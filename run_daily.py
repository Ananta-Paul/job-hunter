"""Daily job discovery, skill scoring, persistence, and reporting entrypoint."""

import json
import logging
from pathlib import Path

from src.fetchers import fetch_all
from src.matcher import score_job
from src.reporter import write_daily_report
from src.storage import create_job_store, load_profile

BASE_DIR = Path(__file__).resolve().parent


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    sources = load_json(BASE_DIR / "config" / "sources.json")
    raw_jobs, errors = fetch_all(sources)

    store = create_job_store(BASE_DIR / "data" / "jobs.db")
    try:
        profile, _ = load_profile(BASE_DIR, store)
        min_score = int(profile.get("preferences", {}).get("min_match_score", 20))
        scored_jobs = [score_job(job, profile) for job in raw_jobs]
        new_jobs, updated_count = store.upsert_jobs(scored_jobs, min_score=min_score)
        store.record_run(len(raw_jobs), len(new_jobs), errors)
        open_jobs = store.get_open_jobs(limit=50)
        store.export_csv(BASE_DIR / "data" / "jobs_tracker.csv")
    finally:
        store.close()

    report_path = write_daily_report(
        reports_dir=BASE_DIR / "reports",
        profile=profile,
        total_fetched=len(raw_jobs),
        new_jobs=new_jobs,
        open_jobs=open_jobs,
        errors=errors,
    )

    print(
        f"Daily fetch complete: fetched={len(raw_jobs)}, "
        f"new_matches={len(new_jobs)}, refreshed={updated_count}, "
        f"open_queue={len(open_jobs)}, errors={len(errors)}"
    )
    print(f"Report: {report_path}")
    print(f"Tracker CSV: {BASE_DIR / 'data' / 'jobs_tracker.csv'}")


if __name__ == "__main__":
    main()
