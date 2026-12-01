"""Optional MQTT sensor subscriber; messages are validated by the integration service."""

import json
import logging
import os
import queue
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)


class MQTTTelemetryAdapter:
    def __init__(self):
        self.messages: queue.Queue[dict] = queue.Queue()
        self.client = None

    def start(self) -> bool:
        broker_url = os.getenv("ASSET_MQTT_URL", "").strip()
        if not broker_url:
            return False
        parsed = urlsplit(broker_url)
        if parsed.scheme not in {"mqtt", "mqtts"} or not parsed.hostname:
            raise ValueError("ASSET_MQTT_URL must be an mqtt:// or mqtts:// URL.")
        topic = os.getenv("ASSET_MQTT_TOPIC", "assets/+/telemetry")
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if parsed.scheme == "mqtts":
            client.tls_set()
        username = os.getenv("ASSET_MQTT_USERNAME", "")
        password = os.getenv("ASSET_MQTT_PASSWORD", "")
        if username:
            client.username_pw_set(username, password or None)

        def on_connect(instance, _userdata, _flags, reason_code, _properties):
            if reason_code.is_failure:
                logger.error("MQTT sensor broker connection failed: %s", reason_code)
                return
            instance.subscribe(topic)

        def on_message(_client, _userdata, message):
            try:
                payload = json.loads(message.payload.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("MQTT telemetry payload must be a JSON object.")
                payload["_topic"] = message.topic
                self.messages.put(payload)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                logger.warning("Ignoring invalid JSON telemetry on MQTT topic %s", message.topic)

        client.on_connect = on_connect
        client.on_message = on_message
        client.connect(parsed.hostname, parsed.port or (8883 if parsed.scheme == "mqtts" else 1883), 60)
        client.loop_start()
        self.client = client
        return True

    def stop(self) -> None:
        if self.client is not None:
            self.client.disconnect()
            self.client.loop_stop()
            self.client = None

    def drain(self) -> list[dict]:
        messages = []
        while True:
            try:
                messages.append(self.messages.get_nowait())
            except queue.Empty:
                return messages
