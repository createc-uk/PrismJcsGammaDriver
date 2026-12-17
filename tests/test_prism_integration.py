"""Native Prism/NATS integration tests using only loopback simulated hardware.

Set JCS_TEST_NATS_SERVER to a nats-server executable to opt in. The default unit
test run needs neither private Prism nor a running broker. Each test starts and
stops its own broker, uses unique subjects, and leaves other services alone.
"""

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import URLError
from urllib.request import urlopen
import uuid


NATS_EXECUTABLE = os.environ.get("JCS_TEST_NATS_SERVER")


def _unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


class _Messages:
    def __init__(self):
        self.condition = threading.Condition()
        self.values = []

    def receive(self, value):
        with self.condition:
            self.values.append(value)
            self.condition.notify_all()

    def wait_for(self, predicate, timeout=4):
        deadline = time.monotonic() + timeout
        with self.condition:
            while True:
                for message in self.values:
                    if predicate(message):
                        return message
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(
                        "Expected native Prism message was not received; "
                        f"observed {len(self.values)} message(s)"
                    )
                self.condition.wait(remaining)

    def snapshot(self):
        with self.condition:
            return list(self.values)


@unittest.skipUnless(NATS_EXECUTABLE, "Set JCS_TEST_NATS_SERVER for native integration tests")
class TestNativePrismIntegration(unittest.TestCase):
    def setUp(self):
        executable = shutil.which(NATS_EXECUTABLE)
        if executable is None:
            self.fail("JCS_TEST_NATS_SERVER does not identify an executable")
        # Keep imports here: ordinary unit CI does not install private Prism.
        import prism  # noqa: F401
        from prism_jcs_gamma.bus import PrismBus

        self.PrismBus = PrismBus
        temporary = tempfile.TemporaryDirectory(prefix="jcs-native-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.prefix = "integration.jcs." + uuid.uuid4().hex
        self.instance_id = uuid.uuid4().bytes
        self.port = _unused_port()
        self.url = f"nats://127.0.0.1:{self.port}"
        self.broker = self._spawn(
            "broker", [executable, "-a", "127.0.0.1", "-p", str(self.port)]
        )
        self._wait_until(self._broker_listening, process=self.broker)

    def _spawn(self, name, command):
        log_path = self.directory / (name + ".log")
        stream = log_path.open("wb")
        self.addCleanup(stream.close)
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        process = subprocess.Popen(
            command, stdout=stream, stderr=subprocess.STDOUT, env=environment,
        )
        process.test_log_path = log_path
        self.addCleanup(_stop_process, process)
        return process

    def _log(self, process):
        return process.test_log_path.read_text(errors="replace")[-5000:]

    def _wait_until(self, predicate, *, process=None, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process is not None and process.poll() is not None:
                self.fail(f"Process exited early ({process.returncode}):\n{self._log(process)}")
            result = predicate()
            if result:
                return result
            time.sleep(0.025)
        self.fail("Condition did not become true" + (
            f"; process output:\n{self._log(process)}" if process is not None else ""
        ))

    def _broker_listening(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.1):
                return True
        except OSError:
            return False

    def _bus(self):
        # Application installs native process handlers. Restore the runner's
        # handlers after this bus is closed; subprocess CLI tests own theirs.
        previous = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
        self.addCleanup(lambda: [signal.signal(number, handler) for number, handler in previous.items()])
        bus = self.PrismBus(self.url, name="JcsNativeIntegration", native_args=("--no-prism-core", "--quiet"))
        self.addCleanup(bus.close)
        return bus

    def _subscriptions(self, bus):
        from prism_jcs_gamma.protocol import HEALTH_TOPICS
        feeds = {}
        for suffix, value_type in (("Dose", str), ("AverageDose", str), ("Status", str),
                                   ("Healthy", bool), ("Alarm", bool),
                                   *((suffix, bool) for suffix in HEALTH_TOPICS.values())):
            feed = feeds[suffix] = _Messages()
            bus.subscribe(self.prefix + "." + suffix, feed.receive, value_type)
        # Wait until all typed subscriptions receive a real native message.
        for suffix, value in (("Dose", "ready"), ("AverageDose", "ready"),
                              ("Status", "ready"), ("Healthy", False), ("Alarm", False),
                              *((suffix, False) for suffix in HEALTH_TOPICS.values())):
            bus.publish(self.prefix + "." + suffix, value)
            feeds[suffix].wait_for(lambda received: received == value)
        for feed in feeds.values():
            with feed.condition:
                feed.values.clear()
        return feeds

    def test_dashboard_http_starts_before_broker_and_recovers(self):
        import yaml

        _stop_process(self.broker)
        config_path = self.directory / "offline.yaml"
        config_path.write_text(yaml.safe_dump({
            "bus": {"url": self.url},
            "retry_interval": 0.2,
            "probes": [{"id": "probe_1", "topic_prefix": self.prefix}],
        }))
        http_port = _unused_port()
        dashboard = self._spawn("offline-dashboard", [
            sys.executable, "-c",
            "from prism_jcs_gamma.cli import dashboard_main; raise SystemExit(dashboard_main())",
            "--config", str(config_path), "--port", str(http_port),
            "--prism-arg=--no-prism-core", "--prism-arg=--quiet",
        ])
        api = f"http://127.0.0.1:{http_port}/api/data"

        def snapshot():
            try:
                with urlopen(api, timeout=0.3) as response:
                    return json.load(response)
            except (OSError, URLError):
                return None

        initial = self._wait_until(snapshot, process=dashboard, timeout=5)
        self.assertIs(initial["broker_connected"], False)
        self.assertEqual(initial["series"][0]["samples"], [])
        self.broker = self._spawn("late-broker", [
            shutil.which(NATS_EXECUTABLE), "-a", "127.0.0.1", "-p", str(self.port),
        ])
        self._wait_until(self._broker_listening, process=self.broker)

        def connected():
            data = snapshot()
            return data and data["broker_connected"]

        self._wait_until(connected, process=dashboard, timeout=12)
        bus = self._bus()

        def delivered():
            bus.publish(self.prefix + ".Dose", "1.3")
            bus.publish(self.prefix + ".Status", "OK")
            data = snapshot()
            return data and data["series"][0]["samples"]

        self._wait_until(delivered, process=dashboard, timeout=5)
        dashboard.terminate()
        dashboard.wait(timeout=3)
        self.assertEqual(dashboard.returncode, 0, self._log(dashboard))

    def test_standard_primitive_roundtrip(self):
        bus = self._bus()
        feeds = self._subscriptions(bus)
        for suffix, value in (("Dose", "246.8"), ("AverageDose", "0.39"), ("Status", "WARNING"),
                              ("Healthy", True), ("Alarm", True)):
            bus.publish(self.prefix + "." + suffix, value)
            received = feeds[suffix].wait_for(lambda received: received == value)
            self.assertIs(type(received), type(value))
        with self.assertRaises(TypeError):
            bus.publish(self.prefix + ".Dose", True)

    def test_tcp_driver_crc_freshness_dashboard_and_clean_sigterm(self):
        from prism_jcs_gamma.protocol import HEALTH_TOPICS, crc_ccitt
        import yaml

        bus = self._bus()
        feeds = self._subscriptions(bus)
        readings, statuses = feeds["Dose"], feeds["Status"]
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4)
        probe_port = listener.getsockname()[1]
        config_path = self.directory / "probe.yaml"
        config_path.write_text(yaml.safe_dump({
            "bus": {"url": self.url},
            "connection": {"mode": "tcp", "tcp_host": "127.0.0.1", "tcp_port": probe_port,
                           "read_timeout": 0.1},
            "stale_timeout": 1.2, "status_interval": 0.2, "retry_interval": 0.1,
            "probes": [{"id": "probe_1", "topic_prefix": self.prefix, "expected_serial": "0157",
                        "name": "Simulated probe", "calibration_factor": 2,
                        "dose_threshold_usvh": 150, "alarm_hysteresis_usvh": 1}],
        }), encoding="utf-8")
        common = ["--config", str(config_path), "--prism-arg=--no-prism-core", "--prism-arg=--quiet"]
        driver = self._spawn("driver", [sys.executable, "-m", "prism_jcs_gamma", *common])
        peer, _ = listener.accept()
        self.addCleanup(peer.close)
        statuses.wait_for(lambda value: value == "WAITING")
        feeds["Healthy"].wait_for(lambda value: value is False)
        self.assertEqual(feeds["Alarm"].snapshot(), [])
        self.assertEqual(readings.snapshot(), [])

        http_port = _unused_port()
        dashboard = self._spawn("dashboard", [
            sys.executable, "-c",
            "from prism_jcs_gamma.cli import dashboard_main; raise SystemExit(dashboard_main())",
            *common, "--port", str(http_port),
        ])
        api = f"http://127.0.0.1:{http_port}/api/data"

        def snapshot():
            try:
                with urlopen(api, timeout=0.3) as response:
                    return json.load(response)
            except (OSError, URLError):
                return None

        initial = self._wait_until(snapshot, process=dashboard)["series"][0]
        self.assertEqual(initial["samples"], [])
        self.assertIsNone(initial["alarm_active"])
        self.assertIsNone(initial["age_seconds"])

        prefix = b"$06,0157,1111,123.4*"
        checksum = crc_ccitt(prefix)
        invalid = prefix + f"{checksum ^ 1:04X}\r".encode("ascii")
        valid = prefix + f"{checksum:04X}\r".encode("ascii")
        peer.sendall(invalid)
        statuses.wait_for(lambda value: value == "ERROR")
        self.assertEqual(feeds["Alarm"].snapshot(), [])
        self.assertEqual(readings.snapshot(), [])

        peer.sendall(valid)
        self.assertAlmostEqual(float(readings.wait_for(lambda value: value != "")), 246.8)
        self.assertAlmostEqual(float(feeds["AverageDose"].wait_for(lambda value: value != "")), 246.8)
        feeds["Alarm"].wait_for(lambda value: value is True)
        feeds["Healthy"].wait_for(lambda value: value is True)
        statuses.wait_for(lambda value: value == "WARNING")
        for suffix in HEALTH_TOPICS.values():
            feeds[suffix].wait_for(lambda value: value is True)

        def dashboard_has_reading():
            value = snapshot()
            return value if value and len(value["series"][0]["samples"]) == 1 and value["series"][0]["alarm_active"] is True and value["series"][0]["diagnostics"] is not None and all(value["series"][0]["diagnostics"]["flags"][name] == "OK" for name in HEALTH_TOPICS) else None

        displayed = self._wait_until(dashboard_has_reading, process=dashboard)["series"][0]
        self.assertAlmostEqual(displayed["samples"][0][1], 246.8)
        self.assertTrue(displayed["alarm_active"])
        peer.sendall(invalid)
        statuses.wait_for(lambda value: value == "STALE")
        self.assertTrue(feeds["Alarm"].snapshot()[-1])
        self.assertFalse(feeds["Healthy"].snapshot()[-1])
        for suffix in HEALTH_TOPICS.values():
            self.assertIs(feeds[suffix].snapshot()[-1], False)
        self.assertEqual(len(readings.snapshot()), 1)

        def dashboard_is_stale():
            value = snapshot()
            if not value:
                return None
            row = value["series"][0]
            if (row["age_seconds"] is not None and row["age_seconds"] >= value["stale_timeout"]
                    and row["diagnostics"] is not None and row["diagnostics"]["state"] == 4):
                return row
            return None

        stale_row = self._wait_until(dashboard_is_stale, process=dashboard)
        self.assertTrue(stale_row["alarm_active"])
        self.assertTrue(all(value is None for value in stale_row["diagnostics"]["flags"].values()))

        # Regression for native Application replacing handlers installed too
        # early: both public entry points must exit cleanly after SIGTERM.
        for process in (driver, dashboard):
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.fail(f"SIGTERM did not stop the process:\n{self._log(process)}")
            self.assertEqual(process.returncode, 0, self._log(process))


if __name__ == "__main__":
    unittest.main()
