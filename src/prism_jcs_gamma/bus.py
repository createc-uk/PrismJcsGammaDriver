"""Native Prism StringValue and BoolValue endpoints."""

from importlib import import_module
from urllib.parse import urlsplit

from .config import validate_bus_url


class PrismBus:
    def __init__(self, url, name="PrismJcsGammaDriver", native_args=()):
        validate_bus_url(url)
        endpoint = urlsplit(url)
        host = f"[{endpoint.hostname}]" if ":" in endpoint.hostname else endpoint.hostname
        try:
            prism = import_module("prism")
        except ImportError as exc:
            raise RuntimeError(
                "Native Prism is required. Install the pinned dependency with "
                "scripts/install_prism.sh, or use the Docker image."
            ) from exc
        self.prism = prism
        self.senders = {}
        self.receivers = []
        self.app = prism.Application(
            name, "JCS gamma probe messaging",
            [name, "--protocol", "nats", "--server", host,
             "--port", str(endpoint.port or 4222), *native_args],
        )
        self.result = self.app.parse()
        if self.result is None:
            if any(arg in ("--help", "-h") for arg in native_args):
                raise SystemExit(0)
            raise ValueError("Invalid native Prism options")
        self.app.init_logger(self.result)
        self.connection = self.app.create_connection(self.result)
        if self.connection is None or not self.connection.is_connected():
            if self.connection is not None:
                self.connection.close()
            raise ConnectionError("Cannot connect to the configured NATS server")

    def _type(self, value_type):
        from prism.types import StringValue, BoolValue
        if value_type is str:
            return StringValue
        if value_type is bool:
            return BoolValue
        raise TypeError("Only standard Prism strings and booleans are supported")

    def publish(self, topic, value):
        if not self.connection.is_connected():
            raise ConnectionError("NATS is disconnected")
        message_type = self._type(type(value))
        if topic not in self.senders:
            config = self.prism.TextSenderConfig()
            config.id = topic
            config.destination = topic
            text_sender = self.app.create_text_sender(self.result, self.connection, config)
            self.senders[topic] = (message_type, self.prism.JsonSender(message_type, text_sender))
        expected, sender = self.senders[topic]
        if expected is not message_type:
            raise TypeError(f"Cannot change the Prism type of {topic}")
        if sender.send(message_type(value=value)) is False:
            raise ConnectionError(f"Prism send failed: {topic}")

    def subscribe(self, topic, callback, value_type=str):
        config = self.prism.TextReceiverConfig()
        config.id = topic
        config.source = topic
        text_receiver = self.app.create_text_receiver(self.result, self.connection, config)
        receiver = self.prism.JsonReceiver(self._type(value_type), text_receiver)
        receiver.on_receive(lambda message, source: callback(message.value))
        receiver.start()
        self.receivers.append(receiver)
        return receiver

    def close(self):
        for receiver in self.receivers:
            receiver.stop()
        self.receivers.clear()
        self.senders.clear()
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
