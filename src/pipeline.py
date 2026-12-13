"""Shared 4-stage job pipeline: fetch -> keyword filter -> DB deduplication -> Gemini AI match."""

from typing import Any

from .ai_matcher import evaluate_jobs_with_ai
from .fetchers import fetch_all
from .matcher import score_job
from .models import JobRecord


def run_job_pipeline(
    store: Any,
    profile: dict[str, Any],
    sources: dict[str, Any],
) -> dict[str, Any]:
    """Execute fetch, keyword scoring, DB uniqueness check, Gemini AI scoring, and persistence."""
    prefs = profile.get("preferences", {})
    min_score = int(prefs.get("min_match_score", 30))
    ai_min_score = int(prefs.get("ai_min_score", min_score))
    ai_min_accept_score = int(prefs.get("ai_min_accept_score", 50))
    ai_max_jobs = int(prefs.get("ai_max_jobs_per_run", 120))

    # 1. Fetch all jobs from configured APIs/portals
    raw_jobs, errors = fetch_all(sources)

    # 2. Pre-score & filter using profile matchers
    scored_jobs = [score_job(job, profile) for job in raw_jobs]
    qualifying = [j for j in scored_jobs if j.keyword_score >= min_score]

    # 3. Check uniqueness in MongoDB / SQLite (jobs + seen_uids) before spending AI quota
    existing_uids = store.get_existing_uids([j.uid for j in qualifying])
    brand_new_for_ai = [
        j for j in qualifying
        if j.uid not in existing_uids and j.keyword_score >= ai_min_score
    ]

    # 4. Run Gemini AI evaluation only on brand-new qualifying jobs
    ai_evaluated = 0
    if brand_new_for_ai:
        _, ai_evaluated, ai_errors = evaluate_jobs_with_ai(
            brand_new_for_ai,
            profile,
            max_jobs=ai_max_jobs,
        )
        errors.extend(ai_errors)

    ai_rejected = sum(
        1 for j in brand_new_for_ai
        if j.ai_evaluated and j.ai_score is not None and j.ai_score < ai_min_accept_score
    )

    new_jobs, refreshed = store.upsert_jobs(
        qualifying, min_score=min_score, ai_min_accept_score=ai_min_accept_score
    )
    store.record_run(len(raw_jobs), len(new_jobs), errors)

    return {
        "raw_jobs": raw_jobs,
        "new_jobs": new_jobs,
        "refreshed": refreshed,
        "ai_candidates": len(brand_new_for_ai),
        "ai_evaluated": ai_evaluated,
        "ai_rejected": ai_rejected,
        "errors": errors,
    }


def make_ai_rescore_fn(max_jobs: int = 120):
    """Build an evaluator callback for re-scoring open jobs via Gemini AI."""

    def _eval(jobs: list[JobRecord], profile: dict[str, Any]) -> None:
        evaluate_jobs_with_ai(jobs, profile, max_jobs=max_jobs)

    return _eval
