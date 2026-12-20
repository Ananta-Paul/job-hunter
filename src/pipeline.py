"""Two-phase job pipeline:
Phase 1 (fetch & stage): fetch -> keyword filter -> dedup -> store as 'not_filtered'.
Phase 2 (AI filter): evaluate 'not_filtered' jobs -> 'filtered' (>=50) or 'not_matched' (<50 in seen_uids).
"""

from datetime import datetime, timezone
from typing import Any

from .ai_matcher import evaluate_jobs_with_ai
from .fetchers import fetch_all
from .matcher import score_job
from .models import JobRecord


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _safe_save_state(store: Any, state: dict[str, Any]) -> None:
    if hasattr(store, "save_run_state"):
        store.save_run_state(state)


def run_fetch_and_stage(
    store: Any,
    profile: dict[str, Any],
    sources: dict[str, Any],
    *,
    mode: str = "local",
    started_at: str | None = None,
    finalize_state: bool = True,
) -> dict[str, Any]:
    """Phase 1: Fetch all jobs, keyword-filter, deduplicate, and stage new ones as 'not_filtered'."""
    prefs = profile.get("preferences", {})
    min_score = int(prefs.get("min_match_score", 30))
    ai_min_accept_score = int(prefs.get("ai_min_accept_score", 50))
    started = started_at or _utc_now()

    _safe_save_state(
        store,
        {
            "running": True,
            "mode": mode,
            "stage": "fetching",
            "started_at": started,
            "finished_at": None,
            "fetched": 0,
            "new_matches": 0,
            "staged_unfiltered": 0,
            "refreshed": 0,
            "ai_evaluated": 0,
            "ai_rejected": 0,
            "errors": [],
            "error_message": None,
        },
    )

    raw_jobs, errors = fetch_all(sources, source_counts_out=(sc := {}))
    if hasattr(store, "purge_expired_skipped"):
        store.purge_expired_skipped(days=7)
    if not sc and raw_jobs:
        for job in raw_jobs:
            sc[job.source] = sc.get(job.source, 0) + 1
    scored_jobs = [score_job(job, profile) for job in raw_jobs]
    qualifying = [j for j in scored_jobs if j.keyword_score >= min_score]

    existing_finalized = store.get_existing_uids([j.uid for j in qualifying], include_unfiltered=False)
    fresh_candidates = [j for j in qualifying if j.uid not in existing_finalized]
    existing_to_refresh = [j for j in qualifying if j.uid in existing_finalized]

    existing_unfiltered = (
        store.get_existing_uids([j.uid for j in fresh_candidates], include_unfiltered=True)
        if fresh_candidates
        else set()
    )
    newly_staged_count = sum(1 for j in fresh_candidates if j.uid not in existing_unfiltered)

    for j in fresh_candidates:
        j.filter_status = "not_filtered"

    if fresh_candidates or existing_to_refresh:
        _, refreshed = store.upsert_jobs(
            fresh_candidates + existing_to_refresh,
            min_score=min_score,
            ai_min_accept_score=ai_min_accept_score,
        )
    else:
        refreshed = 0

    if finalize_state:
        store.record_run(len(raw_jobs), 0, errors, source_counts=sc)
        _safe_save_state(
            store,
            {
                "running": False,
                "mode": mode,
                "stage": "fetched_pending_ai",
                "started_at": started,
                "finished_at": _utc_now(),
                "fetched": len(raw_jobs),
                "new_matches": 0,
                "staged_unfiltered": newly_staged_count,
                "refreshed": refreshed,
                "ai_evaluated": 0,
                "ai_rejected": 0,
                "source_counts": sc,
                "errors": errors,
                "error_message": None,
            },
        )

    return {
        "raw_jobs": raw_jobs,
        "fresh_candidates": fresh_candidates,
        "staged_unfiltered": newly_staged_count,
        "refreshed": refreshed,
        "source_counts": sc,
        "errors": errors,
        "started_at": started,
    }


def apply_ai_evaluations(
    store: Any,
    profile: dict[str, Any],
    jobs: list[JobRecord],
) -> dict[str, Any]:
    """Persist evaluated JobRecords: >= ai_min_accept_score -> 'filtered', else 'not_matched'."""
    prefs = profile.get("preferences", {})
    min_score = int(prefs.get("min_match_score", 30))
    ai_min_accept_score = int(prefs.get("ai_min_accept_score", 50))

    evaluated_jobs = [j for j in jobs if j.ai_evaluated]
    ai_rejected = sum(
        1 for j in evaluated_jobs
        if j.ai_score is not None and j.ai_score < ai_min_accept_score
    )
    if evaluated_jobs:
        new_jobs, _ = store.upsert_jobs(
            evaluated_jobs,
            min_score=min_score,
            ai_min_accept_score=ai_min_accept_score,
        )
    else:
        new_jobs = []
    return {
        "qualified": new_jobs,
        "ai_evaluated": len(evaluated_jobs),
        "ai_rejected": ai_rejected,
    }


def run_ai_filter_pending(
    store: Any,
    profile: dict[str, Any],
    *,
    mode: str = "backend_ai",
    started_at: str | None = None,
    max_jobs: int | None = None,
) -> dict[str, Any]:
    """Phase 2: Evaluate stored 'not_filtered' jobs with Gemini AI and transition statuses."""
    prefs = profile.get("preferences", {})
    ai_min_score = int(prefs.get("ai_min_score", prefs.get("min_match_score", 30)))
    ai_max = max_jobs or int(prefs.get("ai_max_jobs_per_run", 120))
    started = started_at or _utc_now()

    pending = store.get_unfiltered_jobs(limit=ai_max * 2) if hasattr(store, "get_unfiltered_jobs") else []
    ai_pool = [
        j for j in pending if (j.keyword_score or j.score) >= ai_min_score
    ][:ai_max]

    _safe_save_state(
        store,
        {
            "running": True,
            "mode": mode,
            "stage": "ai_matching",
            "started_at": started,
            "finished_at": None,
            "fetched": 0,
            "new_matches": 0,
            "refreshed": 0,
            "ai_candidates": len(ai_pool),
            "ai_evaluated": 0,
            "ai_rejected": 0,
            "errors": [],
            "error_message": None,
        },
    )

    errors: list[str] = []
    if ai_pool:
        _, _, ai_errors = evaluate_jobs_with_ai(ai_pool, profile, max_jobs=ai_max)
        errors.extend(ai_errors)

    applied = apply_ai_evaluations(store, profile, ai_pool)
    new_jobs = applied["qualified"]
    ai_evaluated = applied["ai_evaluated"]
    ai_rejected = applied["ai_rejected"]

    _safe_save_state(
        store,
        {
            "running": False,
            "mode": mode,
            "stage": "completed",
            "started_at": started,
            "finished_at": _utc_now(),
            "fetched": 0,
            "new_matches": len(new_jobs),
            "refreshed": 0,
            "ai_candidates": len(ai_pool),
            "ai_evaluated": ai_evaluated,
            "ai_rejected": ai_rejected,
            "errors": errors,
            "error_message": None,
        },
    )

    return {
        "new_jobs": new_jobs,
        "ai_candidates": len(ai_pool),
        "ai_evaluated": ai_evaluated,
        "ai_rejected": ai_rejected,
        "errors": errors,
    }


def run_job_pipeline(
    store: Any,
    profile: dict[str, Any],
    sources: dict[str, Any],
    *,
    mode: str = "local",
    started_at: str | None = None,
) -> dict[str, Any]:
    """Run Phase 1 (fetch & stage not_filtered) followed immediately by Phase 2 (AI filter)."""
    phase1 = run_fetch_and_stage(
        store,
        profile,
        sources,
        mode=mode,
        started_at=started_at,
        finalize_state=False,
    )
    phase2 = run_ai_filter_pending(
        store,
        profile,
        mode=mode,
        started_at=phase1["started_at"],
    )
    errors = phase1["errors"] + phase2["errors"]
    raw_jobs = phase1["raw_jobs"]
    new_jobs = phase2["new_jobs"]

    store.record_run(len(raw_jobs), len(new_jobs), errors, source_counts=phase1["source_counts"])
    _safe_save_state(
        store,
        {
            "running": False,
            "mode": mode,
            "stage": "completed",
            "started_at": phase1["started_at"],
            "finished_at": _utc_now(),
            "fetched": len(raw_jobs),
            "new_matches": len(new_jobs),
            "staged_unfiltered": phase1["staged_unfiltered"],
            "refreshed": phase1["refreshed"],
            "ai_candidates": phase2["ai_candidates"],
            "ai_evaluated": phase2["ai_evaluated"],
            "ai_rejected": phase2["ai_rejected"],
            "source_counts": phase1["source_counts"],
            "errors": errors,
            "error_message": None,
        },
    )

    return {
        "raw_jobs": raw_jobs,
        "new_jobs": new_jobs,
        "staged_unfiltered": phase1["staged_unfiltered"],
        "refreshed": phase1["refreshed"],
        "ai_candidates": phase2["ai_candidates"],
        "ai_evaluated": phase2["ai_evaluated"],
        "ai_rejected": phase2["ai_rejected"],
        "source_counts": phase1["source_counts"],
        "errors": errors,
    }


def make_ai_rescore_fn(max_jobs: int = 120):
    """Build an evaluator callback for re-scoring open jobs via Gemini AI."""

    def _eval(jobs: list[JobRecord], profile: dict[str, Any]) -> None:
        evaluate_jobs_with_ai(jobs, profile, max_jobs=max_jobs)

    return _eval
