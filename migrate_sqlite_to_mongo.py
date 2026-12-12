"""One-time migration utility: copy local SQLite data/jobs.db into MongoDB Atlas."""

import os
from pathlib import Path
from dotenv import load_dotenv

from src.storage import JobStore, MongoJobStore

BASE_DIR = Path(__file__).resolve().parent


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    uri = os.getenv("MONGODB_URI", "").strip()
    if not uri:
        raise SystemExit("Set MONGODB_URI in your environment or .env file first.")

    db_name = os.getenv("MONGODB_DB", "job_hunter").strip() or "job_hunter"
    sqlite_path = BASE_DIR / "data" / "jobs.db"
    if not sqlite_path.exists():
        raise SystemExit(f"No local SQLite database found at {sqlite_path}")

    sql_store = JobStore(sqlite_path)
    mongo_store = MongoJobStore(uri=uri, db_name=db_name)
    try:
        rows = sql_store.conn.execute("SELECT * FROM jobs").fetchall()
        migrated = 0
        for r in rows:
            doc = dict(r)
            mongo_store.jobs_col.update_one(
                {"uid": doc["uid"]},
                {"$setOnInsert": doc},
                upsert=True,
            )
            migrated += 1

        runs = sql_store.conn.execute("SELECT ran_at, total_fetched, new_matched, errors FROM runs").fetchall()
        for run in runs:
            rdict = dict(run)
            if not mongo_store.runs_col.find_one({"ran_at": rdict["ran_at"]}):
                mongo_store.runs_col.insert_one(rdict)

        sql_profile = sql_store.get_profile()
        if sql_profile:
            mongo_store.save_profile(sql_profile)
        elif (BASE_DIR / "config" / "profile.json").exists() and not mongo_store.get_profile():
            import json
            mongo_store.save_profile(json.loads((BASE_DIR / "config" / "profile.json").read_text(encoding="utf-8")))

        print(f"Migrated {migrated} jobs, {len(runs)} runs, and profile into MongoDB '{db_name}'.")
    finally:
        sql_store.close()
        mongo_store.close()


if __name__ == "__main__":
    main()
