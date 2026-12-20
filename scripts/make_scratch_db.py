#!/usr/bin/env python3
"""Build a scratch SQLite copy of a data/erp.db-style file using the CURRENT schema (so new CHECK rules apply).

    python3 scripts/make_scratch_db.py data/erp.db /tmp/scratch.db
"""
import os
import sqlite3
import sys

src, dst = sys.argv[1], sys.argv[2]
if os.path.exists(dst):
    os.remove(dst)
schema = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "schema", "erp_schema.sql")
db = sqlite3.connect(dst)
db.executescript(open(schema, encoding="utf-8").read())
db.execute("PRAGMA foreign_keys = OFF")
db.execute("ATTACH DATABASE ? AS old", (src,))
for (t,) in db.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
    have = [r[1] for r in db.execute(f"PRAGMA old.table_info({t})")]
    if not have:
        continue
    cols = [r[1] for r in db.execute(f"PRAGMA main.table_info({t})") if r[1] in have]
    db.execute(f"DELETE FROM main.{t}")
    db.execute(f"INSERT INTO main.{t} ({','.join(cols)}) SELECT {','.join(cols)} FROM old.{t}")
db.execute("UPDATE company_profile SET postal_customer_id='1378605615' WHERE postal_customer_id IS NULL")  # test data only
db.commit()
print("scratch database written to", dst)
