import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from prism_jcs_gamma import dashboard
from prism_jcs_gamma.protocol import HEALTH_TOPICS


def config():
    return SimpleNamespace(stale_timeout=5.0, probes=[
        SimpleNamespace(id="probe_1", topic_prefix="gamma.probe1", name="Import Drum Probe",
                        expected_serial="0157", dose_threshold_usvh=150.0),
        SimpleNamespace(id="probe_2", topic_prefix="gamma.probe2", name="LLW Drum Probe",
                        expected_serial="0158", dose_threshold_usvh=75.0),
    ])


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.monotonic = patch.object(dashboard.time, "monotonic", return_value=100.0).start()
        self.history = dashboard.DoseHistory(config())
        self.addCleanup(patch.stopall)

    def record(self, field, value):
        self.history.record("probe_1", field, value)

    def row(self):
        return self.history.snapshot()["series"][0]

    def test_starts_unknown_and_keeps_probes_independent(self):
        self.assertIsNone(self.row()["alarm_active"])
        self.assertIsNone(self.row()["age_seconds"])
        self.record("Dose", "1.3")
        self.record("AverageDose", "0.39")
        self.record("Healthy", True)
        self.record("Alarm", False)
        self.record("Status", "OK")
        first, second = self.history.snapshot()["series"]
        self.assertEqual(first["samples"], [(0.0, 1.3)])
        self.assertEqual(first["average_samples"], [(0.0, 0.39)])
        self.assertEqual(first["topic"], "gamma.probe1.Dose")
        self.assertEqual(first["diagnostics"]["flags"]["healthy"], "OK")
        self.assertIs(first["alarm_active"], False)
        self.assertEqual(second["samples"], [])
        self.assertIsNone(second["diagnostics"])

    def test_status_heartbeat_does_not_refresh_measurement_or_clear_alarm(self):
        self.record("Dose", "200.0")
        self.record("Alarm", True)
        self.record("Healthy", True)
        self.record("Status", "WARNING")
        self.monotonic.return_value = 106.0
        self.record("Healthy", False)
        self.record("Status", "STALE")
        self.assertEqual(self.row()["age_seconds"], 6)
        self.assertIs(self.row()["alarm_active"], True)
        self.assertIsNone(self.row()["diagnostics"]["flags"]["healthy"])

    def test_four_flags_show_individual_health_and_expire(self):
        for i, suffix in enumerate(HEALTH_TOPICS.values()):
            self.record(suffix, i != 2)
        self.record("Status", "WARNING")
        flags = self.row()["diagnostics"]["flags"]
        self.assertEqual([flags[name] for name in HEALTH_TOPICS], ["OK", "OK", "FAULT", "OK"])
        self.monotonic.return_value = 106.0
        self.record("Status", "WARNING")
        self.assertTrue(all(self.row()["diagnostics"]["flags"][name] is None for name in HEALTH_TOPICS))
        self.record("HTOK", True)
        self.record("Status", "ERROR")
        self.assertIsNone(self.row()["diagnostics"]["flags"]["ht_fault"])

    def test_average_has_independent_receipt_age(self):
        self.record("Dose", "1.3")
        self.monotonic.return_value = 102.0
        self.record("AverageDose", "0.39")
        self.assertEqual(self.row()["age_seconds"], 2)
        self.assertEqual(self.row()["average_age_seconds"], 0)

    def test_invalid_payloads_do_not_invent_a_zero(self):
        for invalid in ("", "nan", "inf", "-1", None, 0, False):
            with self.assertRaises((ValueError, TypeError)):
                self.record("Dose", invalid)
        self.assertEqual(self.row()["samples"], [])
        for invalid in ("true", 1, None):
            with self.assertRaises(ValueError):
                self.record("Healthy", invalid)
        with self.assertRaises(ValueError):
            self.record("Status", "bad")

    def test_stale_health_is_unknown_even_if_last_value_true(self):
        self.record("Healthy", True)
        self.record("Status", "OK")
        self.monotonic.return_value = 106.0
        self.record("Status", "OK")
        self.assertIsNone(self.row()["diagnostics"]["flags"]["healthy"])

    def test_history_is_bounded(self):
        for i in range(400):
            self.record("Dose", str(i))
        self.assertEqual(len(self.row()["samples"]), 300)
        self.assertEqual(self.row()["samples"][-1][1], 399)

    def test_subscriptions_use_standard_types(self):
        callbacks = {}
        class Bus:
            def subscribe(self, topic, callback, value_type):
                callbacks[topic] = (callback, value_type)
        dashboard.attach_subscriptions(self.history, Bus())
        self.assertEqual(len(callbacks), 18)
        for suffix in HEALTH_TOPICS.values():
            self.assertIs(callbacks["gamma.probe1." + suffix][1], bool)
        self.assertIs(callbacks["gamma.probe1.Dose"][1], str)
        self.assertIs(callbacks["gamma.probe1.Alarm"][1], bool)
        callbacks["gamma.probe1.Dose"][0]("bad")
        self.assertEqual(self.row()["samples"], [])
        callbacks["gamma.probe1.Dose"][0]("12.5")
        self.assertEqual(self.row()["samples"][-1][1], 12.5)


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
