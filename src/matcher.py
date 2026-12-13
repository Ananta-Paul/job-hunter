"""Skill, location, and company matching engine."""

import re
from typing import Any
from .models import JobRecord


def _contains_term(text: str, term: str) -> bool:
    """Match a keyword cleanly against normalized lowercase text."""
    escaped = re.escape(term.lower())
    pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return re.search(pattern, text) is not None


def score_job(job: JobRecord, profile: dict[str, Any]) -> JobRecord:
    """Score a JobRecord against candidate skills, location preference, and target companies."""
    title_l = job.title.lower()
    desc_l = job.description.lower()
    loc_l = job.location.lower()
    comp_l = job.company.lower()
    combined = f"{title_l} {desc_l}"

    total = 0
    matched: list[str] = []

    for group_name, group in profile.get("skills", {}).items():
        weight = int(group.get("weight", 0))
        target_text = title_l if group_name == "title_negative" else combined
        for kw in group.get("keywords", []):
            if _contains_term(target_text, kw):
                if weight > 0:
                    bonus = int(weight * 1.5) if _contains_term(title_l, kw) else weight
                    total += bonus
                    matched.append(kw)
                else:
                    total += weight

    # Role title affinity bonus
    for role in profile.get("preferences", {}).get("target_roles", []):
        role_words = [w for w in role.lower().split() if len(w) > 2 and w not in {"and", "developer"}]
        if role_words and all(_contains_term(title_l, w) for w in role_words[:2]):
            total += 12
            break

    # Location priority: Remote > Kolkata > India / Global
    location_tier = "Other"
    for tier in profile.get("preferences", {}).get("location_priority", []):
        kws = tier.get("keywords", [])
        if any(_contains_term(loc_l, k) for k in kws) or (
            tier["label"] == "Remote" and _contains_term(title_l, "remote")
        ):
            total += int(tier.get("bonus", 0))
            location_tier = tier["label"]
            break

    # Target MNC / foreign company bonus
    for target in profile.get("target_companies", []):
        if target.lower() in comp_l:
            total += 10
            break

    job.keyword_score = max(0, total)
    if not job.ai_evaluated or job.ai_score is None:
        job.score = job.keyword_score
    job.location_tier = location_tier
    job.matched_skills = sorted(set(matched))
    return job
