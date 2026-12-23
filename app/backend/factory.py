from datetime import datetime
from typing import Literal

from pydantic import BaseModel

MachineType = Literal["die-saw", "die-bonder", "wire-bonder", "mold-press", "trim-form"]
MachineState = Literal["idle", "running", "fault", "maintenance", "emergency-stop", "off"]

MACHINE_TYPES: tuple[MachineType, ...] = (
    "die-saw",
    "die-bonder",
    "wire-bonder",
    "mold-press",
    "trim-form",
)

DOWNTIME_STATES = {"fault", "maintenance", "emergency-stop"}  # "off" = not scheduled

IDEAL_THROUGHPUT: dict[str, float] = {  # cycles/hour
    "die-saw": 450,
    "die-bonder": 300,
    "wire-bonder": 360,
    "mold-press": 240,
    "trim-form": 360,
}

PARAM_RANGES: dict[str, dict[str, tuple[float, float]]] = {
    "die-saw": {"rpm": (15000, 30000), "bladeSpeed": (10, 100), "coolingFlow": (5, 15)},
    "die-bonder": {
        "temperature": (100, 220),
        "vacuumPressure": (40, 100),
        "bondForce": (5, 50),
        "pickSpeed": (50, 500),
    },
    "wire-bonder": {
        "temperature": (150, 250),
        "bondForce": (10, 60),
        "wireLength": (10, 50),
        "loopHeight": (50, 300),
    },
    "mold-press": {
        "moldTemperature": (150, 200),
        "pressure": (500, 1500),
        "cureTime": (8, 25),
        "clampForce": (10, 50),
    },
    "trim-form": {
        "stampForce": (1, 10),
        "formAngle": (0, 45),
        "cutDepth": (0.1, 2.0),
        "feedRate": (5, 50),
    },
}


class StateMessage(BaseModel):
    machineId: str
    lineId: str
    machineType: MachineType
    state: MachineState
    timestamp: datetime
    uptime_seconds: float


class TelemetryMessage(BaseModel):
    machineId: str
    lineId: str
    machineType: MachineType
    timestamp: datetime
    sensors: dict[str, float]


def validate_start_command(machine_type: str, params: dict) -> dict[str, float]:
    ranges = PARAM_RANGES.get(machine_type)
    if ranges is None:
        raise ValueError(f"unknown machine type {machine_type!r}")
    if not params:
        raise ValueError("at least one parameter is required")

    errors = []
    for name, value in params.items():
        if name not in ranges:
            errors.append(f"{name}: not a parameter of {machine_type} (expected {sorted(ranges)})")
        elif isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{name}: must be a number")
        elif not ranges[name][0] <= value <= ranges[name][1]:
            errors.append(f"{name}: {value} outside {ranges[name][0]}–{ranges[name][1]}")
    if errors:
        raise ValueError("; ".join(errors))
    return dict(params)
