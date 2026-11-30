# Chapter 3 — Python C/S Communication & Flask Observation Query Service

**Student:** UDDIN MEJBAH · **ID:** 20243120031 · **Major:** Software Engineering
**Course:** Python Data Processing and Analysis · **Assignment:** Chapter 3 (Tasks A + B)
**Submission folder:** `20243120031_UDDIN_MEJBAH_第3章作业`

This folder is the complete, self-contained deliverable. It contains the socket
client/server pair (Task A), the Flask web service (Task B), the single CSV
dataset both services read, the written report, and 15 screenshots that were
captured from real program runs — not mock-ups.

---

## 1. What is in this folder

```
20243120031_UDDIN_MEJBAH_第3章作业
├── tcp_server.py          Task A — the TCP server (sequential accept loop, one line per message)
├── tcp_client.py          Task A — the TCP client (handles refused / timeout / unknown station)
├── protocol.py            Wire format: one UTF-8 JSON line, "\n" as the message boundary
├── observations.py        Shared data layer: CSV loading, validation, query, statistics
├── app.py                 Task B — the Flask HTTP service (page + JSON API)
├── api_client.py          Extension — a second, pure-stdlib HTTP client for the JSON API
├── selftest.py            Automated acceptance suite: the 8 self-test items + chunked test
├── requirements.txt       Third-party dependency (Flask only)
├── data/observations.csv  The one dataset both services read
├── templates/index.html   The query page (dark "console" UI, server-side rendered)
├── templates/404.html     Styled 404 page
├── evidence/              15 real screenshots + raw transcripts + machine-readable results
├── Submission_Report.pdf  The illustrated report (36 pages, colour, 19 captures + 13 figures)
├── Submission_Report.docx The same report in Word, same section order, for editing or printing
├── README.md              This file — how to run everything
└── REPORT.md              The written report (the four required answers + test tables)
```

The two PDF/DOCX files (`Submission_Report.pdf`, `Submission_Report.docx`) are
generated from the same content source and the same evidence. The PDF is the presentation
copy (26 pages, colour figures); the DOCX is the editable copy (22 pages).

---

## 2. Quick start (Windows, PowerShell)

```powershell
# 0) one-time dependency install
python -m pip install -r requirements.txt

# 1) start the TCP server (leave this window open)
python tcp_server.py
#    -> Listening on 127.0.0.1:9000

# 2) in a second window, query it
python tcp_client.py --station A站          # -> A站 = 22.5 °C
python tcp_client.py --station Z站          # -> station_not_found

# 3) start the web service (third window)
python app.py
#    -> http://127.0.0.1:5000/

# 4) open the browser page, or hit the API directly
curl.exe "http://127.0.0.1:5000/api/observations?station=A站"
```

Ports are fixed by the assignment: **TCP `127.0.0.1:9000`**, **HTTP `127.0.0.1:5000`**.
Both processes must be started from this folder (they resolve `data/observations.csv`
relative to the scripts, and a `--csv` / env var override is available if needed).

---

## 3. Task A — the TCP service

### 3.1 Protocol

| Property | Value |
|---|---|
| Transport | TCP, IPv4, `127.0.0.1:9000` |
| Direction | client connects → sends one request → receives one response → closes |
| Encoding | UTF-8 (`ensure_ascii=False`, so `A站` travels as real bytes, not `\uXXXX`) |
| Framing | the message ends at the first `\n` (LF); `\r\n` is tolerated |
| Request | `{"station": "<name>"}` |
| Success | `{"ok": true, "station": "A站", "temperature": 22.5}` |
| Unknown station | `{"ok": false, "error": "station_not_found"}` |
| Malformed request | `{"ok": false, "error": "bad_request", "detail": "<reason>"}` |
| Size guard | a single message may not exceed 8192 bytes |

`bad_request` covers: truncated JSON, a JSON object without `station`,
a non-string `station` (e.g. `42`), a blank `station`, and non-JSON text.

### 3.2 Server

```powershell
python tcp_server.py                       # 127.0.0.1:9000, data/observations.csv
python tcp_server.py --port 9100           # different port (used by the self-test)
python tcp_server.py --csv data/observations.csv --timeout 10 --quiet
```

On start it prints a banner (address, data file, record count, protocol) and
then logs every connection: accept, request, response, close, elapsed time.
`Ctrl+C` shuts it down cleanly. Exit codes: `0` normal, `2` data file problem,
`1` the port could not be bound.

### 3.3 Client

```powershell
python tcp_client.py                       # interactive prompt
python tcp_client.py --station B站         # one-shot
python tcp_client.py --station C站 --chunked   # advanced: split the request into 3 segments
python tcp_client.py --raw '{"station":"A站"'  # deliberately malformed -> bad_request
```

Exit codes: `0` value returned · `3` nothing listening · `4` timeout ·
`5` invalid response · `6` `station_not_found` · `1` other error.

The client can never hang: `--timeout` (default 5 s) bounds both `connect()` and
`read_message()`, and a stopped server produces

```
REFUSED  : nothing is listening on 127.0.0.1:9000.
           Start the server first:  python tcp_server.py
```

instead of a `ConnectionRefusedError` traceback.

### 3.4 Why `--chunked` exists

A TCP stream is not a message queue. `--chunked` sends the same one-line request
in three `send()` calls and — when the station name contains Chinese — deliberately
cuts **inside** a three-byte UTF-8 character. The server reassembles bytes until
it sees `\n` and only then decodes, so the answer is still `C站 = 25.5 °C`.
This is the advanced test required by the assignment, and its transcript is in
`evidence/11_chunked_message.png`.

---

## 4. Task B — the Flask service

```powershell
python app.py                 # 127.0.0.1:5000
python app.py --port 5055     # used by the self-test
```

| Route | Purpose | Response |
|---|---|---|
| `GET /` | HTML page: all records + a station query form | 200 HTML |
| `GET /api/observations` | all records | `{"count": 3, "records": [...]}` |
| `GET /api/observations?station=A站` | one station | `{"count": 1, "records": [...]}` |
| `GET /api/observations?station=Z站` | unknown station | **200** `{"count": 0, "records": []}` |
| `GET /api/summary` | extension: count/average/min/max/warmest/coldest | JSON |
| `GET /api/stations` | extension: the station list, for the datalist | JSON |
| `GET /healthz` | extension: liveness probe | `{"status": "ok"}` |

On `/`, `?station=` empty or absent means "show everything"; an unknown station
renders an explicit *no observation* card (English + Chinese), never a blank
table. Records are server-side rendered, so the page works with JavaScript
disabled; the JSON preview block simply re-serialises the same list.

`app.py` also exposes `create_app(csv_path)` so the app can be pointed at
another CSV in tests, and sets `app.json.ensure_ascii=False` so Chinese station
names appear as real characters in the JSON body (verified byte-for-byte in
`evidence/09_http_wire.png`).

---

## 5. The shared dataset

`data/observations.csv` — UTF-8, no BOM:

```csv
station,temperature
A站,22.5
B站,19.0
C站,25.5
```

`observations.py` validates on load: header must be exactly `station,temperature`;
every row must have two fields; the temperature must parse as a finite float;
duplicate station names are rejected; blank lines are ignored; file order is
preserved. Failures raise a readable `ObservationDataError`, which the TCP server
turns into exit code `2` and Flask into a 500 page rather than a traceback.

Both services go through this same module — this is what makes self-test item 8
(edit the CSV, restart, both answers change together) true by construction rather
than by coincidence.

---

## 6. Extensions beyond the brief

These are optional and marked as such in the report; none of them changes the
required interfaces.

- `api_client.py` — a second HTTP client written with `urllib` only, so the JSON
  API can be checked without a browser or `curl` (`--summary`, `--station`).
- `/api/summary`, `/api/stations`, `/healthz` — read-only helpers.
- `selftest.py` — runs the entire acceptance table automatically.
- `templates/index.html` — the page is a designed console (KPI panel, quick-pick
  stations, gradient bars), not the default Flask boilerplate.

---

## 7. Automated acceptance suite

```powershell
python selftest.py                 # starts both services on 9100/5055, runs 9 checks, stops them
python selftest.py --keep-running  # leave them up afterwards for manual inspection
```

It starts real processes (no mocks), drives the real client, calls the real HTTP
endpoints, edits the CSV through the API-free path, and writes:

- `evidence/logs/selftest_report.txt` — human-readable, expected vs actual per check
- `evidence/selftest.json` — machine-readable (Python/Flask versions, ports, per-check evidence)

Last run: **9/9 passed, 0 failed, 10.5 s**. Screenshot: `evidence/12_selftest_suite.png`.

---

## 8. Evidence

| File | What it proves |
|---|---|
| `01_tcp_a_station.png` | server banner + one full request/response cycle for `A站` |
| `02_tcp_b_station.png` | a second query on the same, still-running server |
| `03_tcp_unknown_station.png` | `Z站` → `station_not_found`, server keeps serving |
| `04a_tcp_bad_request_server.png` | four malformed requests rejected, each logged with its own diagnosis |
| `04b_tcp_bad_request_client.png` | the client side of the same four rejections, then a valid query |
| `05_client_connection_refused.png` | client run with the server stopped: message, no hang |
| `06_web_query_a.png` | `/` with `?station=A站`: KPI panel, card, table, JSON preview |
| `07_web_query_z.png` | `/` with `?station=Z站`: explicit no-result card |
| `08_api_observations.png` | `GET /api/observations` and the two filters, `count` 3 / 1 / 0 |
| `09_http_wire.png` | `curl -v`: request line, headers, `200 OK`, 62-byte body |
| `10_csv_updated_consistency.png` | CSV edit → both services report the same new value |
| `11_chunked_message.png` | request split mid-character, reassembled, correct answer |
| `12_selftest_suite.png` | the 9-check suite passing |
| `13_project_structure.png` | `tree /F /A` of this folder |
| `14_python_http_client.png` | the `urllib` client against `/api/summary` |
| `15_environment.png` | Python, Flask and OS versions used for every capture |
| `16_web_home.png` | `GET /` with no filter: all rows, live JSON preview |
| `17_flask_request_log.png` | Werkzeug's own request log: method, URL, version, status |
| `18_utf8_bytes.png` | `站` = `e7 ab 99`: three bytes, one character, one decoder |
| `19_two_services.png` | CSV, socket server and Flask service alive at the same moment |

`evidence/logs/*.txt` holds the exact text of each capture, and
`evidence/selftest.json` the machine-readable results.

---

## 9. Requirements → where it is satisfied

| Requirement | Where |
|---|---|
| A1 custom TCP server on 9000, multiple sequential clients | `tcp_server.py` |
| A2 one-line UTF-8 JSON request/response, `\n` boundary | `protocol.py`, §3.1 |
| A3 query returns the temperature | `tcp_server.py: build_response()` |
| A4 unknown station handled gracefully | `ERROR_STATION_NOT_FOUND`, evidence 03 |
| A5 malformed request handled gracefully | `BadRequest`, evidence 04 |
| A6 connection failure handled friendly | `tcp_client.py: query()`, evidence 05 |
| B1 Flask on 5000, `GET /` page with list + form | `app.py`, `templates/index.html` |
| B2 unknown station on the page is explicit | `index.html` no-result card, evidence 07 |
| B3 `GET /api/observations` returns `count` + `records` | `app.py`, evidence 08 |
| B4 `?station=` filter, unknown → 200 + empty list | `app.py: api_observations()`, evidence 08 |
| C1 both services read the same CSV | `observations.py` used by both |
| C2 report answers the four questions | `REPORT.md` §3–§6 |
| C3 self-test table of 8 items + advanced test | `REPORT.md` §7, `selftest.py` |

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `REFUSED` from the client | server not started, or wrong port | start `python tcp_server.py`, check `--port` |
| `TIMEOUT` | server busy or firewall | raise `--timeout`, check the address |
| `OSError: [WinError 10048]` on server start | port 9000 already in use | `Get-NetTCPConnection -LocalPort 9000` then stop that PID, or use `--port` |
| Page still shows the old value after editing the CSV | Flask server not restarted / template cached | restart `app.py`; `TEMPLATES_AUTO_RELOAD` is on, but the CSV is read through the repository signature |
| Chinese text garbled in a redirected console | console code page | `$env:PYTHONIOENCODING = "utf-8"`, or use Windows Terminal |
| `curl` shows `\uXXXX` | another server, not this one | this API sets `ensure_ascii=False`; verify with evidence 09 |
| `pip` cannot reach the index | proxy / offline | `python -m pip install flask --index-url <mirror>` |

---

## 11. Environment

Recorded on the machine that produced every screenshot (`evidence/15_environment.png`):

- Python **3.13.18**
- Flask **3.1.3** (Werkzeug 3.1.9)
- Windows 11 (10.0.26300), PowerShell 7
- No other third-party package: the socket side and `api_client.py` are standard library only
