"""Google Sheet backed store.

The whole database is read from the sheet (through the Apps Script gateway) into an in-memory
SQLite database at start-up. The ERP runs its normal SQL against that copy, and after every
write the changed rows are pushed back to the sheet. The sheet is the source of truth; a local
cache file (data/cache.db) is refreshed after each successful push as a safety copy.
"""
import json
import os
import sqlite3
import sys
import ssl
import threading
import urllib.request

try:  # python.org builds on macOS ship without CA certificates; certifi provides them
    import certifi
    SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    SSL_CONTEXT = ssl.create_default_context()


class SheetStore:
    def __init__(self, url, token, schema_path, cache_path=None):
        self.url, self.token, self.schema_path, self.cache_path = url, token, schema_path, cache_path
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.meta = {}
        self.synced = {}
        self.pending = False
        self.last_error = None

    # ---- gateway call ----
    def call(self, payload):
        body = json.dumps(dict(payload, token=self.token), default=str).encode("utf-8")
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=120, context=SSL_CONTEXT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError("sheet gateway: " + data["error"])
        return data

    # ---- load ----
    def _tables(self):
        return [r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]

    def load(self):
        with self.lock:
            with open(self.schema_path, encoding="utf-8") as fh:
                self.conn.executescript(fh.read())
            self.conn.execute("PRAGMA foreign_keys = OFF")
            for t in self._tables():
                self.conn.execute(f"DELETE FROM {t}")
                info = self.conn.execute(f"PRAGMA table_info({t})").fetchall()
                self.meta[t] = {
                    "cols": [c[1] for c in info],
                    "text": [i for i, c in enumerate(info) if "TEXT" in (c[2] or "").upper()],
                    "notnull": {c[1] for c in info if c[3]},
                }
            data = self.call({"action": "readAll"})["tables"]
            for t, meta in self.meta.items():
                grid = data.get(t) or []
                if not grid:
                    continue
                header = [str(h) for h in grid[0]]
                unknown = [h for h in header if h not in meta["cols"]]
                if unknown:
                    raise RuntimeError(f"tab {t} has unknown columns {unknown}")
                pos = {h: i for i, h in enumerate(header)}
                for raw in grid[1:]:
                    if all(v == "" for v in raw):
                        continue
                    vals = []
                    for i, col in enumerate(meta["cols"]):
                        v = raw[pos[col]] if col in pos and pos[col] < len(raw) else ""
                        vals.append(self._from_sheet(v, i in meta["text"], col in meta["notnull"]))
                    self.conn.execute(
                        f"INSERT INTO {t} ({','.join(meta['cols'])}) VALUES ({','.join('?' * len(vals))})", vals)
            self.conn.commit()
            self.conn.execute("PRAGMA foreign_keys = ON")
            bad = self.conn.execute("PRAGMA foreign_key_check").fetchall()
            if bad:
                print(f"WARNING: {len(bad)} rows break foreign keys after loading from the sheet", file=sys.stderr)
            for t in self.meta:
                self.synced[t] = self._snapshot(t)
            self._backup()

    @staticmethod
    def _from_sheet(v, is_text, notnull):
        if v == "" or v is None:
            return "" if notnull and is_text else (0 if notnull else None)
        if is_text and not isinstance(v, str):
            return str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
        return v

    # ---- diff and push ----
    def _snapshot(self, t):
        return {row[0]: tuple(row) for row in self.conn.execute(f"SELECT * FROM {t}")}

    def sync(self):
        """Push every row changed since the last successful push. Returns True when the sheet is up to date."""
        with self.lock:
            changes, snaps = {}, {}
            for t, meta in self.meta.items():
                cur, old = self._snapshot(t), self.synced[t]
                ups = [r for k, r in cur.items() if old.get(k) != r]
                dels = [k for k in old if k not in cur]
                if ups or dels:
                    changes[t] = {
                        "text": meta["text"],
                        "upserts": [["" if v is None else v for v in r] for r in ups],
                        "deletes": dels,
                    }
                    snaps[t] = cur
            if not changes:
                self.pending = False
                return True
            try:
                self.call({"action": "apply", "changes": changes})
            except Exception as e:  # network or gateway problem: keep the diff for the next attempt
                self.pending, self.last_error = True, str(e)
                print("SHEET SYNC FAILED:", e, file=sys.stderr)
                return False
            self.synced.update(snaps)
            self.pending, self.last_error = False, None
            self._backup()
            return True

    def _backup(self):
        if not self.cache_path:
            return
        try:
            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            dest = sqlite3.connect(self.cache_path)
            self.conn.backup(dest)
            dest.close()
        except Exception as e:
            print("cache backup failed:", e, file=sys.stderr)


class SharedConn:
    """Lets the request handlers keep calling db.close() without closing the shared connection."""

    def __init__(self, conn):
        self._c = conn

    def __getattr__(self, name):
        return getattr(self._c, name)

    def close(self):
        pass
