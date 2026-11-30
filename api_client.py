"""Optional extension -- a pure-Python HTTP client for the Flask JSON API.

This is the third optional extension of the assignment ("write a Python HTTP
client that queries the Flask JSON interface").  It is deliberately *not* a
wrapper of the custom TCP protocol: it speaks HTTP, which is the point being
made in the report -- the same data can be reached through two completely
different applications of the same TCP transport.

Usage
-----
    python api_client.py                     # 127.0.0.1:5000
    python api_client.py --port 5055
    python api_client.py --station A站       # single station via HTTP
    python api_client.py --summary

Output is a plain table, so the program is also usable as a quick health check
from a terminal or from a script.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Sequence

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000
TIMEOUT = 5.0


def fetch_json(host: str, port: int, path: str) -> Any:
    """GET ``path`` and decode the JSON body."""
    url = f"http://{host}:{port}{path}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as reply:
        if reply.status != 200:
            raise RuntimeError(f"unexpected HTTP status {reply.status} for {url}")
        return json.loads(reply.read().decode("utf-8"))


def fetch_all(host: str, port: int, station: str | None = None) -> dict[str, Any]:
    query = ""
    if station:
        query = "?station=" + urllib.parse.quote(station)
    return fetch_json(host, port, f"/api/observations{query}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Query the Flask observation API over HTTP.")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--station", help="filter by station (exact match)")
    parser.add_argument("--summary", action="store_true", help="also print aggregate statistics")
    args = parser.parse_args(argv)

    try:
        payload = fetch_all(args.host, args.port, args.station)
    except urllib.error.URLError as exc:
        print(f"Cannot reach http://{args.host}:{args.port} -- {exc.reason}")
        print("Start the web service first:  python -m flask --app app run --port 5000")
        return 3
    except (json.JSONDecodeError, RuntimeError) as exc:
        print(f"Invalid response: {exc}")
        return 5

    records = payload.get("records", [])
    print(f"GET http://{args.host}:{args.port}/api/observations"
          + (f"?station={args.station}" if args.station else ""))
    print(f"count = {payload.get('count')}")
    print("-" * 34)
    print(f"{'station':<10}{'temperature':>12}   °C")
    print("-" * 34)
    for row in records:
        print(f"{row['station']:<10}{row['temperature']:>12.1f}")
    print("-" * 34)

    if args.summary:
        try:
            stats = fetch_json(args.host, args.port, "/api/summary")
        except (urllib.error.URLError, json.JSONDecodeError) as exc:
            print(f"summary unavailable: {exc}")
            return 0
        print(
            f"average {stats['average']} °C  "
            f"(min {stats['minimum']} °C at {stats['coldest_station']}, "
            f"max {stats['maximum']} °C at {stats['warmest_station']})"
        )
    elif not records:
        print("No observation matches this station name.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
