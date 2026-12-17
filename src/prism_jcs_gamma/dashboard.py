"""Local dashboard for the driver's standard Prism measurement and status topics."""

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

from .protocol import HEALTH_TOPICS


LOG = logging.getLogger(__name__)
STATE_LABELS = {
    "UNKNOWN": 0, "WAITING": 1, "OK": 2, "WARNING": 3, "STALE": 4, "ERROR": 5,
}


class DoseHistory:
    """Track separate typed topics using local message receipt time."""

    def __init__(self, config):
        self.started = time.monotonic()
        self.started_at = time.time()
        self.stale_timeout = config.stale_timeout
        self.lock = threading.Lock()
        self.probes = {probe.id: probe for probe in config.probes}
        self.records = {
            probe.id: {"samples": deque(maxlen=300), "averages": deque(maxlen=300),
                       "healthy": None, "health_time": None, "alarm": None,
                       "status": None, "status_time": None, "flags": {}}
            for probe in config.probes
        }

    def record(self, probe_id, field, value):
        if field in ("Dose", "AverageDose"):
            if not isinstance(value, str):
                raise ValueError("Dose must be a StringValue")
            value = float(value)
            if not math.isfinite(value) or value < 0:
                raise ValueError("Dose must be finite and non-negative")
        elif field in ("Healthy", "Alarm", *HEALTH_TOPICS.values()):
            if type(value) is not bool:
                raise ValueError("Health/alarm must be BoolValue")
        elif field == "Status":
            if value not in STATE_LABELS:
                raise ValueError("Unknown probe status")
        else:
            raise ValueError("Unknown field")
        with self.lock:
            record = self.records[probe_id]
            now = time.monotonic() - self.started
            if field == "Dose":
                record["samples"].append((now, value))
            elif field == "AverageDose":
                record["averages"].append((now, value))
            elif field == "Healthy":
                record["healthy"] = value
                record["health_time"] = now
            elif field == "Alarm":
                record["alarm"] = value
            elif field in HEALTH_TOPICS.values():
                record["flags"][field] = (value, now)
            elif field == "Status":
                # Clear the previous sample's flags across an invalid state.
                if value not in ("OK", "WARNING"):
                    record["flags"].clear()
                record["status"] = value
                record["status_time"] = now

    def snapshot(self):
        with self.lock:
            now = time.monotonic() - self.started
            series = []
            for probe_id, record in self.records.items():
                probe = self.probes[probe_id]
                samples, averages = record["samples"], record["averages"]
                age = now - samples[-1][0] if samples else None
                avg_age = now - averages[-1][0] if averages else None
                status = record["status"]
                status_age = None if record["status_time"] is None else now - record["status_time"]
                health_age = None if record["health_time"] is None else now - record["health_time"]
                fresh_status = status_age is not None and status_age < self.stale_timeout
                fresh_health = health_age is not None and health_age < self.stale_timeout
                valid = fresh_status and status in ("OK", "WARNING")
                healthy = record["healthy"] if valid and fresh_health else None
                flags = {"healthy": "OK" if healthy is True else "FAULT" if healthy is False else None}
                for name, suffix in HEALTH_TOPICS.items():
                    value, received = record["flags"].get(suffix, (None, None))
                    flags[name] = ("OK" if value else "FAULT") if (
                        valid and received is not None and now - received < self.stale_timeout
                    ) else None
                series.append({
                    "probe_id": probe_id, "topic": probe.topic_prefix + ".Dose",
                    "probe_name": probe.name, "samples": list(samples),
                    "average_samples": list(averages), "age_seconds": age,
                    "average_age_seconds": avg_age, "alarm_active": record["alarm"],
                    "threshold_usvh": probe.dose_threshold_usvh,
                    "diagnostics": None if status is None else {
                        "state": STATE_LABELS[status], "message": status,
                        "hardware_id": probe.expected_serial,
                        "flags": flags,
                        "age_seconds": status_age,
                    },
                })
            return {"now": now, "started_at": self.started_at,
                    "stale_timeout": self.stale_timeout, "series": series}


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
    """Subscribe to standard Prism StringValue and BoolValue topics."""
    subscriptions = []
    for probe in history.probes.values():
        for suffix, value_type in (("Dose", str), ("AverageDose", str), ("Healthy", bool),
                                   ("Alarm", bool), ("Status", str),
                                   *((suffix, bool) for suffix in HEALTH_TOPICS.values())):
            def received(value, probe_id=probe.id, field=suffix):
                try:
                    history.record(probe_id, field, value)
                except (ValueError, TypeError) as exc:
                    LOG.warning("Rejected %s message for %s: %s", field, probe_id, exc)

            subscriptions.append(bus.subscribe(probe.topic_prefix + "." + suffix, received, value_type))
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
