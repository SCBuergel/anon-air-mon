#!/usr/bin/env python3
"""Records every reading of the AirGradient monitor and serves the charts. Standard library only.

  air.py run      record and serve
  air.py backup   write a compressed copy of the database to BACKUP_TO, keep the newest BACKUPS_KEPT

Settings come from the environment: DATA (folder), PORT, MONITOR_URL, INTERVAL_SECONDS, TIMEOUT_SECONDS.

Tables, made by migrations/:
  reading(ts, body)                         every answer of the monitor, whole, as it came. Nothing is dropped.
  hourly(hour, field, n, total, low, high)  the same numbers per hour, so that long time ranges open quickly.
"""
import csv
import glob
import gzip
import io
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_ANSWER = 64 * 1024          # bytes; a normal answer is under 1 KB
POINTS = 600                    # points per chart, about what a screen can show
RAW_SPAN = 8 * 86400            # up to this many seconds the chart uses every reading, above it the hourly numbers
FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


def connect(path):
    return sqlite3.connect(path, timeout=30)


def numbers(reading):
    """The fields that can be drawn: finite numbers with a plain name."""
    return {k: float(v) for k, v in reading.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e300 and FIELD.fullmatch(k)}


def not_json(word):
    raise ValueError(f"the monitor's answer holds {word}, which is not JSON")


def store(db, ts, body):
    """Stores one answer under the time of the clock, also when that is before the last reading: an old machine can start with a wrong clock,
    and one reading from the future must not keep out the right ones. False if there is one for this second already."""
    reading = json.loads(body, parse_constant=not_json)
    if not isinstance(reading, dict):
        raise ValueError("the monitor's answer is not a JSON object")
    with db:
        if not db.execute("INSERT OR IGNORE INTO reading VALUES (?, ?)", (ts, body)).rowcount:
            return False
        db.executemany(
            "INSERT INTO hourly VALUES (?, ?, 1, ?, ?, ?) ON CONFLICT (field, hour) DO UPDATE SET n = n + 1, "
            "total = total + excluded.total, low = min(low, excluded.low), high = max(high, excluded.high)",
            [(ts // 3600 * 3600, k, v, v, v) for k, v in numbers(reading).items()])
    return True


def fetch(url, timeout):
    with urllib.request.urlopen(url, timeout=timeout) as answer:
        body = answer.read(MAX_ANSWER + 1)
    if len(body) > MAX_ANSWER:
        raise ValueError("the monitor's answer is too long")
    return body.decode("utf-8")


def record(path, url, interval, timeout):
    db = connect(path)
    failing = False
    while True:
        time.sleep(interval - time.time() % interval)
        try:
            if not store(db, int(time.time()), fetch(url, timeout)):
                raise ValueError("there is a reading for this second already")
            if failing:
                print("readings arrive again", flush=True)
            failing = False
        except Exception as error:  # one failed reading is a gap in the chart; the next minute tries again
            if not failing:
                print(f"no reading: {error}", flush=True)
            failing = True


def series(db, field, start, end):
    """[time, mean, lowest, highest] per step, oldest first. Steps without a reading are left out."""
    span = end - start
    if span <= RAW_SPAN:
        step = max(60, math.ceil(span / POINTS / 60) * 60)
        rows = db.execute(
            "SELECT ts / :s * :s AS t, avg(v), min(v), max(v) FROM (SELECT ts, json_extract(body, :p) AS v FROM reading "
            "WHERE ts >= :a AND ts < :b) WHERE typeof(v) IN ('integer', 'real') GROUP BY t ORDER BY t",
            {"s": step, "p": f"$.{field}", "a": start, "b": end})
    else:
        step = max(3600, math.ceil(span / POINTS / 3600) * 3600)
        rows = db.execute(
            "SELECT hour / :s * :s AS t, sum(total) / sum(n), min(low), max(high) FROM hourly "
            "WHERE field = :f AND hour >= :a AND hour < :b GROUP BY t ORDER BY t",
            {"s": step, "f": field, "a": start, "b": end})
    return {"field": field, "step": step, "points": [[t, round(m, 3), low, high] for t, m, low, high in rows]}


def latest(db):
    """The newest reading that is not from the future (see store)."""
    row = db.execute("SELECT ts, body FROM reading WHERE ts <= ? ORDER BY ts DESC LIMIT 1", (int(time.time()) + 60,)).fetchone()
    return {"ts": row[0], "reading": json.loads(row[1])} if row else {"ts": None, "reading": {}}


def fields(db):
    return [r[0] for r in db.execute("SELECT DISTINCT field FROM hourly ORDER BY field")]


def table(db, start, end, write):
    """Every reading of a time range as CSV, every field that occurs in it as a column. Row by row: a month does not fit the app's memory limit."""
    def rows():
        for ts, body in db.execute("SELECT ts, body FROM reading WHERE ts >= ? AND ts < ? ORDER BY ts", (start, end)):
            yield ts, json.loads(body)

    def line(values):
        out = io.StringIO()
        csv.writer(out).writerow(values)
        write(out.getvalue().encode("utf-8", "replace"))
    db.execute("BEGIN")     # both passes see the same readings
    names = {}
    for _, reading in rows():
        names.update(dict.fromkeys(reading))
    line(["time_utc", *names])
    for ts, reading in rows():
        line([datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")] + [reading.get(k, "") for k in names])


def handler(path):
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "air", ""

        def log_message(self, *_):
            pass

        def answer(self, status, kind, body):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def json(self, value, status=200):
            self.answer(status, "application/json", json.dumps(value).encode())

        def do_GET(self):
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/":
                with open(os.path.join(HERE, "air.html"), "rb") as f:
                    return self.answer(200, "text/html; charset=utf-8", f.read())
            if url.path not in ("/api/latest", "/api/fields", "/api/series", "/api/readings.csv"):
                return self.json({"error": "no such page"}, 404)
            db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
            try:
                if url.path == "/api/latest":
                    return self.json(latest(db))
                if url.path == "/api/fields":
                    return self.json(fields(db))
                try:
                    start, end = int(q["from"]), int(q["to"])
                    if not 0 <= start < end <= 2 ** 40:
                        raise ValueError
                    if url.path == "/api/series" and not FIELD.fullmatch(q["field"]):
                        raise ValueError
                    if url.path == "/api/readings.csv" and end - start > 32 * 86400:
                        raise ValueError
                except (KeyError, ValueError):
                    return self.json({"error": "needs from and to in Unix seconds (CSV: at most 32 days), and a field for a series"}, 400)
                if url.path == "/api/series":
                    return self.json(series(db, q["field"], start, end))
                self.send_response(200)     # without a length: the end of the connection ends the file
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="air.csv"')
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                out = io.BufferedWriter(self.wfile, 1 << 16)
                table(db, start, end, out.write)
                out.detach()        # writes the rest, and leaves the connection open for the server to close
                return None
            finally:
                db.close()

    return Handler


def backup(path, folder, keep):
    """A consistent copy, checked before it gets its final name."""
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    part = os.path.join(folder, ".part")
    try:
        source, copy = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30), sqlite3.connect(part)
        source.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit("backup: the copy is damaged; not kept")
        copy.close()
        source.close()
        with open(part, "rb") as src, gzip.open(part + ".gz", "wb", 6) as dst:
            shutil.copyfileobj(src, dst)
        os.chmod(part + ".gz", 0o640)
        os.replace(part + ".gz", os.path.join(folder, f"air-{day}.db.gz"))
    finally:
        for leftover in glob.glob(part + "*"):
            os.remove(leftover)
    for old in sorted(glob.glob(os.path.join(folder, "air-*.db.gz")))[:-keep]:
        os.remove(old)
    print(f"backup: air-{day}.db.gz")


def main():
    env = os.environ
    path = os.path.join(env.get("DATA", "."), "air.db")
    if sys.argv[1:] == ["run"]:
        server = ThreadingHTTPServer(("127.0.0.1", int(env["PORT"])), handler(path))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"recording {env['MONITOR_URL']}", flush=True)
        record(path, env["MONITOR_URL"], int(env.get("INTERVAL_SECONDS", "60")), int(env.get("TIMEOUT_SECONDS", "10")))
    elif sys.argv[1:] == ["backup"]:
        backup(path, env["BACKUP_TO"], max(1, int(env["BACKUPS_KEPT"])))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
