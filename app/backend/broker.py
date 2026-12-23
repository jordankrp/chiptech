import asyncio
import json
import logging
import ssl
from collections.abc import Callable
from pathlib import Path

import aiomqtt

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
TOPICS = ("factory/+/+/state", "factory/+/+/telemetry")
RECONNECT_DELAY_S = 5


def load_config(path: Path = ROOT / "config.json") -> dict:
    mqtt = json.loads(path.read_text())["mqtt"]
    return {
        "host": mqtt["endpoint"],
        "port": mqtt.get("port", 8883),
        "client_id": mqtt["clientId"],  # == our line id, the only line we may command
        "ca": ROOT / mqtt["ca"],
        "cert": ROOT / mqtt["cert"],
        "key": ROOT / mqtt["key"],
    }


class Broker:
    def __init__(self, config: dict, on_message: Callable[[str, dict], None]):
        self.config = config
        self.line_id: str = config["client_id"]
        self._on_message = on_message
        self._client: aiomqtt.Client | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None

    async def run(self) -> None:
        """Run forever; reconnect and re-subscribe after any connection loss."""
        tls = ssl.create_default_context(cafile=str(self.config["ca"]))
        tls.load_cert_chain(str(self.config["cert"]), str(self.config["key"]))

        while True:
            try:
                async with aiomqtt.Client(
                    hostname=self.config["host"],
                    port=self.config["port"],
                    identifier=self.config["client_id"],
                    tls_context=tls,
                ) as client:
                    for topic in TOPICS:
                        await client.subscribe(topic, qos=1)
                    self._client = client
                    log.info("connected to %s as %s", self.config["host"], self.line_id)

                    async for message in client.messages:
                        topic = str(message.topic)
                        try:
                            self._on_message(topic, json.loads(message.payload))
                        except Exception as error:  # one bad message must not kill ingestion
                            log.warning("dropped message on %s: %s", topic, error)
            except Exception as error:  # CancelledError is not an Exception, so shutdown works
                log.warning("MQTT connection lost (%s); retrying in %ss", error, RECONNECT_DELAY_S)
            finally:
                self._client = None
            await asyncio.sleep(RECONNECT_DELAY_S)

    async def publish(self, topic: str, payload: dict) -> None:
        # Publishing to another line makes the broker close our connection, so we want to prevent it.
        if not topic.startswith(f"factory/{self.line_id}/"):
            raise PermissionError(f"refusing to publish outside {self.line_id}: {topic}")
        if self._client is None:
            raise ConnectionError("not connected to the MQTT broker")
        await self._client.publish(topic, json.dumps(payload), qos=1)
