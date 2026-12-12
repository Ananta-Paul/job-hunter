"""Merge externally discovered jobs (e.g., from web search) into the tracker."""

import argparse
import json
from pathlib import Path

from src.matcher import score_job
from src.models import JobRecord
from src.reporter import write_daily_report
from src.storage import create_job_store, load_profile

BASE_DIR = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge JSON job list into jobs.db and refresh reports.")
    parser.add_argument("json_file", help="Path to JSON array of {source, company, title, location, url, description}")
    args = parser.parse_args()

    items = json.loads(Path(args.json_file).read_text(encoding="utf-8"))

    store = create_job_store(BASE_DIR / "data" / "jobs.db")
    try:
        profile, _ = load_profile(BASE_DIR, store)
        min_score = int(profile.get("preferences", {}).get("min_match_score", 20))
        records = []
        for item in items:
            if not item.get("title") or not item.get("url"):
                continue
            rec = JobRecord(
                source=item.get("source", "Web Search"),
                company=item.get("company", "Unknown"),
                title=item["title"],
                location=item.get("location", "India / Remote"),
                url=item["url"],
                description=item.get("description", ""),
                posted_at=item.get("posted_at", ""),
            )
            records.append(score_job(rec, profile))

        new_jobs, updated_count = store.upsert_jobs(records, min_score=min_score)
        open_jobs = store.get_open_jobs(limit=50)
        store.export_csv(BASE_DIR / "data" / "jobs_tracker.csv")
    finally:
        store.close()

    report_path = write_daily_report(
        reports_dir=BASE_DIR / "reports",
        profile=profile,
        total_fetched=len(records),
        new_jobs=new_jobs,
        open_jobs=open_jobs,
        errors=[],
    )
    print(f"Merged web jobs: input={len(records)}, new_matches={len(new_jobs)}, refreshed={updated_count}")
    print(f"Updated report: {report_path}")


if __name__ == "__main__":
    main()
