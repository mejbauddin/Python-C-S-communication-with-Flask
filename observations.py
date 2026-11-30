"""Shared observation data layer (single source of truth for both services).

Both deliverables of this assignment -- the custom TCP service
(``tcp_server.py``) and the Flask HTTP service (``app.py``) -- obtain station
data exclusively through this module.  Nothing else in the project is allowed
to parse the CSV file, which guarantees that:

* both services always answer with exactly the same numbers;
* the CSV schema is validated in one place;
* a mistyped row fails loudly at start-up instead of silently returning
  fabricated data.

The module has no third-party dependencies (standard library only).

File format (``data/observations.csv``, UTF-8)::

    station,temperature
    A站,22.5
    B站,19.0
    C站,25.5

Semantics implemented here
--------------------------
* station names are compared **exactly** after surrounding whitespace is
  stripped (no fuzzy match, no pinyin folding, no case folding);
* temperatures are converted to ``float`` and stored as numbers, never as
  strings, so JSON output is numeric;
* an unknown station returns ``None`` -- the caller decides how to report it,
  and the data layer never invents a value;
* the file is re-read automatically when its modification time or size
  changes, so editing the CSV and restarting is no longer strictly required
  (restarting remains the documented, simplest workflow).
"""

from __future__ import annotations

import csv
import logging
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

LOGGER = logging.getLogger(__name__)

#: Default location of the CSV file, resolved relative to this module so the
#: programs work no matter which directory they are launched from.
DEFAULT_CSV_PATH: Path = Path(__file__).resolve().parent / "data" / "observations.csv"

#: Header that the CSV file must declare (compared case-insensitively).
EXPECTED_HEADER: tuple[str, str] = ("station", "temperature")


class ObservationDataError(RuntimeError):
    """Raised when the observation file is missing, malformed or unreadable.

    The message always contains the file name and, when applicable, the
    offending line number, because this exception is meant to be read by a
    human running the program for the first time.
    """


@dataclass(frozen=True)
class Observation:
    """One immutable observation row."""

    station: str
    temperature: float

    def as_record(self) -> dict[str, object]:
        """Return the public JSON representation used by both services."""
        return {"station": self.station, "temperature": self.temperature}


def _parse_temperature(raw: str, *, path: Path, line_no: int, station: str) -> float:
    text = raw.strip()
    if not text:
        raise ObservationDataError(
            f"{path.name}: line {line_no}: empty temperature for station {station!r}"
        )
    try:
        value = float(text)
    except ValueError as exc:  # e.g. "22,5" or "22.5C"
        raise ObservationDataError(
            f"{path.name}: line {line_no}: temperature {text!r} is not a number "
            f"(expected a value such as 22.5)"
        ) from exc
    if math.isnan(value) or math.isinf(value):
        raise ObservationDataError(
            f"{path.name}: line {line_no}: temperature {text!r} is not a finite number"
        )
    return value


def load_observations(path: str | Path = DEFAULT_CSV_PATH) -> list[Observation]:
    """Read and validate the whole CSV file.

    Parameters
    ----------
    path:
        Location of the CSV file.  Defaults to ``data/observations.csv`` next
        to this module.

    Returns
    -------
    list[Observation]
        Rows in file order (the order is preserved so the web page and the
        JSON API are stable and easy to compare).

    Raises
    ------
    ObservationDataError
        If the file is missing, the header is wrong, a row has the wrong
        number of fields, a temperature is not a finite number, or a station
        name appears twice.
    """
    csv_path = Path(path).expanduser()

    if not csv_path.is_file():
        raise ObservationDataError(
            f"Observation file not found: {csv_path}\n"
            f"Hint: create data/observations.csv (UTF-8) with the header "
            f"'station,temperature'."
        )

    rows: list[Observation] = []
    seen: dict[str, int] = {}

    try:
        # utf-8-sig transparently removes a byte-order mark if the file was
        # saved by Excel or Notepad on a Chinese Windows installation.
        with csv_path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream)
            header: list[str] | None = None

            for line_no, fields in enumerate(reader, start=1):
                if not fields or all(not field.strip() for field in fields):
                    continue  # tolerate blank lines, including a trailing one

                if header is None:
                    header = [field.strip().lower() for field in fields]
                    if tuple(header) != EXPECTED_HEADER:
                        raise ObservationDataError(
                            f"{csv_path.name}: line {line_no}: expected header "
                            f"'station,temperature', found {','.join(fields)!r}"
                        )
                    continue

                if len(fields) != 2:
                    raise ObservationDataError(
                        f"{csv_path.name}: line {line_no}: expected 2 fields "
                        f"(station,temperature), found {len(fields)}"
                    )

                station = fields[0].strip()
                if not station:
                    raise ObservationDataError(
                        f"{csv_path.name}: line {line_no}: empty station name"
                    )

                temperature = _parse_temperature(
                    fields[1], path=csv_path, line_no=line_no, station=station
                )

                if station in seen:
                    raise ObservationDataError(
                        f"{csv_path.name}: line {line_no}: station {station!r} is "
                        f"already defined on line {seen[station]}; duplicate "
                        f"stations make an exact-match query ambiguous"
                    )

                seen[station] = line_no
                rows.append(Observation(station=station, temperature=temperature))

        if header is None:
            raise ObservationDataError(
                f"{csv_path.name}: the file is empty; expected the header "
                f"'station,temperature'"
            )
    except OSError as exc:
        raise ObservationDataError(f"Cannot read {csv_path}: {exc}") from exc

    if not rows:
        raise ObservationDataError(
            f"{csv_path.name}: the header was found but there are no observation rows"
        )

    return rows


class ObservationRepository:
    """In-memory view of the CSV file shared by every request handler.

    The repository keeps the parsed rows and a cheap file signature
    (``st_mtime_ns`` + ``st_size``).  On every access it compares the signature
    with the current file metadata; if the file changed, the rows are reloaded
    once, under a lock, so a request never sees a half-parsed file.

    This is deliberately not a database: the whole file is tiny and the
    assignment explicitly does not require persistence.
    """

    def __init__(self, path: str | Path = DEFAULT_CSV_PATH, *, auto_reload: bool = True):
        self._path = Path(path).expanduser()
        self._auto_reload = auto_reload
        self._lock = threading.RLock()
        self._rows: list[Observation] = []
        self._signature: tuple[int, int] | None = None
        self.reload()

    # -- introspection ----------------------------------------------------
    @property
    def path(self) -> Path:
        return self._path

    # -- loading ----------------------------------------------------------
    def reload(self) -> list[Observation]:
        """Force a re-read of the CSV file from disk."""
        with self._lock:
            self._rows = load_observations(self._path)
            self._signature = self._file_signature()
            LOGGER.info(
                "Loaded %d observation(s) from %s", len(self._rows), display_path(self._path)
            )
            return self._rows

    def _file_signature(self) -> tuple[int, int] | None:
        try:
            stat = self._path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def _ensure_current(self) -> None:
        if not self._auto_reload:
            return
        current = self._file_signature()
        if current is not None and current != self._signature:
            LOGGER.info("Change detected in %s -- reloading", self._path.name)
            self.reload()

    # -- queries ----------------------------------------------------------
    def records(self) -> list[Observation]:
        """Every row, in file order."""
        with self._lock:
            self._ensure_current()
            return list(self._rows)

    def station_names(self) -> list[str]:
        """Station names in file order (used for the form's autocomplete list)."""
        return [row.station for row in self.records()]

    def query(self, station: str | None) -> Observation | None:
        """Look up a single station.

        ``station`` is stripped of surrounding whitespace first.  An empty
        string (or ``None``) means "no filter" and therefore returns ``None``
        here -- callers that want a full listing must use :meth:`filter`.

        A station that is not in the file yields ``None``: the repository never
        fabricates a temperature.
        """
        if station is None:
            return None
        wanted = station.strip()
        if not wanted:
            return None
        for row in self.records():
            if row.station == wanted:
                return row
        return None

    def filter(self, station: str | None) -> list[Observation]:
        """Filter by station name; blank or missing means "all rows".

        This single helper defines the filtering rule for both deliverables:
        the HTML page and ``GET /api/observations`` therefore behave identically.
        """
        if station is None or not station.strip():
            return self.records()
        match = self.query(station)
        return [match] if match is not None else []

    def summary(self) -> dict[str, object]:
        """Aggregate statistics (extension: average temperature of all stations)."""
        rows = self.records()
        temperatures = [row.temperature for row in rows]
        warmest = max(rows, key=lambda row: row.temperature)
        coldest = min(rows, key=lambda row: row.temperature)
        return {
            "count": len(rows),
            "average": round(sum(temperatures) / len(temperatures), 2),
            "minimum": coldest.temperature,
            "maximum": warmest.temperature,
            "warmest_station": warmest.station,
            "coldest_station": coldest.station,
        }


def to_records(rows: Iterable[Observation]) -> list[dict[str, object]]:
    """Convert observations to the list-of-dicts shape required by the JSON API."""
    return [row.as_record() for row in rows]


def build_repository(path: str | Path | None = None) -> ObservationRepository:
    """Create the repository used by both programs (honours ``OBSERVATIONS_CSV``)."""
    target = path or os.environ.get("OBSERVATIONS_CSV") or DEFAULT_CSV_PATH
    return ObservationRepository(target)


def display_path(path: Path) -> str:
    """Short, readable form of a path for banners and logs (relative when possible)."""
    try:
        return os.path.relpath(path, Path.cwd())
    except ValueError:  # different drive on Windows
        return str(path)
