"""Task A -- TCP server for the station temperature query service.

Usage
-----
    python tcp_server.py                       # listens on 127.0.0.1:9000
    python tcp_server.py --port 9100           # alternative port
    python tcp_server.py --csv data/observations.csv

Behaviour
---------
* Listens on ``127.0.0.1:<port>`` (loopback only: the assignment is a local
  exercise, and nothing is exposed to the network).
* Accepts one client at a time, in a loop, forever: after a client is served
  the server goes back to waiting, so a single bad request can never take the
  service down.
* Each connection carries exactly one request and one response; the response is
  a single UTF-8 JSON line terminated by ``\\n``.
* Every error path is converted into a protocol answer
  (``station_not_found`` / ``bad_request``) or a logged disconnect -- the
  process itself keeps running.

Protocol details live in ``protocol.py``; CSV parsing lives in
``observations.py``.  This module only owns the socket life cycle.
"""

from __future__ import annotations

import argparse
import logging
import socket
import sys
import time
from typing import Sequence

import protocol
from observations import (
    DEFAULT_CSV_PATH,
    ObservationDataError,
    ObservationRepository,
    build_repository,
    display_path,
)

LOGGER = logging.getLogger("tcp_server")


# ---------------------------------------------------------------------------
# One connection = one request + one response
# ---------------------------------------------------------------------------
def handle_connection(
    conn: socket.socket,
    peer: tuple[str, int],
    repository: ObservationRepository,
    *,
    timeout: float,
) -> None:
    """Serve a single client, then return (the caller closes the socket).

    Any protocol violation is answered, logged and swallowed: the accept loop
    must survive it.
    """
    started = time.perf_counter()
    LOGGER.info("Connection accepted from %s:%d", peer[0], peer[1])

    try:
        conn.settimeout(timeout)
        try:
            line = protocol.read_message(conn)
        except socket.timeout:
            LOGGER.warning(
                "No complete request from %s:%d within %.0f s -- closing",
                peer[0],
                peer[1],
                timeout,
            )
            return
        except protocol.BadRequest as exc:
            LOGGER.warning("Malformed message from %s:%d (%s)", peer[0], peer[1], exc)
            _safe_send(conn, protocol.dumps_line(protocol.error_response(protocol.ERROR_BAD_REQUEST)))
            return

        if line is None:
            LOGGER.warning(
                "Peer %s:%d closed before sending a complete message -- nothing to answer",
                peer[0],
                peer[1],
            )
            return

        LOGGER.info("Request  <- %r", line.decode(protocol.ENCODING, "replace"))
        response = build_response(line, repository)
        LOGGER.info("Response -> %s", protocol.dumps_line(response).decode(protocol.ENCODING).rstrip())
        _safe_send(conn, protocol.dumps_line(response))

    except (ConnectionResetError, BrokenPipeError) as exc:
        LOGGER.warning("Peer %s:%d went away (%s)", peer[0], peer[1], exc)
    except OSError as exc:
        LOGGER.error("Socket error with %s:%d: %s", peer[0], peer[1], exc)
    finally:
        elapsed_ms = (time.perf_counter() - started) * 1000
        LOGGER.info("Connection with %s:%d closed in %.1f ms", peer[0], peer[1], elapsed_ms)


def build_response(line: bytes, repository: ObservationRepository) -> dict[str, object]:
    """Turn one request line into one response payload.

    This function is pure apart from the repository read, which makes the
    business rules (unknown station, bad request) easy to test in isolation.
    """
    try:
        payload = protocol.loads_line(line)
        station = protocol.extract_station(payload)
    except protocol.BadRequest as exc:
        LOGGER.warning("bad_request: %s", exc)
        return protocol.error_response(protocol.ERROR_BAD_REQUEST)

    observation = repository.query(station)
    if observation is None:
        LOGGER.info("Station %r not found in %s", station, repository.path.name)
        return protocol.error_response(protocol.ERROR_STATION_NOT_FOUND)

    return protocol.ok_response(observation.station, observation.temperature)


def _safe_send(conn: socket.socket, data: bytes) -> None:
    """Best-effort ``sendall`` that never raises into the accept loop."""
    try:
        conn.sendall(data)
    except OSError as exc:
        LOGGER.warning("Could not deliver response: %s", exc)


# ---------------------------------------------------------------------------
# Accept loop
# ---------------------------------------------------------------------------
def serve(
    host: str,
    port: int,
    repository: ObservationRepository,
    *,
    backlog: int = 16,
    timeout: float = 10.0,
) -> None:
    """Bind, listen and serve forever (until Ctrl+C / SIGINT)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        # Allow an immediate restart after Ctrl+C instead of "address in use".
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(backlog)

        print_banner(host, port, repository)
        LOGGER.info("Listening on %s:%d (Ctrl+C to stop)", host, port)

        try:
            while True:
                conn, peer = server.accept()
                with conn:
                    handle_connection(conn, peer, repository, timeout=timeout)
        except KeyboardInterrupt:
            LOGGER.info("Interrupt received -- shutting down cleanly")
    LOGGER.info("Server stopped")


def print_banner(host: str, port: int, repository: ObservationRepository) -> None:
    rows = repository.records()
    line = "=" * 68
    print(line)
    print("  Observation TCP server  |  Chapter 3 Assignment -- Task A")
    print(line)
    print(f"  Listen address : tcp://{host}:{port}")
    print(f"  Data file      : {display_path(repository.path)}")
    print(f"  Records loaded : {len(rows)}")
    for row in rows:
        print(f"      - {row.station:<6} {row.temperature:>6.1f} °C")
    print(f"  Protocol       : one UTF-8 JSON line per message, '\\n' terminated")
    print(line, flush=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TCP server that answers station temperature queries.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--host", default="127.0.0.1", help="interface to bind (loopback by default)")
    parser.add_argument("--port", type=int, default=9000, help="TCP port to listen on")
    parser.add_argument(
        "--csv",
        default=str(DEFAULT_CSV_PATH),
        help="observation CSV file (shared with the Flask service)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="seconds to wait for a complete request before dropping the client",
    )
    parser.add_argument("--quiet", action="store_true", help="log warnings and errors only")
    return parser


def configure_logging(quiet: bool) -> None:
    logging.basicConfig(
        level=logging.WARNING if quiet else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(args.quiet)

    try:
        repository = build_repository(args.csv)
    except ObservationDataError as exc:
        LOGGER.error("Cannot start: %s", exc)
        return 2

    try:
        serve(args.host, args.port, repository, timeout=args.timeout)
    except OSError as exc:  # port already in use, permission denied, ...
        LOGGER.error("Cannot bind %s:%d -- %s", args.host, args.port, exc)
        LOGGER.error("Hint: choose another port, e.g. --port 9100, and update the client.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
