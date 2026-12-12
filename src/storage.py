"""Dual SQLite and MongoDB persistence plus CSV tracker export."""

import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from .models import JobRecord

CSV_HEADERS = [
    "uid", "status", "score", "location_tier", "company", "title", "location",
    "source", "matched_skills", "url", "posted_at", "first_seen_at", "applied_at", "notes",
]

_MONGO_CLIENTS: dict[tuple[str, str], Any] = {}
_MONGO_INDEXED: set[tuple[str, str]] = set()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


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
                matched_skills TEXT NOT NULL,
                description TEXT,
                posted_at TEXT,
                status TEXT NOT NULL DEFAULT 'new',
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                applied_at TEXT,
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
            """
        )
        self.conn.commit()

    def upsert_jobs(self, jobs: list[JobRecord], min_score: int) -> tuple[list[JobRecord], int]:
        """Insert new qualifying jobs and refresh last_seen_at for existing ones."""
        now = _utc_now()
        newly_added: list[JobRecord] = []
        updated_count = 0

        for job in jobs:
            if job.score < min_score:
                continue
            existing = self.conn.execute(
                "SELECT uid, status FROM jobs WHERE uid = ?", (job.uid,)
            ).fetchone()
            skills_str = ", ".join(job.matched_skills)
            if existing is None:
                self.conn.execute(
                    """
                    INSERT INTO jobs (
                        uid, source, company, title, location, location_tier,
                        url, score, matched_skills, description, posted_at,
                        status, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
                    """,
                    (
                        job.uid, job.source, job.company, job.title, job.location,
                        job.location_tier, job.url, job.score, skills_str,
                        job.description, job.posted_at, now, now,
                    ),
                )
                newly_added.append(job)
            else:
                self.conn.execute(
                    """
                    UPDATE jobs
                    SET score = ?, matched_skills = ?, location_tier = ?, last_seen_at = ?
                    WHERE uid = ?
                    """,
                    (job.score, skills_str, job.location_tier, now, job.uid),
                )
                updated_count += 1

        self.conn.commit()
        return newly_added, updated_count

    def record_run(self, total_fetched: int, new_matched: int, errors: list[str]) -> None:
        """Log summary telemetry for a daily run."""
        self.conn.execute(
            "INSERT INTO runs (ran_at, total_fetched, new_matched, errors) VALUES (?, ?, ?, ?)",
            (_utc_now(), total_fetched, new_matched, " | ".join(errors)),
        )
        self.conn.commit()

    def get_open_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch top unapplied ('new' or 'shortlisted') jobs ordered by score."""
        rows = self.conn.execute(
            """
            SELECT * FROM jobs
            WHERE status IN ('new', 'shortlisted')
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
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query jobs with status, location tier, and keyword filters."""
        clauses: list[str] = []
        params: list[Any] = []

        if status == "open":
            clauses.append("status IN ('new', 'shortlisted')")
        elif status and status != "all":
            clauses.append("status = ?")
            params.append(status)

        if tier and tier != "all":
            clauses.append("location_tier = ?")
            params.append(tier)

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

    def get_stats(self) -> dict[str, Any]:
        """Return summary counts and latest run metadata."""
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
            """
        ).fetchone()
        last_run = self.conn.execute(
            "SELECT ran_at, total_fetched, new_matched, errors FROM runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "total": int((row["total"] if row else 0) or 0),
            "open": int((row["open_count"] if row else 0) or 0),
            "applied": int((row["applied_count"] if row else 0) or 0),
            "skipped": int((row["skipped_count"] if row else 0) or 0),
            "remote_open": int((row["remote_open"] if row else 0) or 0),
            "kolkata_open": int((row["kolkata_open"] if row else 0) or 0),
            "last_run": dict(last_run) if last_run else None,
        }

    def update_status(self, uid: str, status: str, notes: str = "") -> bool:
        """Update job application status ('new', 'shortlisted', 'applied', 'skipped')."""
        applied_at = _utc_now() if status == "applied" else None
        cur = self.conn.execute(
            """
            UPDATE jobs
            SET status = ?,
                applied_at = CASE WHEN ? = 'applied' THEN COALESCE(applied_at, ?) ELSE applied_at END,
                notes = CASE WHEN ? != '' THEN ? ELSE notes END
            WHERE uid = ?
            """,
            (status, status, applied_at, notes, notes, uid),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def export_rows(self) -> list[dict[str, Any]]:
        """Return all tracked jobs ordered for CSV export."""
        rows = self.conn.execute(
            """
            SELECT uid, status, score, location_tier, company, title, location,
                   source, matched_skills, url, posted_at, first_seen_at, applied_at, notes
            FROM jobs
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

    def rescore_jobs(self, profile: dict[str, Any], scorer: Any) -> int:
        """Recompute scores, location_tier, and matched_skills for stored jobs."""
        rows = self.conn.execute("SELECT * FROM jobs").fetchall()
        updated = 0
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
            scored = scorer(rec, profile)
            self.conn.execute(
                "UPDATE jobs SET score = ?, location_tier = ?, matched_skills = ? WHERE uid = ?",
                (scored.score, scored.location_tier, ", ".join(scored.matched_skills), row["uid"]),
            )
            updated += 1
        self.conn.commit()
        return updated

    def close(self) -> None:
        self.conn.close()


class MongoJobStore:
    """MongoDB Atlas-backed store for persistent cloud/mobile job tracking."""

    backend_name = "mongodb"

    def __init__(self, uri: str, db_name: str = "job_hunter") -> None:
        from pymongo import ASCENDING, DESCENDING, MongoClient

        key = (uri, db_name)
        client = _MONGO_CLIENTS.get(key)
        if client is None:
            client = MongoClient(uri, serverSelectionTimeoutMS=10000)
            _MONGO_CLIENTS[key] = client
        self.client = client
        self.db = client[db_name]
        self.jobs_col = self.db["jobs"]
        self.runs_col = self.db["runs"]
        self.settings_col = self.db["settings"]

        if key not in _MONGO_INDEXED:
            self.jobs_col.create_index([("uid", ASCENDING)], unique=True)
            self.jobs_col.create_index([("status", ASCENDING), ("score", DESCENDING)])
            self.runs_col.create_index([("ran_at", DESCENDING)])
            _MONGO_INDEXED.add(key)

    def upsert_jobs(self, jobs: list[JobRecord], min_score: int) -> tuple[list[JobRecord], int]:
        """Bulk insert new qualifying jobs and refresh scores/timestamps for existing ones."""
        from pymongo import InsertOne, UpdateOne

        qualifying = [j for j in jobs if j.score >= min_score]
        if not qualifying:
            return [], 0

        uids = [j.uid for j in qualifying]
        existing_uids = {
            doc["uid"]
            for doc in self.jobs_col.find({"uid": {"$in": uids}}, {"_id": 0, "uid": 1})
        }

        now = _utc_now()
        ops: list[Any] = []
        newly_added: list[JobRecord] = []
        updated_count = 0
        seen_batch: set[str] = set()

        for job in qualifying:
            if job.uid in seen_batch:
                continue
            seen_batch.add(job.uid)
            skills_str = ", ".join(job.matched_skills)

            if job.uid not in existing_uids:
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
                            "matched_skills": skills_str,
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
                newly_added.append(job)
            else:
                ops.append(
                    UpdateOne(
                        {"uid": job.uid},
                        {
                            "$set": {
                                "score": job.score,
                                "matched_skills": skills_str,
                                "location_tier": job.location_tier,
                                "last_seen_at": now,
                            }
                        },
                    )
                )
                updated_count += 1

        if ops:
            self.jobs_col.bulk_write(ops, ordered=False)
        return newly_added, updated_count

    def record_run(self, total_fetched: int, new_matched: int, errors: list[str]) -> None:
        """Log summary telemetry for a daily run."""
        self.runs_col.insert_one(
            {
                "ran_at": _utc_now(),
                "total_fetched": total_fetched,
                "new_matched": new_matched,
                "errors": " | ".join(errors),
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
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query jobs with status, location tier, and keyword filters."""
        from pymongo import DESCENDING

        filt: dict[str, Any] = {}
        if status == "open":
            filt["status"] = {"$in": ["new", "shortlisted"]}
        elif status and status != "all":
            filt["status"] = status

        if tier and tier != "all":
            filt["location_tier"] = tier

        if query:
            rx = {"$regex": re.escape(query.strip()), "$options": "i"}
            filt["$or"] = [
                {"title": rx},
                {"company": rx},
                {"location": rx},
                {"matched_skills": rx},
            ]

        cursor = (
            self.jobs_col.find(filt, {"_id": 0})
            .sort([("score", DESCENDING), ("first_seen_at", DESCENDING)])
            .limit(limit)
        )
        return list(cursor)

    def get_stats(self) -> dict[str, Any]:
        """Return summary counts and latest run metadata."""
        from pymongo import DESCENDING

        total = self.jobs_col.count_documents({})
        open_count = self.jobs_col.count_documents({"status": {"$in": ["new", "shortlisted"]}})
        applied_count = self.jobs_col.count_documents({"status": "applied"})
        skipped_count = self.jobs_col.count_documents({"status": "skipped"})
        remote_open = self.jobs_col.count_documents(
            {"status": {"$in": ["new", "shortlisted"]}, "location_tier": "Remote"}
        )
        kolkata_open = self.jobs_col.count_documents(
            {"status": {"$in": ["new", "shortlisted"]}, "location_tier": "Kolkata"}
        )
        last_run = self.runs_col.find_one({}, {"_id": 0}, sort=[("ran_at", DESCENDING)])
        return {
            "total": int(total),
            "open": int(open_count),
            "applied": int(applied_count),
            "skipped": int(skipped_count),
            "remote_open": int(remote_open),
            "kolkata_open": int(kolkata_open),
            "last_run": last_run,
        }

    def update_status(self, uid: str, status: str, notes: str = "") -> bool:
        """Update job application status ('new', 'shortlisted', 'applied', 'skipped')."""
        set_fields: dict[str, Any] = {"status": status}
        if notes:
            set_fields["notes"] = notes

        existing = self.jobs_col.find_one({"uid": uid}, {"_id": 0, "applied_at": 1})
        if existing is None:
            return False
        if status == "applied" and not existing.get("applied_at"):
            set_fields["applied_at"] = _utc_now()

        self.jobs_col.update_one({"uid": uid}, {"$set": set_fields})
        return True

    def export_rows(self) -> list[dict[str, Any]]:
        """Return all tracked jobs ordered for CSV export."""
        from pymongo import DESCENDING

        status_rank = {"new": 0, "shortlisted": 1, "applied": 2}
        docs = list(self.jobs_col.find({}, {"_id": 0}).sort([("score", DESCENDING)]))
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

    def rescore_jobs(self, profile: dict[str, Any], scorer: Any) -> int:
        """Recompute scores, location_tier, and matched_skills for stored jobs."""
        from pymongo import UpdateOne

        docs = list(self.jobs_col.find({}, {"_id": 0}))
        if not docs:
            return 0
        ops: list[Any] = []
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
            scored = scorer(rec, profile)
            ops.append(
                UpdateOne(
                    {"uid": doc["uid"]},
                    {
                        "$set": {
                            "score": scored.score,
                            "location_tier": scored.location_tier,
                            "matched_skills": ", ".join(scored.matched_skills),
                        }
                    },
                )
            )
        if ops:
            self.jobs_col.bulk_write(ops, ordered=False)
        return len(ops)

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
