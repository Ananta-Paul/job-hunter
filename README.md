# Job Hunter — Daily Discovery, Matching & Mobile Web App (Render + MongoDB)

Automated daily job discovery and skill-matching workspace configured for **Ananta Paul** (SAP CPI & PI/PO Integration Developer | Full-Stack React/Next.js/Node.js, 2.5 years experience; priority: **Remote > Kolkata > India / Global**).

## Structure

- `config/profile.json` — Candidate profile, weighted skills, location tiers, and target MNCs.
- `config/sources.json` — Search queries and portal configurations (IBM, Amazon, Google, LTIMindtree, Accenture, Deloitte, Capgemini, PwC, KPMG, Greenhouse MNC boards, Remotive, Arbeitnow, Jobicy, RemoteOK).
- `src/storage.py` — Dual persistence: uses **MongoDB Atlas** when `MONGODB_URI` is set, and local **SQLite** (`data/jobs.db`) otherwise.
- `server.py` & `web/` — Mobile-first **FastAPI + PWA** dashboard with PIN lock (`APP_PIN`), live filters, one-tap Apply links, `Applied`/`Skip` actions, CSV download, and background fetch trigger.
- `run_daily.py` — CLI daily fetcher & Markdown report writer (`reports/latest.md`).
- `merge_web_jobs.py` — Merges externally discovered roles (e.g. LinkedIn / Infosys web results) into the tracker.
- `assisted_apply.py` — Interactive CLI apply helper.
- `migrate_sqlite_to_mongo.py` — One-time helper to upload local `data/jobs.db` into MongoDB Atlas.

## Local Usage

Run daily fetch locally (SQLite):

```powershell
.\.venv\Scripts\python.exe run_daily.py
```

Run mobile web UI locally:

```powershell
.\.venv\Scripts\python.exe -m uvicorn server:app --reload --port 8000
```

Then open `http://localhost:8000` in your browser.

## Deploy on Render + MongoDB Atlas (Use on Phone)

1. **Create a free MongoDB Atlas M0 cluster:**
   - Allow network access (`0.0.0.0/0` for Render dynamic IPs) and create a DB user.
   - Copy the `mongodb+srv://...` connection string.
2. **Push this project to a private GitHub repository** (`.gitignore` excludes `.venv`, `.env`, and local `data/jobs.db`).
3. **Optional — migrate your existing local jobs to MongoDB:**
   - Set `MONGODB_URI` in `.env` and run `.\.venv\Scripts\python.exe migrate_sqlite_to_mongo.py`.
4. **Deploy on Render (`render.yaml`):**
   - In Render Dashboard → **New + → Blueprint** (or **Web Service**), connect your repo.
   - Set environment variables:
     - `MONGODB_URI` = your MongoDB Atlas URI
     - `MONGODB_DB` = `job_hunter`
     - `APP_PIN` = a strong PIN/passcode to protect your dashboard
     - `CRON_SECRET` = a secret token for automated morning triggers
5. **Install on your phone (PWA):**
   - Open your `https://<your-app>.onrender.com` URL in Chrome (Android) or Safari (iOS) → **Add to Home Screen**.
   - Enter your `APP_PIN` once to unlock and manage applications on the go.
6. **Optional — daily 8:00 AM IST auto-fetch:**
   - In your GitHub repo **Settings → Secrets and variables → Actions**, add `RENDER_APP_URL` and `CRON_SECRET`. The workflow in `.github/workflows/daily_fetch.yml` will wake Render and trigger `/api/run` automatically each morning.
