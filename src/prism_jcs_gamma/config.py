"""Validated YAML configuration for the standalone Prism probe driver."""

from dataclasses import dataclass, fields
from pathlib import Path
import math
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ProbeConfig:
    id: str = "probe_1"
    topic_prefix: str = "jcs.probe_1"
    name: str = "Gamma Probe"
    expected_serial: str = ""
    calibration_factor: float = 1.0
    dose_threshold_usvh: float = 150.0
    alarm_hysteresis_usvh: float = 1.0
    verify_crc: bool = True
    ads_message_symbol: str = ""
    ads_counter_symbol: str = ""


@dataclass(frozen=True)
class ConnectionConfig:
    mode: str = "serial"
    serial_port: str = "/dev/ttyUSB0"
    baud_rate: int = 9600
    tcp_host: str = ""
    tcp_port: int = 3241
    ads_host: str = ""
    ads_ams_net_id: str = ""
    ads_local_ams_net_id: str = ""
    ads_port: int = 851
    ads_timeout_ms: int = 2000
    poll_interval: float = 0.1
    read_timeout: float = 0.2


@dataclass(frozen=True)
class AppConfig:
    nats_url: str
    connection: ConnectionConfig
    probes: tuple[ProbeConfig, ...]
    stale_timeout: float = 5.0
    retry_interval: float = 5.0
    status_interval: float = 1.0


def _mapping(value, label, allowed):
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be a mapping with string keys")
    unknown = set(value) - set(allowed)
    if unknown:
        raise ValueError(f"Unknown {label} settings: {', '.join(sorted(unknown))}")
    return value


def _text(value, label, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f"{label} must be {'a string' if allow_empty else 'a non-empty string'}")
    if value != value.strip():
        raise ValueError(f"{label} must not have surrounding whitespace")


def _number(value, label, positive=True):
    try:
        valid = (not isinstance(value, bool) and isinstance(value, (int, float))
                 and math.isfinite(value) and (value > 0 if positive else value >= 0))
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{label} must be finite and {'positive' if positive else 'non-negative'}")


def _integer(value, label, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer in [{minimum}, {maximum}]")


def _ams(value, label):
    _text(value, label)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){5}", value) or any(int(part) > 255 for part in value.split(".")):
        raise ValueError(f"{label} must contain six decimal bytes")


def validate_connection(connection: ConnectionConfig):
    c = connection
    if c.mode not in ("serial", "tcp", "ads"):
        raise ValueError("connection.mode must be serial, tcp or ads")
    for name in ("serial_port", "tcp_host", "ads_host", "ads_ams_net_id", "ads_local_ams_net_id"):
        _text(getattr(c, name), f"connection.{name}", allow_empty=name != "serial_port")
    _integer(c.baud_rate, "connection.baud_rate", 1, 4000000)
    _integer(c.tcp_port, "connection.tcp_port", 1, 65535)
    _integer(c.ads_port, "connection.ads_port", 1, 65535)
    _integer(c.ads_timeout_ms, "connection.ads_timeout_ms", 1, 2147483647)
    _number(c.poll_interval, "connection.poll_interval")
    _number(c.read_timeout, "connection.read_timeout")
    if c.mode == "tcp":
        _text(c.tcp_host, "connection.tcp_host")
    if c.mode == "ads":
        _text(c.ads_host, "connection.ads_host")
        _ams(c.ads_ams_net_id, "connection.ads_ams_net_id")
        _ams(c.ads_local_ams_net_id, "connection.ads_local_ams_net_id")
        if c.ads_ams_net_id == c.ads_local_ams_net_id:
            raise ValueError("ADS client and PLC AMS Net IDs must differ")


def validate_probe(probe: ProbeConfig):
    p = probe
    for name in ("id", "topic_prefix", "name"):
        _text(getattr(p, name), f"probe.{name}")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", p.id):
        raise ValueError("probe.id must contain letters, digits, underscores or hyphens")
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", p.topic_prefix):
        raise ValueError("probe.topic_prefix must be a literal dot-separated NATS subject")
    _text(p.expected_serial, "probe.expected_serial", allow_empty=True)
    if p.expected_serial and not re.fullmatch(r"[0-9]{4}", p.expected_serial):
        raise ValueError("probe.expected_serial must be four digits in quotes")
    _number(p.calibration_factor, "probe.calibration_factor")
    _number(p.dose_threshold_usvh, "probe.dose_threshold_usvh", positive=False)
    _number(p.alarm_hysteresis_usvh, "probe.alarm_hysteresis_usvh", positive=False)
    if p.alarm_hysteresis_usvh > p.dose_threshold_usvh:
        raise ValueError("probe.alarm_hysteresis_usvh must not exceed dose_threshold_usvh")
    if type(p.verify_crc) is not bool:
        raise ValueError("probe.verify_crc must be a boolean")
    for name in ("ads_message_symbol", "ads_counter_symbol"):
        _text(getattr(p, name), f"probe.{name}", allow_empty=True)


def validate_bus_url(value: str) -> None:
    """Validate the native Prism NATS endpoint without echoing credentials."""
    _text(value, "bus.url")
    try:
        parsed = urlsplit(value)
        valid_url = (parsed.scheme == "nats" and parsed.hostname
                     and parsed.username is None and parsed.password is None
                     and not parsed.path and not parsed.query and not parsed.fragment
                     and not any(character.isspace() for character in parsed.netloc)
                     and (parsed.port is None or 1 <= parsed.port <= 65535))
    except ValueError:
        valid_url = False
    if not valid_url:
        raise ValueError("bus.url must be a nats://host:port URL without credentials, path or query")


def from_mapping(raw: dict) -> AppConfig:
    raw = _mapping(raw, "configuration", ("bus", "connection", "probes", "stale_timeout", "retry_interval", "status_interval"))
    bus = _mapping(raw.get("bus", {}), "bus", ("url",))
    url = bus.get("url", "nats://127.0.0.1:4222")
    validate_bus_url(url)
    connection_fields = {field.name for field in fields(ConnectionConfig)}
    connection_values = _mapping(raw.get("connection", {}), "connection", connection_fields)
    connection = ConnectionConfig(**connection_values)
    validate_connection(connection)
    mode_fields = {
        "serial": {"serial_port", "baud_rate", "read_timeout"},
        "tcp": {"tcp_host", "tcp_port", "read_timeout"},
        "ads": {"ads_host", "ads_ams_net_id", "ads_local_ams_net_id", "ads_port", "ads_timeout_ms"},
    }
    incompatible = set(connection_values) - mode_fields[connection.mode] - {"mode", "poll_interval"}
    if incompatible:
        raise ValueError(f"Connection settings do not apply to {connection.mode}: {', '.join(sorted(incompatible))}")
    probe_values = raw.get("probes", [{}])
    if not isinstance(probe_values, list) or not 1 <= len(probe_values) <= 4:
        raise ValueError("probes must be a list containing one to four probes")
    probes = []
    probe_fields = {field.name for field in fields(ProbeConfig)}
    for index, item in enumerate(probe_values, 1):
        item = _mapping(item, f"probes[{index - 1}]", probe_fields)
        defaults = {"id": f"probe_{index}", "topic_prefix": f"jcs.probe_{index}", "name": f"Gamma Probe {index}"}
        probe = ProbeConfig(**(defaults | item))
        validate_probe(probe)
        if connection.mode == "ads":
            _text(probe.ads_message_symbol, "probe.ads_message_symbol")
            _text(probe.ads_counter_symbol, "probe.ads_counter_symbol")
            if probe.ads_message_symbol == probe.ads_counter_symbol:
                raise ValueError("ADS message and counter symbols must differ")
        elif probe.ads_message_symbol or probe.ads_counter_symbol:
            raise ValueError("ADS symbols only apply to an ADS connection")
        probes.append(probe)
    if connection.mode != "ads" and len(probes) != 1:
        raise ValueError("Serial and TCP connections require exactly one probe")
    for attribute in ("id", "topic_prefix") + (("ads_message_symbol", "ads_counter_symbol") if connection.mode == "ads" else ()):
        if len({getattr(p, attribute) for p in probes}) != len(probes):
            raise ValueError(f"Each probe must have a distinct {attribute}")
    times = {key: raw.get(key, default) for key, default in (("stale_timeout", 5.0), ("retry_interval", 5.0), ("status_interval", 1.0))}
    for key, value in times.items():
        _number(value, key)
    if times["status_interval"] > times["stale_timeout"]:
        raise ValueError("status_interval must not exceed stale_timeout")
    return AppConfig(url, connection, tuple(probes), **times)


def load_config(path: str | Path) -> AppConfig:
    import yaml

    class UniqueKeyLoader(yaml.SafeLoader):
        pass

    def unique_mapping(loader, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ValueError("Configuration mapping keys must be strings")
            if key in result:
                raise ValueError(f"Duplicate configuration key: {key}")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result

    UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)
    with Path(path).open(encoding="utf-8") as stream:
        return from_mapping(yaml.load(stream, Loader=UniqueKeyLoader))
