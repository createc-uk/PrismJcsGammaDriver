import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from prism_jcs_gamma import dashboard
from prism_jcs_gamma.proto import gamma_probe_pb2 as pb


EPOCH_NS = 1_800_000_000_000_000_000
INSTANCE_ID = b"abcdefghijklmnop"


def config():
    return SimpleNamespace(stale_timeout=5.0, probes=[
        SimpleNamespace(id="probe_1", topic_prefix="gamma.probe1", name="Import Drum Probe",
                        expected_serial="0157", dose_threshold_usvh=150.0),
        SimpleNamespace(id="probe_2", topic_prefix="gamma.probe2", name="LLW Drum Probe",
                        expected_serial="0158", dose_threshold_usvh=75.0),
    ])


def reading(**changes):
    values = dict(
        schema_version=1, probe_id="probe_1", serial_number="0157", sequence=1,
        timestamp_ns=EPOCH_NS, dose_rate_usvh=0.0, average_dose_rate_usvh=0.0,
        raw_dose_rate_usvh=0.0, sample_count=1, calibration_factor=1.0,
        threshold_usvh=150.0, hysteresis_usvh=1.0, alarm=1,
        health=pb.ProbeHealth(overload=1, lifetime_counts=1, ht_fault=1, no_counts=1),
        instance_id=INSTANCE_ID,
    )
    values.update(changes)
    return pb.DoseReading(**values)


def status(**changes):
    values = dict(
        schema_version=1, probe_id="probe_1", serial_number="0157",
        timestamp_ns=EPOCH_NS, state=2, alarm=1,
        health=pb.ProbeHealth(overload=1, lifetime_counts=1, ht_fault=1, no_counts=1),
        last_sample_timestamp_ns=EPOCH_NS, last_sequence=1, detail="Normal operation",
        instance_id=INSTANCE_ID,
    )
    values.update(changes)
    return pb.ProbeStatus(**values)


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.monotonic = patch.object(dashboard.time, "monotonic", return_value=100.0).start()
        self.wall = patch.object(dashboard.time, "time_ns", return_value=EPOCH_NS).start()
        self.history = dashboard.DoseHistory(config())
        self.addCleanup(patch.stopall)

    def test_starts_unknown_and_keeps_configured_positions_independent(self):
        initial = self.history.snapshot()["series"]
        self.assertTrue(all(row["alarm_active"] is None for row in initial))
        self.assertTrue(all(row["age_seconds"] is None for row in initial))
        self.assertTrue(self.history.record_reading("probe_1", reading()))
        first, second = self.history.snapshot()["series"]
        self.assertEqual(first["samples"], [(0.0, 0.0)])
        self.assertEqual(first["topic"], "gamma.probe1.Reading")
        self.assertEqual(first["probe_name"], "Import Drum Probe")
        self.assertEqual(first["diagnostics"]["hardware_id"], "0157")
        self.assertIs(first["alarm_active"], False)
        self.assertEqual(second["samples"], [])
        self.assertIsNone(second["diagnostics"])
        self.assertEqual(second["threshold_usvh"], 75.0)

    def test_driver_average_is_not_recomputed_and_alarm_is_typed(self):
        self.history.record_reading("probe_1", reading(
            dose_rate_usvh=200.0, average_dose_rate_usvh=20.0, alarm=2,
            health=pb.ProbeHealth(overload=1, lifetime_counts=1, ht_fault=2, no_counts=1),
        ))
        result = self.history.snapshot()["series"][0]
        self.assertEqual(result["average_samples"], [(0.0, 20.0)])
        self.assertTrue(result["alarm_active"])
        self.assertEqual(result["diagnostics"]["state"], 3)
        self.assertEqual(result["diagnostics"]["flags"]["ht_fault"], "FAULT")

    def test_heartbeat_does_not_refresh_measurement_or_clear_a_latched_alarm(self):
        self.history.record_reading("probe_1", reading(alarm=2))
        self.monotonic.return_value = 106.0
        self.wall.return_value = EPOCH_NS + 6_000_000_000
        self.history.record_status("probe_1", status(
            timestamp_ns=self.wall.return_value, state=4, alarm=2, detail="No fresh data",
        ))
        result = self.history.snapshot()["series"][0]
        self.assertEqual(result["age_seconds"], 6.0)
        self.assertEqual(result["average_age_seconds"], 6.0)
        self.assertEqual(result["diagnostics"]["state"], 4)
        self.assertEqual(result["diagnostics"]["age_seconds"], 0.0)
        self.assertTrue(result["alarm_active"])

    def test_delayed_readings_keep_their_existing_age(self):
        self.wall.return_value = EPOCH_NS + 8_000_000_000
        self.history.record_reading("probe_1", reading())
        self.assertEqual(self.history.snapshot()["series"][0]["age_seconds"], 8.0)
        self.monotonic.return_value = 102.0
        self.assertEqual(self.history.snapshot()["series"][0]["age_seconds"], 10.0)

    def test_duplicate_and_out_of_order_readings_do_not_refresh_age(self):
        self.history.record_reading("probe_1", reading())
        self.monotonic.return_value = 106.0
        self.wall.return_value = EPOCH_NS + 6_000_000_000
        self.assertFalse(self.history.record_reading("probe_1", reading()))
        self.assertFalse(self.history.record_reading("probe_1", reading(timestamp_ns=EPOCH_NS - 1)))
        result = self.history.snapshot()["series"][0]
        self.assertEqual(len(result["samples"]), 1)
        self.assertEqual(result["age_seconds"], 6.0)

    def test_older_reading_cannot_overwrite_newer_error_status(self):
        self.wall.return_value = EPOCH_NS + 2_000_000_000
        self.history.record_status("probe_1", status(timestamp_ns=self.wall.return_value,
                                                    state=5, alarm=2, detail="Read failed"))
        self.history.record_reading("probe_1", reading())
        result = self.history.snapshot()["series"][0]
        self.assertEqual(result["diagnostics"]["state"], 5)
        self.assertTrue(result["alarm_active"])

    def test_history_bounded_and_restart_sequence_accepted(self):
        for index in range(305):
            self.history.record_reading("probe_1", reading(sequence=index + 1,
                timestamp_ns=EPOCH_NS + index, dose_rate_usvh=float(index)))
        self.history.record_reading("probe_1", reading(sequence=1, timestamp_ns=EPOCH_NS + 306,
                                                      instance_id=b"ponmlkjihgfedcba"))
        result = self.history.snapshot()["series"][0]
        self.assertEqual(len(result["samples"]), 300)
        self.assertEqual(result["samples"][0][1], 6.0)
        self.assertEqual(result["samples"][-1][1], 0.0)

    def test_invalid_numeric_identity_and_enum_fields_do_not_change_state(self):
        for changes in (
            {"dose_rate_usvh": float("nan")}, {"average_dose_rate_usvh": float("inf")},
            {"raw_dose_rate_usvh": -1.0}, {"calibration_factor": 0.0},
            {"alarm": 99}, {"schema_version": 0}, {"sample_count": 0}, {"instance_id": b""},
            {"sequence": 0}, {"serial_number": "9999"}, {"probe_id": "probe_2"},
            {"timestamp_ns": 0}, {"timestamp_ns": EPOCH_NS + 6_000_000_000},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.history.record_reading("probe_1", reading(**changes))
        self.assertEqual(self.history.snapshot()["series"][0]["samples"], [])

    def test_unknown_startup_status_keeps_alarm_and_health_unknown(self):
        self.history.record_status("probe_1", status(
            state=1, alarm=0, serial_number="", last_sample_timestamp_ns=0, last_sequence=0,
            health=pb.ProbeHealth(overload=0, lifetime_counts=0, ht_fault=0, no_counts=0),
        ))
        result = self.history.snapshot()["series"][0]
        self.assertIsNone(result["alarm_active"])
        self.assertIsNone(result["age_seconds"])
        self.assertTrue(all(value is None for value in result["diagnostics"]["flags"].values()))

    def test_reading_requires_concrete_health_flags_and_alarm(self):
        messages = []
        for field in ("health", "alarm"):
            message = reading()
            message.ClearField(field)
            messages.append(message)
        for flag in dashboard.HEALTH_FLAGS:
            message = reading()
            setattr(message.health, flag, pb.HEALTH_UNKNOWN)
            messages.append(message)
        for message in messages:
            with self.subTest(message=message), self.assertRaises(ValueError):
                self.history.record_reading("probe_1", message)
        row = self.history.snapshot()["series"][0]
        self.assertEqual(row["samples"], [])
        self.assertIsNone(row["diagnostics"])
        self.assertIsNone(row["alarm_active"])

    def test_ok_status_rejects_incomplete_or_contradictory_fields(self):
        self.history.record_reading("probe_1", reading(alarm=pb.ALARM_ACTIVE))
        invalid = [status(alarm=pb.ALARM_UNKNOWN), status(alarm=pb.ALARM_ACTIVE),
                   status(last_sample_timestamp_ns=0), status(last_sequence=0),
                   status(serial_number="")]
        for flag in dashboard.HEALTH_FLAGS:
            for value in (pb.HEALTH_UNKNOWN, pb.HEALTH_FAULT):
                message = status()
                setattr(message.health, flag, value)
                invalid.append(message)
        for message in invalid:
            with self.subTest(message=message), self.assertRaises(ValueError):
                self.history.record_status("probe_1", message)
        row = self.history.snapshot()["series"][0]
        self.assertEqual(row["diagnostics"]["state"], pb.STATE_WARNING)
        self.assertTrue(row["alarm_active"])

    def test_new_instance_resets_state_and_late_retired_instance_cannot_replace_it(self):
        self.history.record_reading("probe_1", reading(sequence=10, alarm=2))
        self.wall.return_value = EPOCH_NS + 1_000_000_000
        self.history.record_status("probe_1", status(
            instance_id=b"ponmlkjihgfedcba", timestamp_ns=self.wall.return_value,
            state=1, alarm=0, last_sample_timestamp_ns=0, last_sequence=0,
        ))
        row = self.history.snapshot()["series"][0]
        self.assertIsNone(row["age_seconds"])
        self.assertIsNone(row["alarm_active"])
        self.assertFalse(self.history.record_reading("probe_1", reading(
            sequence=11, timestamp_ns=self.wall.return_value,
        )))
        self.assertTrue(self.history.record_reading("probe_1", reading(
            instance_id=b"ponmlkjihgfedcba", sequence=1, timestamp_ns=self.wall.return_value,
        )))

    def test_binary_callbacks_decode_and_reject_invalid_payload_without_fabricating_zero(self):
        callbacks = {}
        bus = SimpleNamespace(subscribe=lambda topic, callback: callbacks.setdefault(topic, callback))
        dashboard.attach_subscriptions(self.history, bus)
        self.assertEqual(len(callbacks), 4)
        with self.assertLogs(dashboard.LOG, level="WARNING"):
            callbacks["gamma.probe1.Reading"](b"\xff")
            callbacks["gamma.probe1.Reading"](b"")
        self.assertEqual(self.history.snapshot()["series"][0]["samples"], [])
        callbacks["gamma.probe1.Reading"](reading(dose_rate_usvh=12.5).SerializeToString())
        self.assertEqual(self.history.snapshot()["series"][0]["samples"][-1][1], 12.5)


class TestHTTP(unittest.TestCase):
    def test_serves_only_page_and_json_with_no_store(self):
        history = dashboard.DoseHistory(config())
        server = dashboard.make_server(history, page=b"<!doctype html><title>Gamma Monitor</title>", port=0)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urlopen(base + "/", timeout=2) as response:
                self.assertIn(b"Gamma Monitor", response.read())
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            with urlopen(base + "/api/data", timeout=2) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                result = json.load(response)
                self.assertEqual(result["series"][0]["probe_name"], "Import Drum Probe")
            with self.assertRaises(HTTPError) as error:
                urlopen(base + "/../pyproject.toml", timeout=2)
            self.assertEqual(error.exception.code, 404)
            error.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
