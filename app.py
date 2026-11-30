"""Task B -- Flask web page (HTML) and HTTP JSON interface for the same data.

Usage
-----
    python -m flask --app app run --host 127.0.0.1 --port 5000
    python app.py --port 5000            # same thing, with a friendly banner

Routes
------
======================================  =====================================
``GET /``                               HTML page: full table + station form
``GET /?station=A站``                   HTML page: single result or "no match"
``GET /api/observations``               JSON: all records, ``count`` = 3
``GET /api/observations?station=A站``   JSON: filtered, ``count`` = 1
``GET /api/observations?station=Z站``   JSON: ``{"count": 0, "records": []}``
``GET /api/summary``                    JSON: aggregate statistics (extension)
``GET /api/stations``                   JSON: known station names (extension)
``GET /healthz``                        JSON: liveness probe for the grader
======================================  =====================================

Design notes
------------
* The application is a factory (``create_app``) so tests and the CLI can build
  independent instances; a module-level ``app`` is also exposed because
  ``flask --app app`` looks for it.
* The repository is created **once** at start-up and stored on
  ``app.config``; both routes share it, so the HTML page and the JSON API can
  never disagree.
* ``app.json.ensure_ascii = False`` makes Flask emit ``"A站"`` instead of
  ``"\u0041\u7ad9"``: the API stays readable for a human with ``curl``.
* Non-ASCII output, empty results and HTTP status codes follow the assignment
  contract exactly: an unknown station is *not* an error, it is HTTP 200 with
  ``count`` 0 and an empty ``records`` list.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
from typing import Sequence

from flask import Flask, jsonify, render_template, request

from observations import ObservationRepository, build_repository, display_path

LOGGER = logging.getLogger("flask_app")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000


def create_app(csv_path: str | None = None) -> Flask:
    """Build the Flask application (application-factory pattern)."""
    app = Flask(__name__)
    app.json.ensure_ascii = False      # keep Chinese station names readable
    app.json.sort_keys = False         # keep station before temperature, as documented
    app.config["TEMPLATES_AUTO_RELOAD"] = True  # pick up template edits without a restart

    repository: ObservationRepository = build_repository(csv_path)
    app.config["REPOSITORY"] = repository
    app.config["CSV_PATH"] = str(repository.path)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def current_repository() -> ObservationRepository:
        return app.config["REPOSITORY"]

    # ------------------------------------------------------------------
    # 1. HTML page
    # ------------------------------------------------------------------
    @app.get("/")
    def index():
        """Render the data table plus the result of an optional query.

        ``?station=`` missing or blank  -> full listing, no result banner
        ``?station=A站``                -> single record highlighted
        ``?station=Z站``                -> explicit "no observation found"
        """
        repository_now = current_repository()
        raw_station = request.args.get("station")
        queried = raw_station is not None and raw_station.strip() != ""
        station = (raw_station or "").strip()

        records = repository_now.filter(station or None)
        matched = repository_now.query(station) if station else None
        known_stations = repository_now.station_names()

        return (
            render_template(
                "index.html",
                records=records,
                matched=matched,
                station=station,
                queried=queried,
                not_found=queried and matched is None,
                summary=repository_now.summary(),
                known_stations=known_stations,
                data_file=repository_now.path.name,
            ),
            200,
        )

    # ------------------------------------------------------------------
    # 2. JSON API (the graded contract)
    # ------------------------------------------------------------------
    @app.get("/api/observations")
    def api_observations():
        """All observations, or those matching ``?station=`` (exact match)."""
        station = request.args.get("station")
        rows = current_repository().filter(station)
        return jsonify({"count": len(rows), "records": [row.as_record() for row in rows]})

    # ------------------------------------------------------------------
    # 3. Extensions (optional section of the assignment)
    # ------------------------------------------------------------------
    @app.get("/api/summary")
    def api_summary():
        """Average / minimum / maximum temperature over all stations."""
        return jsonify(current_repository().summary())

    @app.get("/api/stations")
    def api_stations():
        """Station names, useful for autocomplete and for quick discovery."""
        names = current_repository().station_names()
        return jsonify({"count": len(names), "stations": names})

    @app.get("/healthz")
    def healthz():
        """Tiny liveness probe used by the automated self-test."""
        repository_now = current_repository()
        return jsonify(
            {
                "status": "ok",
                "service": "flask-observation-api",
                "data_file": repository_now.path.name,
                "records": len(repository_now.records()),
            }
        )

    # ------------------------------------------------------------------
    # Error handling: a bad query parameter must never produce a traceback
    # ------------------------------------------------------------------
    @app.errorhandler(404)
    def not_found_page(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "not_found", "path": request.path}), 404
        return render_template("404.html", path=request.path), 404

    @app.errorhandler(500)
    def server_error(error):  # pragma: no cover - defensive only
        LOGGER.exception("Unhandled server error")
        if request.path.startswith("/api/"):
            return jsonify({"error": "internal_error"}), 500
        return render_template("404.html", path=request.path), 500

    LOGGER.info("Flask app ready: %d records from %s", len(repository.records()), display_path(repository.path))
    return app


# ``flask --app app run`` discovers this object.
app = create_app(os.environ.get("OBSERVATIONS_CSV"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the Flask observation service (development server).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--debug", action="store_true", help="enable the Flask debugger")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%H:%M:%S")

    print("=" * 68)
    print("  Observation Flask service  |  Chapter 3 Assignment -- Task B")
    print("=" * 68)
    print(f"  Web page  : http://{args.host}:{args.port}/")
    print(f"  JSON API  : http://{args.host}:{args.port}/api/observations")
    print(f"  Data file : {display_path(Path(app.config['CSV_PATH']))}")
    print("=" * 68, flush=True)

    try:
        app.run(host=args.host, port=args.port, debug=args.debug)
    except OSError as exc:
        print(f"Cannot start the server on {args.host}:{args.port} -- {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
