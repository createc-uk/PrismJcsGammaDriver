"""Driver and dashboard command-line entry points."""

import argparse
from dataclasses import replace
import logging
import os
import signal
import threading

from . import __version__
from .config import load_config


def _arguments(description, argv, dashboard=False):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", required=True, help="Probe YAML configuration")
    parser.add_argument("--nats-url", default=os.environ.get("NATS_URL"),
                        help="Override bus.url; also reads NATS_URL")
    parser.add_argument("--check-config", action="store_true",
                        help="Validate configuration without connecting")
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")
    parser.add_argument("--prism-arg", action="append", default=[], metavar="ARG",
                        help="Additional native Prism option, e.g. --prism-arg=--help")
    if dashboard:
        parser.add_argument("--port", type=int, default=8080)
        parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    else:
        parser.add_argument("--publish-raw", action="store_true", help="Enable optional String .Raw frame topics")
    args = parser.parse_args(argv)
    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s %(message)s")
    config = load_config(args.config)
    if args.nats_url:
        # Use the same validation as YAML, without printing credentials.
        from .config import validate_bus_url
        validate_bus_url(args.nats_url)
        config = replace(config, nats_url=args.nats_url)
    return args, config


def _stop_event(stop=None):
    stop = threading.Event() if stop is None else stop
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda signum, frame: stop.set())
    return stop


def main(argv=None):
    try:
        args, config = _arguments("PrismJcsGammaDriver", argv)
        if args.check_config:
            print(f"Valid configuration: {config.connection.mode}, {len(config.probes)} probe(s)")
            return 0
        from .bus import PrismBus
        from .driver import run
        with PrismBus(config.nats_url, native_args=args.prism_arg) as bus:
            # Native Application installs handlers while constructing itself.
            # Register Python's handlers afterwards so both loops stop cleanly.
            stop = _stop_event()
            run(config, bus, stop, publish_raw=args.publish_raw)
        return 0
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        logging.getLogger(__name__).error("Driver failed: %s", exc)
        return 1


def dashboard_main(argv=None):
    try:
        args, config = _arguments("JCS gamma probe dashboard", argv, dashboard=True)
        if not 1 <= args.port <= 65535:
            raise ValueError("port must be in [1, 65535]")
        if args.check_config:
            print(f"Valid dashboard configuration: {len(config.probes)} probe(s)")
            return 0
        from .bus import PrismBus
        from .dashboard import run
        stop = _stop_event()

        def connect():
            try:
                return PrismBus(config.nats_url, name="PrismJcsGammaDashboard", native_args=args.prism_arg)
            finally:
                # Native Application can install its own signal handlers even
                # if the initial broker connection fails.
                _stop_event(stop)

        run(config, connect, stop, port=args.port, host=args.host)
        return 0
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        logging.getLogger(__name__).error("Dashboard failed: %s", exc)
        return 1
