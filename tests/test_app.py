"""End-to-end tests for dual storage and FastAPI backend endpoints."""

import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest

import requests
import uvicorn

import server
from src.models import JobRecord
from src.storage import JobStore


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class StorageAndServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "test_jobs.db"
        cls.orig_db_path = server.DB_PATH
        cls.orig_pin = os.environ.get("APP_PIN")
        cls.orig_mongo = os.environ.get("MONGODB_URI")
        os.environ["MONGODB_URI"] = ""
        os.environ["APP_PIN"] = "2468"
        server.DB_PATH = cls.db_path

        store = JobStore(cls.db_path)
        try:
            j1 = JobRecord(
                source="Accenture Careers",
                company="Accenture",
                title="SAP CPI Developer",
                location="Kolkata",
                url="https://example.com/job/1",
                description="SAP Integration Suite and Groovy",
                score=95,
                location_tier="Kolkata",
                matched_skills=["sap cpi", "groovy"],
            )
            j2 = JobRecord(
                source="Remotive",
                company="RemoteCo",
                title="Full Stack React Node.js Developer",
                location="Remote",
                url="https://example.com/job/2",
                description="React Next.js Node.js",
                score=85,
                location_tier="Remote",
                matched_skills=["react", "node.js"],
            )
            store.upsert_jobs([j1, j2], min_score=30)
            store.record_run(2, 2, [])
        finally:
            store.close()

        port = _free_port()
        cls.base_url = f"http://127.0.0.1:{port}"
        config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="warning")
        cls.httpd = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.httpd.run, daemon=True)
        cls.thread.start()

        for _ in range(40):
            try:
                if requests.get(f"{cls.base_url}/health", timeout=1).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.should_exit = True
        cls.thread.join(timeout=5)
        server.DB_PATH = cls.orig_db_path
        if cls.orig_pin is None:
            os.environ.pop("APP_PIN", None)
        else:
            os.environ["APP_PIN"] = cls.orig_pin
        if cls.orig_mongo is not None:
            os.environ["MONGODB_URI"] = cls.orig_mongo
        cls.tmp.cleanup()

    def test_health_and_pwa_assets(self) -> None:
        r = requests.get(f"{self.base_url}/health", timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True, "storage": "sqlite", "auth_required": True})

        self.assertEqual(requests.get(f"{self.base_url}/", timeout=5).status_code, 200)
        self.assertEqual(requests.get(f"{self.base_url}/manifest.webmanifest", timeout=5).status_code, 200)
        self.assertEqual(requests.get(f"{self.base_url}/icon.svg", timeout=5).status_code, 200)

    def test_auth_guard_and_jobs_workflow(self) -> None:
        self.assertEqual(requests.get(f"{self.base_url}/api/jobs", timeout=5).status_code, 401)
        self.assertEqual(
            requests.post(f"{self.base_url}/api/auth", json={"pin": "wrong"}, timeout=5).status_code,
            401,
        )
        self.assertEqual(
            requests.post(f"{self.base_url}/api/auth", json={"pin": "2468"}, timeout=5).status_code,
            200,
        )

        headers = {"X-App-Pin": "2468"}
        stats = requests.get(f"{self.base_url}/api/stats", headers=headers, timeout=5).json()["stats"]
        self.assertEqual(stats["open"], 2)
        self.assertEqual(stats["remote_open"], 1)
        self.assertEqual(stats["kolkata_open"], 1)

        kol = requests.get(f"{self.base_url}/api/jobs?tier=Kolkata", headers=headers, timeout=5).json()["jobs"]
        self.assertEqual(len(kol), 1)
        uid = kol[0]["uid"]

        upd = requests.post(
            f"{self.base_url}/api/jobs/{uid}/status",
            headers=headers,
            json={"status": "applied", "notes": "Applied via mobile"},
            timeout=5,
        )
        self.assertEqual(upd.status_code, 200)

        open_jobs = requests.get(f"{self.base_url}/api/jobs?status=open", headers=headers, timeout=5).json()["jobs"]
        self.assertEqual(len(open_jobs), 1)
        applied_jobs = requests.get(f"{self.base_url}/api/jobs?status=applied", headers=headers, timeout=5).json()["jobs"]
        self.assertEqual(len(applied_jobs), 1)
        self.assertEqual(applied_jobs[0]["notes"], "Applied via mobile")

        csv_resp = requests.get(f"{self.base_url}/api/export.csv", headers=headers, timeout=5)
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("SAP CPI Developer", csv_resp.text)

        prof = requests.get(f"{self.base_url}/api/profile", headers=headers, timeout=5).json()
        self.assertIn("Ananta Paul", prof["pitch"])
        self.assertIn("skills", prof["profile"])

        # Edit profile via PUT /api/profile with rescore=True
        updated_profile = prof["profile"]
        updated_profile["candidate"]["name"] = "Ananta P."
        updated_profile["skills"]["primary_sap"]["keywords"].append("event mesh")
        put_resp = requests.put(
            f"{self.base_url}/api/profile",
            headers=headers,
            json={"profile": updated_profile, "rescore": True},
            timeout=5,
        )
        self.assertEqual(put_resp.status_code, 200)
        put_data = put_resp.json()
        self.assertEqual(put_data["source"], "sqlite")
        self.assertEqual(put_data["rescored"], 2)
        self.assertIn("Ananta P.", put_data["pitch"])

        # Reload profile from DB to confirm persistence
        prof2 = requests.get(f"{self.base_url}/api/profile", headers=headers, timeout=5).json()
        self.assertEqual(prof2["source"], "sqlite")
        self.assertEqual(prof2["candidate"]["name"], "Ananta P.")
        self.assertIn("event mesh", prof2["profile"]["skills"]["primary_sap"]["keywords"])

        # Direct rescore endpoint
        rescore_resp = requests.post(f"{self.base_url}/api/rescore", headers=headers, timeout=5)
        self.assertEqual(rescore_resp.status_code, 200)
        self.assertEqual(rescore_resp.json()["rescored"], 2)

        # Phone Gemini digest endpoint
        digest_resp = requests.get(f"{self.base_url}/api/digest?limit=5", headers=headers, timeout=5)
        self.assertEqual(digest_resp.status_code, 200)
        digest_data = digest_resp.json()
        self.assertGreaterEqual(digest_data["count"], 1)
        self.assertIn("Full Stack React Node.js Developer", digest_data["digest"])

    def test_deduplicated_ai_pipeline(self) -> None:
        from unittest.mock import MagicMock, patch
        from src.pipeline import run_job_pipeline

        with tempfile.TemporaryDirectory() as tmpdir:
            store = JobStore(Path(tmpdir) / "pipe.db")
            try:
                profile = {
                    "candidate": {"name": "Ananta Paul", "years_of_experience": 2.5},
                    "preferences": {
                        "location_priority": [{"label": "Remote", "keywords": ["remote"], "bonus": 30}],
                        "target_roles": ["SAP CPI Developer"],
                        "min_match_score": 30,
                        "ai_min_score": 30,
                        "ai_min_accept_score": 50,
                        "ai_max_jobs_per_run": 10,
                    },
                    "skills": {"primary": {"weight": 15, "keywords": ["sap cpi", "groovy"]}},
                    "target_companies": ["IBM"],
                }
                existing_job = JobRecord(
                    source="IBM", company="IBM", title="SAP CPI Developer",
                    location="Remote", url="https://example.com/1",
                    description="SAP CPI and Groovy",
                )
                new_job = JobRecord(
                    source="IBM", company="IBM", title="SAP CPI Integration Engineer",
                    location="Remote", url="https://example.com/2",
                    description="SAP CPI and Groovy iFlows",
                )
                rejected_job = JobRecord(
                    source="IBM", company="IBM", title="Senior SAP CPI Lead Architect",
                    location="Remote", url="https://example.com/4",
                    description="SAP CPI 12+ years",
                )
                low_job = JobRecord(
                    source="Other", company="Other", title="Office Admin",
                    location="On-site", url="https://example.com/3",
                    description="Scheduling",
                )

                # Seed existing_job beforehand
                from src.matcher import score_job
                store.upsert_jobs([score_job(existing_job, profile)], min_score=30)

                import json as _json

                fake_resp = MagicMock()
                fake_resp.json.return_value = {
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": _json.dumps([
                                    {
                                        "uid": new_job.uid,
                                        "ai_score": 94,
                                        "ai_reason": "Strong SAP CPI + Groovy match.",
                                        "ai_pitch": "Hi IBM team, I have 2.5 yrs in SAP CPI.",
                                    },
                                    {
                                        "uid": rejected_job.uid,
                                        "ai_score": 35,
                                        "ai_reason": "Too senior (12+ yrs).",
                                        "ai_pitch": "",
                                    },
                                ])
                            }]
                        }
                    }]
                }

                def _fresh_batch():
                    return [
                        JobRecord(
                            source="IBM", company="IBM", title="SAP CPI Developer",
                            location="Remote", url="https://example.com/1",
                            description="SAP CPI and Groovy",
                        ),
                        JobRecord(
                            source="IBM", company="IBM", title="SAP CPI Integration Engineer",
                            location="Remote", url="https://example.com/2",
                            description="SAP CPI and Groovy iFlows",
                        ),
                        JobRecord(
                            source="IBM", company="IBM", title="Senior SAP CPI Lead Architect",
                            location="Remote", url="https://example.com/4",
                            description="SAP CPI 12+ years",
                        ),
                        JobRecord(
                            source="Other", company="Other", title="Office Admin",
                            location="On-site", url="https://example.com/3",
                            description="Scheduling",
                        ),
                    ]

                with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), \
                     patch("src.pipeline.fetch_all", side_effect=[(_fresh_batch(), []), (_fresh_batch(), [])]), \
                     patch("src.ai_matcher.requests.post", return_value=fake_resp) as mock_post:
                    res = run_job_pipeline(store, profile, {})

                    # Second run with same jobs: rejected_job must be ignored via seen_uids and NOT sent to AI again
                    res2 = run_job_pipeline(store, profile, {})

                self.assertEqual(res["ai_candidates"], 2)
                self.assertEqual(res["ai_evaluated"], 2)
                self.assertEqual(res["ai_rejected"], 1)
                self.assertEqual(res2["ai_candidates"], 0)
                self.assertEqual(len(res2["new_jobs"]), 0)
                self.assertEqual(mock_post.call_count, 1)

                open_jobs = store.get_open_jobs(limit=10)
                by_uid = {j["uid"]: j for j in open_jobs}
                self.assertEqual(by_uid[new_job.uid]["ai_score"], 94)
                self.assertEqual(by_uid[new_job.uid]["score"], 94)
                self.assertEqual(by_uid[new_job.uid]["ai_evaluated"], 1)
                self.assertEqual(by_uid[existing_job.uid]["ai_evaluated"], 0)
                self.assertNotIn(rejected_job.uid, by_uid)
                self.assertIn(rejected_job.uid, store.get_existing_uids([rejected_job.uid]))
            finally:
                store.close()

    def test_mongo_store_import_and_cli_scripts(self) -> None:
        from src.storage import MongoJobStore

        self.assertEqual(MongoJobStore.backend_name, "mongodb")

    def test_signal_extraction_and_rescore_cleanup(self) -> None:
        from src.ai_matcher import _extract_relevant_description
        from src.matcher import score_job

        boilerplate = "Welcome to Global Consulting Corp. " * 35
        full_desc = (
            boilerplate
            + "Requirements: Minimum 2+ years of hands-on SAP CPI, Groovy, and OData integration experience. "
            + "Must have REST API and iFlows skills."
        )
        profile = {
            "preferences": {
                "min_match_score": 50,
                "ai_min_accept_score": 60,
                "location_priority": [{"label": "Remote", "keywords": ["remote"], "bonus": 30}],
                "target_roles": ["SAP CPI Developer"],
            },
            "skills": {
                "primary": {"weight": 12, "keywords": ["sap cpi", "groovy", "odata"]},
                "title_negative": {"weight": -22, "keywords": ["sap mm"]},
            },
            "target_companies": ["IBM"],
        }
        snippet = _extract_relevant_description(full_desc, profile, max_chars=500)
        self.assertLessEqual(len(snippet), 500)
        self.assertIn("SAP CPI", snippet)
        self.assertIn("2+ years", snippet)

        with tempfile.TemporaryDirectory() as tmpdir:
            store = JobStore(Path(tmpdir) / "cleanup.db")
            try:
                bad_job = JobRecord(
                    source="PwC", company="PwC", title="Senior Associate SAP MM",
                    location="Kolkata", url="https://example.com/sap-mm",
                    description="SAP MM configuration", score=53,
                )
                good_job = JobRecord(
                    source="IBM", company="IBM", title="SAP CPI Developer",
                    location="Remote", url="https://example.com/sap-cpi",
                    description="SAP CPI Groovy OData", score=80,
                )
                store.upsert_jobs([bad_job, good_job], min_score=30)
                store.rescore_jobs(profile, score_job)
                open_uids = {j["uid"] for j in store.get_open_jobs(limit=10)}
                self.assertNotIn(bad_job.uid, open_uids)
                self.assertIn(good_job.uid, open_uids)
            finally:
                store.close()

    def test_date_range_filter(self) -> None:
        from datetime import datetime, timedelta, timezone

        with tempfile.TemporaryDirectory() as tmpdir:
            store = JobStore(Path(tmpdir) / "dates.db")
            try:
                now = datetime.now(timezone.utc)
                today_job = JobRecord(
                    source="IBM", company="IBM", title="SAP CPI Today",
                    location="Remote", url="https://example.com/today", score=90,
                )
                old_job = JobRecord(
                    source="IBM", company="IBM", title="SAP CPI Last Year",
                    location="Remote", url="https://example.com/old", score=80,
                )
                store.upsert_jobs([today_job, old_job], min_score=30)
                last_year_ts = (now - timedelta(days=400)).strftime("%Y-%m-%d %H:%M:%S UTC")
                store.conn.execute("UPDATE jobs SET first_seen_at = ? WHERE uid = ?", (last_year_ts, old_job.uid))
                store.conn.commit()

                self.assertEqual(len(store.list_jobs(date_range="all")), 2)
                for rng in ("today", "week", "month", "year"):
                    res = store.list_jobs(date_range=rng, tz_offset=330)
                    self.assertEqual([j["uid"] for j in res], [today_job.uid], f"Failed for range={rng}")
            finally:
                store.close()

    def test_autoform_cloud_sync_and_userscript_route(self) -> None:
        headers = {"X-App-Pin": "2468"}
        self.assertEqual(requests.get(f"{self.base_url}/api/autoform-memory", timeout=5).status_code, 401)

        us_resp = requests.get(f"{self.base_url}/autoform-ai.user.js", timeout=5)
        self.assertEqual(us_resp.status_code, 200)
        self.assertIn("==UserScript==", us_resp.text)

        desktop_payload = {
            "profile": {"firstName": "Ananta", "email": "ananta@example.com"},
            "learnedFields": [
                {
                    "id": "lf_1",
                    "label": "First Name",
                    "normalizedLabel": "first name",
                    "automationId": "legalNameSection_firstName",
                    "domain": "pwc.wd3.myworkdayjobs.com",
                    "value": "Ananta",
                    "updatedAt": 1000,
                }
            ],
        }
        r1 = requests.post(
            f"{self.base_url}/api/autoform-memory/sync",
            headers=headers,
            json=desktop_payload,
            timeout=5,
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(len(r1.json()["learnedFields"]), 1)

        mobile_payload = {
            "profile": {"phone": "+91 8967545085"},
            "learnedFields": [
                {
                    "id": "lf_2",
                    "label": "Require Sponsorship",
                    "normalizedLabel": "require sponsorship",
                    "automationId": "",
                    "domain": "pwc.wd3.myworkdayjobs.com",
                    "value": "No",
                    "updatedAt": 2000,
                }
            ],
        }
        r2 = requests.post(
            f"{self.base_url}/api/autoform-memory/sync",
            headers=headers,
            json=mobile_payload,
            timeout=5,
        )
        self.assertEqual(r2.status_code, 200)
        merged = r2.json()
        self.assertEqual(merged["profile"]["firstName"], "Ananta")
        self.assertEqual(merged["profile"]["phone"], "+91 8967545085")
        self.assertEqual(len(merged["learnedFields"]), 2)


if __name__ == "__main__":
    unittest.main()
