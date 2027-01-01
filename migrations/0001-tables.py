"""The first tables. Later changes go into files of their own, never into this one."""
import os
import sqlite3

db = sqlite3.connect(os.path.join(os.environ["DATA"], "air.db"))
db.execute("PRAGMA journal_mode=WAL")
db.executescript("""
CREATE TABLE IF NOT EXISTS reading (ts INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hourly (hour INTEGER, field TEXT, n INTEGER NOT NULL, total REAL NOT NULL,
  low REAL NOT NULL, high REAL NOT NULL, PRIMARY KEY (field, hour)) WITHOUT ROWID;
""")
db.close()
