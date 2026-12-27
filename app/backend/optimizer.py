"""Automatic parameter optimizer for our line.

Strategy: one coordinate search per machine, all five run in parallel rounds.
- Why per machine: the experiments showed each machine's speed responds only to its own
  settings, so five small searches replace one search over 19 parameters.
- Per parameter: try best + step; if not better, best - step; if neither, halve the step and
  move on. A better value is kept and the same direction tried again.
- A parameter that changes nothing in either direction at the first step is skipped from then
  on (the factory reference says not to assume a parameter responds at all).
- Then, per parameter, move to the centre of its "good band" (the values measured within
  MIN_GAIN of the best) and confirm it there. The live factory turned out to respond in steps
  (about 74% / 83% / 93% speed), and the search otherwise ends on the first good value it
  found, which can sit right at the edge of the band where a small drift drops a level.
- Done when every parameter is centred, below MIN_STEP or skipped. The best settings are then sent.

Score per machine: performance x quality x availability, where availability only counts
faults and emergency stops. Scheduled maintenance runs on a fixed timer whatever the settings,
and one 90 s maintenance inside a 5-minute evaluation would make a good setting look 30% worse.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, Field

from factory import MACHINE_TYPES, MachineType
from oee import WINDOW, Sample, StateEvent, cycle_counts, performance, state_durations

log = logging.getLogger("optimizer")

SETTLE = timedelta(seconds=15)  # let the machine change over before measuring
FIRST_STEP = 0.25  # first step, as a fraction of the parameter's range
MIN_STEP = FIRST_STEP / 8  # stop refining a parameter below this
MIN_GAIN = 0.01  # a change must beat the best score by this much to count (noise margin)
MIN_RUNNING = 5  # running throughput readings needed for a score
MAX_RETRIES = 1  # re-measure a trial that had too little data this many times


class Score(BaseModel, frozen=True):
    value: float
    availability: float  # faults and e-stops only; maintenance excluded
    performance: float
    quality: float
    running: int  # running readings it's based on


def score_machine(machine_type: str, states: list[StateEvent], samples: list[Sample],
                  start: datetime, end: datetime) -> Score | None:
    """Score one machine over [start, end], or None if there's too little data to judge."""
    running = sum(1 for s in samples if start < s.at <= end and s.throughput > 0)
    good, bad = cycle_counts(states, start, end)
    if running < MIN_RUNNING or good + bad == 0:
        return None
    durations = state_durations(states, start, end)
    scheduled = sum(seconds for state, seconds in durations.items() if state not in ("off", "maintenance"))
    unplanned = durations.get("fault", 0.0) + durations.get("emergency-stop", 0.0)
    if scheduled == 0:
        return None
    A = (scheduled - unplanned) / scheduled
    P = performance(machine_type, samples, start, end)
    Q = good / (good + bad)
    return Score(value=A * P * Q, availability=A, performance=P, quality=Q, running=running)


class Trial(BaseModel):
    round: int
    params: dict[str, float]
    param: str | None = None  # None for the baseline measurement
    change: str
    score: Score | None = None
    outcome: str = "measuring"
    centring: bool = False  # a move to the centre of the parameter's good band


class Search(BaseModel):
    """Coordinate search with step halving for one machine. Pure: no clock, no I/O."""

    machine_type: MachineType
    ranges: dict[str, tuple[float, float]]
    best: dict[str, float]
    best_score: float | None = None
    baseline_score: float | None = None
    steps: dict[str, float]
    param_index: int = 0
    direction: int = 1
    improved: bool = False  # the current parameter already improved: don't step back where we came from
    first_deltas: dict[str, list[float]] = Field(default_factory=dict)
    inert: list[str] = Field(default_factory=list)
    centres: dict[str, float | None] | None = None  # worked out once, when the search proper ends
    centred: list[str] = Field(default_factory=list)  # parameters already offered a centring trial
    pending: Trial | None = None
    retries: int = 0
    history: list[Trial] = Field(default_factory=list)
    done: bool = False

    @classmethod
    def begin(cls, machine_type: MachineType, ranges: dict[str, tuple[float, float]],
              params: dict[str, float]) -> "Search":
        return cls(machine_type=machine_type, ranges=ranges, best=dict(params),
                   steps={name: FIRST_STEP for name in ranges})

    def active(self) -> list[str]:
        return [p for p in self.ranges if p not in self.inert and self.steps[p] >= MIN_STEP]

    def next_trial(self, round_: int) -> Trial | None:
        """The settings to measure next round, or None when the search is done."""
        if self.pending:
            return self.pending  # re-measure: last round had too little data
        if self.best_score is None:
            self.pending = Trial(round=round_, params=dict(self.best), change="baseline (current settings)")
            return self.pending
        names = list(self.ranges)
        for _ in range(4 * len(names)):  # enough to pass over every parameter in both directions
            if not self.active():
                break
            name = names[self.param_index % len(names)]
            if name not in self.active():
                self._next_param()
                continue
            lo, hi = self.ranges[name]
            value = round(min(hi, max(lo, self.best[name] + self.direction * self.steps[name] * (hi - lo))), 3)
            if value == self.best[name]:  # already at the edge of the range in this direction
                self._direction_failed(name)
                continue
            self.pending = Trial(round=round_, params={**self.best, name: value}, param=name,
                                 change=f"{name} {self.best[name]:g} → {value:g}")
            return self.pending
        return self.next_centring(round_)

    def next_centring(self, round_: int) -> Trial | None:
        if self.centres is None:  # all at once: a kept centring trial changes `best` for the rest
            self.centres = {name: self.band_centre(name) for name in self.ranges if name not in self.inert}
        for name, centre in self.centres.items():
            if name in self.centred:
                continue
            self.centred.append(name)
            lo, hi = self.ranges[name]
            if centre is not None and abs(centre - self.best[name]) > MIN_STEP * (hi - lo) / 2:
                self.pending = Trial(round=round_, params={**self.best, name: centre}, param=name, centring=True,
                                     change=f"{name} {self.best[name]:g} → {centre:g} (centre of good band)")
                return self.pending
        self.done = True
        return None

    def band_centre(self, name: str) -> float | None:
        """Middle of the values of `name` that scored within MIN_GAIN of the best, measured with
        every other parameter at its current best value."""
        others = {k: v for k, v in self.best.items() if k != name}
        good = [
            t.params[name] for t in self.history
            if t.score and t.score.value >= self.best_score - MIN_GAIN
            and all(t.params.get(k) == v for k, v in others.items())
        ]
        return round((min(good) + max(good)) / 2, 3) if good else None

    def report(self, score: Score | None) -> None:
        trial = self.pending
        if score is None:
            if trial.param is None or self.retries < MAX_RETRIES:
                self.retries += 1
                trial.outcome = "too little data, measuring again"
                return
            trial.outcome = "too little data, skipped"
            self._finish(trial)
            if not trial.centring:
                self._direction_failed(trial.param)
            return
        trial.score = score
        if trial.param is None:
            self.best_score = self.baseline_score = score.value
            trial.outcome = "baseline"
            self._finish(trial)
            return
        name, delta = trial.param, score.value - self.best_score
        if trial.centring:
            if delta >= -MIN_GAIN:
                self.best, self.best_score = dict(trial.params), max(self.best_score, score.value)
                trial.outcome = f"as good at the centre ({delta * 100:+.1f} pts), kept"
            else:
                trial.outcome = f"worse at the centre ({delta * 100:+.1f} pts), edge value kept"
            self._finish(trial)
            return
        if self.steps[name] == FIRST_STEP:
            self.first_deltas.setdefault(name, []).append(delta)
        if delta > MIN_GAIN:
            self.best, self.best_score = dict(trial.params), score.value
            self.improved = True
            trial.outcome = f"better (+{delta * 100:.1f} pts), kept"
        elif (self.steps[name] == FIRST_STEP and self.direction == -1
              and all(abs(d) < MIN_GAIN for d in self.first_deltas[name])):
            self.inert.append(name)
            trial.outcome = "no effect either way, parameter skipped"
            self._next_param()
        else:
            trial.outcome = f"{'worse' if delta < -MIN_GAIN else 'no clear change'} ({delta * 100:+.1f} pts)"
            self._direction_failed(name)
        self._finish(trial)

    def _finish(self, trial: Trial) -> None:
        self.pending, self.retries = None, 0
        self.history.append(trial)

    def _next_param(self) -> None:
        self.param_index += 1
        self.direction, self.improved = 1, False

    def _direction_failed(self, name: str) -> None:
        if self.direction == 1 and not self.improved:
            self.direction = -1
        else:
            self.steps[name] /= 2
            self._next_param()


class Optimizer:
    """Runs the five searches in rounds against the live factory: send every machine its next
    trial, wait SETTLE + a full evaluation window, score each machine, repeat."""

    def __init__(self, send: Callable[[str, dict], Awaitable[object]],
                 history: Callable[[str], tuple[list[StateEvent], list[Sample]]],
                 connected: Callable[[], bool], path: Path | None = None,
                 evaluation: timedelta = WINDOW, settle: timedelta = SETTLE):
        self.send, self.history, self.connected = send, history, connected
        self.path, self.evaluation, self.settle = path, evaluation, settle
        self.state = "idle"  # idle | running | stopping | finished | stopped | failed
        self.message = ""
        self.round = 0
        self.measuring_from: datetime | None = None
        self.measuring_until: datetime | None = None
        self.searches: dict[str, Search] = {}
        self.task: asyncio.Task | None = None
        self.load()

    @property
    def running(self) -> bool:
        return self.state in ("running", "stopping")

    def start(self, params: dict[str, dict[str, float]], ranges: dict[str, dict]) -> None:
        self.searches = {t: Search.begin(t, ranges[t], params[t]) for t in MACHINE_TYPES}
        self.state, self.round, self.message = "running", 0, ""
        self.task = asyncio.create_task(self.run())

    def stop(self) -> None:
        if self.state == "running":
            self.state = "stopping"

    async def shutdown(self) -> None:
        self.stop()
        if self.task:
            await self.task

    async def run(self) -> None:
        try:
            while self.state == "running":
                trials = {t: s.next_trial(self.round + 1) for t, s in self.searches.items() if not s.done}
                trials = {t: trial for t, trial in trials.items() if trial}
                if not trials:
                    self.state = "finished"
                    break
                if not await self.send_all(trials):
                    continue
                self.round += 1
                self.measuring_from = datetime.now(UTC) + self.settle
                self.measuring_until = self.measuring_from + self.evaluation
                log.info("round %d: %s", self.round, {t: trial.change for t, trial in trials.items()})
                while datetime.now(UTC) < self.measuring_until and self.state == "running":
                    await asyncio.sleep(1)
                if self.state != "running":
                    break
                for machine_type in trials:
                    states, samples = self.history(machine_type)
                    score = score_machine(machine_type, states, samples, self.measuring_from, self.measuring_until)
                    self.searches[machine_type].report(score)
                self.save()
        except Exception as error:
            log.exception("optimizer failed")
            self.state, self.message = "failed", f"stopped by an error: {error}"
        finally:
            self.measuring_from = self.measuring_until = None
            await self.apply_best()
            if self.state in ("running", "stopping"):
                self.state = "stopped"
            self.save()

    async def send_all(self, trials: dict[str, Trial]) -> bool:
        """Send every trial. On a lost connection, wait for it to come back and retry the round."""
        try:
            for machine_type, trial in trials.items():
                await self.send(machine_type, trial.params)
            self.message = ""
            return True
        except ConnectionError:
            self.message = "factory disconnected: waiting to resume"
            while not self.connected() and self.state == "running":
                await asyncio.sleep(1)
            return False

    async def apply_best(self) -> None:
        """Leave every machine on the best settings found, whatever ended the search."""
        for machine_type, search in self.searches.items():
            if search.best_score is None:
                continue
            try:
                await self.send(machine_type, search.best)
            except Exception as error:
                log.warning("could not apply best settings to %s: %s", machine_type, error)
                self.message = f"could not apply the best settings to {machine_type}: {error}"

    def status(self) -> dict:
        return {
            "state": self.state,
            "message": self.message,
            "round": self.round,
            "measuringFrom": self.measuring_from,
            "measuringUntil": self.measuring_until,
            "evaluationSeconds": self.evaluation.total_seconds(),
            "machines": [search.model_dump() for search in self.searches.values()],
        }

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(exist_ok=True)
            data = {"state": self.state, "round": self.round,
                    "searches": {t: s.model_dump(mode="json") for t, s in self.searches.items()}}
            self.path.write_text(json.dumps(data, indent=1))

    def load(self) -> None:
        """Show the last run's result after a restart. A run is never resumed automatically."""
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
            self.searches = {t: Search.model_validate(s) for t, s in data["searches"].items()}
            self.round = data["round"]
            self.state = data["state"] if data["state"] in ("finished", "failed") else "stopped"
        except (ValueError, KeyError):
            log.warning("ignoring saved optimizer state in an unknown format")
