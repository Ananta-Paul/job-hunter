"""Gemini AI semantic job matching and tailored pitch generator."""

import json
import logging
import os
import re
from typing import Any
import requests

from .models import JobRecord

LOGGER = logging.getLogger("job_hunter.ai")

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def ai_is_configured() -> bool:
    """Return True when GEMINI_API_KEY is present in the environment."""
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _compact_profile(profile: dict[str, Any]) -> dict[str, Any]:
    cand = profile.get("candidate", {})
    prefs = profile.get("preferences", {})
    skills = {
        grp: val.get("keywords", [])
        for grp, val in profile.get("skills", {}).items()
        if int(val.get("weight", 0)) > 0
    }
    return {
        "name": cand.get("name", ""),
        "headline": cand.get("headline", ""),
        "years_of_experience": cand.get("years_of_experience", 0),
        "current_company": cand.get("current_company", ""),
        "current_location": cand.get("current_location", ""),
        "summary": cand.get("summary", ""),
        "target_roles": prefs.get("target_roles", []),
        "location_priority": [t.get("label") for t in prefs.get("location_priority", [])],
        "skills": skills,
    }


def _extract_json_payload(text: str) -> Any:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()
    return json.loads(cleaned)


def _call_gemini_batch(
    profile_summary: dict[str, Any],
    batch: list[JobRecord],
    api_key: str,
    model: str,
) -> list[dict[str, Any]]:
    jobs_payload = [
        {
            "uid": j.uid,
            "company": j.company,
            "title": j.title,
            "location": j.location,
            "location_tier": j.location_tier,
            "keyword_score": j.keyword_score or j.score,
            "matched_skills": j.matched_skills[:12],
            "description": (j.description or "")[:900],
        }
        for j in batch
    ]

    prompt = (
        "You are an expert technical recruiter evaluating jobs for the candidate below.\n"
        "Score each job 0-100 based on:\n"
        "1) Semantic skill match (SAP CPI / Integration Suite / PI-PO / API Management, OR Full-Stack React/Next.js/Node.js/Java).\n"
        "2) Experience level fit (candidate has ~"
        f"{profile_summary.get('years_of_experience', 2.5)} years; penalize 7+ yrs / Director / Lead / Sales / unrelated roles).\n"
        "3) Location preference priority: Remote > Kolkata > India / Global.\n\n"
        "Return a JSON array with one object per input job, using exact schema:\n"
        '[{"uid": "...", "ai_score": 0-100, "ai_reason": "1-2 concise sentences explaining fit and any gap", '
        '"ai_pitch": "3-line tailored outreach note mentioning candidate strengths for this specific role"}]\n\n'
        f"CANDIDATE_PROFILE:\n{json.dumps(profile_summary, ensure_ascii=False)}\n\n"
        f"JOBS:\n{json.dumps(jobs_payload, ensure_ascii=False)}"
    )

    resp = requests.post(
        GEMINI_ENDPOINT.format(model=model),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        },
        timeout=60,
    )
    resp.raise_for_status()
    data = resp.json()
    text = (
        data.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "[]")
    )
    parsed = _extract_json_payload(text)
    return parsed if isinstance(parsed, list) else []


def evaluate_jobs_with_ai(
    jobs: list[JobRecord],
    profile: dict[str, Any],
    *,
    max_jobs: int = 30,
    batch_size: int = 10,
) -> tuple[list[JobRecord], int, list[str]]:
    """Run Gemini evaluation on pre-filtered new jobs. Falls back safely if unconfigured or errored."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or not jobs:
        return jobs, 0, []

    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    profile_summary = _compact_profile(profile)

    candidates = sorted(jobs, key=lambda j: j.keyword_score or j.score, reverse=True)[:max_jobs]
    by_uid = {j.uid: j for j in candidates}

    evaluated_count = 0
    errors: list[str] = []

    for start in range(0, len(candidates), batch_size):
        batch = candidates[start : start + batch_size]
        try:
            results = _call_gemini_batch(profile_summary, batch, api_key, model)
            for item in results:
                if not isinstance(item, dict):
                    continue
                uid = str(item.get("uid", "")).strip()
                job = by_uid.get(uid)
                if job is None:
                    continue
                raw_score = item.get("ai_score")
                if raw_score is None:
                    continue
                ai_score = max(0, min(100, int(round(float(raw_score)))))
                job.ai_score = ai_score
                job.ai_reason = str(item.get("ai_reason", "")).strip()[:500]
                job.ai_pitch = str(item.get("ai_pitch", "")).strip()[:900]
                job.ai_evaluated = True
                job.score = ai_score
                evaluated_count += 1
        except Exception as exc:
            msg = f"Gemini AI batch failed: {exc}"
            LOGGER.warning(msg)
            errors.append(msg)

    return jobs, evaluated_count, errors
