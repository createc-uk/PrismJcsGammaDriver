from dataclasses import replace
import unittest

from prism_jcs_gamma.config import ProbeConfig
from prism_jcs_gamma.core import AlarmState, ProbeState, ProbeStatus
from prism_jcs_gamma.protocol import HealthFlag, crc_ccitt


def frame(dose=12.5, health="1111", serial="0042"):
    payload = f"$06,{serial},{health},{dose}*"
    return (payload + f"{crc_ccitt(payload):04X}").encode("ascii")


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.state = ProbeState(ProbeConfig())
        self.state.mark_waiting(monotonic=0)

    def test_startup_has_unknown_alarm_and_health(self):
        status = self.state.status(0)
        self.assertEqual(status.state, ProbeStatus.WAITING)
        self.assertEqual(status.alarm_state, AlarmState.UNKNOWN)
        self.assertEqual(status.health, (HealthFlag.UNKNOWN,) * 4)
        self.assertIsNone(status.last_sample_age)
        self.assertTrue(self.state.check_stale(5))

    def test_independent_calibration_average_and_threshold_hysteresis(self):
        high = ProbeState(replace(ProbeConfig(), calibration_factor=2))
        low = ProbeState(replace(ProbeConfig(), calibration_factor=0.5))
        observed = [high.process(frame(value), index, index) for index, value in enumerate((75, 74.5, 74))]
        self.assertEqual([r.dose_usvh for r in observed], [150, 149, 148])
        self.assertEqual([r.alarm_state for r in observed], [AlarmState.ACTIVE, AlarmState.ACTIVE, AlarmState.INACTIVE])
        self.assertEqual(observed[-1].average_usvh, 149)
        self.assertEqual(low.process(frame(75), 0, 0).alarm_state, AlarmState.INACTIVE)

    def test_ten_valid_samples_and_instantaneous_alarm(self):
        for index in range(10):
            self.state.process(frame(10), index, index)
        result = self.state.process(frame(200), 10, 10)
        self.assertEqual(result.average_usvh, 29)
        self.assertEqual(result.sample_count, 10)
        self.assertEqual(result.alarm_state, AlarmState.ACTIVE)

    def test_stale_retains_alarm_and_resets_average_only_for_affected_probe(self):
        second = ProbeState(ProbeConfig())
        self.state.process(frame(200), 0, 0)
        second.process(frame(10), 0, 0)
        second.process(frame(20), 4, 4)
        self.assertTrue(self.state.check_stale(5))
        self.assertFalse(second.check_stale(5))
        status = self.state.status(5)
        self.assertEqual(status.alarm_state, AlarmState.ACTIVE)
        self.assertEqual(status.health, (HealthFlag.UNKNOWN,) * 4)
        self.assertEqual(self.state.process(frame(20), 6, 6).average_usvh, 20)
        self.assertEqual(second.process(frame(30), 6, 6).average_usvh, 20)

    def test_implicit_gap_resets_average_without_a_status_tick(self):
        self.state.process(frame(200), 0, 0)
        self.assertEqual(self.state.process(frame(20), 8, 8).average_usvh, 20)

    def test_fault_health_is_published_without_forcing_dose_alarm(self):
        reading = self.state.process(frame(10, "0111"), 123, 0)
        self.assertEqual(reading.dose_usvh, 10)
        self.assertEqual(reading.unix_ns, 123)
        self.assertEqual(reading.sequence, 1)
        self.assertEqual(reading.alarm_state, AlarmState.INACTIVE)
        self.assertEqual(self.state.status(0).state, ProbeStatus.WARNING)

    def test_bad_frames_never_advance_freshness_or_clear_alarm(self):
        self.state.process(frame(200), 0, 0)
        for now in (2, 4, 6):
            with self.assertRaises(ValueError):
                self.state.process(b"invalid", now, now)
        self.assertEqual(self.state.sequence, 1)
        self.assertTrue(self.state.check_stale(6))
        self.assertEqual(self.state.alarm_state, AlarmState.ACTIVE)

    def test_wrong_expected_serial_rejected(self):
        state = ProbeState(replace(ProbeConfig(), expected_serial="0157"))
        with self.assertRaisesRegex(ValueError, "serial"):
            state.process(frame(serial="0158"), 0, 0)
        self.assertIsNone(state.last_valid)

    def test_nonfinite_calibration_overflow_preserves_previous_sample(self):
        state = ProbeState(replace(ProbeConfig(), calibration_factor=1e308))
        for index in range(10):
            result = state.process(frame(1), index, index)
        self.assertAlmostEqual(result.average_usvh / 1e308, 1)
        with self.assertRaises(ValueError):
            state.process(frame(2), 11, 11)
        self.assertEqual(state.sequence, 10)
        self.assertEqual(state.alarm_state, AlarmState.ACTIVE)

    def test_disconnect_clears_average_and_health_but_keeps_alarm(self):
        self.state.process(frame(200), 0, 0)
        self.state.mark_error("Disconnected")
        self.assertEqual(self.state.status(1).state, ProbeStatus.ERROR)
        self.assertEqual(self.state.status(1).alarm_state, AlarmState.ACTIVE)
        self.state.mark_waiting(monotonic=1)
        self.assertEqual(self.state.process(frame(20), 2, 2).average_usvh, 20)
