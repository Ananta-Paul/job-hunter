"""Gemini AI semantic job matching and tailored pitch generator."""

import json
import logging
import os
import re
from typing import Any
import requests

from .models import JobRecord

LOGGER = logging.getLogger("job_hunter.ai")

DEFAULT_GEMINI_MODEL = "gemini-3-flash-preview"
FALLBACK_GEMINI_MODELS = [
    "gemini-3-flash-preview",
    "gemini-2.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
]
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _candidate_models() -> list[str]:
    configured = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip().removeprefix("models/")
    ordered = [configured] if configured else []
    for fallback in FALLBACK_GEMINI_MODELS:
        if fallback not in ordered:
            ordered.append(fallback)
    return ordered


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


def _extract_relevant_description(
    description: str,
    profile: dict[str, Any],
    max_chars: int = 950,
) -> str:
    """Extract high-signal requirement, skill, and experience snippets instead of raw boilerplate."""
    text = re.sub(r"\s+", " ", (description or "")).strip()
    if len(text) <= max_chars:
        return text

    # Collect positive/negative profile keywords for signal scoring
    skill_kws: list[str] = []
    for grp in profile.get("skills", {}).values():
        skill_kws.extend(str(k).lower() for k in grp.get("keywords", []) if k)

    signal_re = re.compile(
        r"\b(require\w*|qualif\w*|must\s+have|preferred|responsibilit\w*|experience|years?|"
        r"skills?|tech\s*stack|proficien\w*|mandatory|good\s+to\s+have|hybrid|remote|onsite|"
        r"on-site|sap\s+\w+|b\.?tech|degree|\d+\s*\+?)\b",
        flags=re.IGNORECASE,
    )

    sentences = re.split(r"(?<=[.!?])\s+|\s*[•|▪●]\s*", text)
    sentences = [s.strip() for s in sentences if len(s.strip()) > 12]
    if not sentences:
        return text[:max_chars]

    # Always keep brief opening context (up to 180 chars)
    opening = sentences[0][:180]
    scored: list[tuple[int, int, str]] = []
    for idx, sent in enumerate(sentences[1:], start=1):
        sl = sent.lower()
        hits = len(signal_re.findall(sent))
        kw_hits = sum(2 for kw in skill_kws if kw in sl)
        score = hits + kw_hits
        if score > 0:
            scored.append((score, idx, sent))

    # Sort by signal richness descending, pick top snippets, then restore original order
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen: list[tuple[int, str]] = []
    used_len = len(opening) + 5
    for _, idx, sent in scored:
        snippet = sent[:260]
        if used_len + len(snippet) + 3 > max_chars:
            continue
        chosen.append((idx, snippet))
        used_len += len(snippet) + 3
        if used_len >= max_chars - 40:
            break

    chosen.sort(key=lambda x: x[0])
    parts = [opening] + [s for _, s in chosen]
    return " ... ".join(p for p in parts if p)[:max_chars]


def _call_gemini_batch(
    profile_summary: dict[str, Any],
    batch: list[JobRecord],
    api_key: str,
    model: str,
    profile: dict[str, Any] | None = None,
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
            "description": _extract_relevant_description(j.description or "", profile or {}),
        }
        for j in batch
    ]

    prompt = (
        "You are an expert technical recruiter evaluating jobs for the candidate below.\n"
        "Score each job 0-100 strictly based on:\n"
        "1) Semantic skill match: SAP CPI / Integration Suite / SAP BTP Integration / PI-PO / API Management, OR Full-Stack React/Next.js/Node.js/TypeScript.\n"
        "   - Give <45 if it is an unrelated SAP functional/basis module (SAP MM, FICO, SD, PP, HCM, SuccessFactors, ABAP-only) or unrelated stack (.NET/C#, Spark, ML, pure Java).\n"
        "2) Experience level fit: candidate has ~"
        f"{profile_summary.get('years_of_experience', 2.5)} years. Give <45 for 5+ yrs, Senior Manager, Director, Lead, Architect, or Business Analyst roles.\n"
        "3) Location fit: India (especially Kolkata / Remote) or true Global Remote. Give <45 if strictly US-only/EU-only onsite or US-only remote.\n\n"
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
    max_jobs: int = 120,
    batch_size: int = 10,
) -> tuple[list[JobRecord], int, list[str]]:
    """Run Gemini evaluation on pre-filtered new jobs. Falls back safely if unconfigured or errored."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or not jobs:
        return jobs, 0, []

    model_candidates = _candidate_models()
    profile_summary = _compact_profile(profile)

    candidates = sorted(jobs, key=lambda j: j.keyword_score or j.score, reverse=True)[:max_jobs]
    by_uid = {j.uid: j for j in candidates}

    evaluated_count = 0
    errors: list[str] = []

    for start in range(0, len(candidates), batch_size):
        batch = candidates[start : start + batch_size]
        results = None
        last_exc: Exception | None = None
        for idx, model in enumerate(list(model_candidates)):
            try:
                results = _call_gemini_batch(profile_summary, batch, api_key, model, profile=profile)
                if idx > 0:
                    # Promote the working model to the front for subsequent batches
                    model_candidates = [model] + [m for m in model_candidates if m != model]
                break
            except requests.HTTPError as exc:
                last_exc = exc
                status = exc.response.status_code if exc.response is not None else 0
                if status in (400, 404, 429):
                    LOGGER.warning("Gemini model %s returned HTTP %s; trying fallback", model, status)
                    continue
                break
            except Exception as exc:
                last_exc = exc
                break

        if results is None:
            msg = f"Gemini AI batch failed: {last_exc}"
            LOGGER.warning(msg)
            errors.append(msg)
            continue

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

    return jobs, evaluated_count, errors
