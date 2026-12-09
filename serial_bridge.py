#!/usr/bin/env python3
"""Forward a serial probe's bytes to one TCP client, without probe commands."""

import argparse
import socket


def main():
    import serial

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM6")
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--tcp-port", type=int, default=3241)
    args = parser.parse_args()
    with serial.Serial(args.port, args.baud, timeout=0.2) as probe:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((args.bind, args.tcp_port))
            server.listen(1)
            print(f"Reading {args.port}; listening on {args.bind}:{args.tcp_port}", flush=True)
            while True:
                client, address = server.accept()
                with client:
                    # Frames accumulated without a client are historical; the
                    # receiving driver has no acquisition timestamp for them.
                    probe.reset_input_buffer()
                    client.settimeout(2.0)
                    print(f"Client connected: {address}", flush=True)
                    try:
                        while True:
                            chunk = probe.read(min(max(probe.in_waiting, 1), 4096))
                            if chunk:
                                client.sendall(chunk)
                    except OSError as exc:
                        print(f"Client disconnected: {exc}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
