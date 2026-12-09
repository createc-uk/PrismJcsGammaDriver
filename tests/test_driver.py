"""Regressions for blocking device reads, publication delays and queue timing."""

import threading
import time
import unittest
from unittest.mock import patch

from prism_jcs_gamma.config import from_mapping
from prism_jcs_gamma.driver import read_source, run
from prism_jcs_gamma.protocol import crc_ccitt
from prism_jcs_gamma.proto import gamma_probe_pb2 as pb


def frame(dose=200):
    prefix = f"$06,0157,1111,{dose:.1f}*".encode()
    return prefix + f"{crc_ccitt(prefix):04X}".encode()


class MemoryBus:
    def __init__(self, delay_reading=0):
        self.messages = []
        self.condition = threading.Condition()
        self.delay_reading = delay_reading

    def publish(self, topic, message):
        if topic.endswith(".Reading") and self.delay_reading:
            time.sleep(self.delay_reading)
        with self.condition:
            self.messages.append((topic, message))
            self.condition.notify_all()

    def wait(self, predicate, timeout=2):
        with self.condition:
            return self.condition.wait_for(lambda: predicate(self.messages), timeout)


class OneReadingThenBlocked:
    def __init__(self):
        self.sent = False
        self.closed = False

    def connect(self):
        pass

    def poll(self):
        if not self.sent:
            self.sent = True
            return [("probe_1", frame())]
        self.stop_event.wait(1)
        return []

    def close(self):
        self.closed = True


class DriverTests(unittest.TestCase):
    def config(self):
        return from_mapping({"stale_timeout": 0.1, "status_interval": 0.02, "retry_interval": 0.02})

    def test_blocking_source_cannot_block_staleness_and_alarm_is_retained(self):
        bus, transport, stop = MemoryBus(), OneReadingThenBlocked(), threading.Event()
        thread = threading.Thread(target=run, args=(self.config(), bus, stop),
                                  kwargs={"transport": transport})
        thread.start()
        try:
            self.assertTrue(bus.wait(lambda rows: any(
                isinstance(message, pb.ProbeStatus) and message.state == pb.STATE_STALE
                and message.last_sequence == 1 for _, message in rows)))
        finally:
            stop.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(transport.closed)
        readings = [m for _, m in bus.messages if isinstance(m, pb.DoseReading)]
        self.assertEqual(len(readings), 1)
        self.assertEqual(readings[0].dose_rate_usvh, 200)
        stale = next(m for _, m in bus.messages if isinstance(m, pb.ProbeStatus) and m.state == pb.STATE_STALE)
        self.assertEqual(stale.alarm, pb.ALARM_ACTIVE)
        self.assertEqual(stale.health.overload, pb.HEALTH_UNKNOWN)
        self.assertEqual(stale.last_sample_timestamp_ns, readings[0].timestamp_ns)

    def test_slow_publication_cannot_emit_a_fresh_ok_status_for_an_old_sample(self):
        bus, transport, stop = MemoryBus(delay_reading=0.2), OneReadingThenBlocked(), threading.Event()
        thread = threading.Thread(target=run, args=(self.config(), bus, stop),
                                  kwargs={"transport": transport})
        thread.start()
        try:
            self.assertTrue(bus.wait(lambda rows: any(
                isinstance(message, pb.ProbeStatus) and message.last_sequence == 1
                for _, message in rows)))
        finally:
            stop.set()
            thread.join(2)
        status = next(m for _, m in bus.messages if isinstance(m, pb.ProbeStatus) and m.last_sequence == 1)
        self.assertEqual(status.state, pb.STATE_STALE)

    def test_missing_transport_dependency_fails_instead_of_reconnecting_forever(self):
        class MissingDependency:
            def connect(self):
                raise ImportError("Missing optional device dependency")

            def close(self):
                pass

        with self.assertRaisesRegex(RuntimeError, "Missing optional"):
            run(self.config(), MemoryBus(), transport=MissingDependency())

    def test_same_stream_batch_keeps_receipt_time_under_queue_backpressure(self):
        now = [100.0]
        stop = threading.Event()
        events = []

        class DelayedQueue:
            def put(self, event, timeout):
                events.append(event)
                frames = [e for e in events if e.kind == "frame"]
                if len(frames) == 1:
                    now[0] = 110.0
                elif len(frames) == 2:
                    stop.set()

        class BatchTransport:
            def connect(self):
                pass

            def poll(self):
                return [("probe_1", frame(1)), ("probe_1", frame(2))]

            def close(self):
                pass

        with patch("prism_jcs_gamma.driver.time.monotonic", side_effect=lambda: now[0]), \
             patch("prism_jcs_gamma.driver.time.time_ns", side_effect=lambda: int(now[0] * 1e9)):
            read_source(self.config(), BatchTransport(), DelayedQueue(), stop)
        frames = [e for e in events if e.kind == "frame"]
        self.assertEqual([e.monotonic for e in frames], [100.0, 100.0])
        self.assertEqual([e.timestamp_ns for e in frames], [100_000_000_000] * 2)
