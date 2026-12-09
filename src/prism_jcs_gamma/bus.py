"""Native Prism binary endpoints. No alternate messaging implementation."""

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
            name, "JCS gamma probe binary messaging",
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

    def publish(self, topic, message):
        if not self.connection.is_connected():
            raise ConnectionError("NATS is disconnected")
        sender = self.senders.get(topic)
        if sender is None:
            config = self.prism.BinarySenderConfig()
            config.id = topic
            config.destination = topic
            config.flushAfterSend = True
            config.timeoutMs = 1000
            sender = self.app.create_binary_sender(self.result, self.connection, config)
            self.senders[topic] = sender
        # Prism adds its native binary transport framing around these protobuf bytes.
        sender.send(message.SerializeToString())

    def subscribe(self, topic, callback):
        config = self.prism.BinaryReceiverConfig()
        config.id = topic
        config.source = topic
        receiver = self.app.create_binary_receiver(self.result, self.connection, config)
        receiver.on_receive(lambda payload, source: callback(payload))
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
