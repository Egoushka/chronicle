"""Make the data of an imaginary reading app: a SQLite file with four invented notes.

Usage: python examples/your-own-source/make_app.py DIR
"""
import sqlite3
import sys
from pathlib import Path

folder = Path(sys.argv[1])
folder.mkdir(parents=True, exist_ok=True)
path = folder / "reader.db"
path.unlink(missing_ok=True)
con = sqlite3.connect(path)
con.execute("CREATE TABLE note (id INTEGER PRIMARY KEY, created_at TEXT, body TEXT)")
con.executemany("INSERT INTO note (created_at, body) VALUES (?, ?)", [
    ("2026-01-12T09:10:00+00:00", "The flat on Lisova has a boiler; ask what a winter costs."),
    ("2026-01-12T15:50:00+00:00", "Contract: read the deposit clause before Friday."),
    ("2026-02-03T20:05:00+00:00", "Finished the book on sleep. Lent it to Anna."),
    ("2026-03-21T11:30:00+00:00", "Boiler service is due every autumn."),
])
con.commit()
con.close()
print(path)
