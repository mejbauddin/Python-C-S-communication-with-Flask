"""Wire protocol of the custom TCP service.

The protocol is deliberately tiny and fully specified:

    <one JSON object, UTF-8, no line breaks>\\n

* **Encoding** -- UTF-8.  Chinese station names (``A站``) are therefore sent as
  multi-byte sequences and must be decoded only after the whole message has
  arrived.
* **Boundary** -- a single ``\\n`` terminates the message.  The delimiter is
  *not* part of the JSON document.  One TCP connection carries exactly one
  request and exactly one response.
* **Grammar** -- a request is a JSON *object* with a non-empty string member
  ``station``.  Anything else (invalid JSON, an array, a number, a missing
  field, a blank field) is answered with ``{"ok": false, "error": "bad_request"}``.
* **Unknown station** -- answered with
  ``{"ok": false, "error": "station_not_found"}``.

Why a delimiter is required
---------------------------
TCP is a *byte stream*, not a message stream: the sender's single ``sendall``
may arrive as 1, 2 or 5 ``recv()`` calls, and two sends may even be merged into
one read.  A delimiter turns the stream back into messages: read until the
``\\n`` appears, then decode and parse the accumulated bytes.

This module is imported by both ``tcp_server.py`` and ``tcp_client.py`` so the
two programs cannot drift apart -- there is literally one implementation of the
grammar.
"""

from __future__ import annotations

import json
from typing import Any

#: Character encoding used for every message on the wire.
ENCODING = "utf-8"

#: Message terminator (the message boundary).
DELIMITER = b"\n"

#: Upper bound for a single request; protects the server from a hostile or
#: broken client that never sends a newline.
MAX_MESSAGE_BYTES = 8 * 1024

#: Error code returned when the station is syntactically valid but unknown.
ERROR_STATION_NOT_FOUND = "station_not_found"

#: Error code returned when the request is not a well-formed request object.
ERROR_BAD_REQUEST = "bad_request"


class BadRequest(ValueError):
    """The peer sent something that is not a valid request message."""


# ---------------------------------------------------------------------------
# Encoding / decoding helpers
# ---------------------------------------------------------------------------
def dumps_line(payload: dict[str, Any]) -> bytes:
    """Serialise ``payload`` as one UTF-8 JSON line (including the delimiter).

    ``ensure_ascii=False`` keeps Chinese characters readable in logs,
    ``separators`` keeps the wire format compact and byte-for-byte predictable.
    """
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return body.encode(ENCODING) + DELIMITER


def loads_line(line: bytes) -> dict[str, Any]:
    """Parse one complete message (delimiter already removed).

    Raises :class:`BadRequest` for undecodable bytes, invalid JSON, or JSON
    that is not an object.
    """
    try:
        text = line.decode(ENCODING)
    except UnicodeDecodeError as exc:
        raise BadRequest(f"message is not valid UTF-8: {exc}") from exc

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BadRequest(f"message is not valid JSON: {exc.msg}") from exc

    if not isinstance(payload, dict):
        raise BadRequest(f"message must be a JSON object, got {type(payload).__name__}")

    return payload


def extract_station(payload: dict[str, Any]) -> str:
    """Return the ``station`` member of a request, validated and stripped.

    Raises :class:`BadRequest` when the member is missing, not a string, or
    blank after stripping.
    """
    if "station" not in payload:
        raise BadRequest("request object has no 'station' member")

    station = payload["station"]
    if not isinstance(station, str):
        raise BadRequest("'station' must be a string")
    if not station.strip():
        raise BadRequest("'station' must not be empty")

    return station.strip()


def read_message(sock, *, max_bytes: int = MAX_MESSAGE_BYTES) -> bytes | None:
    """Read bytes from ``sock`` until the ``\\n`` delimiter, then return the line.

    The socket is drained **chunk by chunk**, so a message split by the peer
    into several TCP segments is still reassembled correctly.

    Returns
    ``None`` when the peer closed the connection before the delimiter arrived
    (an incomplete message is never treated as a request).

    Raises :class:`BadRequest` when the message exceeds ``max_bytes``.
    """
    buffer = b""

    while True:
        if DELIMITER in buffer:
            line, _rest = buffer.split(DELIMITER, 1)
            return line.rstrip(b"\r")  # tolerate CRLF from non-Python clients

        chunk = sock.recv(4096)
        if not chunk:
            return None  # EOF before a complete message

        buffer += chunk
        if len(buffer) > max_bytes:
            raise BadRequest(
                f"message exceeds {max_bytes} bytes without a terminator"
            )


# ---------------------------------------------------------------------------
# Response builders (the only place response shapes are created)
# ---------------------------------------------------------------------------
def ok_response(station: str, temperature: float) -> dict[str, Any]:
    """Success payload: ``{"ok": true, "station": ..., "temperature": ...}``."""
    return {"ok": True, "station": station, "temperature": temperature}


def error_response(code: str) -> dict[str, Any]:
    """Failure payload: ``{"ok": false, "error": "<code>"}``."""
    return {"ok": False, "error": code}
