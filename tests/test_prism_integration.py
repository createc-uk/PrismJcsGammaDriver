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
    def __init__(self, message_type):
        self.message_type = message_type
        self.condition = threading.Condition()
        self.values = []

    def receive(self, payload):
        message = self.message_type()
        message.ParseFromString(payload)
        with self.condition:
            self.values.append(message)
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
        from prism_jcs_gamma.proto import gamma_probe_pb2

        self.PrismBus = PrismBus
        self.pb = gamma_probe_pb2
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

    def _reading(self, **overrides):
        pb = self.pb
        values = dict(
            schema_version=1, probe_id="probe_1", serial_number="0157", sequence=1,
            timestamp_ns=time.time_ns(), dose_rate_usvh=246.8, average_dose_rate_usvh=246.8,
            raw_dose_rate_usvh=123.4, sample_count=1, calibration_factor=2,
            threshold_usvh=150, hysteresis_usvh=1, alarm=pb.ALARM_ACTIVE,
            health=pb.ProbeHealth(overload=pb.HEALTH_OK, lifetime_counts=pb.HEALTH_OK,
                                  ht_fault=pb.HEALTH_OK, no_counts=pb.HEALTH_OK),
            instance_id=self.instance_id,
        )
        values.update(overrides)
        return pb.DoseReading(**values)

    def _status(self, **overrides):
        values = dict(schema_version=1, probe_id="probe_1", timestamp_ns=time.time_ns(),
                      state=self.pb.STATE_WAITING, alarm=self.pb.ALARM_UNKNOWN,
                      instance_id=self.instance_id)
        values.update(overrides)
        return self.pb.ProbeStatus(**values)

    def _subscriptions(self, bus):
        readings, statuses = _Messages(self.pb.DoseReading), _Messages(self.pb.ProbeStatus)
        bus.subscribe(self.prefix + ".Reading", readings.receive)
        bus.subscribe(self.prefix + ".Status", statuses.receive)
        # Prove subscription readiness over the actual native transport. A PONG
        # alone does not prove that Python's receiving callback has run.
        bus.publish(self.prefix + ".Status", self._status(probe_id="subscription_ready"))
        statuses.wait_for(lambda value: value.probe_id == "subscription_ready")
        return readings, statuses

    def test_binary_protobuf_roundtrip_and_failed_broker_publish(self):
        bus = self._bus()
        readings, statuses = self._subscriptions(bus)
        expected = self._reading()
        expected_status = self._status(
            state=self.pb.STATE_WARNING, alarm=self.pb.ALARM_ACTIVE,
            health=expected.health, serial_number=expected.serial_number,
            last_sample_timestamp_ns=expected.timestamp_ns, last_sequence=expected.sequence,
        )
        bus.publish(self.prefix + ".Reading", expected)
        bus.publish(self.prefix + ".Status", expected_status)
        self.assertEqual(readings.wait_for(lambda value: value.probe_id == "probe_1"), expected)
        self.assertEqual(statuses.wait_for(lambda value: value.probe_id == "probe_1"), expected_status)

        _stop_process(self.broker)
        # Native is_connected() can remain true while NATS is reconnecting. The
        # synchronous publication/flush must still expose the failed delivery.
        with self.assertRaises((RuntimeError, ConnectionError)):
            bus.publish(self.prefix + ".Reading", self._reading(sequence=2))

    def test_tcp_driver_crc_freshness_dashboard_and_clean_sigterm(self):
        from prism_jcs_gamma.protocol import crc_ccitt
        import yaml

        pb = self.pb
        bus = self._bus()
        readings, statuses = self._subscriptions(bus)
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
        startup = statuses.wait_for(lambda value: value.probe_id == "probe_1" and value.state == pb.STATE_WAITING)
        self.assertEqual(startup.alarm, pb.ALARM_UNKNOWN)
        self.assertEqual(startup.last_sequence, 0)
        self.assertEqual(startup.last_sample_timestamp_ns, 0)
        self.assertEqual([startup.health.overload, startup.health.lifetime_counts,
                          startup.health.ht_fault, startup.health.no_counts], [pb.HEALTH_UNKNOWN] * 4)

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
        rejected = statuses.wait_for(lambda value: value.probe_id == "probe_1"
                                     and value.state == pb.STATE_ERROR and value.last_sequence == 0)
        self.assertEqual(rejected.alarm, pb.ALARM_UNKNOWN)
        self.assertEqual(readings.snapshot(), [])

        peer.sendall(valid)
        reading = readings.wait_for(lambda value: value.probe_id == "probe_1")
        self.assertEqual(reading.schema_version, 1)
        self.assertEqual(reading.sequence, 1)
        self.assertEqual(reading.serial_number, "0157")
        self.assertEqual(len(reading.instance_id), 16)
        self.assertEqual(reading.instance_id, startup.instance_id)
        self.assertGreater(reading.timestamp_ns, 0)
        self.assertLessEqual(reading.timestamp_ns, time.time_ns())
        self.assertAlmostEqual(reading.raw_dose_rate_usvh, 123.4)
        self.assertAlmostEqual(reading.dose_rate_usvh, 246.8)
        self.assertAlmostEqual(reading.average_dose_rate_usvh, 246.8)
        self.assertEqual(reading.sample_count, 1)
        self.assertEqual(reading.alarm, pb.ALARM_ACTIVE)

        def dashboard_has_reading():
            value = snapshot()
            return value if value and len(value["series"][0]["samples"]) == 1 else None

        displayed = self._wait_until(dashboard_has_reading, process=dashboard)["series"][0]
        self.assertAlmostEqual(displayed["samples"][0][1], 246.8)
        self.assertTrue(displayed["alarm_active"])
        peer.sendall(invalid)
        statuses.wait_for(lambda value: value.probe_id == "probe_1"
                          and value.state == pb.STATE_ERROR and value.last_sequence == 1)
        stale = statuses.wait_for(lambda value: value.probe_id == "probe_1"
                                  and value.state == pb.STATE_STALE and value.last_sequence == 1)
        self.assertEqual(stale.alarm, pb.ALARM_ACTIVE)
        self.assertEqual(stale.last_sample_timestamp_ns, reading.timestamp_ns)
        self.assertEqual([stale.health.overload, stale.health.lifetime_counts,
                          stale.health.ht_fault, stale.health.no_counts], [pb.HEALTH_UNKNOWN] * 4)
        self.assertEqual(len(readings.snapshot()), 1)

        def dashboard_is_stale():
            value = snapshot()
            if not value:
                return None
            row = value["series"][0]
            if (row["age_seconds"] is not None and row["age_seconds"] >= value["stale_timeout"]
                    and row["diagnostics"] is not None and row["diagnostics"]["state"] == pb.STATE_STALE):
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
