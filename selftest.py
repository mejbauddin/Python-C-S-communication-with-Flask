"""Automated acceptance suite for the Chapter 3 assignment (stdlib only).

It reproduces the whole self-test table of the assignment, plus the two
advanced checks, against *real* running services:

    python selftest.py                   # runs all 9 checks, writes evidence
    python selftest.py --tcp-port 9123 --http-port 5077
    python selftest.py --keep-running    # leave both services up for a demo

Every check starts/stops its own server processes on private ports, so the
suite can run while the normal 9000/5000 services are also running.

Outputs
-------
``evidence/logs/selftest_report.txt``  human-readable report
``evidence/selftest.json``             machine-readable results (used by the
                                       illustrated report generator)
``evidence/logs/*.log``                raw stdout/stderr of every process

Exit code ``0`` means every check passed, ``1`` means at least one failed.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "observations.csv"
EVIDENCE = ROOT / "evidence"
LOG_DIR = EVIDENCE / "logs"

GREEN, RED, DIM, RESET, BOLD = "\033[32m", "\033[31m", "\033[2m", "\033[0m", "\033[1m"


# ---------------------------------------------------------------------------
# Result bookkeeping
# ---------------------------------------------------------------------------
@dataclass
class Check:
    ident: int
    title: str
    expected: str
    actual: str = ""
    status: str = "PASS"
    detail: str = ""
    evidence: str = ""


@dataclass
class Suite:
    checks: list[Check] = field(default_factory=list)
    started: float = field(default_factory=time.perf_counter)
    logs: list[Path] = field(default_factory=list)

    def add(self, check: Check) -> bool:
        self.checks.append(check)
        mark = f"{GREEN}PASS{RESET}" if check.status == "PASS" else f"{RED}FAIL{RESET}"
        print(f"  [{check.ident:>2}] {mark}  {check.title}")
        print(f"       {DIM}expected: {check.expected}{RESET}")
        print(f"       {DIM}actual  : {check.actual}{RESET}")
        return check.status == "PASS"

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.status != "PASS"]


# ---------------------------------------------------------------------------
# Process helpers
# ---------------------------------------------------------------------------
class Services:
    """Starts / stops the two services and captures their output to log files."""

    def __init__(self, suite: Suite, tcp_port: int, http_port: int, csv_path: Path):
        self.suite = suite
        self.tcp_port = tcp_port
        self.http_port = http_port
        self.csv_path = csv_path
        self.tcp: subprocess.Popen | None = None
        self.http: subprocess.Popen | None = None
        self._files: list[Any] = []

    # -- low level ------------------------------------------------------
    def _spawn(self, name: str, cmd: list[str], env: dict[str, str] | None = None) -> subprocess.Popen:
        log_path = LOG_DIR / f"{name}.log"
        handle = log_path.open("w", encoding="utf-8", errors="replace")
        self._files.append(handle)
        self.suite.logs.append(log_path)
        return subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            stdout=handle,
            stderr=subprocess.STDOUT,
            env=env,
            text=True,
        )

    def _env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["OBSERVATIONS_CSV"] = str(self.csv_path)
        return env

    # -- lifecycle ------------------------------------------------------
    def start_tcp(self, *, wait: bool = True) -> None:
        self.tcp = self._spawn(
            "tcp_server",
            [sys.executable, "tcp_server.py", "--port", str(self.tcp_port), "--csv", str(self.csv_path)],
            env=self._env(),
        )
        if wait:
            wait_for_tcp(self.tcp_port)

    def start_http(self, *, wait: bool = True) -> None:
        self.http = self._spawn(
            "flask_server",
            [
                sys.executable, "-m", "flask", "--app", "app", "run",
                "--host", "127.0.0.1", "--port", str(self.http_port), "--no-reload",
            ],
            env=self._env(),
        )
        if wait:
            wait_for_http(self.http_port)

    def stop_tcp(self) -> None:
        if self.tcp and self.tcp.poll() is None:
            self.tcp.terminate()
            try:
                self.tcp.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.tcp.kill()
        self.tcp = None

    def stop_http(self) -> None:
        if self.http and self.http.poll() is None:
            self.http.terminate()
            try:
                self.http.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.http.kill()
        self.http = None

    def stop_all(self) -> None:
        self.stop_tcp()
        self.stop_http()
        for handle in self._files:
            try:
                handle.close()
            except Exception:
                pass
        self._files.clear()


def wait_for_tcp(port: int, timeout: float = 20.0) -> bool:
    """Poll until the TCP server answers a real request (no bogus probe)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            response = tcp_query(port, '{"station":"A站"}')
            if response.get("ok") is True:
                return True
        except OSError:
            time.sleep(0.2)
    return False


def wait_for_http(port: int, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as reply:
                if reply.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    return False


# ---------------------------------------------------------------------------
# Wire-level and HTTP helpers
# ---------------------------------------------------------------------------
def tcp_query(port: int, payload: str, *, timeout: float = 5.0, chunks: int = 1) -> dict[str, Any]:
    """Send one raw request line and return the decoded response object."""
    data = payload.encode("utf-8")
    if not data.endswith(b"\n"):
        data += b"\n"
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        if chunks <= 1:
            sock.sendall(data)
        else:
            size = max(1, len(data) // chunks)
            for start in range(0, len(data), size):
                sock.sendall(data[start : start + size])
                time.sleep(0.03)
        received = b""
        while b"\n" not in received:
            chunk = sock.recv(4096)
            if not chunk:
                break
            received += chunk
    line = received.split(b"\n", 1)[0]
    return json.loads(line.decode("utf-8"))


def http_get(port: int, path: str) -> tuple[int, str, bytes]:
    url = f"http://127.0.0.1:{port}{path}"
    with urllib.request.urlopen(url, timeout=5) as reply:
        body = reply.read()
        return reply.status, reply.headers.get("Content-Type", ""), body


def http_json(port: int, path: str) -> Any:
    status, _ctype, body = http_get(port, path)
    assert status == 200, f"unexpected status {status}"
    return json.loads(body.decode("utf-8"))


def run_client(args: list[str], *, timeout: float = 20.0) -> tuple[int, str, float]:
    """Run tcp_client.py, returning (exit code, output, elapsed seconds)."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"          # keep captured logs free of ANSI escapes
    started = time.perf_counter()
    completed = subprocess.run(
        [sys.executable, "tcp_client.py", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
    )
    return completed.returncode, completed.stdout + completed.stderr, time.perf_counter() - started


# ---------------------------------------------------------------------------
# The nine checks
# ---------------------------------------------------------------------------
def check_1(suite: Suite, svc: Services) -> None:
    response = tcp_query(svc.tcp_port, '{"station":"A站"}')
    code, output, _ = run_client(["--station", "A站", "--port", str(svc.tcp_port), "--timeout", "4"])
    ok = (
        response == {"ok": True, "station": "A站", "temperature": 22.5}
        and code == 0
        and re.search(r"RESULT\s*:\s*A站 = 22\.5", output) is not None
    )
    suite.add(
        Check(
            1,
            "Start the TCP server, query A站 from the client",
            "A站 / 22.5 °C, client exit code 0",
            f"{response.get('station')} / {response.get('temperature')} °C, client exit {code}",
            "PASS" if ok else "FAIL",
            evidence="evidence/01_tcp_a_station.png",
        )
    )


def check_2(suite: Suite, svc: Services) -> None:
    response = tcp_query(svc.tcp_port, '{"station":"B站"}')
    code, output, _ = run_client(["--station", "B站", "--port", str(svc.tcp_port)])
    alive = svc.tcp is not None and svc.tcp.poll() is None
    ok = (
        response.get("station") == "B站"
        and response.get("temperature") == 19.0
        and code == 0
        and alive
    )
    suite.add(
        Check(
            2,
            "Second query B站 without restarting the server",
            "B站 / 19.0 °C and the server still accepts connections",
            f"{response.get('station')} / {response.get('temperature')} °C, server alive={alive}",
            "PASS" if ok else "FAIL",
            evidence="evidence/02_tcp_b_station.png",
        )
    )


def check_3(suite: Suite, svc: Services) -> None:
    response = tcp_query(svc.tcp_port, '{"station":"Z站"}')
    code, output, _ = run_client(["--station", "Z站", "--port", str(svc.tcp_port)])
    after = tcp_query(svc.tcp_port, '{"station":"C站"}')
    ok = (
        response.get("error") == "station_not_found"
        and code == 6
        and after.get("ok") is True
    )
    suite.add(
        Check(
            3,
            "Query an unknown station Z站",
            "station_not_found, then the server keeps serving (C站 still answers)",
            f"{response.get('error')}, client exit {code}, next query ok={after.get('ok')}",
            "PASS" if ok else "FAIL",
            evidence="evidence/03_tcp_unknown_station.png",
        )
    )


def check_4(suite: Suite, svc: Services) -> None:
    bad = tcp_query(svc.tcp_port, '{"station":"A站"')          # truncated, not valid JSON
    missing = tcp_query(svc.tcp_port, '{"city":"A站"}')       # valid JSON, wrong members
    wrong_type = tcp_query(svc.tcp_port, '{"station":42}')
    blank = tcp_query(svc.tcp_port, '{"station":"   "}')
    good = tcp_query(svc.tcp_port, '{"station":"A站"}')
    ok = (
        bad.get("error") == "bad_request"
        and missing.get("error") == "bad_request"
        and wrong_type.get("error") == "bad_request"
        and blank.get("error") == "bad_request"
        and good.get("temperature") == 22.5
    )
    suite.add(
        Check(
            4,
            "Malformed requests, then a valid one",
            "bad_request for truncated / wrong-member / non-string / blank station; the next valid query still works",
            f"truncated={bad.get('error')}, wrong member={missing.get('error')}, "
            f"non-string={wrong_type.get('error')}, blank={blank.get('error')}, next ok={good.get('ok')}",
            "PASS" if ok else "FAIL",
            evidence="evidence/04_tcp_bad_request.png",
        )
    )


def check_5(suite: Suite, svc: Services) -> None:
    svc.stop_tcp()
    time.sleep(0.4)
    code, output, elapsed = run_client(
        ["--station", "A站", "--port", str(svc.tcp_port), "--timeout", "4"]
    )
    friendly = "REFUSED" in output or "TIMEOUT" in output
    fast = elapsed < 5.0
    key_line = next(
        (line.strip() for line in output.splitlines() if "REFUSED" in line or "TIMEOUT" in line),
        output.strip().splitlines()[-1] if output.strip() else "(no output)",
    )
    check = Check(
        5,
        "Run the client while the server is stopped",
        "A clear connection-failure message, no infinite wait (and exit code 3)",
        f"client exit {code} after {elapsed:.1f} s · “{key_line}”",
        "PASS" if (code == 3 and friendly and fast) else "FAIL",
        evidence="evidence/05_client_connection_refused.png",
    )
    suite.add(check)
    svc.start_tcp()   # restore the service for later checks


def check_6(suite: Suite, svc: Services) -> None:
    status_a, ctype_a, body_a = http_get(svc.http_port, "/?station=A%E7%AB%99")
    status_z, ctype_z, body_z = http_get(svc.http_port, "/?station=Z%E7%AB%99")
    page_a = body_a.decode("utf-8")
    page_z = body_z.decode("utf-8")
    ok = (
        status_a == 200
        and "utf-8" in ctype_a.lower()
        and "22.5" in page_a
        and "A站" in page_a
        and status_z == 200
        and ("未查询到" in page_z or "No observation found" in page_z)
    )
    suite.add(
        Check(
            6,
            "Open / in a browser and query A站 and Z站",
            "/?station=A站 shows 22.5 °C; /?station=Z站 shows an explicit “no observation” message",
            f"A站 page 200 + 22.5={('22.5' in page_a)}; Z站 page 200 + not-found={('未查询到' in page_z)}",
            "PASS" if ok else "FAIL",
            evidence="evidence/06_web_page_a_station.png",
        )
    )


def check_7(suite: Suite, svc: Services) -> None:
    all_rows = http_json(svc.http_port, "/api/observations")
    one = http_json(svc.http_port, "/api/observations?station=A%E7%AB%99")
    none = http_json(svc.http_port, "/api/observations?station=Z%E7%AB%99")
    blank = http_json(svc.http_port, "/api/observations?station=%20%20")
    typed = all(
        isinstance(row.get("temperature"), (int, float)) and isinstance(row.get("station"), str)
        for row in all_rows["records"]
    )
    ok = (
        all_rows["count"] == 3
        and one["count"] == 1
        and none["count"] == 0
        and none["records"] == []
        and blank["count"] == 3
        and typed
    )
    suite.add(
        Check(
            7,
            "GET /api/observations, then filter A站 and Z站",
            "count 3 / 1 / 0, numeric temperature, empty list for an unknown station",
            f"counts {all_rows['count']} / {one['count']} / {none['count']} / blank {blank['count']}, numeric={typed}",
            "PASS" if ok else "FAIL",
            evidence="evidence/07_api_endpoints.png",
        )
    )


def check_8(suite: Suite, svc: Services, workdir: Path) -> None:
    """Edit the CSV, restart both services, confirm both report the new value."""
    csv_copy = workdir / "observations.csv"
    shutil.copyfile(DATA_FILE, csv_copy)
    svc.csv_path = csv_copy

    svc.stop_all()
    svc.start_tcp()
    svc.start_http()

    before_tcp = tcp_query(svc.tcp_port, '{"station":"A站"}')
    before_http = http_json(svc.http_port, "/api/observations?station=A%E7%AB%99")

    text = csv_copy.read_text(encoding="utf-8")
    text = text.replace("A站,22.5", "A站,21.7")
    csv_copy.write_text(text, encoding="utf-8")

    svc.stop_all()
    svc.start_tcp()
    svc.start_http()

    after_tcp = tcp_query(svc.tcp_port, '{"station":"A站"}')
    after_http = http_json(svc.http_port, "/api/observations?station=A%E7%AB%99")

    ok = (
        before_tcp.get("temperature") == 22.5
        and before_http["records"][0]["temperature"] == 22.5
        and after_tcp.get("temperature") == 21.7
        and after_http["records"][0]["temperature"] == 21.7
    )
    suite.add(
        Check(
            8,
            "Change one temperature in the CSV and restart both services",
            "22.5 → 21.7 in both the socket answer and the JSON API, identical value",
            f"before: tcp {before_tcp.get('temperature')} / http {before_http['records'][0]['temperature']}; "
            f"after: tcp {after_tcp.get('temperature')} / http {after_http['records'][0]['temperature']}",
            "PASS" if ok else "FAIL",
            evidence="evidence/08_csv_consistency.png",
        )
    )


def check_9(suite: Suite, svc: Services) -> None:
    """Advanced: one logical request split into several TCP segments."""
    chunked = tcp_query(svc.tcp_port, '{"station":"C站"}', chunks=6)
    code, output, _ = run_client(
        ["--station", "C站", "--port", str(svc.tcp_port), "--chunked"]
    )
    ok = chunked.get("temperature") == 25.5 and code == 0
    suite.add(
        Check(
            9,
            "Advanced: send a Chinese request in several pieces",
            "The server waits for the ‘\\n’ boundary and still answers C站 / 25.5 °C",
            f"6-segment request → {chunked.get('station')} / {chunked.get('temperature')} °C, --chunked client exit {code}",
            "PASS" if ok else "FAIL",
            evidence="evidence/09_chunked_message.png",
        )
    )


# ---------------------------------------------------------------------------
# Report writers
# ---------------------------------------------------------------------------
def render_table(suite: Suite, tcp_port: int, http_port: int) -> str:
    """Human-readable block report -- no truncation, CJK-safe in any font."""
    elapsed = time.perf_counter() - suite.started
    passed, failed = len(suite.checks) - len(suite.failures), len(suite.failures)
    lines = [
        "  " + "-" * 74,
        f"  {'ID':<4}{'RESULT':<9}SELF-TEST ITEM",
        "  " + "-" * 74,
    ]
    for check in suite.checks:
        lines.append(f"  [{check.ident:>2}]  {check.status:<6} {check.title}")
        lines.append(f"        expected : {check.expected}")
        lines.append(f"        actual   : {check.actual}")
    lines.append("  " + "-" * 74)
    lines.append(f"  RESULT: {passed}/{len(suite.checks)} checks passed, {failed} failed, {elapsed:.1f} s")
    lines.append(f"  PORTS : TCP 127.0.0.1:{tcp_port}   HTTP 127.0.0.1:{http_port}")
    return "\n".join(lines)


def write_reports(suite: Suite, tcp_port: int, http_port: int) -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    banner = [
        "=" * 78,
        "  AUTOMATED ACCEPTANCE SUITE -- Chapter 3 Assignment",
        "  Student: UDDIN MEJBAH (20243120031) -- Software Engineering",
        "=" * 78,
        f"  Python   : {platform.python_version()} ({platform.system()} {platform.release()})",
        f"  Flask    : {flask_version()}",
        f"  Data     : {DATA_FILE}",
        "=" * 78,
    ]
    text = "\n".join(banner) + "\n\n" + render_table(suite, tcp_port, http_port) + "\n"

    (LOG_DIR / "selftest_report.txt").write_text(text, encoding="utf-8")
    payload = {
        "student": {"name": "UDDIN MEJBAH", "id": "20243120031", "major": "Software Engineering"},
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "python": platform.python_version(),
        "flask": flask_version(),
        "platform": f"{platform.system()} {platform.release()}",
        "tcp_port": tcp_port,
        "http_port": http_port,
        "total": len(suite.checks),
        "passed": len(suite.checks) - len(suite.failures),
        "failed": len(suite.failures),
        "checks": [
            {
                "id": c.ident,
                "title": c.title,
                "expected": c.expected,
                "actual": c.actual,
                "status": c.status,
                "evidence": c.evidence,
            }
            for c in suite.checks
        ],
    }
    (EVIDENCE / "selftest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def flask_version() -> str:
    try:
        from importlib.metadata import version

        return version("flask")
    except Exception:  # pragma: no cover
        return "unknown"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the full acceptance suite.")
    parser.add_argument("--tcp-port", type=int, default=9100)
    parser.add_argument("--http-port", type=int, default=5055)
    parser.add_argument("--keep-running", action="store_true", help="do not stop the services at the end")
    args = parser.parse_args(argv)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("tcp_server.log", "flask_server.log"):
        (LOG_DIR / name).unlink(missing_ok=True)

    suite = Suite()
    print(f"{BOLD}Chapter 3 assignment -- automated acceptance suite{RESET}")
    print(f"{DIM}TCP :{args.tcp_port}   HTTP :{args.http_port}   data: {DATA_FILE.name}{RESET}\n")

    workdir = Path(tempfile.mkdtemp(prefix="ch3_selftest_"))
    services = Services(suite, args.tcp_port, args.http_port, DATA_FILE)

    try:
        services.start_tcp()
        services.start_http()
        check_1(suite, services)
        check_2(suite, services)
        check_3(suite, services)
        check_4(suite, services)
        check_5(suite, services)
        check_6(suite, services)
        check_7(suite, services)
        check_8(suite, services, workdir)
        check_9(suite, services)
    finally:
        if not args.keep_running:
            services.stop_all()
        else:
            print(f"\n{DIM}Services left running: TCP :{args.tcp_port}, HTTP :{args.http_port}{RESET}")

    write_reports(suite, args.tcp_port, args.http_port)
    shutil.rmtree(workdir, ignore_errors=True)

    print()
    print(render_table(suite, args.tcp_port, args.http_port))
    print()
    print(f"{DIM}Report written to evidence/logs/selftest_report.txt and evidence/selftest.json{RESET}")

    if suite.failures:
        print(f"\n{RED}{len(suite.failures)} check(s) failed.{RESET}")
        for c in suite.failures:
            print(f"  - [{c.ident}] {c.title}: {c.actual}")
        return 1
    print(f"\n{GREEN}All {len(suite.checks)} checks passed.{RESET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
