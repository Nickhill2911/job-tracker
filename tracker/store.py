"""SQLite storage. Every processed email is stored once (keyed by Gmail's message id),
so nothing is ever counted twice and Claude is never asked about the same email again."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
  msgid TEXT PRIMARY KEY,
  thrid TEXT,
  date TEXT,
  sender TEXT,
  subject TEXT,
  category TEXT,
  company TEXT,
  role TEXT,
  confidence REAL,
  reason TEXT,
  model TEXT,
  processed_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS summaries (app_id TEXT PRIMARY KEY, fingerprint TEXT, model TEXT, summary TEXT,
  created_at TEXT DEFAULT (datetime('now')));
"""
BODY_LIMIT = 8000


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        with self._conn() as c:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(emails)")}
            if "body" not in cols:  # upgrade databases created by the first version
                c.execute("ALTER TABLE emails ADD COLUMN body TEXT")
            if "roles" not in cols:  # every job title an email is about (JSON list)
                c.execute("ALTER TABLE emails ADD COLUMN roles TEXT")

    @contextmanager
    def _conn(self):
        """Open, commit, and ALWAYS close (sqlite3's own 'with' only commits - it leaks the connection)."""
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def known_ids(self) -> set[str]:
        with self._conn() as c:
            return {r[0] for r in c.execute("SELECT msgid FROM emails")}

    def save(self, e: dict, r: dict, model: str):
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO emails (msgid,thrid,date,sender,subject,category,company,role,confidence,reason,model,body,roles)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (e["msgid"], e.get("thrid"), e["date"], e["sender"], e["subject"], r["category"],
                 r.get("company"), r.get("role"), r.get("confidence"), r.get("reason"), model,
                 (e.get("body") or "")[:BODY_LIMIT] if r["category"] != "not_job" else None,
                 json.dumps(r.get("roles") or [])))

    def missing_bodies(self, msgids: list[str] | None = None) -> list[str]:
        with self._conn() as c:
            ids = [r[0] for r in c.execute("SELECT msgid FROM emails WHERE category != 'not_job' AND body IS NULL")]
        return [i for i in ids if msgids is None or i in set(msgids)]

    def set_body(self, msgid: str, body: str):
        with self._conn() as c:
            c.execute("UPDATE emails SET body=? WHERE msgid=?", (body[:BODY_LIMIT], msgid))

    def emails_by_ids(self, msgids: list[str]) -> list[dict]:
        if not msgids:
            return []
        q = ",".join("?" * len(msgids))
        with self._conn() as c:
            return [dict(x) for x in c.execute(f"SELECT * FROM emails WHERE msgid IN ({q}) ORDER BY date", msgids)]

    def get_summary(self, app_id: str):
        with self._conn() as c:
            r = c.execute("SELECT * FROM summaries WHERE app_id=?", (app_id,)).fetchone()
            return dict(r) if r else None

    def save_summary(self, app_id: str, fingerprint: str, model: str, summary: str):
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO summaries (app_id,fingerprint,model,summary,created_at)"
                      " VALUES (?,?,?,?,datetime('now'))", (app_id, fingerprint, model, summary))

    def job_emails(self) -> list[dict]:
        with self._conn() as c:
            return [dict(x) for x in c.execute(
                "SELECT * FROM emails WHERE category != 'not_job' ORDER BY date")]

    def counts(self) -> dict:
        with self._conn() as c:
            return {r[0]: r[1] for r in c.execute("SELECT category, COUNT(*) FROM emails GROUP BY category")}

    def get_meta(self, key: str, default=None):
        with self._conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return r[0] if r else default

    def set_meta(self, key: str, value: str):
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta (key,value) VALUES (?,?)", (key, value))