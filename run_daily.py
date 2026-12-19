"""Job discovery, keyword filtering, staging ('not_filtered'), and optional AI matching."""

import argparse
import json
import logging
import os
from pathlib import Path

from src.pipeline import run_fetch_and_stage, run_job_pipeline
from src.reporter import write_daily_report
from src.storage import create_job_store, load_profile

BASE_DIR = Path(__file__).resolve().parent


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run job discovery & filtering pipeline.")
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="Fetch, keyword-filter, deduplicate, and stage new jobs as 'not_filtered' without calling AI.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    sources = load_json(BASE_DIR / "config" / "sources.json")
    mode = "github_actions" if os.getenv("GITHUB_ACTIONS") == "true" else "local"
    store = create_job_store(BASE_DIR / "data" / "jobs.db")
    try:
        profile, prof_source = load_profile(BASE_DIR, store)
        logging.info("Loaded profile from %s; storage backend=%s", prof_source, store.backend_name)
        try:
            if args.fetch_only:
                result = run_fetch_and_stage(store, profile, sources, mode=mode)
            else:
                result = run_job_pipeline(store, profile, sources, mode=mode)
        except Exception as exc:
            if hasattr(store, "save_run_state"):
                store.save_run_state(
                    {
                        "running": False,
                        "mode": mode,
                        "stage": "failed",
                        "error_message": str(exc),
                    }
                )
            raise
        open_jobs = store.get_open_jobs(limit=50)
        if not os.getenv("GITHUB_ACTIONS"):
            store.export_csv(BASE_DIR / "data" / "jobs_tracker.csv")
    finally:
        store.close()

    raw_jobs = result["raw_jobs"]
    errors = result["errors"]

    if args.fetch_only:
        print(
            f"Fetch & stage complete: fetched={len(raw_jobs)}, "
            f"staged_not_filtered={result['staged_unfiltered']}, "
            f"refreshed={result['refreshed']}, errors={len(errors)}"
        )
        return

    new_jobs = result["new_jobs"]
    updated_count = result["refreshed"]

    if not os.getenv("GITHUB_ACTIONS"):
        report_path = write_daily_report(
            reports_dir=BASE_DIR / "reports",
            profile=profile,
            total_fetched=len(raw_jobs),
            new_jobs=new_jobs,
            open_jobs=open_jobs,
            errors=errors,
        )
        print(f"Report: {report_path}")
        print(f"Tracker CSV: {BASE_DIR / 'data' / 'jobs_tracker.csv'}")

    print(
        f"Fetch complete: fetched={len(raw_jobs)}, "
        f"ai_qualified={len(new_jobs)}, ai_rejected={result['ai_rejected']}, "
        f"refreshed={updated_count}, ai_evaluated={result['ai_evaluated']}, "
        f"open_queue={len(open_jobs)}, errors={len(errors)}"
    )


if __name__ == "__main__":
    main()
