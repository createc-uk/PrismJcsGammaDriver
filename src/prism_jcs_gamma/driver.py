"""Read probes on one worker, keeping messaging and freshness on a separate loop."""

from dataclasses import dataclass
import logging
import queue
import threading
import time
import uuid

from .core import ProbeState
from .messages import reading_message, status_message
from .proto import gamma_probe_pb2 as pb
from .transports import make_transport

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class SourceEvent:
    kind: str
    payload: object
    monotonic: float
    timestamp_ns: int


def read_source(config, transport, events, stop):
    """A single owner for serial/TCP/ADS. Never writes probe or PLC variables."""
    def emit(kind, payload, sampled_at=None):
        monotonic, timestamp_ns = sampled_at or (time.monotonic(), time.time_ns())
        event = SourceEvent(kind, payload, monotonic, timestamp_ns)
        while not stop.is_set():
            try:
                events.put(event, timeout=0.1)
                return
            except queue.Full:
                continue

    try:
        while not stop.is_set():
            try:
                transport.connect()
                emit("connected", None)
                while not stop.is_set():
                    samples = transport.poll()
                    # Stream reads can return several frames from one received
                    # chunk. Queue pressure must not give later frames new times.
                    batch_time = (time.monotonic(), time.time_ns()) if isinstance(samples, list) else None
                    # ADS yields immediately after each individual stable read.
                    for sample in samples:
                        if stop.is_set():
                            break
                        emit("frame", sample, batch_time)
                    if config.connection.mode == "ads":
                        stop.wait(config.connection.poll_interval)
            except ImportError as exc:
                emit("fatal", str(exc))
                return
            except Exception as exc:
                LOG.warning("Probe connection failed: %s", exc)
                emit("error", str(exc))
            finally:
                try:
                    transport.close()
                except Exception as exc:
                    LOG.warning("Probe connection cleanup failed: %s", exc)
            stop.wait(config.retry_interval)
    finally:
        LOG.debug("Probe reader stopped")


def run(config, bus, stop=None, *, publish_raw=False, transport=None):
    stop = stop if stop is not None else threading.Event()
    transport = transport if transport is not None else make_transport(config.connection, config.probes)
    transport.stop_event = stop
    instance_id = uuid.uuid4().bytes
    states = {probe.id: ProbeState(probe, config.stale_timeout) for probe in config.probes}
    last_samples = {probe.id: 0 for probe in config.probes}
    events = queue.Queue(maxsize=256)
    reader = threading.Thread(target=read_source, args=(config, transport, events, stop),
                              name="probe-reader", daemon=True)
    last_bus_warning = float("-inf")

    def publish(topic, message):
        nonlocal last_bus_warning
        try:
            bus.publish(topic, message)
        except Exception as exc:
            now = time.monotonic()
            if now - last_bus_warning >= 5:
                LOG.error("Prism delivery failed or is unconfirmed; no application replay: %s", exc)
                last_bus_warning = now

    def publish_status(probe_id):
        state = states[probe_id]
        # A preceding synchronous broker flush may have used most of the
        # freshness window. Heartbeat time never overrides sample age.
        state.check_stale(time.monotonic())
        publish(state.config.topic_prefix + ".Status", status_message(
            probe_id, state.status(time.monotonic()), time.time_ns(),
            last_samples[probe_id], instance_id,
        ))

    for probe_id in states:
        publish_status(probe_id)
    reader.start()
    next_status = time.monotonic() + config.status_interval
    try:
        while not stop.is_set():
            try:
                event = events.get(timeout=min(0.1, max(0.001, next_status - time.monotonic())))
            except queue.Empty:
                event = None
            if event is not None:
                if event.kind == "fatal":
                    raise RuntimeError(event.payload)
                if event.kind in ("connected", "error"):
                    for probe_id, state in states.items():
                        if event.kind == "connected":
                            state.mark_waiting("Connected; waiting for fresh probe data", event.monotonic)
                        else:
                            state.mark_error(event.payload)
                        publish_status(probe_id)
                elif event.kind == "frame":
                    probe_id, frame = event.payload
                    state = states[probe_id]
                    if publish_raw:
                        publish(state.config.topic_prefix + ".Raw", pb.RawFrame(
                            schema_version=1, probe_id=probe_id, timestamp_ns=event.timestamp_ns,
                            data=frame, instance_id=instance_id,
                        ))
                    # Never turn a queued old frame into a fresh measurement.
                    if time.monotonic() - event.monotonic >= config.stale_timeout:
                        state.mark_error("Input backlog exceeded stale_timeout")
                        publish_status(probe_id)
                    else:
                        try:
                            reading = state.process(frame, event.timestamp_ns, event.monotonic)
                        except ValueError as exc:
                            LOG.warning("Rejected frame for %s: %s", probe_id, exc)
                        else:
                            last_samples[probe_id] = reading.unix_ns
                            publish(state.config.topic_prefix + ".Reading",
                                    reading_message(state.config, reading, instance_id))
                        publish_status(probe_id)
            now = time.monotonic()
            for probe_id, state in states.items():
                if state.check_stale(now):
                    publish_status(probe_id)
            if now >= next_status:
                for probe_id in states:
                    publish_status(probe_id)
                next_status = now + config.status_interval
    finally:
        stop.set()
        # ADS operations have a configured timeout; avoid closing its handle while
        # the reader owns it. The worker closes it when its current read finishes.
        reader.join(timeout=max(3.0, config.connection.ads_timeout_ms / 1000 + 1.0,
                                config.connection.read_timeout + 1.0))
        if reader.is_alive():
            LOG.warning("Probe reader is still completing its bounded I/O call")
        for probe_id, state in states.items():
            state.mark_error("Driver stopped")
            publish_status(probe_id)
