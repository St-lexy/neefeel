"""
Per-founder persistent company state (SQLite, stdlib only).

This is the "AI Co-founder remembers everything" layer. It holds the
structured facts that must survive a restart and must never leak between
founders: company profile, founder decisions, goals, the chat transcript,
and a snapshot of every execution run. Vector memory (semantic recall)
lives separately in `memory/sqlite_store.py`; both share one database file.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
  founder_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated REAL NOT NULL,
  PRIMARY KEY (founder_id, key));
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, founder_id TEXT NOT NULL, text TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'chat', created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, founder_id TEXT NOT NULL, title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active', metric TEXT NOT NULL DEFAULT '',
  target TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
  updated REAL NOT NULL, UNIQUE (founder_id, title));
CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY AUTOINCREMENT, founder_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT NOT NULL, department TEXT, task_id TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, founder_id TEXT NOT NULL, prompt TEXT NOT NULL,
  plan_json TEXT NOT NULL, results_json TEXT NOT NULL DEFAULT '{}',
  statuses_json TEXT NOT NULL DEFAULT '{}', created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS kv (
  founder_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (founder_id, key));
CREATE TABLE IF NOT EXISTS vectors (
  founder_id TEXT NOT NULL, namespace TEXT NOT NULL, key TEXT NOT NULL, text TEXT NOT NULL,
  metadata TEXT NOT NULL DEFAULT '{}', embedding TEXT NOT NULL,
  PRIMARY KEY (founder_id, namespace, key));
"""

_ID_RE = re.compile(r"[^a-z0-9_-]+")


def safe_founder_id(raw: str) -> str:
    """Founder IDs become namespaces and file names, so normalise hard."""
    cleaned = _ID_RE.sub("-", (raw or "").strip().lower()).strip("-")
    return cleaned[:48] or "default"


def founder_id_for_name(name: str) -> str:
    """Stable per-person id from a display name. 'Ada Lovelace' -> 'ada-lovelace'; accents are folded
    ('Chidí' -> 'chidi'); names that cannot be written in ASCII ('阿达') get a short hash so two different
    people never collapse into the same id."""
    cleaned = " ".join(name.split()).casefold()
    folded = "".join(c for c in unicodedata.normalize("NFKD", cleaned) if unicodedata.category(c) != "Mn")
    if folded.isascii() and re.search(r"[a-z0-9]", folded):
        return safe_founder_id(folded)
    ascii_part = safe_founder_id("".join(c for c in folded if c.isascii())) if re.search(r"[a-z0-9]", "".join(c for c in folded if c.isascii())) else "user"
    return f"{ascii_part}-{hashlib.sha1(cleaned.encode()).hexdigest()[:8]}"


class CompanyStateStore:
    def __init__(self, path: str | Path = "./neefeel_data/neefeel.db"):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Many founders share one database file on a public deployment: wait for each other instead of failing.
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=30000")
            self._db.executescript(_SCHEMA)
            self._db.commit()

    # -- internals ---------------------------------------------------------------
    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _all(self, sql: str, args: tuple = ()) -> List[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- profile ------------------------------------------------------------------
    def set_profile(self, founder_id: str, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO profile VALUES (?,?,?,?) ON CONFLICT(founder_id,key) "
            "DO UPDATE SET value=excluded.value, updated=excluded.updated",
            (founder_id, key, value, time.time()),
        )

    def get_profile(self, founder_id: str) -> Dict[str, str]:
        return {r["key"]: r["value"] for r in
                self._all("SELECT key,value FROM profile WHERE founder_id=?", (founder_id,))}

    # -- small private flags (e.g. when the last brief was shown) ----------------------
    def set_kv(self, founder_id: str, key: str, value: str) -> None:
        self._exec("INSERT INTO kv VALUES (?,?,?) ON CONFLICT(founder_id,key) DO UPDATE SET value=excluded.value",
                   (founder_id, key, value))

    def get_kv(self, founder_id: str, key: str) -> Optional[str]:
        rows = self._all("SELECT value FROM kv WHERE founder_id=? AND key=?", (founder_id, key))
        return rows[0]["value"] if rows else None

    def last_activity(self, founder_id: str) -> Optional[float]:
        rows = self._all("SELECT MAX(created) AS t FROM turns WHERE founder_id=?", (founder_id,))
        return rows[0]["t"] if rows and rows[0]["t"] else None

    # -- decisions ----------------------------------------------------------------
    def add_decision(self, founder_id: str, text: str, source: str = "chat") -> bool:
        text = text.strip()
        if not text:
            return False
        dup = self._all("SELECT 1 FROM decisions WHERE founder_id=? AND lower(text)=lower(?)",
                        (founder_id, text))
        if dup:
            return False
        self._exec("INSERT INTO decisions (founder_id,text,source,created) VALUES (?,?,?,?)",
                   (founder_id, text, source, time.time()))
        return True

    def list_decisions(self, founder_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self._all("SELECT text,source,created FROM decisions WHERE founder_id=? "
                         "ORDER BY id DESC LIMIT ?", (founder_id, limit))
        return [dict(r) for r in reversed(rows)]

    # -- goals --------------------------------------------------------------------
    def upsert_goal(self, founder_id: str, title: str, status: str = "active",
                    metric: str = "", target: str = "", due: str = "") -> None:
        now = time.time()
        self._exec(
            "INSERT INTO goals (founder_id,title,status,metric,target,due,created,updated) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(founder_id,title) DO UPDATE SET "
            "status=excluded.status, metric=excluded.metric, target=excluded.target, "
            "due=excluded.due, updated=excluded.updated",
            (founder_id, title.strip(), status, metric, target, due, now, now),
        )

    def list_goals(self, founder_id: str, status: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM goals WHERE founder_id=?", [founder_id]
        if status:
            sql += " AND status=?"; args.append(status)
        return [dict(r) for r in self._all(sql + " ORDER BY id", tuple(args))]

    # -- conversation -------------------------------------------------------------
    def add_turn(self, founder_id: str, role: str, content: str,
                 department: Optional[str] = None, task_id: Optional[str] = None) -> None:
        self._exec("INSERT INTO turns (founder_id,role,content,department,task_id,created) "
                   "VALUES (?,?,?,?,?,?)", (founder_id, role, content, department, task_id, time.time()))

    def recent_turns(self, founder_id: str, limit: int = 24, since: float = 0.0) -> List[Dict[str, Any]]:
        rows = self._all("SELECT role,content,department,task_id FROM turns WHERE founder_id=? AND created>=? "
                         "ORDER BY id DESC LIMIT ?", (founder_id, since, limit))
        return [dict(r) for r in reversed(rows)]

    # -- runs ---------------------------------------------------------------------
    def save_run(self, founder_id: str, run_id: str, prompt: str, plan: Dict[str, Any],
                 results: Dict[str, Any], statuses: Dict[str, str]) -> None:
        now = time.time()
        self._exec(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET "
            "results_json=excluded.results_json, statuses_json=excluded.statuses_json, "
            "plan_json=excluded.plan_json, updated=excluded.updated",
            (run_id, founder_id, prompt, json.dumps(plan), json.dumps(results),
             json.dumps(statuses), now, now),
        )

    def get_run(self, founder_id: str, run_id: str) -> Optional[Dict[str, Any]]:
        rows = self._all("SELECT * FROM runs WHERE run_id=? AND founder_id=?", (run_id, founder_id))
        return self._run_row(rows[0]) if rows else None

    def latest_run(self, founder_id: str, since: float = 0.0) -> Optional[Dict[str, Any]]:
        rows = self._all("SELECT * FROM runs WHERE founder_id=? AND updated>=? ORDER BY updated DESC LIMIT 1",
                         (founder_id, since))
        return self._run_row(rows[0]) if rows else None

    def list_runs(self, founder_id: str, limit: int = 20, since: float = 0.0) -> List[Dict[str, Any]]:
        return [self._run_row(r) for r in self._all(
            "SELECT * FROM runs WHERE founder_id=? AND updated>=? ORDER BY updated DESC LIMIT ?",
            (founder_id, since, limit))]

    @staticmethod
    def _run_row(r: sqlite3.Row) -> Dict[str, Any]:
        return {"run_id": r["run_id"], "founder_id": r["founder_id"], "prompt": r["prompt"],
                "plan": json.loads(r["plan_json"]), "results": json.loads(r["results_json"]),
                "statuses": json.loads(r["statuses_json"]), "created": r["created"],
                "updated": r["updated"]}

    # -- helper: open work (not done yet) ---------------------------------------------
    def open_work(self, founder_id: str, since: float = 0.0) -> List[Dict[str, str]]:
        """Tasks of the founder's most recent runs that still need attention."""
        out: List[Dict[str, str]] = []
        for run in self.list_runs(founder_id, limit=5, since=since):
            titles = {t["task_id"]: t.get("title", t["task_id"]) for t in run["plan"].get("tasks", [])}
            for tid, st in run["statuses"].items():
                if st in ("blocked_on_hitl", "failed", "blocked_on_dependency"):
                    out.append({"run_id": run["run_id"], "task_id": tid,
                                "title": titles.get(tid, tid), "status": st})
        return out

    # -- vectors (used by SQLitePersistentStore) -------------------------------------------
    def put_vector(self, founder_id: str, namespace: str, key: str, text: str,
                   metadata: Dict[str, Any], embedding: List[float]) -> None:
        self._exec(
            "INSERT INTO vectors VALUES (?,?,?,?,?,?) ON CONFLICT(founder_id,namespace,key) "
            "DO UPDATE SET text=excluded.text, metadata=excluded.metadata, embedding=excluded.embedding",
            (founder_id, namespace, key, text, json.dumps(metadata, default=str), json.dumps(embedding)),
        )

    def vectors(self, founder_id: str, namespace: str) -> List[Dict[str, Any]]:
        return [{"key": r["key"], "text": r["text"], "metadata": json.loads(r["metadata"]),
                 "embedding": json.loads(r["embedding"])}
                for r in self._all("SELECT * FROM vectors WHERE founder_id=? AND namespace=?",
                                   (founder_id, namespace))]

    def vector(self, founder_id: str, namespace: str, key: str) -> Optional[Dict[str, Any]]:
        rows = self._all("SELECT * FROM vectors WHERE founder_id=? AND namespace=? AND key=?",
                         (founder_id, namespace, key))
        if not rows:
            return None
        r = rows[0]
        return {"key": r["key"], "text": r["text"], "metadata": json.loads(r["metadata"])}
