"""Regressions for blocking device reads, publication delays and queue timing."""

import threading
import time
import unittest
from unittest.mock import patch

from prism_jcs_gamma.config import from_mapping
from prism_jcs_gamma.driver import read_source, run
from prism_jcs_gamma.protocol import HEALTH_TOPICS, crc_ccitt


def frame(dose=200, health="1111"):
    prefix = f"$06,0157,{health},{dose:.1f}*".encode()
    return prefix + f"{crc_ccitt(prefix):04X}".encode()


class MemoryBus:
    def __init__(self, delay_reading=0):
        self.messages = []
        self.condition = threading.Condition()
        self.delay_reading = delay_reading

    def publish(self, topic, message):
        if topic.endswith(".Dose") and self.delay_reading:
            time.sleep(self.delay_reading)
        with self.condition:
            self.messages.append((topic, message))
            self.condition.notify_all()

    def wait(self, predicate, timeout=2):
        with self.condition:
            return self.condition.wait_for(lambda: predicate(self.messages), timeout)


class OneReadingThenBlocked:
    def __init__(self, health="1111"):
        self.health = health
        self.sent = False
        self.closed = False

    def connect(self):
        pass

    def poll(self):
        if not self.sent:
            self.sent = True
            return [("probe_1", frame(health=self.health))]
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
                topic.endswith(".Status") and message == "STALE" for topic, message in rows)))
        finally:
            stop.set()
            thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(transport.closed)
        readings = [m for t, m in bus.messages if t.endswith(".Dose")]
        self.assertEqual(readings, ["200.0"])
        self.assertEqual([m for t, m in bus.messages if t.endswith(".AverageDose")], ["200.0"])
        self.assertTrue(all(m is True for t, m in bus.messages if t.endswith(".Alarm")))
        self.assertTrue(all(type(m) in (bool, str) for _, m in bus.messages))
        stale = next(i for i, (t, m) in enumerate(bus.messages) if t.endswith(".Status") and m == "STALE")
        self.assertEqual([m for t, m in bus.messages[:stale] if t.endswith(".Healthy")][-1], False)

    def test_individual_health_topics_preserve_bit_order_and_withdraw_on_stale(self):
        # Each one-hot fault must affect exactly the corresponding named topic.
        for index, suffix in enumerate(HEALTH_TOPICS.values()):
            with self.subTest(suffix=suffix):
                bits = "1111"[:index] + "0" + "1111"[index + 1:]
                bus, transport, stop = MemoryBus(), OneReadingThenBlocked(bits), threading.Event()
                thread = threading.Thread(target=run, args=(self.config(), bus, stop),
                                          kwargs={"transport": transport})
                thread.start()
                try:
                    self.assertTrue(bus.wait(lambda rows: any(
                        t.endswith(".Status") and m == "STALE" for t, m in rows)))
                finally:
                    stop.set()
                    thread.join(2)
                self.assertFalse(thread.is_alive())
                waiting = next(i for i, (t, m) in enumerate(bus.messages) if t.endswith(".Status") and m == "WAITING")
                warning = next(i for i, (t, m) in enumerate(bus.messages) if t.endswith(".Status") and m == "WARNING")
                stale = next(i for i, (t, m) in enumerate(bus.messages) if t.endswith(".Status") and m == "STALE")
                for j, name in enumerate(HEALTH_TOPICS.values()):
                    topic_suffix = "." + name
                    for end, expected in ((waiting, False), (warning, j != index), (stale, False)):
                        self.assertIs([m for t, m in bus.messages[:end] if t.endswith(topic_suffix)][-1], expected)

    def test_slow_publication_cannot_emit_a_fresh_ok_status_for_an_old_sample(self):
        bus, transport, stop = MemoryBus(delay_reading=0.2), OneReadingThenBlocked(), threading.Event()
        thread = threading.Thread(target=run, args=(self.config(), bus, stop),
                                  kwargs={"transport": transport})
        thread.start()
        try:
            self.assertTrue(bus.wait(lambda rows: any(t.endswith(".Status") and m == "STALE"
                                                      for t, m in rows)))
        finally:
            stop.set()
            thread.join(2)
        self.assertNotIn("OK", [m for t, m in bus.messages if t.endswith(".Status")])
        self.assertNotIn("WARNING", [m for t, m in bus.messages if t.endswith(".Status")])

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
