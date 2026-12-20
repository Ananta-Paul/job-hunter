"""Dual SQLite and MongoDB persistence plus CSV tracker export."""

import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from .models import JobRecord

CSV_HEADERS = [
    "uid", "status", "score", "keyword_score", "ai_score", "location_tier", "company", "title", "location",
    "source", "matched_skills", "ai_reason", "url", "posted_at", "first_seen_at", "applied_at", "notes",
]

_MONGO_CLIENTS: dict[tuple[str, str], Any] = {}
_MONGO_INDEXED: set[tuple[str, str]] = set()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _date_cutoff_utc(date_range: str, tz_offset_min: int = 0) -> str | None:
    """Return UTC timestamp string cutoff for 'today', 'week', 'month', or 'year' in caller's timezone."""
    key = (date_range or "").strip().lower()
    if key not in {"today", "week", "month", "year"}:
        return None
    offset = timedelta(minutes=max(-720, min(840, int(tz_offset_min or 0))))
    now_local = datetime.now(timezone.utc) + offset
    if key == "today":
        start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    elif key == "week":
        start_local = (now_local - timedelta(days=now_local.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    elif key == "month":
        start_local = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        start_local = now_local.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    start_utc = start_local - offset
    return start_utc.strftime("%Y-%m-%d %H:%M:%S UTC")


def _write_csv_rows(csv_path: Path, rows: list[dict[str, Any]]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADERS)
        for row in rows:
            writer.writerow([row.get(h, "") for h in CSV_HEADERS])


class JobStore:
    """SQLite-backed store for deduplicated job tracking across daily runs."""

    backend_name = "sqlite"

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                uid TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                location TEXT NOT NULL,
                location_tier TEXT NOT NULL,
                url TEXT NOT NULL,
                score INTEGER NOT NULL,
                keyword_score INTEGER DEFAULT 0,
                matched_skills TEXT NOT NULL,
                ai_score INTEGER,
                ai_reason TEXT DEFAULT '',
                ai_pitch TEXT DEFAULT '',
                ai_evaluated INTEGER DEFAULT 0,
                filter_status TEXT NOT NULL DEFAULT 'not_filtered',
                description TEXT,
                posted_at TEXT,
                status TEXT NOT NULL DEFAULT 'new',
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                applied_at TEXT,
                skipped_at TEXT,
                notes TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ran_at TEXT NOT NULL,
                total_fetched INTEGER NOT NULL,
                new_matched INTEGER NOT NULL,
                errors TEXT
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS seen_uids (
                uid TEXT PRIMARY KEY,
                filter_status TEXT NOT NULL DEFAULT 'not_matched',
                ai_score INTEGER,
                title TEXT DEFAULT '',
                company TEXT DEFAULT '',
                url TEXT DEFAULT '',
                seen_at TEXT NOT NULL
            );
            """
        )
        existing_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        migrations = [
            ("keyword_score", "INTEGER DEFAULT 0"),
            ("ai_score", "INTEGER"),
            ("ai_reason", "TEXT DEFAULT ''"),
            ("ai_pitch", "TEXT DEFAULT ''"),
            ("ai_evaluated", "INTEGER DEFAULT 0"),
            ("filter_status", "TEXT NOT NULL DEFAULT 'not_filtered'"),
            ("skipped_at", "TEXT"),
        ]
        for col, col_def in migrations:
            if col not in existing_cols:
                self.conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {col_def}")
                if col == "filter_status":
                    self.conn.execute(
                        "UPDATE jobs SET filter_status = 'filtered' WHERE ai_evaluated = 1"
                    )
                elif col == "skipped_at":
                    self.conn.execute(
                        "UPDATE jobs SET skipped_at = COALESCE(last_seen_at, first_seen_at) WHERE status = 'skipped' AND skipped_at IS NULL"
                    )

        seen_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(seen_uids)").fetchall()
        }
        for col, col_def in (
            ("filter_status", "TEXT NOT NULL DEFAULT 'not_matched'"),
            ("title", "TEXT DEFAULT ''"),
            ("company", "TEXT DEFAULT ''"),
            ("url", "TEXT DEFAULT ''"),
        ):
            if col not in seen_cols:
                self.conn.execute(f"ALTER TABLE seen_uids ADD COLUMN {col} {col_def}")

        runs_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(runs)").fetchall()
        }
        if "source_counts" not in runs_cols:
            self.conn.execute("ALTER TABLE runs ADD COLUMN source_counts TEXT DEFAULT '{}'")
        self.conn.commit()

    def get_existing_uids(self, uids: list[str], include_unfiltered: bool = False) -> set[str]:
        """Return subset of uids already finalized (filtered in jobs, or in seen_uids)."""
        found: set[str] = set()
        jobs_clause = "" if include_unfiltered else "AND filter_status = 'filtered'"
        for start in range(0, len(uids), 400):
            chunk = uids[start : start + 400]
            if not chunk:
                continue
            placeholders = ",".join("?" for _ in chunk)
            rows = self.conn.execute(
                f"SELECT uid FROM jobs WHERE uid IN ({placeholders}) {jobs_clause}", chunk
            ).fetchall()
            found.update(row["uid"] for row in rows)
            seen_rows = self.conn.execute(
                f"SELECT uid FROM seen_uids WHERE uid IN ({placeholders})", chunk
            ).fetchall()
            found.update(row["uid"] for row in seen_rows)
        return found

    def get_unfiltered_jobs(self, limit: int = 120) -> list[JobRecord]:
        """Fetch staged jobs with filter_status='not_filtered' awaiting AI evaluation."""
        rows = self.conn.execute(
            """
            SELECT * FROM jobs
            WHERE filter_status = 'not_filtered'
            ORDER BY keyword_score DESC, score DESC, first_seen_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        recs: list[JobRecord] = []
        for row in rows:
            recs.append(
                JobRecord(
                    source=row["source"],
                    company=row["company"],
                    title=row["title"],
                    location=row["location"],
                    url=row["url"],
                    description=row["description"] or "",
                    posted_at=row["posted_at"] or "",
                    score=int(row["score"] or 0),
                    keyword_score=int(row["keyword_score"] or row["score"] or 0),
                    location_tier=row["location_tier"],
                    matched_skills=[s.strip() for s in (row["matched_skills"] or "").split(",") if s.strip()],
                    filter_status="not_filtered",
                )
            )
        return recs

    def _mark_seen_uid(
        self,
        uid: str,
        ai_score: int | None,
        now: str,
        *,
        title: str = "",
        company: str = "",
        url: str = "",
        filter_status: str = "not_matched",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO seen_uids (uid, filter_status, ai_score, title, company, url, seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(uid) DO UPDATE SET
                filter_status = excluded.filter_status,
                ai_score = excluded.ai_score,
                title = COALESCE(NULLIF(excluded.title, ''), seen_uids.title),
                company = COALESCE(NULLIF(excluded.company, ''), seen_uids.company),
                url = COALESCE(NULLIF(excluded.url, ''), seen_uids.url),
                seen_at = excluded.seen_at
            """,
            (uid, filter_status, ai_score, title[:180], company[:120], url[:500], now),
        )

    def upsert_jobs(
        self, jobs: list[JobRecord], min_score: int, ai_min_accept_score: int = 50
    ) -> tuple[list[JobRecord], int]:
        """Stage/update jobs: AI-qualified -> filtered, rejected -> not_matched in seen_uids only."""
        now = _utc_now()
        newly_added: list[JobRecord] = []
        updated_count = 0

        for job in jobs:
            kw_score = job.keyword_score or job.score
            if not job.ai_evaluated and kw_score < min_score:
                continue

            if job.ai_evaluated and job.ai_score is not None and job.ai_score < ai_min_accept_score:
                job.filter_status = "not_matched"
                self._mark_seen_uid(
                    job.uid,
                    job.ai_score,
                    now,
                    title=job.title,
                    company=job.company,
                    url=job.url,
                    filter_status="not_matched",
                )
                self.conn.execute("DELETE FROM jobs WHERE uid = ?", (job.uid,))
                continue

            seen_row = self.conn.execute(
                "SELECT uid FROM seen_uids WHERE uid = ?", (job.uid,)
            ).fetchone()
            if seen_row is not None and not job.ai_evaluated:
                continue

            next_filter = "filtered" if job.ai_evaluated else (job.filter_status or "not_filtered")
            job.filter_status = next_filter
            existing = self.conn.execute(
                "SELECT uid, status, ai_evaluated, filter_status FROM jobs WHERE uid = ?", (job.uid,)
            ).fetchone()
            skills_str = ", ".join(job.matched_skills)
            if existing is None:
                self.conn.execute(
                    """
                    INSERT INTO jobs (
                        uid, source, company, title, location, location_tier,
                        url, score, keyword_score, matched_skills,
                        ai_score, ai_reason, ai_pitch, ai_evaluated, filter_status,
                        description, posted_at, status, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
                    """,
                    (
                        job.uid, job.source, job.company, job.title, job.location,
                        job.location_tier, job.url, job.score, kw_score, skills_str,
                        job.ai_score, job.ai_reason, job.ai_pitch, int(job.ai_evaluated),
                        next_filter, job.description, job.posted_at, now, now,
                    ),
                )
                if next_filter == "filtered":
                    newly_added.append(job)
            else:
                if job.ai_evaluated:
                    self.conn.execute(
                        """
                        UPDATE jobs
                        SET score = ?, keyword_score = ?, matched_skills = ?, location_tier = ?,
                            ai_score = ?, ai_reason = ?, ai_pitch = ?, ai_evaluated = 1,
                            filter_status = 'filtered', last_seen_at = ?
                        WHERE uid = ?
                        """,
                        (
                            job.score, kw_score, skills_str, job.location_tier,
                            job.ai_score, job.ai_reason, job.ai_pitch, now, job.uid,
                        ),
                    )
                    if existing["filter_status"] != "filtered":
                        newly_added.append(job)
                else:
                    # Keep previously computed AI score & filtered status intact when refreshing
                    self.conn.execute(
                        """
                        UPDATE jobs
                        SET score = CASE WHEN ai_evaluated = 1 THEN score ELSE ? END,
                            keyword_score = ?, matched_skills = ?, location_tier = ?, last_seen_at = ?
                        WHERE uid = ?
                        """,
                        (job.score, kw_score, skills_str, job.location_tier, now, job.uid),
                    )
                updated_count += 1

        self.conn.commit()
        return newly_added, updated_count

    def record_run(
        self,
        total_fetched: int,
        new_matched: int,
        errors: list[str],
        source_counts: dict[str, int] | None = None,
    ) -> None:
        """Log summary telemetry for a daily run."""
        self.conn.execute(
            "INSERT INTO runs (ran_at, total_fetched, new_matched, errors, source_counts) VALUES (?, ?, ?, ?, ?)",
            (_utc_now(), total_fetched, new_matched, " | ".join(errors), json.dumps(source_counts or {})),
        )
        self.conn.commit()

    def get_open_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch top AI-qualified unapplied ('new' or 'shortlisted') jobs ordered by score."""
        rows = self.conn.execute(
            """
            SELECT * FROM jobs
            WHERE filter_status = 'filtered' AND status IN ('new', 'shortlisted')
            ORDER BY score DESC, first_seen_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_jobs(
        self,
        *,
        status: str = "open",
        tier: str = "",
        query: str = "",
        date_range: str = "all",
        tz_offset: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query AI-qualified jobs with status, location tier, date range, and keyword filters."""
        clauses: list[str] = ["filter_status = 'filtered'"]
        params: list[Any] = []

        if status == "open":
            clauses.append("status IN ('new', 'shortlisted')")
        elif status and status != "all":
            clauses.append("status = ?")
            params.append(status)

        if tier and tier != "all":
            clauses.append("location_tier = ?")
            params.append(tier)

        cutoff = _date_cutoff_utc(date_range, tz_offset)
        if cutoff:
            clauses.append("first_seen_at >= ?")
            params.append(cutoff)

        if query:
            like = f"%{query.lower()}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(company) LIKE ? OR LOWER(location) LIKE ? OR LOWER(matched_skills) LIKE ?)"
            )
            params.extend([like, like, like, like])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM jobs {where} ORDER BY score DESC, first_seen_at DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def purge_expired_skipped(self, days: int = 7) -> int:
        """Delete skipped jobs older than `days` from dashboard while retaining IDs in seen_uids."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S UTC")
        rows = self.conn.execute(
            """
            SELECT uid, ai_score, title, company, url
            FROM jobs
            WHERE status = 'skipped' AND COALESCE(skipped_at, last_seen_at, first_seen_at) < ?
            """,
            (cutoff,),
        ).fetchall()
        if not rows:
            return 0
        now = _utc_now()
        uids = [r["uid"] for r in rows]
        for r in rows:
            self._mark_seen_uid(
                r["uid"],
                r["ai_score"],
                now,
                title=r["title"] or "",
                company=r["company"] or "",
                url=r["url"] or "",
                filter_status="skipped_expired",
            )
        for start in range(0, len(uids), 400):
            chunk = uids[start : start + 400]
            placeholders = ",".join("?" for _ in chunk)
            self.conn.execute(f"DELETE FROM jobs WHERE uid IN ({placeholders})", chunk)
        self.conn.commit()
        return len(rows)

    def get_stats(self) -> dict[str, Any]:
        """Return summary counts (AI-qualified jobs only) and latest run metadata."""
        self.purge_expired_skipped(days=7)
        row = self.conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status IN ('new', 'shortlisted') THEN 1 ELSE 0 END) AS open_count,
                SUM(CASE WHEN status = 'applied' THEN 1 ELSE 0 END) AS applied_count,
                SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count,
                SUM(CASE WHEN status IN ('new', 'shortlisted') AND location_tier = 'Remote' THEN 1 ELSE 0 END) AS remote_open,
                SUM(CASE WHEN status IN ('new', 'shortlisted') AND location_tier = 'Kolkata' THEN 1 ELSE 0 END) AS kolkata_open
            FROM jobs
            WHERE filter_status = 'filtered'
            """
        ).fetchone()
        pending_ai = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM jobs WHERE filter_status = 'not_filtered'"
        ).fetchone()["cnt"]
        not_matched = self.conn.execute("SELECT COUNT(*) AS cnt FROM seen_uids").fetchone()["cnt"]
        last_run = self.conn.execute(
            "SELECT ran_at, total_fetched, new_matched, errors, source_counts FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        last_run_dict = dict(last_run) if last_run else None
        if last_run_dict is not None:
            try:
                last_run_dict["source_counts"] = json.loads(last_run_dict.get("source_counts") or "{}")
            except Exception:
                last_run_dict["source_counts"] = {}
        stored_counts = {
            r["source"]: int(r["cnt"])
            for r in self.conn.execute(
                "SELECT source, COUNT(*) AS cnt FROM jobs WHERE filter_status = 'filtered' GROUP BY source"
            ).fetchall()
        }
        return {
            "total": int((row["total"] if row else 0) or 0),
            "open": int((row["open_count"] if row else 0) or 0),
            "applied": int((row["applied_count"] if row else 0) or 0),
            "skipped": int((row["skipped_count"] if row else 0) or 0),
            "remote_open": int((row["remote_open"] if row else 0) or 0),
            "kolkata_open": int((row["kolkata_open"] if row else 0) or 0),
            "pending_ai": int(pending_ai or 0),
            "not_matched": int(not_matched or 0),
            "source_counts": stored_counts,
            "last_run": last_run_dict,
        }

    def update_status(self, uid: str, status: str, notes: str = "") -> bool:
        """Update job application status ('new', 'shortlisted', 'applied', 'skipped')."""
        now = _utc_now()
        applied_at = now if status == "applied" else None
        skipped_at = now if status == "skipped" else None
        cur = self.conn.execute(
            """
            UPDATE jobs
            SET status = ?,
                applied_at = CASE WHEN ? = 'applied' THEN COALESCE(applied_at, ?) ELSE applied_at END,
                skipped_at = CASE WHEN ? = 'skipped' THEN COALESCE(skipped_at, ?) ELSE NULL END,
                notes = CASE WHEN ? != '' THEN ? ELSE notes END
            WHERE uid = ?
            """,
            (status, status, applied_at, status, skipped_at, notes, notes, uid),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def export_rows(self) -> list[dict[str, Any]]:
        """Return AI-qualified tracked jobs ordered for CSV export."""
        rows = self.conn.execute(
            """
            SELECT uid, status, score, keyword_score, ai_score, location_tier, company, title, location,
                   source, matched_skills, ai_reason, url, posted_at, first_seen_at, applied_at, notes
            FROM jobs
            WHERE filter_status = 'filtered'
            ORDER BY
                CASE status WHEN 'new' THEN 0 WHEN 'shortlisted' THEN 1 WHEN 'applied' THEN 2 ELSE 3 END,
                score DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def export_csv(self, csv_path: Path) -> None:
        """Export all tracked jobs to a spreadsheet-friendly CSV."""
        _write_csv_rows(csv_path, self.export_rows())

    def get_profile(self) -> dict[str, Any] | None:
        """Return stored profile JSON if present in SQLite settings."""
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = 'profile'"
        ).fetchone()
        if not row:
            return None
        return json.loads(row["value"])

    def save_profile(self, profile: dict[str, Any]) -> None:
        """Persist profile JSON into SQLite settings."""
        now = _utc_now()
        self.conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES ('profile', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (json.dumps(profile, ensure_ascii=False), now),
        )
        self.conn.commit()

    def get_autoform_memory(self) -> dict[str, Any]:
        """Return AutoForm profile & learnedFields stored in SQLite settings."""
        row = self.conn.execute(
            "SELECT value, updated_at FROM settings WHERE key = 'autoform_memory'"
        ).fetchone()
        if not row:
            return {"profile": {}, "learnedFields": [], "updated_at": ""}
        data = json.loads(row["value"])
        if not isinstance(data, dict):
            return {"profile": {}, "learnedFields": [], "updated_at": row["updated_at"]}
        data.setdefault("profile", {})
        data.setdefault("learnedFields", [])
        data["updated_at"] = row["updated_at"]
        return data

    def save_autoform_memory(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist AutoForm memory JSON into SQLite settings."""
        now = _utc_now()
        clean = {
            "profile": payload.get("profile") if isinstance(payload.get("profile"), dict) else {},
            "learnedFields": payload.get("learnedFields") if isinstance(payload.get("learnedFields"), list) else [],
        }
        self.conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES ('autoform_memory', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (json.dumps(clean, ensure_ascii=False), now),
        )
        self.conn.commit()
        return {**clean, "updated_at": now}

    def get_run_state(self) -> dict[str, Any] | None:
        """Return persisted run_state from SQLite settings if present."""
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key = 'run_state'"
        ).fetchone()
        if not row:
            return None
        data = json.loads(row["value"])
        return data if isinstance(data, dict) else None

    def save_run_state(self, state: dict[str, Any]) -> None:
        """Persist run_state JSON into SQLite settings."""
        now = _utc_now()
        self.conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES ('run_state', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (json.dumps(state, ensure_ascii=False), now),
        )
        self.conn.commit()

    def rescore_jobs(self, profile: dict[str, Any], scorer: Any, ai_evaluator: Any = None) -> int:
        """Recompute keyword scores (and optionally AI evaluation on open/not_filtered jobs)."""
        rows = self.conn.execute("SELECT * FROM jobs").fetchall()
        recs: list[tuple[str, str, bool, int | None, JobRecord]] = []
        for row in rows:
            rec = JobRecord(
                source=row["source"],
                company=row["company"],
                title=row["title"],
                location=row["location"],
                url=row["url"],
                description=row["description"] or "",
                posted_at=row["posted_at"] or "",
            )
            scorer(rec, profile)
            recs.append((row["uid"], row["status"], bool(row["ai_evaluated"]), row["ai_score"], rec))

        min_kw = int(profile.get("preferences", {}).get("min_match_score", 30))
        if ai_evaluator is not None:
            # Prioritize unevaluated open jobs first so existing scored jobs aren't re-billed unnecessarily
            unevaluated = [
                rec for _, status, was_eval, _, rec in recs
                if status in ("new", "shortlisted") and rec.keyword_score >= min_kw and not was_eval
            ]
            open_recs = unevaluated or [
                rec for _, status, _, _, rec in recs
                if status in ("new", "shortlisted") and rec.keyword_score >= min_kw
            ]
            ai_evaluator(open_recs, profile)

        ai_min_accept = int(profile.get("preferences", {}).get("ai_min_accept_score", 50))
        now = _utc_now()
        for uid, status, was_eval, prev_ai_score, rec in recs:
            if status == "new" and rec.keyword_score < min_kw:
                self._mark_seen_uid(
                    uid, prev_ai_score, now, title=rec.title, company=rec.company, url=rec.url
                )
                self.conn.execute("DELETE FROM jobs WHERE uid = ?", (uid,))
                continue
            if status == "new" and was_eval and not rec.ai_evaluated and prev_ai_score is not None and int(prev_ai_score) < ai_min_accept:
                self._mark_seen_uid(
                    uid, int(prev_ai_score), now, title=rec.title, company=rec.company, url=rec.url
                )
                self.conn.execute("DELETE FROM jobs WHERE uid = ?", (uid,))
                continue
            if rec.ai_evaluated:
                if rec.ai_score is not None and rec.ai_score < ai_min_accept:
                    self._mark_seen_uid(
                        uid, rec.ai_score, now, title=rec.title, company=rec.company, url=rec.url
                    )
                    self.conn.execute("DELETE FROM jobs WHERE uid = ?", (uid,))
                    continue
                self.conn.execute(
                    """
                    UPDATE jobs
                    SET score = ?, keyword_score = ?, location_tier = ?, matched_skills = ?,
                        ai_score = ?, ai_reason = ?, ai_pitch = ?, ai_evaluated = 1,
                        filter_status = 'filtered'
                    WHERE uid = ?
                    """,
                    (
                        rec.score, rec.keyword_score, rec.location_tier, ", ".join(rec.matched_skills),
                        rec.ai_score, rec.ai_reason, rec.ai_pitch, uid,
                    ),
                )
            else:
                self.conn.execute(
                    """
                    UPDATE jobs
                    SET score = CASE WHEN ai_evaluated = 1 THEN score ELSE ? END,
                        keyword_score = ?, location_tier = ?, matched_skills = ?
                    WHERE uid = ?
                    """,
                    (rec.score, rec.keyword_score, rec.location_tier, ", ".join(rec.matched_skills), uid),
                )
        self.conn.commit()
        return len(recs)

    def close(self) -> None:
        self.conn.close()


class MongoJobStore:
    """MongoDB Atlas-backed store for persistent cloud/mobile job tracking."""

    backend_name = "mongodb"

    def __init__(self, uri: str, db_name: str = "job_hunter") -> None:
        import certifi
        from pymongo import ASCENDING, DESCENDING, MongoClient

        key = (uri, db_name)
        client = _MONGO_CLIENTS.get(key)
        if client is None:
            client = MongoClient(
                uri,
                tlsCAFile=certifi.where(),
                serverSelectionTimeoutMS=10000,
            )
            _MONGO_CLIENTS[key] = client
        self.client = client
        self.db = client[db_name]
        self.jobs_col = self.db["jobs"]
        self.runs_col = self.db["runs"]
        self.settings_col = self.db["settings"]
        self.seen_col = self.db["seen_uids"]

        if key not in _MONGO_INDEXED:
            self.jobs_col.create_index([("uid", ASCENDING)], unique=True)
            self.jobs_col.create_index([("filter_status", ASCENDING), ("status", ASCENDING), ("score", DESCENDING)])
            self.runs_col.create_index([("ran_at", DESCENDING)])
            self.seen_col.create_index([("uid", ASCENDING)], unique=True)
            _MONGO_INDEXED.add(key)

    _FILTERED_CLAUSE: dict[str, Any] = {
        "$or": [
            {"filter_status": "filtered"},
            {"filter_status": {"$exists": False}, "ai_evaluated": True},
        ]
    }

    def get_existing_uids(self, uids: list[str], include_unfiltered: bool = False) -> set[str]:
        """Return subset of uids already finalized (filtered in jobs, or in seen_uids)."""
        if not uids:
            return set()
        found: set[str] = set()
        for start in range(0, len(uids), 500):
            chunk = uids[start : start + 500]
            jobs_q: dict[str, Any] = {"uid": {"$in": chunk}}
            if not include_unfiltered:
                jobs_q.update(self._FILTERED_CLAUSE)
            found.update(
                doc["uid"]
                for doc in self.jobs_col.find(jobs_q, {"_id": 0, "uid": 1})
            )
            found.update(
                doc["uid"]
                for doc in self.seen_col.find({"uid": {"$in": chunk}}, {"_id": 0, "uid": 1})
            )
        return found

    def get_unfiltered_jobs(self, limit: int = 120) -> list[JobRecord]:
        """Fetch staged jobs with filter_status='not_filtered' awaiting AI evaluation."""
        from pymongo import DESCENDING

        docs = self.jobs_col.find(
            {"filter_status": "not_filtered"}, {"_id": 0}
        ).sort([("keyword_score", DESCENDING), ("score", DESCENDING)]).limit(limit)
        recs: list[JobRecord] = []
        for doc in docs:
            recs.append(
                JobRecord(
                    source=doc.get("source", ""),
                    company=doc.get("company", ""),
                    title=doc.get("title", ""),
                    location=doc.get("location", ""),
                    url=doc.get("url", ""),
                    description=doc.get("description", "") or "",
                    posted_at=doc.get("posted_at", "") or "",
                    score=int(doc.get("score") or 0),
                    keyword_score=int(doc.get("keyword_score") or doc.get("score") or 0),
                    location_tier=doc.get("location_tier", "Other"),
                    matched_skills=[
                        s.strip() for s in str(doc.get("matched_skills") or "").split(",") if s.strip()
                    ],
                    filter_status="not_filtered",
                )
            )
        return recs

    def upsert_jobs(
        self, jobs: list[JobRecord], min_score: int, ai_min_accept_score: int = 50
    ) -> tuple[list[JobRecord], int]:
        """Stage/update jobs: AI-qualified -> filtered, rejected -> not_matched in seen_uids only."""
        from pymongo import InsertOne, UpdateOne

        qualifying = [
            j for j in jobs if j.ai_evaluated or (j.keyword_score or j.score) >= min_score
        ]
        if not qualifying:
            return [], 0

        uids = [j.uid for j in qualifying]
        existing_docs = {
            doc["uid"]: {
                "ai_evaluated": bool(doc.get("ai_evaluated", False)),
                "filter_status": doc.get("filter_status") or ("filtered" if doc.get("ai_evaluated") else "not_filtered"),
            }
            for doc in self.jobs_col.find(
                {"uid": {"$in": uids}}, {"_id": 0, "uid": 1, "ai_evaluated": 1, "filter_status": 1}
            )
        }
        seen_uids = {
            doc["uid"]
            for doc in self.seen_col.find({"uid": {"$in": uids}}, {"_id": 0, "uid": 1})
        }

        now = _utc_now()
        ops: list[Any] = []
        seen_ops: list[Any] = []
        delete_uids: list[str] = []
        newly_added: list[JobRecord] = []
        updated_count = 0
        seen_batch: set[str] = set()

        for job in qualifying:
            if job.uid in seen_batch:
                continue
            seen_batch.add(job.uid)

            if job.ai_evaluated and job.ai_score is not None and job.ai_score < ai_min_accept_score:
                job.filter_status = "not_matched"
                seen_ops.append(
                    UpdateOne(
                        {"uid": job.uid},
                        {
                            "$set": {
                                "uid": job.uid,
                                "filter_status": "not_matched",
                                "ai_score": job.ai_score,
                                "title": job.title[:180],
                                "company": job.company[:120],
                                "url": job.url[:500],
                                "seen_at": now,
                            }
                        },
                        upsert=True,
                    )
                )
                if job.uid in existing_docs:
                    delete_uids.append(job.uid)
                continue

            if job.uid in seen_uids and not job.ai_evaluated:
                continue

            next_filter = "filtered" if job.ai_evaluated else (job.filter_status or "not_filtered")
            job.filter_status = next_filter
            skills_str = ", ".join(job.matched_skills)
            kw_score = job.keyword_score or job.score

            if job.uid not in existing_docs:
                ops.append(
                    InsertOne(
                        {
                            "uid": job.uid,
                            "source": job.source,
                            "company": job.company,
                            "title": job.title,
                            "location": job.location,
                            "location_tier": job.location_tier,
                            "url": job.url,
                            "score": job.score,
                            "keyword_score": kw_score,
                            "matched_skills": skills_str,
                            "ai_score": job.ai_score,
                            "ai_reason": job.ai_reason,
                            "ai_pitch": job.ai_pitch,
                            "ai_evaluated": bool(job.ai_evaluated),
                            "filter_status": next_filter,
                            "description": job.description,
                            "posted_at": job.posted_at,
                            "status": "new",
                            "first_seen_at": now,
                            "last_seen_at": now,
                            "applied_at": None,
                            "notes": "",
                        }
                    )
                )
                if next_filter == "filtered":
                    newly_added.append(job)
            else:
                set_doc: dict[str, Any] = {
                    "keyword_score": kw_score,
                    "matched_skills": skills_str,
                    "location_tier": job.location_tier,
                    "last_seen_at": now,
                }
                if job.ai_evaluated:
                    set_doc.update(
                        {
                            "score": job.score,
                            "ai_score": job.ai_score,
                            "ai_reason": job.ai_reason,
                            "ai_pitch": job.ai_pitch,
                            "ai_evaluated": True,
                            "filter_status": "filtered",
                        }
                    )
                    if existing_docs[job.uid]["filter_status"] != "filtered":
                        newly_added.append(job)
                elif not existing_docs[job.uid]["ai_evaluated"]:
                    set_doc["score"] = job.score

                ops.append(UpdateOne({"uid": job.uid}, {"$set": set_doc}))
                updated_count += 1

        if seen_ops:
            self.seen_col.bulk_write(seen_ops, ordered=False)
        if delete_uids:
            self.jobs_col.delete_many({"uid": {"$in": delete_uids}})
        if ops:
            self.jobs_col.bulk_write(ops, ordered=False)
        return newly_added, updated_count

    def record_run(
        self,
        total_fetched: int,
        new_matched: int,
        errors: list[str],
        source_counts: dict[str, int] | None = None,
    ) -> None:
        """Log summary telemetry for a daily run."""
        self.runs_col.insert_one(
            {
                "ran_at": _utc_now(),
                "total_fetched": total_fetched,
                "new_matched": new_matched,
                "errors": " | ".join(errors),
                "source_counts": source_counts or {},
            }
        )

    def get_open_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch top unapplied ('new' or 'shortlisted') jobs ordered by score."""
        return self.list_jobs(status="open", limit=limit)

    def list_jobs(
        self,
        *,
        status: str = "open",
        tier: str = "",
        query: str = "",
        date_range: str = "all",
        tz_offset: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query AI-qualified jobs with status, location tier, date range, and keyword filters."""
        from pymongo import DESCENDING

        clauses: list[dict[str, Any]] = [self._FILTERED_CLAUSE]
        if status == "open":
            clauses.append({"status": {"$in": ["new", "shortlisted"]}})
        elif status and status != "all":
            clauses.append({"status": status})

        if tier and tier != "all":
            clauses.append({"location_tier": tier})

        cutoff = _date_cutoff_utc(date_range, tz_offset)
        if cutoff:
            clauses.append({"first_seen_at": {"$gte": cutoff}})

        if query:
            rx = {"$regex": re.escape(query.strip()), "$options": "i"}
            clauses.append(
                {
                    "$or": [
                        {"title": rx},
                        {"company": rx},
                        {"location": rx},
                        {"matched_skills": rx},
                    ]
                }
            )

        filt: dict[str, Any] = {"$and": clauses} if len(clauses) > 1 else clauses[0]
        cursor = (
            self.jobs_col.find(filt, {"_id": 0})
            .sort([("score", DESCENDING), ("first_seen_at", DESCENDING)])
            .limit(limit)
        )
        return list(cursor)

    def purge_expired_skipped(self, days: int = 7) -> int:
        """Delete skipped jobs older than `days` from MongoDB jobs while keeping IDs in seen_uids."""
        from pymongo import UpdateOne

        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S UTC")
        expired = list(
            self.jobs_col.find(
                {
                    "status": "skipped",
                    "$or": [
                        {"skipped_at": {"$lt": cutoff}},
                        {"skipped_at": {"$exists": False}, "last_seen_at": {"$lt": cutoff}},
                        {"skipped_at": None, "last_seen_at": {"$lt": cutoff}},
                    ],
                },
                {"_id": 0, "uid": 1, "ai_score": 1, "title": 1, "company": 1, "url": 1},
            )
        )
        if not expired:
            return 0
        now = _utc_now()
        seen_ops = [
            UpdateOne(
                {"uid": d["uid"]},
                {
                    "$set": {
                        "uid": d["uid"],
                        "filter_status": "skipped_expired",
                        "ai_score": d.get("ai_score"),
                        "title": str(d.get("title") or "")[:180],
                        "company": str(d.get("company") or "")[:120],
                        "url": str(d.get("url") or "")[:500],
                        "seen_at": now,
                    }
                },
                upsert=True,
            )
            for d in expired
        ]
        self.seen_col.bulk_write(seen_ops, ordered=False)
        self.jobs_col.delete_many({"uid": {"$in": [d["uid"] for d in expired]}})
        return len(expired)

    def get_stats(self) -> dict[str, Any]:
        """Return summary counts (AI-qualified jobs only) and latest run metadata."""
        from pymongo import DESCENDING

        self.purge_expired_skipped(days=7)
        f = self._FILTERED_CLAUSE
        total = self.jobs_col.count_documents(f)
        open_count = self.jobs_col.count_documents({"$and": [f, {"status": {"$in": ["new", "shortlisted"]}}]})
        applied_count = self.jobs_col.count_documents({"$and": [f, {"status": "applied"}]})
        skipped_count = self.jobs_col.count_documents({"$and": [f, {"status": "skipped"}]})
        remote_open = self.jobs_col.count_documents(
            {"$and": [f, {"status": {"$in": ["new", "shortlisted"]}, "location_tier": "Remote"}]}
        )
        kolkata_open = self.jobs_col.count_documents(
            {"$and": [f, {"status": {"$in": ["new", "shortlisted"]}, "location_tier": "Kolkata"}]}
        )
        pending_ai = self.jobs_col.count_documents({"filter_status": "not_filtered"})
        not_matched = self.seen_col.count_documents({})
        last_run = self.runs_col.find_one({}, {"_id": 0}, sort=[("ran_at", DESCENDING)])
        stored_counts = {
            doc["_id"]: int(doc["cnt"])
            for doc in self.jobs_col.aggregate(
                [
                    {"$match": f},
                    {"$group": {"_id": "$source", "cnt": {"$sum": 1}}},
                ]
            )
            if doc.get("_id")
        }
        return {
            "total": int(total),
            "open": int(open_count),
            "applied": int(applied_count),
            "skipped": int(skipped_count),
            "remote_open": int(remote_open),
            "kolkata_open": int(kolkata_open),
            "pending_ai": int(pending_ai),
            "not_matched": int(not_matched),
            "source_counts": stored_counts,
            "last_run": last_run,
        }

    def update_status(self, uid: str, status: str, notes: str = "") -> bool:
        """Update job application status ('new', 'shortlisted', 'applied', 'skipped')."""
        now = _utc_now()
        set_fields: dict[str, Any] = {"status": status}
        unset_fields: dict[str, Any] = {}
        if notes:
            set_fields["notes"] = notes

        existing = self.jobs_col.find_one({"uid": uid}, {"_id": 0, "applied_at": 1, "skipped_at": 1})
        if existing is None:
            return False
        if status == "applied" and not existing.get("applied_at"):
            set_fields["applied_at"] = now
        if status == "skipped":
            if not existing.get("skipped_at"):
                set_fields["skipped_at"] = now
        else:
            unset_fields["skipped_at"] = ""

        update_doc: dict[str, Any] = {"$set": set_fields}
        if unset_fields:
            update_doc["$unset"] = unset_fields
        self.jobs_col.update_one({"uid": uid}, update_doc)
        return True

    def export_rows(self) -> list[dict[str, Any]]:
        """Return AI-qualified tracked jobs ordered for CSV export."""
        from pymongo import DESCENDING

        status_rank = {"new": 0, "shortlisted": 1, "applied": 2}
        docs = list(self.jobs_col.find(self._FILTERED_CLAUSE, {"_id": 0}).sort([("score", DESCENDING)]))
        docs.sort(key=lambda d: (status_rank.get(d.get("status", ""), 3), -(d.get("score") or 0)))
        return docs

    def export_csv(self, csv_path: Path) -> None:
        """Export all tracked jobs to a spreadsheet-friendly CSV."""
        _write_csv_rows(csv_path, self.export_rows())

    def get_profile(self) -> dict[str, Any] | None:
        """Return stored profile JSON if present in MongoDB settings."""
        doc = self.settings_col.find_one({"_id": "profile"}, {"_id": 0, "value": 1})
        if not doc:
            return None
        val = doc.get("value")
        return val if isinstance(val, dict) else None

    def save_profile(self, profile: dict[str, Any]) -> None:
        """Persist profile JSON into MongoDB settings."""
        self.settings_col.update_one(
            {"_id": "profile"},
            {"$set": {"value": profile, "updated_at": _utc_now()}},
            upsert=True,
        )

    def get_autoform_memory(self) -> dict[str, Any]:
        """Return AutoForm profile & learnedFields stored in MongoDB settings."""
        doc = self.settings_col.find_one({"_id": "autoform_memory"}, {"_id": 0, "value": 1, "updated_at": 1})
        if not doc or not isinstance(doc.get("value"), dict):
            return {"profile": {}, "learnedFields": [], "updated_at": ""}
        val = doc["value"]
        return {
            "profile": val.get("profile") if isinstance(val.get("profile"), dict) else {},
            "learnedFields": val.get("learnedFields") if isinstance(val.get("learnedFields"), list) else [],
            "updated_at": doc.get("updated_at", ""),
        }

    def save_autoform_memory(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist AutoForm memory JSON into MongoDB settings."""
        now = _utc_now()
        clean = {
            "profile": payload.get("profile") if isinstance(payload.get("profile"), dict) else {},
            "learnedFields": payload.get("learnedFields") if isinstance(payload.get("learnedFields"), list) else [],
        }
        self.settings_col.update_one(
            {"_id": "autoform_memory"},
            {"$set": {"value": clean, "updated_at": now}},
            upsert=True,
        )
        return {**clean, "updated_at": now}

    def get_run_state(self) -> dict[str, Any] | None:
        """Return persisted run_state from MongoDB settings if present."""
        doc = self.settings_col.find_one({"_id": "run_state"}, {"_id": 0, "value": 1})
        if not doc or not isinstance(doc.get("value"), dict):
            return None
        return doc["value"]

    def save_run_state(self, state: dict[str, Any]) -> None:
        """Persist run_state JSON into MongoDB settings."""
        self.settings_col.update_one(
            {"_id": "run_state"},
            {"$set": {"value": state, "updated_at": _utc_now()}},
            upsert=True,
        )

    def rescore_jobs(self, profile: dict[str, Any], scorer: Any, ai_evaluator: Any = None) -> int:
        """Recompute keyword scores (and optionally AI evaluation on open jobs)."""
        from pymongo import UpdateOne

        docs = list(self.jobs_col.find({}, {"_id": 0}))
        if not docs:
            return 0

        recs: list[tuple[dict[str, Any], JobRecord]] = []
        for doc in docs:
            rec = JobRecord(
                source=doc.get("source", ""),
                company=doc.get("company", ""),
                title=doc.get("title", ""),
                location=doc.get("location", ""),
                url=doc.get("url", ""),
                description=doc.get("description", "") or "",
                posted_at=doc.get("posted_at", "") or "",
            )
            scorer(rec, profile)
            recs.append((doc, rec))

        min_kw = int(profile.get("preferences", {}).get("min_match_score", 30))
        if ai_evaluator is not None:
            unevaluated = [
                rec for doc, rec in recs
                if doc.get("status") in ("new", "shortlisted")
                and rec.keyword_score >= min_kw
                and not doc.get("ai_evaluated", False)
            ]
            open_recs = unevaluated or [
                rec for doc, rec in recs
                if doc.get("status") in ("new", "shortlisted") and rec.keyword_score >= min_kw
            ]
            ai_evaluator(open_recs, profile)

        ai_min_accept = int(profile.get("preferences", {}).get("ai_min_accept_score", 50))
        now = _utc_now()
        ops: list[Any] = []
        seen_ops: list[Any] = []
        delete_uids: list[str] = []
        for doc, rec in recs:
            if doc.get("status") == "new" and rec.keyword_score < min_kw:
                seen_ops.append(
                    UpdateOne(
                        {"uid": doc["uid"]},
                        {
                            "$set": {
                                "uid": doc["uid"],
                                "filter_status": "not_matched",
                                "ai_score": doc.get("ai_score"),
                                "title": rec.title[:180],
                                "company": rec.company[:120],
                                "url": rec.url[:500],
                                "seen_at": now,
                            }
                        },
                        upsert=True,
                    )
                )
                delete_uids.append(doc["uid"])
                continue
            prev_ai_score = doc.get("ai_score")
            if (
                doc.get("status") == "new"
                and doc.get("ai_evaluated", False)
                and not rec.ai_evaluated
                and prev_ai_score is not None
                and int(prev_ai_score) < ai_min_accept
            ):
                seen_ops.append(
                    UpdateOne(
                        {"uid": doc["uid"]},
                        {
                            "$set": {
                                "uid": doc["uid"],
                                "filter_status": "not_matched",
                                "ai_score": int(prev_ai_score),
                                "title": rec.title[:180],
                                "company": rec.company[:120],
                                "url": rec.url[:500],
                                "seen_at": now,
                            }
                        },
                        upsert=True,
                    )
                )
                delete_uids.append(doc["uid"])
                continue
            if rec.ai_evaluated and rec.ai_score is not None and rec.ai_score < ai_min_accept:
                seen_ops.append(
                    UpdateOne(
                        {"uid": doc["uid"]},
                        {
                            "$set": {
                                "uid": doc["uid"],
                                "filter_status": "not_matched",
                                "ai_score": rec.ai_score,
                                "title": rec.title[:180],
                                "company": rec.company[:120],
                                "url": rec.url[:500],
                                "seen_at": now,
                            }
                        },
                        upsert=True,
                    )
                )
                delete_uids.append(doc["uid"])
                continue
            set_doc: dict[str, Any] = {
                "keyword_score": rec.keyword_score,
                "location_tier": rec.location_tier,
                "matched_skills": ", ".join(rec.matched_skills),
            }
            if rec.ai_evaluated:
                set_doc.update(
                    {
                        "score": rec.score,
                        "ai_score": rec.ai_score,
                        "ai_reason": rec.ai_reason,
                        "ai_pitch": rec.ai_pitch,
                        "ai_evaluated": True,
                        "filter_status": "filtered",
                    }
                )
            elif not doc.get("ai_evaluated", False):
                set_doc["score"] = rec.score

            ops.append(UpdateOne({"uid": doc["uid"]}, {"$set": set_doc}))
        if seen_ops:
            self.seen_col.bulk_write(seen_ops, ordered=False)
        if delete_uids:
            self.jobs_col.delete_many({"uid": {"$in": delete_uids}})
        if ops:
            self.jobs_col.bulk_write(ops, ordered=False)
        return len(ops) + len(delete_uids)

    def close(self) -> None:
        """Keep pooled MongoClient open across requests."""
        return None


def default_profile() -> dict[str, Any]:
    """Minimal fallback profile template if no profile JSON exists anywhere."""
    return {
        "candidate": {
            "name": "Candidate",
            "headline": "",
            "email": "",
            "phone": "",
            "current_location": "",
            "current_company": "",
            "years_of_experience": 0,
            "education": "",
            "summary": "",
        },
        "preferences": {
            "location_priority": [
                {"label": "Remote", "keywords": ["remote", "work from home", "wfh"], "bonus": 30},
                {"label": "India / Global", "keywords": ["india"], "bonus": 5},
            ],
            "target_roles": [],
            "min_match_score": 30,
        },
        "skills": {
            "primary": {"weight": 10, "keywords": []},
        },
        "target_companies": [],
    }


def load_profile(base_dir: Path, store: JobStore | MongoJobStore | None = None) -> tuple[dict[str, Any], str]:
    """Load profile from DB -> PROFILE_JSON env -> /etc/secrets/profile.json -> config/profile.json -> default."""
    if store is not None:
        stored = store.get_profile()
        if stored:
            return stored, store.backend_name

    env_raw = os.getenv("PROFILE_JSON", "").strip()
    if env_raw:
        return json.loads(env_raw), "env"

    secret_path = Path("/etc/secrets/profile.json")
    if secret_path.exists():
        return json.loads(secret_path.read_text(encoding="utf-8")), "secret_file"

    local_path = base_dir / "config" / "profile.json"
    if local_path.exists():
        return json.loads(local_path.read_text(encoding="utf-8")), "local_file"

    return default_profile(), "default"


def create_job_store(db_path: Path | None = None) -> JobStore | MongoJobStore:
    """Instantiate MongoJobStore when MONGODB_URI is configured, else local SQLite JobStore."""
    try:
        from dotenv import load_dotenv

        load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    except ImportError:
        pass
    mongo_uri = os.getenv("MONGODB_URI", "").strip()
    if mongo_uri:
        db_name = os.getenv("MONGODB_DB", "job_hunter").strip() or "job_hunter"
        return MongoJobStore(uri=mongo_uri, db_name=db_name)
    return JobStore(db_path or Path("data/jobs.db"))
