"""Daily job discovery, skill scoring, persistence, and reporting entrypoint."""

import json
import logging
from pathlib import Path

from src.pipeline import run_job_pipeline
from src.reporter import write_daily_report
from src.storage import create_job_store, load_profile

BASE_DIR = Path(__file__).resolve().parent


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    sources = load_json(BASE_DIR / "config" / "sources.json")
    store = create_job_store(BASE_DIR / "data" / "jobs.db")
    try:
        profile, _ = load_profile(BASE_DIR, store)
        result = run_job_pipeline(store, profile, sources)
        open_jobs = store.get_open_jobs(limit=50)
        store.export_csv(BASE_DIR / "data" / "jobs_tracker.csv")
    finally:
        store.close()

    raw_jobs = result["raw_jobs"]
    new_jobs = result["new_jobs"]
    updated_count = result["refreshed"]
    errors = result["errors"]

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
        f"ai_evaluated={result['ai_evaluated']}, open_queue={len(open_jobs)}, errors={len(errors)}"
    )
    print(f"Report: {report_path}")
    print(f"Tracker CSV: {BASE_DIR / 'data' / 'jobs_tracker.csv'}")


if __name__ == "__main__":
    main()
