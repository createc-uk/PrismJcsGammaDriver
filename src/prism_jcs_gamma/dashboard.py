"""Local dashboard for the driver's binary Prism measurement and status feeds."""

from __future__ import annotations

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import logging
import math
import threading
import time
from urllib.parse import urlsplit


LOG = logging.getLogger(__name__)
HEALTH_FLAGS = ("overload", "lifetime_counts", "ht_fault", "no_counts")
HEALTH_LABELS = {0: None, 1: "OK", 2: "FAULT"}
STATE_LABELS = {
    0: "Status unknown", 1: "Waiting for fresh data", 2: "Normal operation",
    3: "Probe warning", 4: "No fresh valid probe data", 5: "Probe connection or data error",
}


def _finite_number(value, name, *, positive=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0 or (positive and value == 0)):
        raise ValueError(f"{name} must be finite and {'positive' if positive else 'non-negative'}")


def _enum(value, values, name):
    if isinstance(value, bool) or not isinstance(value, int) or value not in values:
        raise ValueError(f"Unknown {name}: {value!r}")
    return value


class DoseHistory:
    """Maintain independently aged readings and health for each configured probe.

    The browser uses a local monotonic time axis. Source timestamps contribute
    their existing age when a message arrives, so delayed messages and status
    heartbeats cannot make an old measurement look current.
    """

    def __init__(self, config):
        self.started = time.monotonic()
        self.started_at = time.time()
        self.stale_timeout = config.stale_timeout
        self.lock = threading.Lock()
        self.probes = {probe.id: probe for probe in config.probes}
        self.records = {
            probe.id: {
                "samples": deque(maxlen=300),
                "averages": deque(maxlen=300),
                "sample_time": None,
                "sample_timestamp_ns": 0,
                "sample_sequence": 0,
                "alarm": 0,
                "threshold": probe.dose_threshold_usvh,
                "diagnostics": None,
                "instance_id": None,
                "retired_instances": deque(maxlen=32),
                "event_timestamp_ns": 0,
            }
            for probe in config.probes
        }

    def _validate_identity(self, probe_id, message):
        if probe_id not in self.probes:
            raise ValueError(f"Unconfigured probe: {probe_id}")
        if message.schema_version != 1:
            raise ValueError(f"Unsupported message schema version: {message.schema_version}")
        if message.probe_id != probe_id:
            raise ValueError(f"Message probe ID does not match its configured subject: {probe_id}")
        if not isinstance(message.timestamp_ns, int) or message.timestamp_ns <= 0:
            raise ValueError("Message timestamp must be a positive Unix nanosecond value")
        if not isinstance(message.instance_id, bytes) or len(message.instance_id) != 16:
            raise ValueError("Driver instance_id must contain 16 UUID bytes")
        _enum(message.alarm, (0, 1, 2), "alarm state")
        for name in HEALTH_FLAGS:
            _enum(getattr(message.health, name), (0, 1, 2), f"health flag {name}")
        expected = getattr(self.probes[probe_id], "expected_serial", "")
        if message.serial_number and expected and message.serial_number != expected:
            raise ValueError(f"Unexpected serial number for {probe_id}")

    def _source_time(self, timestamp_ns):
        age = (time.time_ns() - timestamp_ns) / 1_000_000_000
        # Materially future-dated messages cannot establish sample freshness.
        # Allow a small clock discrepancy, but do not turn a large skew into zero age.
        if age < -self.stale_timeout:
            raise ValueError("Message timestamp is in the future; check clock synchronisation")
        return time.monotonic() - self.started - max(0.0, age)

    @staticmethod
    def _diagnostic(message, source_time, state, detail):
        return {
            "received": source_time,
            "timestamp_ns": message.timestamp_ns,
            "state": state,
            "message": detail or STATE_LABELS[state],
            "hardware_id": message.serial_number,
            "flags": {name: HEALTH_LABELS[getattr(message.health, name)] for name in HEALTH_FLAGS},
        }

    @staticmethod
    def _accept_instance(record, message):
        if message.instance_id == record["instance_id"]:
            return True
        if (message.instance_id in record["retired_instances"] or
                message.timestamp_ns < record["event_timestamp_ns"]):
            return False
        if record["instance_id"] is not None:
            record["retired_instances"].append(record["instance_id"])
        record["instance_id"] = message.instance_id
        record["sample_time"] = None
        record["sample_timestamp_ns"] = 0
        record["sample_sequence"] = 0
        record["alarm"] = 0
        record["diagnostics"] = None
        return True

    def record_reading(self, probe_id, message):
        """Record one decoded DoseReading; ignore duplicates and older samples."""
        self._validate_identity(probe_id, message)
        _enum(message.alarm, (1, 2), "reading alarm state")
        for name in HEALTH_FLAGS:
            _enum(getattr(message.health, name), (1, 2), f"reading health flag {name}")
        for name in ("dose_rate_usvh", "average_dose_rate_usvh", "raw_dose_rate_usvh",
                     "threshold_usvh", "hysteresis_usvh"):
            _finite_number(getattr(message, name), name)
        _finite_number(message.calibration_factor, "calibration_factor", positive=True)
        if (isinstance(message.sample_count, bool) or not isinstance(message.sample_count, int)
                or not 1 <= message.sample_count <= 10):
            raise ValueError("sample_count must be in [1, 10]")
        if isinstance(message.sequence, bool) or not isinstance(message.sequence, int) or message.sequence < 1:
            raise ValueError("Reading sequence must be positive")
        if not message.serial_number:
            raise ValueError("Reading serial number is missing")
        source_time = self._source_time(message.timestamp_ns)
        with self.lock:
            record = self.records[probe_id]
            if not self._accept_instance(record, message):
                return False
            if (message.timestamp_ns < record["sample_timestamp_ns"] or
                    message.sequence <= record["sample_sequence"]):
                return False
            record["samples"].append((source_time, message.dose_rate_usvh))
            record["averages"].append((source_time, message.average_dose_rate_usvh))
            record["sample_time"] = source_time
            record["sample_timestamp_ns"] = message.timestamp_ns
            record["sample_sequence"] = message.sequence
            record["threshold"] = message.threshold_usvh
            record["event_timestamp_ns"] = max(record["event_timestamp_ns"], message.timestamp_ns)
            diagnostic = record["diagnostics"]
            if diagnostic is None or message.timestamp_ns >= diagnostic["timestamp_ns"]:
                record["alarm"] = message.alarm
                state = 3 if message.alarm == 2 or any(
                    getattr(message.health, name) == 2 for name in HEALTH_FLAGS
                ) else 2
                record["diagnostics"] = self._diagnostic(message, source_time, state, "")
            return True

    def record_status(self, probe_id, message):
        """Record health without updating measurement age or inventing a reading."""
        self._validate_identity(probe_id, message)
        _enum(message.state, tuple(STATE_LABELS), "probe state")
        if message.last_sample_timestamp_ns < 0 or message.last_sample_timestamp_ns > message.timestamp_ns:
            raise ValueError("Last sample timestamp is invalid")
        if message.state == 2 and (
                message.alarm != 1 or any(getattr(message.health, name) != 1 for name in HEALTH_FLAGS)
                or message.last_sample_timestamp_ns == 0 or message.last_sequence == 0
                or not message.serial_number):
            raise ValueError("OK status requires healthy flags, an inactive alarm and an identified sample")
        source_time = self._source_time(message.timestamp_ns)
        with self.lock:
            record = self.records[probe_id]
            if not self._accept_instance(record, message):
                return False
            diagnostic = record["diagnostics"]
            if (message.last_sequence < record["sample_sequence"] or
                    (diagnostic is not None and message.timestamp_ns < diagnostic["timestamp_ns"])):
                return False
            record["alarm"] = message.alarm
            record["diagnostics"] = self._diagnostic(message, source_time, message.state, message.detail)
            record["event_timestamp_ns"] = max(record["event_timestamp_ns"], message.timestamp_ns)
            # A driver restart invalidates prior health immediately. Last known
            # curves remain on the chart, with their original sample age.
            return True

    def snapshot(self):
        with self.lock:
            now = time.monotonic() - self.started
            series = []
            for probe_id, record in self.records.items():
                probe = self.probes[probe_id]
                diagnostic = record["diagnostics"]
                age = None if record["sample_time"] is None else max(0.0, now - record["sample_time"])
                series.append({
                    "probe_id": probe_id,
                    "topic": probe.topic_prefix + ".Reading",
                    "probe_name": probe.name,
                    "samples": list(record["samples"]),
                    "average_samples": list(record["averages"]),
                    "age_seconds": age,
                    "average_age_seconds": age,
                    "alarm_active": {0: None, 1: False, 2: True}[record["alarm"]],
                    "threshold_usvh": record["threshold"],
                    "diagnostics": None if diagnostic is None else {
                        "state": diagnostic["state"],
                        "message": diagnostic["message"],
                        "hardware_id": diagnostic["hardware_id"],
                        "flags": dict(diagnostic["flags"]),
                        "age_seconds": max(0.0, now - diagnostic["received"]),
                    },
                })
            return {
                "now": now,
                "started_at": self.started_at,
                "stale_timeout": self.stale_timeout,
                "series": series,
            }


def make_server(history, page=None, port=8080, host="127.0.0.1"):
    """Serve the bundled dashboard and its read-only JSON presentation API."""
    if page is None:
        page = files("prism_jcs_gamma").joinpath("web/dose_plot.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                body = page
                content_type = "text/html; charset=utf-8"
            elif path == "/api/data":
                body = json.dumps(history.snapshot(), allow_nan=False).encode("utf-8")
                content_type = "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_request(self, code="-", size="-"):
            if str(code) != "200":
                LOG.debug("Dashboard HTTP %s %s", self.path, code)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def attach_subscriptions(history, bus):
    """Decode binary Prism messages; invalid payloads do not alter displayed state."""
    from google.protobuf.message import DecodeError
    from .proto import gamma_probe_pb2

    subscriptions = []
    for probe in history.probes.values():
        for suffix, message_type, recorder in (
            ("Reading", gamma_probe_pb2.DoseReading, history.record_reading),
            ("Status", gamma_probe_pb2.ProbeStatus, history.record_status),
        ):
            def received(payload, probe_id=probe.id, cls=message_type, save=recorder):
                try:
                    message = cls()
                    message.ParseFromString(payload)
                    save(probe_id, message)
                except (DecodeError, ValueError, TypeError) as exc:
                    LOG.warning("Rejected %s message for %s: %s", cls.__name__, probe_id, exc)

            subscriptions.append(bus.subscribe(probe.topic_prefix + "." + suffix, received))
    return subscriptions


def run(config, bus, stop_event, port=8080, host="127.0.0.1"):
    """Run the viewer until stop_event; the caller owns the Prism connection."""
    history = DoseHistory(config)
    subscriptions = attach_subscriptions(history, bus)
    server = make_server(history, port=port, host=host)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    LOG.info("Gamma dashboard: http://%s:%d", host, server.server_port)
    try:
        stop_event.wait()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        for subscription in subscriptions:
            if subscription is not None and hasattr(subscription, "stop"):
                subscription.stop()
