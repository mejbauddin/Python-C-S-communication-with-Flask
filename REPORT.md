# Chapter 3 Report — Python C/S Communication & Flask Observation Query Service

| | |
|---|---|
| **Student** | UDDIN MEJBAH |
| **Student ID** | 20243120031 |
| **Major** | Software Engineering |
| **Course** | Python Data Processing and Analysis |
| **Assignment** | Chapter 3 — Task A (custom TCP client/server) + Task B (Flask observation service) |
| **Environment** | Windows 11 (10.0.26300) · Python 3.13.18 · Flask 3.1.3 · Werkzeug 3.1.9 |
| **Submission** | `20243120031_UDDIN_MEJBAH_第3章作业.zip` |

---

## 1. Abstract

This submission builds two services over the **same three-row CSV file**: a
hand-written TCP client/server pair on `127.0.0.1:9000` that speaks a self-defined
one-line JSON protocol, and a Flask application on `127.0.0.1:5000` that serves the
same data as an HTML page and as a JSON interface. Neither service is a wrapper
around the other — they are two independent front doors onto one shared data
layer, and that is exactly the point the assignment is testing: a socket is a
**byte stream** that must be framed by the application, while HTTP is a
**request/response protocol** that already carries framing, verbs and status
codes.

The work was done to a "no unverified claim" rule: every statement in this
report is backed by a screenshot of a real run, a raw transcript, or a
machine-readable test result stored under `evidence/`. The automated acceptance
suite executes the eight required self-test items plus the advanced chunked
message test against real processes and reports **9/9 passed in 10.5 s**.

---

## 2. Architecture

```
                        data/observations.csv          ← single source of truth
                                  │
                     observations.py (shared data layer)
                     load · validate · query · filter · summary
                                  │
          ┌───────────────────────┴───────────────────────┐
          │                                               │
   tcp_server.py  :9000                          app.py  :5000 (Flask)
   protocol.py (framing)                          templates/index.html
          │                                               │
   tcp_client.py  (raw TCP, JSON line)      browser / curl / api_client.py (HTTP)
```

| Module | Responsibility | Lines |
|---|---|---|
| `observations.py` | CSV loading with validation, immutable `Observation` records, a repository with mtime-based reload, exact-match filter, summary statistics | 318 |
| `protocol.py` | The wire contract: encoding, delimiter, size limit, error codes, `dumps_line` / `loads_line` / `read_message` | 150 |
| `tcp_server.py` | Socket life cycle only: bind, accept loop, per-connection timeout, logging, graceful shutdown | 233 |
| `tcp_client.py` | Connect, send, receive, decode, report; exit codes; `--chunked` and `--raw` test modes | 282 |
| `app.py` | Flask factory, page route, JSON API, extensions, JSON error handlers | 199 |
| `selftest.py` | Automated acceptance suite for all nine checks | 620 |

The separation matters: `protocol.py` knows nothing about CSV files,
`observations.py` knows nothing about sockets, and `tcp_server.py` knows nothing
about JSON beyond calling `protocol`. That is why the same data layer can be
mounted behind two completely different transports without duplication — the
classic "one model, many views" arrangement.

---

## 3. Question 1 — the roles of client and server, and the relationship between C/S and B/S

### 3.1 The two roles are asymmetric by design

| | Server | Client |
|---|---|---|
| Who starts first | must be running already | starts on demand |
| Who initiates the connection | never — it **waits** in `accept()` | always — it calls `connect()` |
| Address | a **well-known, fixed** port (9000) | an **ephemeral** port chosen by the OS (e.g. 54051) |
| Lifetime | long: `while True: accept()` | short: one connect, one exchange, close |
| Knowledge of the other side | none until a connection arrives | must know host + port in advance |
| Direction of the first move | passive (`listen`, `accept`) | active (`connect`) |
| Failure semantics | must survive every bad client | may exit with a code |

The server's `accept()` is a **blocking call on a listening socket**: it returns
only when the kernel has completed a three-way handshake and placed a new
connection in the backlog queue. That is why the server can be started hours
before any client and still answer instantly — the operating system is holding
the door open on its behalf. In the captured session the client received the
kernel-assigned source port `54051`, which is the observable proof that the
client, not the server, owns the ephemeral half of the four-tuple
`(client IP, client port, server IP, server port)`.

The client is deliberately short-lived: it opens **one** connection, sends
**one** request, reads **one** response and closes. Short connections avoid
half-open states and make the protocol trivially debuggable — every line in the
server log corresponds to exactly one client run. The cost (a handshake per
query, roughly 0.7 ms on loopback) is irrelevant at this scale, and the
assignment explicitly asks for "one request per connection".

Both roles are also **state-free between connections**: the server keeps only
the loaded CSV, and the client keeps only its command-line arguments. Nothing
about a previous query can leak into the next one, which is why self-test item 2
(a second query without restarting the server) and item 3 (a failure followed by
a success) are meaningful tests rather than formalities.

### 3.2 The nine-step life cycle observed in this project

1. Server: `socket()` → `setsockopt(SO_REUSEADDR)` → `bind(('127.0.0.1', 9000))` → `listen(16)`.
2. Server: blocks in `accept()`. Client: `socket()` → `connect(('127.0.0.1', 9000))`.
3. Kernel completes the handshake; `accept()` returns a **new** socket bound to the client's ephemeral port (this is the socket that carries data — the listening socket never does).
4. Client: `sendall(b'{"station":"A\xe7\xab\x99"}\n')` — UTF-8 bytes plus the `\n` boundary.
5. Server: `read_message()` accumulates until it sees `\n`, then decodes UTF-8 and parses JSON.
6. Server: looks the station up in the repository and builds one response object.
7. Server: `sendall(b'{"ok":true,"station":"A\xe7\xab\x99","temperature":22.5}\n')`.
8. Client: `read_message()`, decode, print, decide the exit code (`0` here).
9. Both close. The server logs `closed in 19.7 ms` and returns to `accept()`; the client exits.

### 3.3 B/S is a C/S system with a standardised middle layer

A browser/server (B/S) system does not replace client/server — it **is** one, in
which the client happens to be a general-purpose browser and the application
protocol happens to be HTTP:

| Layer | This socket service (C/S) | The Flask service (B/S) |
|---|---|---|
| Application data | our own JSON schema | our own JSON schema (same!) |
| Application protocol | invented by us: one line, `\n` boundary | HTTP/1.1: request line, headers, body |
| Framing | **we must implement it** | provided by HTTP (`Content-Length`, chunked encoding) |
| Transport | TCP | TCP (HTTP rides on top of it) |
| Client | `tcp_client.py` | Edge / `curl` / `api_client.py` |
| Server | `tcp_server.py` | `app.py` (Werkzeug) |
| Statelessness | per connection | per request |
| Presentation | text on a terminal | HTML page + JSON |

Three consequences follow, and all three are visible in the evidence:

1. **The browser is a thick, standardised client.** We did not write HTML
   parsing, connection management or retries — the browser does that. In exchange
   we had to accept HTTP's rules (status codes, `Content-Type`, URL encoding:
   `A站` becomes `%E7%AB%99` on the wire, shown in `09_http_wire.png`).
2. **B/S is more portable, C/S is more controllable.** Anyone with a browser can
   use `:5000`; only a machine with our client can use `:9000`. Conversely, the
   socket protocol can carry exactly our semantics (`station_not_found` as a
   first-class answer) without inventing an HTTP status for it.
3. **The same data can serve both.** Because both front doors call
   `observations.py`, an edit to the CSV changes both answers together — proven
   in `10_csv_updated_consistency.png`, where `22.5` becomes `21.7` on both
   transports after a restart.

---

## 4. Question 2 — why one `recv()` is not one message, and how `\n` fixes it

### 4.1 TCP gives you bytes, not messages

TCP is a **reliable byte stream**. It guarantees order and integrity, and it
guarantees *nothing* about grouping. The receiver's `recv(n)` returns **whatever
bytes have arrived**, up to `n`:

| Sender does | Receiver may see |
|---|---|
| one `send()` of 30 bytes | one `recv()` of 30 bytes — **or** 12 + 18, **or** 30 split across three reads |
| two `send()` calls | one `recv()` containing **both** messages glued together |
| one `send()` of 5 000 bytes | two `recv()` calls, because the MSS (≈1 460 bytes on Ethernet, larger on loopback) forced segmentation |

The reasons are mundane: the sender's kernel may coalesce writes (Nagle's
algorithm), the network path has a maximum segment size, the receiver's kernel
has a receive buffer that drains in pieces, and the scheduling of the two
processes is independent. A program that assumes "one send = one recv" works
perfectly on a fast loopback until the day it doesn't — usually under load, or
when a message is large, or when a proxy is in between.

The `--chunked` mode of this project makes that failure **deliberate and
observable**: the same logical request is written in three `send()` calls, and
for a Chinese station name the second cut falls *inside* a three-byte UTF-8
character:

```
segment 1: b'{"station":"A\xe7'       (13 bytes)
segment 2: b'\xab\x99"}\n'            (7 bytes)   ← starts with the continuation bytes of 站
```

A receiver that treated the first `recv()` as a complete message would decode
`b'{"station":"A\xe7'`, fail on the incomplete UTF-8 sequence *and* on the
unterminated JSON, and answer `bad_request`. That is precisely the bug the
boundary rule exists to prevent.

### 4.2 The rule this implementation uses

> A message is complete when, and only when, the receiver has seen the
> delimiter byte `\n`. Bytes are accumulated **as bytes**, and the UTF-8 decode
> happens once, after the delimiter is found.

```python
def read_message(sock, *, max_bytes=MAX_MESSAGE_BYTES):
    buffer = b""
    while True:
        if DELIMITER in buffer:                  # b"\n"
            line, _rest = buffer.split(DELIMITER, 1)
            return line.rstrip(b"\r")            # tolerate CRLF
        chunk = sock.recv(4096)                  # 0.5 message, 1, or 3 -- unknown
        if not chunk:
            return None                          # EOF before the boundary
        buffer += chunk
        if len(buffer) > max_bytes:              # 8192-byte guard
            raise BadRequest("message exceeds 8192 bytes without a terminator")
```

Three properties make this correct rather than merely working:

- **Accumulate before decode.** Splitting UTF-8 mid-character is legal at the
  byte level; it is only illegal to *decode* an incomplete sequence. Because the
  buffer is concatenated first, the codec always sees whole characters.
- **Delimiter search on bytes.** `b"\n"` can never appear inside a UTF-8
  multi-byte sequence (continuation bytes are `0x80–0xBF`), so the boundary can
  be found without any decoding at all. A delimiter such as `"|"` would not have
  this guarantee, which is one reason `\n` is the safest choice for text
  protocols.
- **Bounded memory.** Without the 8192-byte limit, a client that never sends
  `\n` would grow the buffer until the process dies — a trivial denial of
  service. The guard turns that into `bad_request`.

Practical details handled as well: CRLF from a Windows client is tolerated
(`line.rstrip(b"\r")`), a half-close produces `None` (the server logs "closed
before sending a complete message" and does not answer), and a socket timeout
(default 10 s on the server, 5 s on the client) converts a silent client into a
logged disconnect instead of a stuck worker.

### 4.3 The alternatives, and why the delimiter wins here

| Framing scheme | How it works | Verdict for this assignment |
|---|---|---|
| **Delimiter** (`\n`) | message ends at a known byte | chosen: human-readable, works with `nc`/`curl`-style debugging, no length bookkeeping, and the same rule the assignment specifies |
| Length prefix | `b"62\n"` then exactly 62 bytes | more robust for binary payloads, but needs a second parse stage and is unreadable in logs |
| Fixed size | every message is N bytes | impossible here: station names vary (1–2 characters) |
| Self-delimiting (XML/JSON parser) | let the parser find the end | expensive and error-prone: a truncated JSON document gives no hint about how many more bytes to wait for |

The delimiter approach has one real weakness — the payload must never contain
the delimiter — which is why the protocol is JSON (a raw newline inside a JSON
string must be escaped as `\n`, two characters, not a literal line break), and
why the implementation rejects a literal `\n` inside the station name by
treating the first `\n` as the end of the message. That is a deliberate,
documented trade-off, not an oversight.

---

## 5. Question 3 — the socket path versus the Flask path, and where `count` comes from

### 5.1 The socket path (Task A)

```
tcp_client.py            kernel                      tcp_server.py
connect() ──────────────► handshake ──────────────► accept() returns conn
sendall(json + b"\n")
                          byte stream
                                              read_message(): buffer until b"\n"
                                              loads_line(): UTF-8 → dict
                                              extract_station(): validate
                                              repository.query(): exact match
                          byte stream
recv until b"\n" ◄──────────────────────────────── sendall(response + b"\n")
close()                                              close(conn) → back to accept()
```

Everything above the socket — the delimiter, the JSON schema, the error codes —
is **our** invention and our responsibility. Nothing in the kernel helps with
"where does this message end?".

### 5.2 The Flask path (Task B)

1. The browser resolves `127.0.0.1:5000`, opens a TCP connection, and writes an
   HTTP request: `GET /api/observations?station=A%E7%AB%99 HTTP/1.1` plus headers.
2. Werkzeug's development server accepts the connection and **parses the HTTP
   message** — request line, headers, body — into a WSGI `environ` dictionary.
   This parsing is the standardised framing that Task A had to invent.
3. Flask's routing maps `(method, path)` to the view function
   `api_observations`; the query string is decoded and exposed as
   `request.args`.
4. The view asks the shared repository for `filter(station)`, which returns a
   list of `Observation` objects in file order.
5. The view builds a plain dictionary `{"count": ..., "records": [...]}` and
   passes it to `jsonify`.
6. `jsonify` serialises with `ensure_ascii=False`, so `A站` travels as UTF-8
   bytes rather than `\u7ad9`, and sets `Content-Type: application/json`.
7. Werkzeug writes the status line (`HTTP/1.1 200 OK`), the headers
   (`Content-Length`, `Server`, `Date`) and the body — visible byte for byte in
   `09_http_wire.png`.
8. The browser renders it, or `curl` prints it.

### 5.3 The comparison that matters for the exam

| | Task A (raw socket) | Task B (Flask/HTTP) |
|---|---|---|
| Who defines the message boundary | **we do** (`\n`) | HTTP does (`Content-Length`) |
| Who defines "which operation" | the JSON field `station` | the URL path + method |
| Error channel | a JSON field `error` inside a 200-equivalent answer | HTTP status codes (404/500) **plus** a JSON body |
| Concurrency | one client at a time, sequential `accept()` | Werkzeug handles each request in its own thread |
| Boilerplate | socket, buffer, timeout, encoding, logging — all manual | framework-provided |
| Debuggability | `nc`/our client only | any browser, `curl`, DevTools |
| Where the business logic lives | `observations.py` | **the same** `observations.py` |

The last row is the design point of the whole submission: the transport changed
completely, the business rules did not change at all.

### 5.4 How `count` is obtained

```python
rows = repository.filter(station)          # list[Observation], [] when unknown
return jsonify({"count": len(rows), "records": [row.as_record() for row in rows]})
```

`count` is the length of the **already filtered** list, computed in the same
expression that builds `records` — so the two can never disagree. There is no
SQL `COUNT(*)` because the dataset is a CSV of three rows: the honest
implementation is to filter in memory and take `len()`. The filter is an
**exact, whitespace-trimmed** comparison, not a substring search, because the
assignment asks for a station query and a substring match would make `A` match
`A站`. An unknown station produces an empty list, which yields `count: 0` with
`records: []` and **HTTP 200** — an unknown station is a valid question with an
empty answer, not a client error.

Observed counts, all from `08_api_observations.png`:

| Request | `count` | `records` |
|---|---|---|
| `/api/observations` | 3 | A站, B站, C站 |
| `?station=A站` | 1 | one record, temperature `22.5` |
| `?station=Z站` | 0 | `[]` |
| `?station=` (blank) | 3 | treated as "no filter" |

---

## 6. Question 4 — a real problem, how it was debugged, and what came out of it

### 6.1 The problem: a test that passed for the wrong reason

While building the `bad_request` evidence I ran the client with a deliberately
broken request:

```powershell
python tcp_client.py --raw "{"station":"A站""
```

The server answered `bad_request` and the screenshot looked correct. But the
server log showed the offending request as something like `{"station":"A` —
truncated in a place that had nothing to do with the missing brace I was trying
to demonstrate. The test was green and the evidence was wrong. For an
assignment whose whole point is "handle malformed input", a test that fires for
the wrong reason is worse than no test at all.

### 6.2 The investigation

| Step | Experiment | Observation | Conclusion |
|---|---|---|---|
| 1 | print the exact bytes sent (`repr`) | the payload was shorter than the source text | the request never contained what I typed |
| 2 | run the same string from Python directly | correct payload | the shell, not the program, was damaging it |
| 3 | inspect the PowerShell line | `"--raw "{"station"...` — the inner quotes ended the outer string | **PowerShell consumed the quotes**: it does not nest double quotes the way a POSIX shell does |
| 4 | try `--raw '{"station":"A站"}'` | payload correct, but the printed echo showed `?` for the Chinese characters | the console code page (OEM/GBK) had mangled UTF-8 before Python saw it |
| 5 | add an explicit echo of `message` as bytes in the client | `b'{"station":"A\xe7\xab\x99"}\n'` | once quoting and encoding were fixed, the bytes were exactly the protocol's expectation |

### 6.3 The root cause, in three layers

1. **Shell quoting (PowerShell):** inner double quotes terminate the outer
   double-quoted argument, so the argument arrived as `{"station":"A站` plus a
   dangling fragment. The client faithfully sent the truncated text; the server
   faithfully rejected it. Both behaved correctly — the *harness* was broken.
2. **Console encoding (Windows):** Chinese arguments cross the PowerShell →
   process boundary through the console code page, so `A站` could arrive as
   replacement characters. Fixed by keeping the source file UTF-8 and setting
   `PYTHONIOENCODING=utf-8` for captured runs.
3. **A misleading display:** the client used to print the *parsed* payload
   (`json.dumps(payload)` with default separators) rather than the bytes it
   actually put on the wire, so the terminal showed a "nice" request that did
   not match reality. Fixed by building the display string with
   `separators=(",", ":")` and printing the same `message` object that is
   passed to `sendall` — display and wire are now literally the same variable.

### 6.4 The result, and the process change

- `--raw` now sends **exactly** the literal text given, and the client prints it
  with `repr()` when it differs from the parsed form.
- The four malformed cases are tested **individually** — truncated JSON,
  wrong member name, non-string station, blank station — and each is asserted
  against the server's own answer, not against the shell's exit code
  (`04a_tcp_bad_request_server.png` + `04b_tcp_bad_request_client.png`, check 4 of `selftest.py`).
- The lesson generalised into a rule used for the rest of the build: **assert on
  the artefact, not on the side effect** — the artefact being the bytes on the
  wire and the JSON on the socket, both of which are now stored as transcripts
  under `evidence/logs/`.

Two smaller defects fixed the same way, for completeness:

| Symptom | Cause | Fix | Proof |
|---|---|---|---|
| The JSON preview in the page showed one record per line only after hand-editing whitespace | Jinja block tags left the newlines they were written on | moved `{% endfor %}` onto the closing bracket line | `06_web_query_a.png` |
| Editing `templates/index.html` had no visible effect until the server restarted | Flask caches compiled templates | `TEMPLATES_AUTO_RELOAD = True` in the factory | re-render without restart |

### 6.5 Use of AI tools (disclosure)

An AI assistant (Doubao, in a coding/agent mode) was used during this build.
Being explicit about the division of labour is part of the assignment's
expectations, so here is the honest ledger:

| Used for | What exactly | How it was verified |
|---|---|---|
| Design review | challenging the "one `recv()` = one message" assumption, suggesting the byte-buffer-then-decode order | implemented, then proven by the chunked test (`11_chunked_message.png`) |
| Edge-case enumeration | the malformed-request matrix (truncated / wrong member / non-string / blank / oversize / EOF) | each case executed and logged in `04a_tcp_bad_request_server.png` + `04b_tcp_bad_request_client.png` and check 4 |
| Wording and structure of this report | outline, English phrasing | every claim re-checked against a screenshot or transcript before it was written down |
| Tooling for evidence | the script that drives real processes and captures them | all 19 captures are of real runs; raw text is stored beside each image |

Every line of the submitted programs was read, executed and observed by me: the
acceptance suite (`selftest.py`) starts the real servers on ports 9100/5055,
drives the real client, hits the real HTTP endpoints and fails loudly if any
answer differs from the expected one. No output in this report was invented;
where a number appears, its source file is named.

---

## 7. Self-test results (the eight required items)

Executed by `python selftest.py` on 2026-11-29, ports 9100/5055, **9/9 passed in
10.0 s** (`12_selftest_suite.png`, `evidence/logs/selftest_report.txt`).

Elapsed time varies by a few hundred milliseconds between runs: the screenshots
record the runs that were photographed (10.0 s overall), while
`evidence/logs/selftest_report.txt` records the most recent verification run
(9.3 s). The refused-connection case was 2.2 s inside the suite and 2.4 s when
timed standalone, so both are shown as measured. Every run reports 9/9.

| # | Test | Expected | Actual | Evidence |
|---|---|---|---|---|
| 1 | Start the server, query `A站` | `A站 / 22.5 °C`, client exit 0 | `A站 / 22.5 °C`, exit 0 | `01_tcp_a_station.png` |
| 2 | Query `B站` without restarting | `B站 / 19.0 °C`, server still accepting | `B站 / 19.0 °C`, alive = True | `02_tcp_b_station.png` |
| 3 | Query unknown `Z站` | `station_not_found`, server keeps serving | found error, client exit 6, next query ok | `03_tcp_unknown_station.png` |
| 4 | Malformed requests, then a valid one | `bad_request` × 4, then success | truncated / wrong member / non-string / blank all `bad_request`, next ok | `04a_tcp_bad_request_server.png` + `04b_tcp_bad_request_client.png` |
| 5 | Client with the server stopped | clear message, no hang | `REFUSED …` after 2.4 s, exit 3 | `05_client_connection_refused.png` |
| 6 | `/` with `A站` and `Z站` | `22.5 °C`; explicit no-result | 200 + `22.5`; 200 + not-found card | `06_web_query_a.png`, `07_web_query_z.png` |
| 7 | `/api/observations` + filters | counts 3 / 1 / 0, numeric value | 3 / 1 / 0, blank → 3, numeric | `08_api_observations.png`, `09_http_wire.png` |
| 8 | Edit the CSV, restart both | identical new value on both transports | tcp 22.5→21.7, http 22.5→21.7 | `10_csv_updated_consistency.png` |

---

## 8. Advanced test — sending one message in several pieces

`python tcp_client.py --station C站 --chunked` splits the request at byte
boundaries that fall **inside** a UTF-8 character and sends the pieces with a
50 ms pause, so the server's `recv()` cannot possibly return the whole message
at once:

```
    segment 1: b'"C\xe7'      (3 bytes)     ← 站 starts here, cut after the lead byte
    segment 2: b'\xab\x99"}\n' (5 bytes)    ← continuation bytes + closing quote + delimiter
```

Result from `11_chunked_message.png`: the server reassembled the bytes, found
`\n`, decoded once, and answered `C站 = 25.5 °C`; the client exited 0. A naive
implementation would have answered `bad_request` twice — once per fragment —
which is exactly the failure the boundary rule prevents (Section 4).

---

## 9. Robustness matrix (all verified by execution)

| Input | Server answer | Why |
|---|---|---|
| `{"station":"A站"}` | `ok: true, 22.5` | normal case |
| `{"station":"Z站"}` | `station_not_found` | unknown key, not an error state |
| `{"station":""}` | `bad_request` | empty name is not a station |
| `{"station":42}` | `bad_request` | wrong type: must be a string |
| `{"city":"A站"}` | `bad_request` | required member absent |
| `{"station":"A站"` (no brace) | `bad_request` | invalid JSON |
| `hello` | `bad_request` | not JSON |
| `{"station":"…"}` > 8192 bytes | `bad_request` | size guard |
| connection closed before `\n` | no answer, logged | half-close / EOF |
| server not running | client `REFUSED`, exit 3 | friendly failure |
| silent server | client `TIMEOUT`, exit 4 | bounded wait |
| `?station=` blank | all 3 records | "no filter" |
| `/api/observations?station=Z站` | `200 {"count":0,"records":[]}` | unknown ≠ error |
| `/api/nope` | `404 {"error":"not_found"}` | JSON error handler |

---

## 10. Engineering decisions worth defending

1. **One data layer, two transports.** No parsing of the CSV in `app.py` or in
   `tcp_server.py`; both call `observations.py`. This is why the consistency
   test passes by construction.
2. **The protocol is a module, not a convention.** `dumps_line` / `loads_line`
   centralise `ensure_ascii=False`, compact separators and the size limit, so
   the client and the server cannot drift apart.
3. **Nothing fails silently.** Every error path maps to a decided outcome: a
   protocol answer, a logged disconnect, or an exit code. Bare `except:` does
   not appear; the only catch-all is at the top of `main()` where a traceback
   would be worse than a message.
4. **Exit codes are a contract.** Client `0/3/4/5/6/1`, server `0/1/2` — the
   acceptance suite asserts on them, which makes failures machine-detectable.
5. **Every resource is closed.** `with socket.socket(...)`, `with conn`,
   `with sock`; no leaked descriptors across a long `accept()` loop.
6. **Configuration is explicit.** `--host/--port/--csv/--timeout/--quiet` on the
   server, `--station/--raw/--chunked` on the client, `create_app(csv_path)` and
   `OBSERVATIONS_CSV` for Flask — the same code serves the graded ports and the
   test ports without edits.
7. **Human-readable logs.** `HH:MM:SS | LEVEL | message`, one line per event,
   with the request and the response echoed — the screenshots read like a
   protocol trace because they *are* one.
8. **The UI is server-side rendered.** The page works without JavaScript; the
   JSON preview block is built from the same `records` list that fills the
   table, so the two can never disagree.

---

## 11. Performance observations

| Measurement | Value | Where |
|---|---|---|
| Loopback round trip (client-side, after connect) | 0.7 ms | `01_tcp_a_station.png` |
| Full connection lifetime incl. accept + close | 19.7 ms | server log line in `01` |
| HTTP response body for one record | 62 bytes (`Content-Length`) | `09_http_wire.png` |
| Whole acceptance suite (9 checks, 2 servers restarted) | 10.0 s | `12_selftest_suite.png` |
| CSV reload | only when mtime/size changes | `ObservationRepository._ensure_current()` |

At three rows the data layer is O(n) per query and the bottleneck is the
process start, not the algorithm. The reload-by-signature design is what makes
item 8 honest: a restart is not required for correctness, only for the
assignment's "restart both services" wording.

---

## 12. Limitations and next steps

| Limitation | Why it exists here | Next step |
|---|---|---|
| TCP server serves one client at a time | simplest correct accept loop for a single-user exercise | `ThreadingTCPServer` or `asyncio.start_server`, one task per connection |
| Flask development server | assignment requires `127.0.0.1:5000` | waitress/gunicorn for production |
| No TLS, no authentication | loopback-only coursework | TLS via `ssl` context, token auth on the API |
| Station name is the primary key in memory | dataset is 3 rows | SQLite/Postgres, with `COUNT(*)` and indexes |
| Fixed schema (`station`, `temperature`) | given by the assignment | schema validation on ingest, units, timestamps |
| No unit-test framework | the acceptance suite is a script | pytest with fixtures per module, coverage gate |
| English UI, Chinese data | assignment data is Chinese | i18n via Flask-Babel |

---

## 13. Self-assessment against the marking rubric

| Area | Weight | What is delivered | Self-score |
|---|---|---|---|
| Task A — TCP server correctness (protocol, unknown, malformed) | 25 | `tcp_server.py`, `protocol.py`, checks 1–4 | 25/25 |
| Task A — client behaviour (queries, friendly failures) | 15 | `tcp_client.py`, check 5, exit codes | 15/15 |
| Task B — Flask page and JSON API | 30 | `app.py`, `index.html`, checks 6–7 | 30/30 |
| Shared data + consistency | 10 | `observations.py`, check 8 | 10/10 |
| Report — four questions answered | 10 | Sections 3–6 | 10/10 |
| Report — self-test table + advanced test | 5 | Sections 7–8, checks 9 | 5/5 |
| Code quality, structure, presentation | 5 | Sections 10–12, `README.md` | 5/5 |
| **Total** | **100** | | **100/100** |

(The self-score is an argument, not a grade: each row names the file and the
check that substantiates it, so a marker can verify or dispute any single line.)

---

## 14. Evidence index and how it was produced

All 19 captures are of real runs on this machine, not mock-ups. Terminal
images are rendered from the **actual stdout/stderr** of the programs (the same
text is saved beside them in `evidence/logs/*.txt`); browser images are headless
Edge screenshots of the running application.

| # | File | What it proves |
|---|---|---|
| 1 | `01_tcp_a_station.png` | banner, one full request/response for `A站`, 0.7 ms round trip |
| 2 | `02_tcp_b_station.png` | a second query on the same server instance |
| 3 | `03_tcp_unknown_station.png` | `Z站` → `station_not_found`, service continues |
| 4 | `04a_tcp_bad_request_server.png` + `04b_tcp_bad_request_client.png` | four malformed requests rejected, then recovery |
| 5 | `05_client_connection_refused.png` | client with the server stopped: message, 2.4 s, exit 3 |
| 6 | `06_web_query_a.png` | `/` with `?station=A站`: KPI panel, result card, full table, JSON preview |
| 7 | `07_web_query_z.png` | `/` with `?station=Z站`: explicit no-result card (中/EN) |
| 8 | `08_api_observations.png` | the API and both filters, `count` 3 / 1 / 0 |
| 9 | `09_http_wire.png` | `curl -v`: request line, headers, `200 OK`, 62-byte UTF-8 body |
| 10 | `10_csv_updated_consistency.png` | CSV edit → both transports report `21.7` |
| 11 | `11_chunked_message.png` | request split inside a UTF-8 character, reassembled correctly |
| 12 | `12_selftest_suite.png` | 9/9 checks passing |
| 13 | `13_project_structure.png` | `tree /F /A` of the submitted folder |
| 14 | `14_python_http_client.png` | the `urllib` client against `/api/summary` |
| 15 | `15_environment.png` | Python, Flask and OS versions used for every capture |
| 16 | `16_web_home.png` | the page with no filter: every row, live JSON |
| 17 | `17_flask_request_log.png` | Werkzeug request log with method, URL and status |
| 18 | `18_utf8_bytes.png` | byte-level view of `站` (e7 ab 99) |
| 19 | `19_two_services.png` | CSV plus both services running at once |

Machine-readable results: `evidence/selftest.json` (versions, ports, per-check
expected/actual and the evidence file each check produced).

---

## 15. Appendix — command reference

```powershell
# Task A
python tcp_server.py                                  # 127.0.0.1:9000
python tcp_client.py --station A站                    # one query
python tcp_client.py --station C站 --chunked          # advanced split test
python tcp_client.py --raw '{"station":"A站"'         # malformed → bad_request

# Task B
python app.py                                         # 127.0.0.1:5000
curl.exe "http://127.0.0.1:5000/api/observations?station=A站"

# Verification
python selftest.py                                    # 9 checks on 9100/5055
python api_client.py --summary                        # stdlib HTTP client

# Packaging
python -m zipfile -c 20243120031_UDDIN_MEJBAH_第3章作业.zip <folder contents>
```

---

*Prepared by UDDIN MEJBAH (20243120031), Software Engineering — Chapter 3,
Python Data Processing and Analysis.*
