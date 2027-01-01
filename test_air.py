import gzip
import json
import os
import runpy
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import air

T = 1_800_000_000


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

    def test_clock_going_back_is_refused(self):
        self.assertTrue(self.put(T, rco2=1))
        self.assertFalse(self.put(T - 5, rco2=2))
        self.assertEqual(self.db.execute("SELECT count(*) FROM reading").fetchone()[0], 1)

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
