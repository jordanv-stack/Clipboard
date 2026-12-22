"""SQLite store for runs, proposals and reviewer decisions.

Re-run safety comes from the `fingerprint` column. Each proposal is identified by WHAT it would
change. If a later run produces the same fingerprint, it is skipped, whatever its status
(pending, approved, rejected, applied). A rejected change therefore never comes back unless
the underlying data changes, because a different change has a different fingerprint.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    locations_found INTEGER,
    proposals_new INTEGER,
    proposals_skipped INTEGER,
    proposals_superseded INTEGER,
    summary_json TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    account_id TEXT,
    location_slug TEXT,
    confidence TEXT,
    steps_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|applied|rejected|failed|stale|superseded
    created_at TEXT NOT NULL,
    decided_at TEXT,
    reviewer TEXT,
    decision_note TEXT,
    result_json TEXT
);
"""

FINAL_STATUSES = ("applied", "rejected")


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


@contextmanager
def connect(path=None):
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def start_run(conn):
    return conn.execute("INSERT INTO runs (started_at) VALUES (?)", (now(),)).lastrowid


def finish_run(conn, run_id, **fields):
    fields["finished_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE runs SET {sets} WHERE id = ?", (*fields.values(), run_id))


def save_proposals(conn, run_id, proposals):
    """Insert proposals that have never been seen. Returns (new, skipped, superseded)."""
    new = skipped = 0
    current = set()
    for p in proposals:
        current.add(p["fingerprint"])
        exists = conn.execute("SELECT id, status FROM proposals WHERE fingerprint = ?", (p["fingerprint"],)).fetchone()
        if exists and exists["status"] in ("pending",) + FINAL_STATUSES:
            skipped += 1  # already queued, or already decided by a reviewer
            continue
        if exists:
            # stale / failed / superseded and still needed: re-open it with fresh evidence.
            conn.execute(
                """UPDATE proposals SET status = 'pending', run_id = ?, title = ?, steps_json = ?, evidence_json = ?,
                   confidence = ?, decided_at = NULL, reviewer = NULL, decision_note = NULL, result_json = NULL
                   WHERE id = ?""",
                (run_id, p["title"], json.dumps(p["steps"]), json.dumps(p["evidence"], default=str),
                 p.get("confidence"), exists["id"]))
            new += 1
            continue
        conn.execute(
            """INSERT INTO proposals (fingerprint, run_id, kind, title, account_id, location_slug, confidence,
                                      steps_json, evidence_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (p["fingerprint"], run_id, p["kind"], p["title"], p.get("account_id"), p.get("location_slug"),
             p.get("confidence"), json.dumps(p["steps"]), json.dumps(p["evidence"], default=str), now()))
        new += 1

    # A pending proposal that today's run no longer produces has been overtaken by events
    # (someone fixed it in the CRM, or the website changed). Retire it so nobody approves stale data.
    superseded = 0
    for row in conn.execute("SELECT id, fingerprint FROM proposals WHERE status = 'pending'").fetchall():
        if row["fingerprint"] not in current:
            conn.execute("UPDATE proposals SET status = 'superseded', decided_at = ? WHERE id = ?", (now(), row["id"]))
            superseded += 1
    return new, skipped, superseded


def get_proposal(conn, proposal_id):
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    return _hydrate(row) if row else None


def list_proposals(conn, status=None):
    sql, args = "SELECT * FROM proposals", ()
    if status:
        sql, args = sql + " WHERE status = ?", (status,)
    rows = conn.execute(sql + " ORDER BY location_slug IS NULL, location_slug, account_id, id", args).fetchall()
    return [_hydrate(r) for r in rows]


def status_counts(conn):
    return dict(conn.execute("SELECT status, COUNT(*) FROM proposals GROUP BY status").fetchall())


def last_run(conn):
    """Most recent run that actually finished (an interrupted run has no summary to show)."""
    row = conn.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    run = dict(row)
    run["summary"] = json.loads(run["summary_json"]) if run.get("summary_json") else None
    return run


def last_run_with_locations(conn, exclude_id=None):
    row = conn.execute(
        "SELECT locations_found FROM runs WHERE locations_found IS NOT NULL AND error IS NULL AND id != ? "
        "ORDER BY id DESC LIMIT 1", (exclude_id or -1,)).fetchone()
    return row["locations_found"] if row else None


def record_decision(conn, proposal_id, status, reviewer="", note="", result=None):
    conn.execute(
        "UPDATE proposals SET status = ?, decided_at = ?, reviewer = ?, decision_note = ?, result_json = ? WHERE id = ?",
        (status, now(), reviewer, note, json.dumps(result) if result is not None else None, proposal_id))


def _hydrate(row):
    p = dict(row)
    p["steps"] = json.loads(p.pop("steps_json"))
    p["evidence"] = json.loads(p.pop("evidence_json"))
    p["result"] = json.loads(p["result_json"]) if p.get("result_json") else None
    return p
