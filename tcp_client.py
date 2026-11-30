"""Task A -- interactive TCP client for the station temperature query service.

Usage
-----
    python tcp_client.py                      # asks for a station name
    python tcp_client.py --station A站        # one-shot query
    python tcp_client.py --station A站 --chunked   # split the request on purpose
    python tcp_client.py --port 9100 --timeout 3

Exit codes
----------
===========  ==================================================
``0``        a temperature was returned
``3``        the server could not be reached (nothing listening)
``4``        the server did not answer within ``--timeout`` seconds
``5``        the response was not a valid protocol message
``6``        the server answered ``station_not_found``
``1``        any other unexpected error
===========  ==================================================

The client reads one station name from the keyboard (or ``--station``), opens
one TCP connection, sends one UTF-8 JSON line, waits for one UTF-8 JSON line,
prints it and closes the connection.  It never loops silently, and it never
waits forever: a socket timeout guarantees that a stopped server produces a
readable message instead of a frozen terminal.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
from typing import Any, Sequence

import protocol

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9000
DEFAULT_TIMEOUT = 5.0

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_UNREACHABLE = 3
EXIT_TIMEOUT = 4
EXIT_BAD_RESPONSE = 5
EXIT_NOT_FOUND = 6


# ---------------------------------------------------------------------------
# Minimal terminal styling (disabled when the output is redirected)
# ---------------------------------------------------------------------------
class Palette:
    """ANSI colours, switched off automatically for pipes and ``NO_COLOR``."""

    def __init__(self, enabled: bool):
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)


def make_palette(force: bool) -> Palette:
    if force:
        return Palette(True)
    if os.environ.get("NO_COLOR"):
        return Palette(False)
    return Palette(sys.stdout.isatty())


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------
def send_chunked(sock: socket.socket, payload: bytes) -> None:
    """Send one logical message in three TCP segments (advanced self-test).

    This deliberately violates the naive assumption "one send == one recv",
    and -- when the station name contains Chinese characters -- the second
    cut is placed *inside* a three-byte UTF-8 character.  The server must
    reassemble the bytes before it is allowed to decode them.
    """
    first_non_ascii = next((i for i, byte in enumerate(payload) if byte >= 0x80), None)
    if first_non_ascii is not None and first_non_ascii + 2 < len(payload) - 1:
        cuts = [max(1, first_non_ascii - 2), first_non_ascii + 1]  # cut inside a character
        note = "a multi-byte character is split across segments"
    else:
        size = max(1, len(payload) // 3)
        cuts = [size, size * 2]
        note = "no multi-byte character in this request"

    bounds = [0, *cuts, len(payload)]
    for index, (start, end) in enumerate(zip(bounds, bounds[1:]), start=1):
        chunk = payload[start:end]
        sock.sendall(chunk)
        print(f"    segment {index}: {chunk!r}  ({len(chunk)} bytes)")
        time.sleep(0.05)
    print(f"    ({note})")


def query(station: str, *, host: str, port: int, timeout: float, chunked: bool, raw: str | None) -> int:
    """Open one connection, exchange one message pair, print the result."""
    palette = make_palette(force=False)

    if raw is not None:
        message = raw.encode(protocol.ENCODING) + protocol.DELIMITER
        request = raw
    else:
        payload = {"station": station}
        # Display exactly what goes on the wire: compact JSON, no spaces.
        request = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        message = protocol.dumps_line(payload)

    print(palette.bold(f"Observation query client  ->  {host}:{port}"))
    print(f"  request  : {palette.cyan(request)}  {palette.dim('(+ newline boundary)')}")

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
    except socket.timeout:
        print(palette.red(f"  TIMEOUT  : no answer from {host}:{port} within {timeout:g} s."))
        print(palette.dim("             The server may be busy or the address is filtered."))
        sock.close()
        return EXIT_TIMEOUT
    except ConnectionRefusedError:
        print(palette.red(f"  REFUSED  : nothing is listening on {host}:{port}."))
        print(palette.dim("             Start the server first:  python tcp_server.py"))
        sock.close()
        return EXIT_UNREACHABLE
    except OSError as exc:
        print(palette.red(f"  ERROR    : cannot connect to {host}:{port} -- {exc}"))
        sock.close()
        return EXIT_UNREACHABLE

    # `with sock` guarantees the connection is closed on every path.
    try:
        with sock:
            if chunked:
                print(palette.dim(f"  sending in {3} separate segments to exercise the boundary rule:"))
                send_chunked(sock, message)
            else:
                sock.sendall(message)

            started = time.perf_counter()
            try:
                line = protocol.read_message(sock)
            except socket.timeout:
                print(palette.red(f"  TIMEOUT  : server accepted the connection but sent no reply in {timeout:g} s."))
                return EXIT_TIMEOUT
            elapsed_ms = (time.perf_counter() - started) * 1000

            if line is None:
                print(palette.red("  ERROR    : the server closed the connection without a reply."))
                return EXIT_BAD_RESPONSE

            try:
                response: dict[str, Any] = protocol.loads_line(line)
            except protocol.BadRequest as exc:
                print(palette.red(f"  ERROR    : invalid response ({exc}); raw bytes: {line!r}"))
                return EXIT_BAD_RESPONSE

        return report(response, palette, elapsed_ms)

    except OSError as exc:
        print(palette.red(f"  ERROR    : network failure -- {exc}"))
        return EXIT_UNREACHABLE


def report(response: dict[str, Any], palette: Palette, elapsed_ms: float) -> int:
    """Print the decoded response in both raw and human form."""
    pretty = json.dumps(response, ensure_ascii=False, indent=2)
    print("  response :")
    for row in pretty.splitlines():
        print(f"    {palette.green(row)}")
    print(palette.dim(f"  round trip: {elapsed_ms:.1f} ms"))

    if response.get("ok") is True:
        station = response.get("station")
        temperature = response.get("temperature")
        print(palette.green(f"  RESULT   : {station} = {temperature} °C"))
        return EXIT_OK

    error = response.get("error")
    if error == protocol.ERROR_STATION_NOT_FOUND:
        print(palette.yellow("  RESULT   : station not found -- no temperature was returned."))
        print(palette.dim("             (Unknown stations are never given a fabricated value.)"))
        return EXIT_NOT_FOUND

    print(palette.yellow(f"  RESULT   : request rejected by the server ({error})."))
    return EXIT_BAD_RESPONSE


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def ask_station() -> str:
    """Prompt for a station name, tolerating Chinese input and blank answers."""
    try:
        answer = input("Station name (e.g. A站, B站, C站): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""
    return answer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Query one observation station over the custom TCP protocol.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--station", help="station name; omit to be prompted")
    parser.add_argument("--host", default=DEFAULT_HOST, help="server host")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="server port")
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT, help="connect/read timeout in seconds"
    )
    parser.add_argument(
        "--chunked",
        action="store_true",
        help="send the request in three TCP segments (advanced boundary test)",
    )
    parser.add_argument(
        "--raw",
        help="send this literal text instead of a JSON request (for bad_request tests)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    station = args.station
    if station is None and args.raw is None:
        if not sys.stdin.isatty():
            print("No station given (use --station NAME when input is redirected).")
            return EXIT_ERROR
        station = ask_station()
        if not station:
            print("No station name entered -- nothing to query.")
            return EXIT_ERROR

    try:
        return query(
            station or "",
            host=args.host,
            port=args.port,
            timeout=args.timeout,
            chunked=args.chunked,
            raw=args.raw,
        )
    except KeyboardInterrupt:
        print("\nInterrupted by user.")
        return EXIT_ERROR
    except Exception as exc:  # last-resort guard: never dump a raw traceback at a student
        print(f"Unexpected error: {type(exc).__name__}: {exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
