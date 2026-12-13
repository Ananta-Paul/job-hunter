"""FastAPI backend + mobile PWA UI for Render + MongoDB Atlas deployment."""

import csv
import io
import json
import logging
import os
from pathlib import Path
import secrets
import threading
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel

from src.ai_matcher import ai_is_configured
from src.matcher import score_job
from src.pipeline import make_ai_rescore_fn, run_job_pipeline
from src.storage import CSV_HEADERS, create_job_store, load_profile

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
DB_PATH = BASE_DIR / "data" / "jobs.db"

load_dotenv(BASE_DIR / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
LOGGER = logging.getLogger("job_hunter.server")

app = FastAPI(title="Job Hunter API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "PUT", "OPTIONS"],
    allow_headers=["Content-Type", "X-App-Pin", "Authorization"],
)

_RUN_LOCK = threading.Lock()
_RUN_STATE: dict[str, Any] = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "fetched": 0,
    "new_matches": 0,
    "refreshed": 0,
    "ai_evaluated": 0,
    "ai_rejected": 0,
    "errors": [],
    "error_message": None,
}


class StatusUpdate(BaseModel):
    status: Literal["new", "shortlisted", "applied", "skipped"]
    notes: str = ""


class AuthRequest(BaseModel):
    pin: str


class ProfileUpdateRequest(BaseModel):
    profile: dict[str, Any]
    rescore: bool = False
    use_ai: bool = False


class AutoFormSyncRequest(BaseModel):
    profile: dict[str, Any] = {}
    learnedFields: list[dict[str, Any]] = []
    replace: bool = False


def _app_pin() -> str:
    return os.getenv("APP_PIN", "").strip()


def _cron_secret() -> str:
    return os.getenv("CRON_SECRET", "").strip() or _app_pin()


def _extract_token(x_app_pin: str | None, authorization: str | None) -> str:
    if x_app_pin:
        return x_app_pin.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def require_auth(
    x_app_pin: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    expected = _app_pin()
    if not expected:
        return
    token = _extract_token(x_app_pin, authorization)
    if not token or not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing APP_PIN")


def require_run_auth(
    x_app_pin: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    expected = _cron_secret()
    if not expected:
        return
    token = _extract_token(x_app_pin, authorization)
    app_pin = _app_pin()
    valid = (token and secrets.compare_digest(token, expected)) or (
        app_pin and token and secrets.compare_digest(token, app_pin)
    )
    if not valid:
        raise HTTPException(status_code=401, detail="Invalid or missing run token")


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _build_pitch(profile: dict[str, Any]) -> str:
    cand = profile.get("candidate", {})
    summary = (cand.get("summary") or "").strip()
    details = (
        summary
        if summary
        else "I build and support end-to-end production solutions and bring strong engineering and DSA fundamentals."
    )
    return (
        "Hi Hiring Team,\n\n"
        f"I am {cand.get('name', 'Ananta Paul')} ({cand.get('headline', 'Software & Integration Developer')}) "
        f"with {cand.get('years_of_experience', 2.5)} years of experience at {cand.get('current_company', 'TCS')}.\n"
        f"{details}\n\n"
        f"Email: {cand.get('email', '')} | Phone: {cand.get('phone', '')} | Location: {cand.get('current_location', '')}"
    )


def _execute_fetch_job() -> None:
    from datetime import datetime, timezone

    try:
        sources = _load_json(BASE_DIR / "config" / "sources.json")
        store = create_job_store(DB_PATH)
        try:
            profile, _ = load_profile(BASE_DIR, store)
            result = run_job_pipeline(store, profile, sources)
        finally:
            store.close()

        with _RUN_LOCK:
            _RUN_STATE.update(
                {
                    "running": False,
                    "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "fetched": len(result["raw_jobs"]),
                    "new_matches": len(result["new_jobs"]),
                    "refreshed": result["refreshed"],
                    "ai_evaluated": result["ai_evaluated"],
                    "ai_rejected": result["ai_rejected"],
                    "errors": result["errors"],
                    "error_message": None,
                }
            )
    except Exception as exc:
        LOGGER.exception("Background fetch failed")
        with _RUN_LOCK:
            _RUN_STATE.update(
                {
                    "running": False,
                    "error_message": str(exc),
                }
            )


@app.get("/health")
def health() -> dict[str, Any]:
    backend = "mongodb" if os.getenv("MONGODB_URI", "").strip() else "sqlite"
    return {"ok": True, "storage": backend, "auth_required": bool(_app_pin())}


@app.get("/", response_class=HTMLResponse)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/manifest.webmanifest")
def manifest() -> Response:
    content = (WEB_DIR / "manifest.webmanifest").read_text(encoding="utf-8")
    return Response(content=content, media_type="application/manifest+json")


@app.get("/icon.svg")
def icon() -> FileResponse:
    return FileResponse(WEB_DIR / "icon.svg", media_type="image/svg+xml")


@app.get("/autoform-ai.user.js")
def autoform_userscript() -> FileResponse:
    script_path = WEB_DIR / "autoform-ai.user.js"
    if not script_path.exists():
        raise HTTPException(status_code=404, detail="Userscript not built")
    return FileResponse(script_path, media_type="application/javascript; charset=utf-8")


@app.post("/api/auth")
def check_auth(body: AuthRequest) -> dict[str, bool]:
    expected = _app_pin()
    if not expected:
        return {"ok": True, "auth_required": False}
    if not secrets.compare_digest(body.pin.strip(), expected):
        raise HTTPException(status_code=401, detail="Incorrect PIN")
    return {"ok": True, "auth_required": True}


@app.get("/api/profile", dependencies=[Depends(require_auth)])
def get_profile() -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        profile, source = load_profile(BASE_DIR, store)
    finally:
        store.close()
    return {
        "profile": profile,
        "candidate": profile.get("candidate", {}),
        "pitch": _build_pitch(profile),
        "source": source,
    }


def _validate_profile(profile: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(profile, dict):
        raise HTTPException(status_code=400, detail="Profile must be a JSON object")
    if not isinstance(profile.get("candidate"), dict) or not isinstance(profile.get("preferences"), dict):
        raise HTTPException(status_code=400, detail="Profile must contain 'candidate' and 'preferences' objects")
    if not isinstance(profile.get("skills"), dict):
        raise HTTPException(status_code=400, detail="Profile must contain a 'skills' object")
    return profile


@app.put("/api/profile", dependencies=[Depends(require_auth)])
def update_profile(body: ProfileUpdateRequest) -> dict[str, Any]:
    profile = _validate_profile(body.profile)
    store = create_job_store(DB_PATH)
    try:
        store.save_profile(profile)
        ai_fn = make_ai_rescore_fn(max_jobs=120) if (body.rescore and body.use_ai and ai_is_configured()) else None
        rescored = store.rescore_jobs(profile, score_job, ai_evaluator=ai_fn) if body.rescore else 0
        source = store.backend_name
    finally:
        store.close()
    return {
        "ok": True,
        "profile": profile,
        "candidate": profile.get("candidate", {}),
        "pitch": _build_pitch(profile),
        "source": source,
        "rescored": rescored,
        "ai_enabled": ai_is_configured(),
    }


@app.post("/api/rescore", dependencies=[Depends(require_auth)])
def rescore_all_jobs(use_ai: bool = Query(default=False)) -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        profile, _ = load_profile(BASE_DIR, store)
        ai_fn = make_ai_rescore_fn(max_jobs=120) if (use_ai and ai_is_configured()) else None
        rescored = store.rescore_jobs(profile, score_job, ai_evaluator=ai_fn)
    finally:
        store.close()
    return {"ok": True, "rescored": rescored, "used_ai": bool(ai_fn)}


@app.get("/api/stats", dependencies=[Depends(require_auth)])
def get_stats() -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        stats = store.get_stats()
        backend = store.backend_name
    finally:
        store.close()
    with _RUN_LOCK:
        run_state = dict(_RUN_STATE)
    return {
        "stats": stats,
        "storage": backend,
        "auth_required": bool(_app_pin()),
        "ai_enabled": ai_is_configured(),
        "run_state": run_state,
    }


@app.get("/api/digest", dependencies=[Depends(require_auth)])
def get_digest(limit: int = Query(default=15, ge=1, le=50)) -> dict[str, Any]:
    """Return a compact AI-ready job digest to share or paste into Gemini on mobile."""
    store = create_job_store(DB_PATH)
    try:
        profile, _ = load_profile(BASE_DIR, store)
        jobs = store.list_jobs(status="open", limit=limit)
    finally:
        store.close()

    cand = profile.get("candidate", {})
    lines = [
        f"Candidate: {cand.get('name', 'Ananta Paul')} | {cand.get('headline', '')} | {cand.get('years_of_experience', 2.5)} yrs exp",
        f"Current: {cand.get('current_company', '')} ({cand.get('current_location', '')})",
        "Help me prioritize these top matched jobs, highlight any gaps, and draft custom applications:",
        "",
    ]
    for idx, job in enumerate(jobs, start=1):
        ai_tag = f"AI {job['ai_score']}" if job.get("ai_evaluated") and job.get("ai_score") is not None else f"KW {job.get('score', 0)}"
        lines.append(
            f"{idx}. [{ai_tag}] {job.get('title')} at {job.get('company')} ({job.get('location')} | {job.get('location_tier')})"
        )
        if job.get("matched_skills"):
            lines.append(f"   Skills: {job['matched_skills']}")
        if job.get("ai_reason"):
            lines.append(f"   AI Fit: {job['ai_reason']}")
        lines.append(f"   Apply: {job.get('url')}")
    return {"digest": "\n".join(lines), "count": len(jobs), "jobs": jobs}


@app.get("/api/jobs", dependencies=[Depends(require_auth)])
def get_jobs(
    status: str = Query(default="open"),
    tier: str = Query(default="all"),
    q: str = Query(default=""),
    date_range: str = Query(default="all"),
    tz_offset: int = Query(default=0),
    limit: int = Query(default=100, ge=1, le=300),
) -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        jobs = store.list_jobs(
            status=status,
            tier=tier,
            query=q,
            date_range=date_range,
            tz_offset=tz_offset,
            limit=limit,
        )
    finally:
        store.close()
    return {"jobs": jobs, "count": len(jobs)}


@app.post("/api/jobs/{uid}/status", dependencies=[Depends(require_auth)])
def set_job_status(uid: str, body: StatusUpdate) -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        updated = store.update_status(uid, body.status, body.notes.strip())
    finally:
        store.close()
    if not updated:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"ok": True, "uid": uid, "status": body.status}


@app.post("/api/run", dependencies=[Depends(require_run_auth)])
def trigger_run() -> dict[str, Any]:
    from datetime import datetime, timezone

    with _RUN_LOCK:
        if _RUN_STATE["running"]:
            return {"started": False, "message": "Fetch already in progress", "run_state": dict(_RUN_STATE)}
        _RUN_STATE.update(
            {
                "running": True,
                "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                "error_message": None,
            }
        )

    thread = threading.Thread(target=_execute_fetch_job, daemon=True)
    thread.start()
    with _RUN_LOCK:
        return {"started": True, "run_state": dict(_RUN_STATE)}


@app.get("/api/run-status", dependencies=[Depends(require_auth)])
def run_status() -> dict[str, Any]:
    with _RUN_LOCK:
        return {"run_state": dict(_RUN_STATE)}


@app.get("/api/export.csv", dependencies=[Depends(require_auth)])
def export_csv() -> StreamingResponse:
    store = create_job_store(DB_PATH)
    try:
        rows = store.export_rows()
    finally:
        store.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_HEADERS)
    for row in rows:
        writer.writerow([row.get(h, "") for h in CSV_HEADERS])

    return StreamingResponse(
        iter(["\ufeff" + buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="jobs_tracker.csv"'},
    )


def _merge_autoform_memories(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge desktop and mobile AutoForm profiles & learnedFields, keeping newest entries."""
    merged_profile = dict(existing.get("profile") or {})
    for k, v in (incoming.get("profile") or {}).items():
        if v is not None and str(v).strip() != "":
            merged_profile[k] = v

    def _entry_key(item: dict[str, Any]) -> str:
        norm = str(item.get("normalizedLabel") or "").strip()
        sec = str(item.get("section") or "").strip()
        aid = str(item.get("automationId") or "").strip()
        dom = str(item.get("domain") or "").strip()
        if norm or aid:
            return f"{norm}|{aid}|{sec}|{dom}"
        return str(item.get("id") or "")

    by_key: dict[str, dict[str, Any]] = {}
    for src_list in (existing.get("learnedFields") or [], incoming.get("learnedFields") or []):
        if not isinstance(src_list, list):
            continue
        for item in src_list:
            if not isinstance(item, dict) or not item.get("label"):
                continue
            key = _entry_key(item)
            if not key:
                continue
            prev = by_key.get(key)
            if prev is None or int(item.get("updatedAt") or 0) >= int(prev.get("updatedAt") or 0):
                by_key[key] = item

    merged_fields = sorted(
        by_key.values(),
        key=lambda x: int(x.get("updatedAt") or x.get("createdAt") or 0),
        reverse=True,
    )
    return {"profile": merged_profile, "learnedFields": merged_fields}


@app.get("/api/autoform-memory", dependencies=[Depends(require_auth)])
def get_autoform_memory() -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        data = store.get_autoform_memory()
    finally:
        store.close()
    return {"ok": True, **data}


@app.post("/api/autoform-memory/sync", dependencies=[Depends(require_auth)])
def sync_autoform_memory(body: AutoFormSyncRequest) -> dict[str, Any]:
    store = create_job_store(DB_PATH)
    try:
        if body.replace:
            saved = store.save_autoform_memory(
                {"profile": body.profile, "learnedFields": body.learnedFields}
            )
        else:
            existing = store.get_autoform_memory()
            merged = _merge_autoform_memories(
                existing, {"profile": body.profile, "learnedFields": body.learnedFields}
            )
            saved = store.save_autoform_memory(merged)
    finally:
        store.close()
    return {"ok": True, **saved}
