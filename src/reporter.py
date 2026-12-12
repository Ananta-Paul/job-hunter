"""Daily Markdown shortlist and application pitch generator."""

from datetime import datetime
from pathlib import Path
from typing import Any

from .models import JobRecord


def _escape_md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def write_daily_report(
    reports_dir: Path,
    profile: dict[str, Any],
    total_fetched: int,
    new_jobs: list[JobRecord],
    open_jobs: list[dict[str, Any]],
    errors: list[str],
) -> Path:
    """Write a dated Markdown shortlist report and update reports/latest.md."""
    reports_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    report_path = reports_dir / f"{today}.md"
    latest_path = reports_dir / "latest.md"

    new_sorted = sorted(new_jobs, key=lambda j: j.score, reverse=True)
    cand = profile.get("candidate", {})

    lines: list[str] = [
        f"# Daily Job Shortlist — {today}",
        "",
        f"**Candidate:** {cand.get('name', 'Ananta Paul')} ({cand.get('years_of_experience', 2.5)} yrs exp)  ",
        "**Location Priority:** Remote > Kolkata > India / Global  ",
        f"**Total Fetched:** {total_fetched} | **New Matches Today:** {len(new_sorted)} | **Open Queue:** {len(open_jobs)}",
        "",
    ]

    if errors:
        lines.append("## Source Warnings")
        for err in errors:
            lines.append(f"- {err}")
        lines.append("")

    lines.append("## New Matching Jobs Today")
    if not new_sorted:
        lines.append("_No brand-new qualifying roles above threshold in this run._")
    else:
        lines.extend([
            "| Score | Tier | Company | Title | Location | Matched Skills | Apply |",
            "|---:|---|---|---|---|---|---|",
        ])
        for job in new_sorted[:40]:
            skills = ", ".join(job.matched_skills[:6]) or "-"
            lines.append(
                f"| {job.score} | {_escape_md(job.location_tier)} | {_escape_md(job.company)} | "
                f"{_escape_md(job.title)} | {_escape_md(job.location)} | {_escape_md(skills)} | "
                f"[Apply]({job.url}) |"
            )
    lines.append("")

    lines.append("## Top Open Queue (All Unapplied Shortlisted Roles)")
    if not open_jobs:
        lines.append("_Queue is empty._")
    else:
        lines.extend([
            "| ID | Score | Tier | Company | Title | Location | Apply |",
            "|---|---:|---|---|---|---|---|",
        ])
        for row in open_jobs[:30]:
            lines.append(
                f"| `{row['uid'][:8]}` | {row['score']} | {_escape_md(row['location_tier'])} | "
                f"{_escape_md(row['company'])} | {_escape_md(row['title'])} | "
                f"{_escape_md(row['location'])} | [Apply]({row['url']}) |"
            )
    lines.append("")

    lines.extend([
        "## Quick Copy-Paste Application Pitch",
        "```text",
        f"Hi Hiring Team,",
        f"",
        f"I am {cand.get('name', 'Ananta Paul')}, an SAP CPI & PI/PO Integration Developer with {cand.get('years_of_experience', 2.5)} years of experience at Tata Consultancy Services (TCS).",
        "I build and support end-to-end SAP Integration Suite (CPI) and PI/PO iFlows (REST, SOAP, IDoc, SFTP, OData), API Management proxies, Java/Groovy/XSLT mappings, and automated interface health monitoring—delivering a 30% reduction in message processing latency and government e-invoice integrations across multiple countries.",
        "I also bring full-stack engineering experience (React, Next.js, Node.js) and strong DSA fundamentals.",
        "",
        f"Email: {cand.get('email', '')} | Phone: {cand.get('phone', '')} | Location: {cand.get('current_location', '')}",
        "```",
        "",
        "Run `assisted_apply.py` to open shortlisted links in your browser and update statuses (`applied` / `skipped`).",
    ])

    content = "\n".join(lines) + "\n"
    report_path.write_text(content, encoding="utf-8")
    latest_path.write_text(content, encoding="utf-8")
    return report_path
