import contextlib
import glob
import gzip
import io
import json
import os
import re
import runpy
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import tracemalloc
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import air

T = 1_700_000_000      # in the past: /api/latest leaves out the future


class Air(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.folder.name, "air.db")
        os.environ["DATA"] = self.folder.name
        runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(air.__file__)), "migrations", "0001-tables.py"))
        self.db = air.connect(self.path)

    def tearDown(self):
        self.db.close()
        self.folder.cleanup()

    def put(self, ts, **reading):
        return air.store(self.db, ts, json.dumps(reading))

    def test_whole_answer_is_kept(self):
        body = '{"rco2": 576, "ledMode": "co2", "new": {"a": 1}}'
        air.store(self.db, T, body)
        self.assertEqual(self.db.execute("SELECT body FROM reading").fetchone()[0], body)

    def test_only_numbers_are_drawn(self):
        self.put(T, rco2=1, name="x", on=True, gone=None)
        self.assertEqual(air.fields(self.db), ["rco2"])

    def test_missing_field_is_a_gap(self):
        self.put(T, rco2=500, atmp=20)
        self.put(T + 60, atmp=21)
        self.put(T + 120, rco2=600)
        points = air.series(self.db, "rco2", T, T + 3600)["points"]
        self.assertEqual([p[1] for p in points], [500, 600])

    def test_wrong_clock_never_stops_the_recording(self):
        now = int(time.time())
        self.assertTrue(self.put(now + 10 * 365 * 86400, rco2=9))
        self.assertTrue(self.put(now, rco2=1))
        self.assertTrue(self.put(now - 86400, rco2=2))
        self.assertFalse(self.put(now, rco2=3))
        self.assertEqual(air.latest(self.db), {"ts": now, "reading": {"rco2": 1}})
        self.assertEqual(air.series(self.db, "rco2", now - 3600, now + 1)["points"][-1][1], 1)

    def test_odd_answers(self):
        with self.assertRaises(ValueError):
            air.store(self.db, T, '{"rco2": NaN}')
        self.assertTrue(air.store(self.db, T, '{"rco2": 1, "huge": 1' + "0" * 400 + '}'))
        self.assertEqual(air.fields(self.db), ["rco2"])

    def test_not_an_object(self):
        with self.assertRaises(ValueError):
            air.store(self.db, T, "[1]")

    def test_raw_and_hourly_agree(self):
        for i in range(120):
            self.put(T + i * 60, rco2=400 + i)
        long = air.series(self.db, "rco2", T - 30 * 86400, T + 86400)["points"]
        raw = air.series(self.db, "rco2", T, T + 7200)["points"]
        self.assertEqual(min(p[2] for p in long), 400)
        self.assertEqual(max(p[3] for p in long), 519)
        self.assertEqual(len(raw), 120)
        hours = air.series(self.db, "rco2", T - 9 * 86400, T + 86400)
        self.assertEqual(hours["step"] % 3600, 0)
        want = {}
        for i in range(120):
            want.setdefault((T + i * 60) // hours["step"] * hours["step"], []).append(400 + i)
        self.assertEqual([p[:2] for p in hours["points"]], [[t, round(sum(v) / len(v), 3)] for t, v in sorted(want.items())])

    def test_backup_restores_and_old_ones_go(self):
        self.put(T, rco2=576)
        for day in ("2026-01-01", "2026-01-02"):
            open(os.path.join(self.folder.name, f"air-{day}.db.gz"), "w").close()
        air.backup(self.path, self.folder.name, 2)
        kept = sorted(f for f in os.listdir(self.folder.name) if f.endswith(".gz"))
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[0], "air-2026-01-02.db.gz")
        out = os.path.join(self.folder.name, "restored.db")
        with gzip.open(os.path.join(self.folder.name, kept[1])) as f, open(out, "wb") as g:
            g.write(f.read())
        self.assertEqual(sqlite3.connect(out).execute("SELECT count(*) FROM reading").fetchone()[0], 1)

    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def get(self, url):
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.read().decode()

    def test_what_the_home_server_watches(self):
        base = self.serve(air.handler(self.path))
        self.assertEqual(json.loads(self.get(base + "/api/fields")), [])
        self.assertEqual(json.loads(self.get(base + "/api/latest")), {"ts": None, "reading": {}})
        self.put(T, rco2=576)
        self.assertEqual(json.loads(self.get(base + "/api/fields")), ["rco2"])
        self.assertEqual(json.loads(self.get(base + "/api/latest")), {"ts": T, "reading": {"rco2": 576}})

    def test_recording_goes_on_after_failures(self):
        answers = [b"x" * (air.MAX_ANSWER + 1), None, b"[]", b'{"rco2": 576}']
        asked = threading.Semaphore(0)

        class Monitor(BaseHTTPRequestHandler):
            def do_GET(self):
                body = answers.pop(0) if len(answers) > 1 else answers[0]
                self.send_response(200 if body else 500)
                self.end_headers()
                self.wfile.write(body or b"")
                asked.release()

            def log_message(self, *_):
                pass
        url = self.serve(Monitor)
        with self.assertRaisesRegex(ValueError, "too long"):
            air.fetch(url, 5)

        class Enough(BaseException):
            pass
        rounds = iter(range(6))

        def sleep(_):       # no waiting, and an end
            if next(rounds, None) is None:
                raise Enough
        clock = iter(range(T, T + 1000))
        fake = type("Time", (), {"sleep": staticmethod(sleep), "time": staticmethod(lambda: next(clock))})
        with mock.patch.object(air, "time", fake), contextlib.redirect_stdout(io.StringIO()) as said, self.assertRaises(Enough):
            air.record(self.path, url, 60, 5)
        self.assertEqual(said.getvalue().count("no reading"), 1)
        self.assertEqual(said.getvalue().count("readings arrive again"), 1)
        self.assertEqual({b for b, in self.db.execute("SELECT body FROM reading")}, {'{"rco2": 576}'})

    def test_csv(self):
        self.put(T, rco2=576)
        self.put(T + 60, atmp=20, name="a,b")
        air.store(self.db, T + 120, '{"name": "\\ud800"}')
        base = self.serve(air.handler(self.path))
        lines = self.get(f"{base}/api/readings.csv?from={T}&to={T + 180}").split("\r\n")
        self.assertEqual(lines[0], "time_utc,rco2,atmp,name")
        self.assertTrue(lines[1].endswith(",576,,") and lines[2].endswith(',,20,"a,b"') and lines[3].endswith(",,,?"), lines)

    def test_csv_does_not_fill_the_memory(self):
        body = json.dumps({f"field{i}": i * 1.5 for i in range(30)})
        with self.db:
            self.db.executemany("INSERT INTO reading VALUES (?, ?)", ((T + i * 60, body) for i in range(5000)))
        size = [0]
        tracemalloc.start()
        air.table(self.db, T, T + 5000 * 60, lambda b: size.__setitem__(0, size[0] + len(b)))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertGreater(size[0], 500_000)
        self.assertLess(peak, 200_000)

    def test_page_fits_the_server(self):
        """Without a browser: what the page's script asks for and looks up exists, and its brackets close."""
        with open(os.path.join(os.path.dirname(os.path.abspath(air.__file__)), "air.html"), encoding="utf-8") as f:
            page = f.read()
        script = page.split("<script>")[1].split("</script>")[0]
        self.assertLessEqual(set(re.findall(r'\$\("(\w+)"\)', script)), set(re.findall(r'id="(\w+)"', page)))
        self.assertEqual(set(re.findall(r"/api/[a-z.]+", script)), {"/api/latest", "/api/fields", "/api/series", "/api/readings.csv"})
        self.assertTrue(script.strip().startswith('"use strict";'))
        bare = re.sub(r"//[^\n]*|\"[^\"\n]*\"", "", script)
        for a, b in ("()", "[]", "{}"):
            self.assertEqual(bare.count(a), bare.count(b), a + b)

    def test_page_in_a_browser(self):
        """The script runs and draws. Needs Chromium; skipped where there is none."""
        found = [shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome")] + glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/*/chrome"))
        browser = next(filter(None, found), None)
        if not browser:
            self.skipTest("no Chromium")
        now = int(time.time())
        for i in range(5):
            self.put(now - i * 60, rco2=500 + i)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            page = subprocess.run([browser, "--headless=new", "--no-sandbox", "--disable-gpu", f"--user-data-dir={profile}", "--virtual-time-budget=4000", "--dump-dom",
                                   self.serve(air.handler(self.path)) + "/"], capture_output=True, text=True, timeout=60).stdout
        self.assertIn("Last reading", page)
        self.assertIn('class="mean"', page)

    def test_web(self):
        self.put(T, rco2=576, model="I-9PSL")
        server = ThreadingHTTPServer(("127.0.0.1", 0), air.handler(self.path))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"

        def get(p):
            with urllib.request.urlopen(base + p) as r:
                return r.read().decode()
        self.assertEqual(json.loads(get("/api/latest"))["reading"]["rco2"], 576)
        self.assertIn("I-9PSL", get(f"/api/readings.csv?from={T}&to={T + 60}"))
        self.assertEqual(len(json.loads(get(f"/api/series?field=rco2&from={T}&to={T + 60}"))["points"]), 1)
        self.assertIn("<html", get("/"))
        for bad in ("/api/series?field=a'b&from=1&to=2", "/api/series?field=rco2&from=2&to=1", "/api/readings.csv?from=0&to=99999999"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                get(bad)
            self.assertEqual(e.exception.code, 400)
            e.exception.close()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    unittest.main()
