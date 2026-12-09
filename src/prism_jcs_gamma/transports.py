"""Read-only serial, TCP and shared Beckhoff ADS probe inputs."""

import importlib
import socket
from collections.abc import Iterator

from .config import ConnectionConfig, ProbeConfig, validate_connection
from .protocol import FrameBuffer


class TransportError(OSError):
    """Connection failure; the driver may close and reconnect."""


class StreamTransport:
    def __init__(self, connection: ConnectionConfig, probe: ProbeConfig):
        self.config = connection
        self.probe = probe
        self.connection = None
        self.frames = FrameBuffer()
        self.stop_event = None

    def connect(self):
        self.close()
        self.frames = FrameBuffer()
        try:
            if self.config.mode == "tcp":
                self.connection = socket.create_connection(
                    (self.config.tcp_host, self.config.tcp_port), timeout=self.config.read_timeout)
            else:
                try:
                    serial = importlib.import_module("serial")
                except ImportError as exc:
                    raise ImportError("Serial input requires pyserial; install prism-jcs-gamma-driver[serial]") from exc
                self.connection = serial.Serial(port=self.config.serial_port,
                                                baudrate=self.config.baud_rate,
                                                bytesize=serial.EIGHTBITS,
                                                parity=serial.PARITY_NONE,
                                                stopbits=serial.STOPBITS_ONE,
                                                timeout=self.config.read_timeout)
        except OSError as exc:
            self.close()
            raise TransportError(str(exc)) from exc

    def poll(self) -> list[tuple[str, bytes]]:
        if self.connection is None:
            raise TransportError("Probe transport is not connected")
        try:
            if self.config.mode == "tcp":
                try:
                    chunk = self.connection.recv(4096)
                except socket.timeout:
                    return []
                if not chunk:
                    raise TransportError("Probe TCP stream closed")
            else:
                chunk = self.connection.read(min(max(self.connection.in_waiting, 1), 4096))
        except OSError as exc:
            raise TransportError(str(exc)) from exc
        return [(self.probe.id, raw) for raw in self.frames.feed(chunk)]

    def close(self):
        connection, self.connection = self.connection, None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass


class AdsTransport:
    """One ADS connection; independent stable-sequence tracking for every probe."""

    def __init__(self, connection: ConnectionConfig, probes: tuple[ProbeConfig, ...]):
        self.config = connection
        self.probes = probes
        self.ads = None
        self.connection = None
        self.sequences = {}
        self.stop_event = None

    def _cancelled(self):
        return self.stop_event is not None and self.stop_event.is_set()

    def _counter(self, symbol):
        counter = self.connection.read_by_name(symbol, self.ads.PLCTYPE_UDINT)
        if type(counter) is not int or not 0 <= counter <= 0xFFFFFFFF:
            raise TransportError("ADS sequence must be a UDINT")
        return counter

    def connect(self):
        self.close()
        if self._cancelled():
            return
        try:
            self.ads = importlib.import_module("pyads")
        except ImportError as exc:
            raise ImportError("ADS input requires pyads; install prism-jcs-gamma-driver[ads]") from exc
        try:
            self.ads.open_port()
            try:
                self.ads.set_local_address(self.config.ads_local_ams_net_id)
            finally:
                self.ads.close_port()
            if self._cancelled():
                return
            self.connection = self.ads.Connection(self.config.ads_ams_net_id,
                                                  self.config.ads_port, self.config.ads_host)
            self.connection.open()
            if self._cancelled():
                return
            self.connection.set_timeout(self.config.ads_timeout_ms)
            # Establish baselines even on reconnect. A retained PLC STRING is
            # never considered a new measurement merely because we connected.
            for probe in self.probes:
                if self._cancelled():
                    return
                self.sequences[probe.id] = self._counter(probe.ads_counter_symbol)
        except (self.ads.ADSError, OSError) as exc:
            self.close()
            raise TransportError(str(exc)) from exc

    def poll(self) -> Iterator[tuple[str, bytes]]:
        if self.connection is None:
            raise TransportError("ADS transport is not connected")
        try:
            for probe in self.probes:
                if self._cancelled():
                    return
                before = self._counter(probe.ads_counter_symbol)
                if before % 2:
                    continue
                if self._cancelled():
                    return
                message = self.connection.read_by_name(probe.ads_message_symbol, self.ads.PLCTYPE_STRING)
                if self._cancelled():
                    return
                after = self._counter(probe.ads_counter_symbol)
                if self._cancelled():
                    return
                if before != after or after == self.sequences[probe.id]:
                    continue
                self.sequences[probe.id] = after
                # Invalid bytes remain invalid input for this probe, without
                # suppressing independent feeds on the same PLC connection.
                if isinstance(message, str):
                    try:
                        raw = message.encode("ascii")
                    except UnicodeEncodeError:
                        raw = b""
                elif isinstance(message, bytes):
                    raw = message
                else:
                    raw = b""
                # Yield immediately: the caller timestamps this receipt before
                # another channel can delay it or fail. Do not batch samples
                # behind subsequent ADS requests.
                yield probe.id, raw
        except (self.ads.ADSError, OSError) as exc:
            raise TransportError(str(exc)) from exc

    def close(self):
        connection, self.connection = self.connection, None
        self.sequences = {}
        if connection is not None:
            try:
                connection.close()
            except (self.ads.ADSError, OSError):
                pass


def make_transport(connection: ConnectionConfig, probes: tuple[ProbeConfig, ...]):
    validate_connection(connection)
    if connection.mode == "ads":
        return AdsTransport(connection, probes)
    if len(probes) != 1:
        raise ValueError("Serial and TCP connections require exactly one probe")
    return StreamTransport(connection, probes[0])
