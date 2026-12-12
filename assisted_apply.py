"""Interactive assisted-apply helper: opens shortlisted links and tracks status."""

import argparse
import json
from pathlib import Path
import webbrowser

from src.storage import create_job_store, load_profile

BASE_DIR = Path(__file__).resolve().parent


def print_candidate_card(profile: dict) -> None:
    cand = profile.get("candidate", {})
    print("\n--- Quick Copy-Paste Candidate Info ---")
    print(f"Name       : {cand.get('name')}")
    print(f"Email      : {cand.get('email')}")
    print(f"Phone      : {cand.get('phone')}")
    print(f"Location   : {cand.get('current_location')}")
    print(f"Experience : {cand.get('years_of_experience')} years ({cand.get('current_company')})")
    print(f"Summary    : {cand.get('summary')}")
    print("---------------------------------------\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Review shortlisted jobs and apply with browser assistance.")
    parser.add_argument("--limit", type=int, default=20, help="Max open jobs to display")
    parser.add_argument("--filter", default="", help="Optional keyword filter on title/company/skills")
    args = parser.parse_args()

    store = create_job_store(BASE_DIR / "data" / "jobs.db")
    try:
        profile, _ = load_profile(BASE_DIR, store)
        jobs = store.get_open_jobs(limit=100)
        if args.filter:
            q = args.filter.lower()
            jobs = [
                j for j in jobs
                if q in j["title"].lower()
                or q in j["company"].lower()
                or q in (j["matched_skills"] or "").lower()
            ]
        jobs = jobs[: args.limit]
        if not jobs:
            print("No matching open jobs in queue. Run run_daily.py first.")
            return

        print_candidate_card(profile)
        for idx, job in enumerate(jobs, start=1):
            print(f"[{idx}/{len(jobs)}] Score={job['score']} | {job['location_tier']} | {job['company']} — {job['title']}")
            print(f"   Location: {job['location']} | Skills: {job['matched_skills']}")
            print(f"   URL: {job['url']}")

            while True:
                choice = input("Action ([o]pen browser, [a]pplied, [s]kip, [n]ext, [q]uit): ").strip().lower()
                if choice == "o":
                    webbrowser.open(job["url"])
                elif choice == "a":
                    note = input("Optional note (Enter to skip): ").strip()
                    store.update_status(job["uid"], "applied", note)
                    store.export_csv(BASE_DIR / "data" / "jobs_tracker.csv")
                    print("Marked as APPLIED.\n")
                    break
                elif choice == "s":
                    note = input("Optional reason (Enter to skip): ").strip()
                    store.update_status(job["uid"], "skipped", note)
                    store.export_csv(BASE_DIR / "data" / "jobs_tracker.csv")
                    print("Marked as SKIPPED.\n")
                    break
                elif choice in ("n", ""):
                    print()
                    break
                elif choice == "q":
                    print("Exiting assisted apply.")
                    return
    finally:
        store.close()


if __name__ == "__main__":
    main()
