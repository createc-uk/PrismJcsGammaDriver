from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from prism_jcs_gamma.config import from_mapping, load_config, validate_bus_url


ADS = {
    "connection": {"mode": "ads", "ads_host": "192.0.2.10", "ads_ams_net_id": "1.2.3.4.1.1",
                   "ads_local_ams_net_id": "192.0.2.20.1.1"},
    "probes": [{"id": f"probe_{i}", "topic_prefix": f"jcs.probe_{i}",
                "ads_message_symbol": f"GVL.Raw{i}", "ads_counter_symbol": f"GVL.Seq{i}"}
               for i in range(1, 5)],
}


class ConfigTests(unittest.TestCase):
    def test_bus_url_override_uses_same_validation_and_does_not_expose_secrets(self):
        validate_bus_url("nats://localhost:4222")
        for value in ("nats://user:secret@localhost:70000", "tls://user:secret@localhost",
                      "ws://localhost:4222", "nats://localhost:bad", "",
                      "nats://user:secret@localhost:4222", "nats://localhost/path",
                      "nats://localhost?token=secret", "nats://local host:4222"):
            with self.subTest(value=value), self.assertRaises(ValueError) as context:
                validate_bus_url(value)
            self.assertNotIn("secret", str(context.exception))

    def test_defaults_and_shared_connection(self):
        self.assertTrue(from_mapping({}).probes[0].verify_crc)
        result = from_mapping(ADS)
        self.assertEqual(len(result.probes), 4)
        self.assertEqual(result.connection.ads_port, 851)

    def test_unknown_keys_types_duplicates_and_topics_fail(self):
        cases = [{"bogus": 1}, {"bus": {"url": "http://localhost"}},
                 {"bus": {"url": "nats://localhost:bad"}},
                 {"connection": {"mode": "serial", "tcp_host": "bridge"}},
                 {"connection": {"baud_rate": True}}, {"stale_timeout": 0},
                 {"stale_timeout": 0.5, "status_interval": 1},
                 {"probes": [{"verify_crc": "false"}]},
                 {"probes": [{"expected_serial": 157}]},
                 {"probes": [{"topic_prefix": "jcs.*"}]},
                 {"probes": [{"topic_prefix": "jcs..one"}]},
                 {"probes": [{"calibration_factor": float("nan")}]},
                 {"probes": [{"calibration_factor": 0}]},
                 {"probes": [{"alarm_hysteresis_usvh": 151}]},
                 {"probes": [{"dose_threshold_usvh": -1}]},
                 {"probes": []}, {"probes": [{}, {}]}]
        for config in cases:
            with self.subTest(config=config), self.assertRaises(ValueError):
                from_mapping(config)
        for attribute in ("id", "topic_prefix", "ads_message_symbol", "ads_counter_symbol"):
            config = deepcopy(ADS)
            config["probes"][1][attribute] = config["probes"][0][attribute]
            with self.subTest(attribute=attribute), self.assertRaises(ValueError):
                from_mapping(config)

    def test_invalid_ams_and_missing_symbols_rejected(self):
        for field, value in (("ads_ams_net_id", "1.2.3.4"), ("ads_local_ams_net_id", "999.2.3.4.1.1"),
                             ("ads_port", 0), ("ads_timeout_ms", False)):
            config = deepcopy(ADS)
            config["connection"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                from_mapping(config)
        config = deepcopy(ADS)
        del config["probes"][0]["ads_message_symbol"]
        with self.assertRaises(ValueError):
            from_mapping(config)

    def test_yaml_preserves_serial_and_rejects_duplicate_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.yaml"
            path.write_text('probes:\n  - expected_serial: "0157"\n', encoding="utf-8")
            self.assertEqual(load_config(path).probes[0].expected_serial, "0157")
            path.write_text("stale_timeout: 5\nstale_timeout: 10\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                load_config(path)
