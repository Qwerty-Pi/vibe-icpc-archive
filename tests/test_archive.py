import json
import re
import shutil
import sqlite3
import unittest
from html import unescape
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pymupdf
from pypdf import PdfReader, PdfWriter
from werkzeug.security import generate_password_hash

from app import create_app


PDF = Path(__file__).resolve().parents[1] / "data/examples/2025-icpc-world-finals.pdf"
PASSWORD_HASH = generate_password_hash("test-admin-password")


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.client = self.make_client()
        self.pdf = PDF.read_bytes()

    def make_client(self):
        app = create_app(self.data)
        app.config.update(TESTING=True, SECRET_KEY="test-session-key", ADMIN_PASSWORD_HASH=PASSWORD_HASH)
        return app.test_client()

    def upload(self, name):
        return BytesIO(self.pdf), name

    def login_token(self):
        reply = self.client.get("/admin/login")
        return re.search(rb'name="csrf" value="([^"]+)"', reply.data)[1].decode()

    def sign_in(self):
        response = self.client.post("/admin/login", data={
            "username": "archive", "password": "test-admin-password", "csrf": self.login_token(),
        })
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.location, "/admin/")
        page = self.client.get("/admin/")
        token = re.search(rb'name="archive-csrf" content="([^"]+)"', page.data)[1].decode()
        self.write_headers = {"X-Archive-Request": "1", "X-Archive-CSRF": token}
        return page

    def test_writes_use_admin_routes(self):
        self.assertEqual(self.client.post("/api/contests").status_code, 401)
        self.assertEqual(self.client.post("/admin/api/contests").status_code, 401)
        self.sign_in()
        self.assertEqual(self.client.post("/admin/api/contests").status_code, 403)
        response = self.client.post("/admin/api/contests", headers={"X-Archive-Request": "1"})
        self.assertEqual(response.status_code, 403)

    def test_unconfigured_archive_allows_local_management_without_sign_in(self):
        with patch.dict("os.environ", {"ICPC_ADMIN_PASSWORD_HASH": "", "ICPC_SECRET_KEY": ""}):
            client = create_app(self.data).test_client()
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/admin/login").location, "/admin/")
        page = client.get("/admin/")
        self.assertEqual(page.status_code, 200)
        token = re.search(rb'name="archive-csrf" content="([^"]+)"', page.data)[1].decode()
        record = {"id": "local-contest", "title": "Local Contest", "year": "2025", "region": "practice"}
        response = client.post("/admin/api/contests", data={
            "records": json.dumps([record]), "files": self.upload("local.pdf"),
        }, headers={"X-Archive-Request": "1", "X-Archive-CSRF": token})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(client.get("/contests/local-contest").status_code, 200)
        self.assertEqual(client.delete("/admin/api/contests/local-contest").status_code, 403)

    def test_login_rejects_bad_password_and_requires_csrf(self):
        response = self.client.post("/admin/login", data={"username": "archive", "password": "wrong"})
        self.assertEqual(response.status_code, 400)
        response = self.client.post("/admin/login", data={
            "username": "archive", "password": "wrong", "csrf": self.login_token(),
        })
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("WWW-Authenticate", response.headers)

    def test_logout_clears_admin_session(self):
        self.sign_in()
        self.assertEqual(self.client.post("/admin/logout").status_code, 403)
        response = self.client.post("/admin/logout", data={"csrf": self.write_headers["X-Archive-CSRF"]})
        self.assertEqual(response.location, "/admin/login")
        self.assertEqual(self.client.post("/admin/api/contests", headers=self.write_headers).status_code, 401)

    def test_coverage_requires_admin_and_reads_progress(self):
        self.assertEqual(self.client.get("/admin/coverage").status_code, 303)
        self.assertEqual(self.client.get("/admin/api/coverage/progress").status_code, 401)
        self.sign_in()
        (self.data / ".contest-discovery-progress.json").write_text(
            json.dumps({"state": "Running", "processed": 5}), encoding="utf-8"
        )
        self.assertEqual(self.client.get("/admin/coverage").status_code, 200)
        self.assertEqual(self.client.get("/admin/api/coverage/progress").json["processed"], 5)
        self.assertEqual(self.client.get("/admin/api/coverage").json["rows"], [])

    def test_discovered_catalog_prioritises_hosted_and_excludes_missing_pdfs(self):
        rows = [
            {"id": "nwerc-2025", "title": "Duplicate of hosted", "year": 2025, "region": "Regional",
             "existence": "Documented", "pdf_status": "External PDF", "source": "https://example.org/nwerc",
             "pdf_url": "https://example.org/nwerc.pdf"},
            {"id": "euc-2025", "title": "ICPC Europe Championship 2025", "year": 2025,
             "region": "Super-regional", "area": "Europe", "existence": "Documented", "pdf_status": "External PDF",
             "source": "https://example.org/euc", "pdf_url": "https://example.org/euc.pdf", "date": "2025-03-02"},
            {"id": "unknown-2005", "title": "Unknown 2005", "year": 2005, "region": "Regional",
             "existence": "Unconfirmed", "pdf_status": "PDF not found"},
        ]
        (self.data / ".contest-catalogue.json").write_text(
            json.dumps({"contests": rows, "series": []}), encoding="utf-8"
        )
        folder = self.data / "open"
        folder.mkdir()
        shutil.copyfile(PDF, folder / "nwerc-2025.pdf")
        self.sign_in()
        public = {row["id"]: row for row in self.client.get("/api/contests").json}
        self.assertEqual(set(public), {"nwerc-2025", "euc-2025"})
        self.assertNotIn("pdf_url", public["nwerc-2025"])
        self.assertEqual(public["euc-2025"]["region"], "regional-finals")
        self.assertEqual(self.client.get("/api/contests/euc-2025").json["pdf_url"], "https://example.org/euc.pdf")
        self.assertIn(b"<dt>Contest date</dt><dd>2025-03-02</dd>",
                      self.client.get("/contests/euc-2025").data)
        self.assertIn(b"<dt>Contest date</dt><dd>Unknown</dd>",
                      self.client.get("/contests/unknown-2005").data)
        self.assertNotIn(b"Contest date", self.client.get("/").data)
        coverage_data = self.client.get("/admin/api/coverage").json
        self.assertEqual(coverage_data["years"], [2025, 2005])
        self.assertIn("Europe", coverage_data["areas"])
        coverage = {row["id"]: row for row in coverage_data["rows"]}
        self.assertEqual(coverage["unknown-2005"]["pdf_status"], "PDF not found")
        self.assertEqual(coverage["nwerc-2025"]["pdf_status"], "Hosted PDF")
        self.assertNotIn("html_coverage_url", coverage["euc-2025"])
        html_status = self.client.get(coverage["nwerc-2025"]["html_coverage_url"]).json
        self.assertEqual((html_status["finished"], html_status["total"]), (0, 1))
        self.assertFalse(html_status["problems"][0]["finished_statement"])

        mirror = self.data / "mirrors"
        mirror.mkdir()
        shutil.copyfile(PDF, mirror / "euc-2025.pdf")
        metadata = {**rows[1], "credit": "Contest jury", "url": rows[1]["pdf_url"],
                    "license": "CC BY-SA 4.0", "license_url": "https://creativecommons.org/licenses/by-sa/4.0/"}
        (mirror / "euc-2025.json").write_text(json.dumps(metadata), encoding="utf-8")
        public = {row["id"]: row for row in self.client.get("/api/contests").json}
        self.assertEqual(len(public), 2)
        self.assertNotIn("pdf_url", public["euc-2025"])
        self.assertEqual(public["euc-2025"]["attribution"]["credit"], "Contest jury")
        with self.client.get("/api/contests/euc-2025/pdf") as response:
            self.assertEqual(response.data, self.pdf)

    def test_private_backup_only_served_to_signed_in_admin(self):
        private_directory = self.data / ".private-pdfs"
        private_directory.mkdir(mode=0o700)
        shutil.copyfile(PDF, private_directory / "private-2025.pdf")
        fixture = {"contests": [{"id": "private-2025", "title": "Private test 2025", "year": 2025,
                                 "region": "Regional", "existence": "Documented", "pdf_status": "PDF not found"}],
                   "series": []}
        (self.data / ".contest-catalogue.json").write_text(json.dumps(fixture), encoding="utf-8")
        self.assertEqual(self.client.get("/api/contests").status_code, 401)
        self.assertEqual(self.client.get("/api/contests/private-2025/pdf").status_code, 401)
        self.assertEqual(self.client.get("/admin/private-pdfs/private-2025").status_code, 303)
        self.sign_in()
        entry, = self.client.get("/api/contests").json
        self.assertEqual(entry["statement_url"], "/admin/statements/private-2025")
        result = self.client.get("/admin/api/coverage").json
        self.assertEqual(result["private_count"], 1)
        self.assertTrue(result["rows"][0]["private_copy"])
        with self.client.get("/admin/private-pdfs/private-2025") as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(response.data, self.pdf)

    def test_imported_contest_can_be_deleted_after_renaming(self):
        edition = {
            "id": "imported-2025", "title": "Imported contest", "year": 2025,
            "area": "Asia East", "region": "regional", "existence": "Documented",
            "pdf_status": "PDF not found",
        }
        catalogue = self.data / ".contest-catalogue.json"
        catalogue.write_text(json.dumps({"contests": [edition], "series": []}), encoding="utf-8")
        statements = self.data / "statement"
        statements.mkdir()
        (statements / "imported-2025.pdf").write_bytes(self.pdf)
        self.sign_in()
        renamed = self.client.patch("/admin/api/contests/imported-2025", headers=self.write_headers, data={
            "id": "new-id-2025", "title": edition["title"], "year": "2025", "region": "regional",
        })
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(self.client.delete("/admin/api/contests/new-id-2025",
                                            headers=self.write_headers).status_code, 204)

        # The import file still contains the original record.
        self.client = self.make_client()
        self.sign_in()
        for path in ("/api/contests", "/admin/api/contests"):
            self.assertEqual(self.client.get(path).json, [])
        self.assertEqual(self.client.get("/admin/api/coverage").json["rows"], [])
        for contest_id in ("imported-2025", "new-id-2025"):
            self.assertEqual(self.client.get(f"/contests/{contest_id}").status_code, 404)
            self.assertEqual(self.client.get(f"/admin/statements/{contest_id}").status_code, 404)

    def test_imported_metadata_can_be_edited_without_a_pdf(self):
        fixture = {"contests": [{
            "id": "imported-2025", "title": "Published title", "official_title": "Published title",
            "year": 2025, "region": "regional", "area": "Asia East",
            "existence": "Documented", "pdf_status": "PDF not found",
        }], "series": []}
        (self.data / ".contest-catalogue.json").write_text(json.dumps(fixture), encoding="utf-8")
        self.sign_in()
        record, = self.client.get("/admin/api/contests").json
        self.assertTrue(record["catalog_record"])
        fields = {"id": record["id"], "title": "Edited title", "year": "2024",
                  "region": "subregional", "area": "Asia East Continent"}
        response = self.client.patch("/admin/api/contests/imported-2025",
                                     headers=self.write_headers, data=fields)
        self.assertEqual(response.status_code, 200)
        self.client = self.make_client()
        self.sign_in()
        record, = self.client.get("/admin/api/contests").json
        self.assertEqual((record["title"], record["year"], record["region"], record["area"]),
                         ("Edited title", 2024, "subregional", "Asia East"))
        coverage, = self.client.get("/admin/api/coverage").json["rows"]
        self.assertEqual(coverage["title"], "Edited title")
        self.assertEqual(self.client.get("/api/contests").json, [])

        fields["file"] = self.upload("statement.pdf")
        response = self.client.patch("/admin/api/contests/imported-2025",
                                     headers=self.write_headers, data=fields)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/contests/imported-2025").json["title"], "Edited title")
        with self.client.get("/api/contests/imported-2025/pdf") as response:
            self.assertEqual(response.data, self.pdf)

    def test_imported_contest_rename_moves_statement_and_tutorial(self):
        fixture = {"contests": [{
            "id": "old-2025", "title": "Contest", "year": 2025, "region": "regional",
            "existence": "Documented", "pdf_status": "PDF not found",
        }], "series": []}
        (self.data / ".contest-catalogue.json").write_text(json.dumps(fixture), encoding="utf-8")
        folders = [self.data / name for name in (".private-pdfs", ".private-tutorials")]
        for folder in folders:
            folder.mkdir()
            shutil.copyfile(PDF, folder / "old-2025.pdf")
        self.sign_in()
        fields = {"id": "new-2025", "title": "Contest", "year": "2025", "region": "regional"}
        response = self.client.patch("/admin/api/contests/old-2025",
                                     headers=self.write_headers, data=fields)
        self.assertEqual(response.status_code, 200)
        for folder in folders:
            self.assertFalse((folder / "old-2025.pdf").exists())
            self.assertEqual((folder / "new-2025.pdf").read_bytes(), self.pdf)
        record, = self.client.get("/api/contests").json
        self.assertEqual(record["id"], "new-2025")
        for field in ("statement_url", "tutorial_url"):
            with self.client.get(record[field]) as response:
                self.assertEqual(response.data, self.pdf)
        coverage, = self.client.get("/admin/api/coverage").json["rows"]
        self.assertEqual(coverage["id"], "new-2025")
        self.assertTrue(coverage["private_copy"])

    def test_ec_duplicate_booklet_attaches_to_canonical_online_edition(self):
        primary = {"id": "asia-east-online-1-2026", "title": "2026 ICPC Asia EC Regionals Online Contest (I)",
                   "year": 2026, "region": "subregional", "existence": "Documented", "pdf_status": "PDF not found"}
        duplicate = dict(primary, id="asia-east-continent-online-contest-2026", region="regional",
                         title="The 2026 ICPC Asia East Continent Online Contest (I)")
        (self.data / ".contest-catalogue.json").write_text(
            json.dumps({"contests": [primary], "series": []}), encoding="utf-8"
        )
        (self.data / ".icpcarchives-editions.json").write_text(
            json.dumps({duplicate["id"]: duplicate}), encoding="utf-8"
        )
        statements = self.data / ".private-pdfs"
        statements.mkdir()
        shutil.copyfile(PDF, statements / f'{duplicate["id"]}.pdf')
        self.sign_in()
        record, = self.client.get("/api/contests").json
        self.assertEqual(record["id"], primary["id"])
        self.assertEqual(record["region"], "subregional")
        self.assertIn(duplicate["id"], record["statement_url"])
        response = self.client.patch("/admin/api/contests/" + primary["id"], headers=self.write_headers,
                                     data={**primary, "id": "aec-online-i-2026"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue((statements / "aec-online-i-2026.pdf").is_file())
        record, = self.client.get("/api/contests").json
        self.assertEqual(record["id"], "aec-online-i-2026")

    def test_discovers_and_serves_pdfs_from_data_directory(self):
        shutil.copyfile(PDF, self.data / PDF.name)
        self.sign_in()
        contest, = self.client.get("/api/contests").get_json()
        self.assertEqual(contest["title"], "2025 ICPC World Finals")
        with self.client.get(f"/api/contests/{contest['id']}/pdf?download=1") as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertEqual(response.data, self.pdf)

    def test_problem_reader_serves_only_the_selected_pdf_pages(self):
        writer = PdfWriter()
        for width in (100, 200, 300, 400):
            writer.add_blank_page(width, 600)
        writer.add_outline_item("Problem A: First", 1)
        writer.add_outline_item("Problem B: A $k^2$ Title", 3)
        writer.write(self.data / "kyrgyzstan-2026.pdf")

        endpoint = "/api/contests/kyrgyzstan-2026/problems"
        self.assertEqual(self.client.get(f"{endpoint}/A/pdf").status_code, 401)
        self.assertEqual(self.client.get(f"{endpoint}/A").status_code, 401)
        self.sign_in()
        page = self.client.get("/contests/kyrgyzstan-2026/problems/A")
        self.assertIn(f'src="{endpoint}/A/pdf"'.encode(), page.data)
        self.assertIn(rb"The \(n^2 + 1\) Conjecture", page.data)
        self.assertIn(b"MathJax", page.data)
        contest_page = self.client.get("/contests/kyrgyzstan-2026")
        self.assertIn(rb"A \(k^2\) Title", contest_page.data)
        self.assertIn(b"MathJax", contest_page.data)
        for label, expected in [("A", [200, 300]), ("B", [400])]:
            with self.client.get(f"{endpoint}/{label}/pdf") as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "application/pdf")
                self.assertEqual([page.mediabox.width for page in PdfReader(BytesIO(response.data)).pages], expected)
        self.assertEqual(self.client.get(f"{endpoint}/C/pdf").status_code, 404)
        self.assertEqual(self.client.get(f"{endpoint}/C").status_code, 404)
        self.assertIsNone(self.client.get(f"{endpoint}/A").json["statement_html"])

        all_url = "/contests/kyrgyzstan-2026/problems"
        self.assertIn(f'href="{all_url}"'.encode(), contest_page.data)
        empty_view = self.client.get(all_url).data
        self.assertIn(b"HTML statement unavailable.", empty_view)
        self.assertIn(f'href="{endpoint}/A/pdf"'.encode(), empty_view)
        for label in ("A", "B"):
            result = self.client.patch(f"/admin{endpoint}/{label}", headers=self.write_headers, json={
                "statement_html": f"<p>Statement body for {label}.</p>",
                "time_limit": "2 seconds",
                "samples": [{"input": label, "output": label.lower()}],
            })
            self.assertEqual(result.status_code, 200)
        all_page = self.client.get(all_url)
        self.assertEqual(all_page.status_code, 200)
        self.assertIn(b'href="#problem-A"', all_page.data)
        self.assertIn(b'href="#problem-B"', all_page.data)
        self.assertLess(all_page.data.index(b"Statement body for A."), all_page.data.index(b"Statement body for B."))
        self.assertEqual(all_page.data.count(b'class="sample-table"'), 2)
        self.assertEqual(all_page.data.count(b"<dd>2 seconds</dd>"), 2)
        self.assertNotIn(b"<iframe", all_page.data)
        signed_out = self.make_client().get(all_url)
        self.assertEqual(signed_out.status_code, 303)
        self.assertIn("next=contest_problems_page", signed_out.location)
        self.assertEqual(self.client.get(signed_out.location).location, all_url)

    def test_agent_queue_lists_pending_problems_and_accepts_completed_work(self):
        writer = PdfWriter()
        writer.add_blank_page(100, 600)
        writer.add_blank_page(200, 600)
        writer.add_outline_item("Problem A: First", 0)
        writer.add_outline_item("Problem B: Second", 1)
        writer.write(self.data / "agent-booklet.pdf")

        self.assertEqual(self.client.get("/admin/agent").location, "/admin/login?next=agent_jobs")
        self.assertEqual(self.client.get("/admin/agent?format=json").status_code, 401)
        self.sign_in()
        page = self.client.get("/admin/agent")
        self.assertIn(b"Terminal agent prompt", page.data)
        self.assertIn(b"Copy prompt", page.data)
        self.assertIn(b"X-Archive-Agent-Token: ", page.data)
        self.assertNotIn(b"$ICPC_AGENT_TOKEN", page.data)
        self.assertIn(b"$ARCHIVE_ORIGIN/admin/agent?format=json", page.data)
        self.assertIn(b"Problem B", page.data)
        queue = self.client.get("/admin/agent", headers={"Accept": "application/json"}).json
        job, = queue["jobs"]
        self.assertEqual(job["label"], "A")
        self.assertTrue(queue["instructions"])
        self.assertEqual(queue["csrf_token"], self.write_headers["X-Archive-CSRF"])
        next_page = self.client.get("/admin/agent", query_string={
            "format": "json", "after": queue["next_cursor"],
        }).json
        self.assertEqual([job["label"] for job in next_page["jobs"]], ["B"])
        with self.client.get(job["pdf_url"]) as response:
            self.assertEqual(len(PdfReader(BytesIO(response.data)).pages), 1)
        self.assertFalse((self.data / ".problem-html").exists())

        payload = {"statement_html": "<p>Finished statement.</p>", "source_sha256": "stale"}
        self.assertEqual(self.client.patch(job["update_url"], json=payload, headers=self.write_headers).status_code, 409)
        payload["source_sha256"] = job["source_sha256"]
        self.assertEqual(self.client.patch(job["update_url"], json=payload, headers=self.write_headers).status_code, 200)
        remaining = self.client.get("/admin/agent?format=json").json
        self.assertEqual([job["label"] for job in remaining["jobs"]], ["B"])
        self.assertIsNone(remaining["next_cursor"])
        coverage_url = f"/admin/api/coverage/contests/{job['contest_id']}/statements"
        self.assertEqual(self.make_client().get(coverage_url).status_code, 401)
        coverage = self.client.get(coverage_url).json
        self.assertEqual((coverage["finished"], coverage["total"]), (1, 2))
        self.assertEqual([(row["label"], row["finished_statement"]) for row in coverage["problems"]],
                         [("A", True), ("B", False)])

        problem_url = f"/contests/{job['contest_id']}/problems/A"
        toggle_url = f"/admin{problem_url}/finished"
        self.assertIn(b'aria-checked="true"', self.client.get(problem_url).data)
        form = {"source_sha256": job["source_sha256"], "finished_statement": "false"}
        self.assertEqual(self.client.post(toggle_url, data=form).status_code, 403)
        form["csrf"] = self.write_headers["X-Archive-CSRF"]
        result = self.client.post(toggle_url, data=form)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.location, problem_url)
        self.assertIn(b'aria-checked="false"', self.client.get(problem_url).data)
        self.assertEqual(self.client.get("/admin/agent?format=json").json["jobs"][0]["label"], "A")
        statement = self.client.get(f"/api{problem_url}").json
        self.assertFalse(statement["finished_statement"])
        self.assertEqual(self.client.get(coverage_url).json["finished"], 0)
        self.assertEqual(statement["statement_html"], payload["statement_html"])
        form["finished_statement"] = "true"
        self.assertEqual(self.client.post(toggle_url, data=form).status_code, 303)
        self.assertTrue(self.client.get(f"/api{problem_url}").json["finished_statement"])
        self.assertEqual(self.client.get("/admin/agent?format=json").json["jobs"][0]["label"], "B")

    def test_classification_queue_uses_saved_html_and_rejects_stale_results(self):
        shutil.copyfile(PDF, self.data / "classification.pdf")
        self.sign_in()
        with patch.dict("os.environ", {"ICPC_AGENT_TOKEN": "classification-test-token"}):
            agent = self.make_client()
        headers = {"X-Archive-Agent-Token": "classification-test-token"}
        queue_url = "/admin/agent?queue=classification&format=json"
        self.assertEqual(agent.get(queue_url).status_code, 401)
        self.assertEqual(agent.get(queue_url, headers=headers).json["jobs"], [])
        self.assertFalse((self.data / ".problem-html").exists())

        contest, = self.client.get("/api/contests").json
        api_url = f"/api/contests/{contest['id']}/problems/A"
        statement = self.client.get(api_url).json
        self.assertFalse(statement["finished_statement"])
        self.assertEqual(agent.get(queue_url, headers=headers).json["jobs"], [])
        self.client.patch(f"/admin{api_url}", headers=self.write_headers,
                          json={"statement_html": statement["statement_html"]})
        with patch("app.problem_index", side_effect=AssertionError("Classification must not index PDFs")):
            queue = agent.get(queue_url, headers=headers).json
        job, = queue["jobs"]
        self.assertEqual(queue["queue"], "classification")
        self.assertEqual(job["statement_html"], statement["statement_html"])
        self.assertEqual(job["samples"], statement["samples"])
        page = self.client.get("/admin/agent?queue=classification")
        self.assertIn(b"Pending classifications", page.data)
        self.assertIn(b"statement_sha256", page.data)
        self.assertNotIn(b"Download its PDF to a temporary file", page.data)

        submission = {
            "source_sha256": job["source_sha256"],
            "statement_sha256": job["statement_sha256"],
            "tags": ["Dynamic Programming", "dynamic programming"],
            "difficulty": "medium",
        }
        self.assertEqual(agent.patch(job["update_url"], json=submission).status_code, 401)
        result = agent.patch(job["update_url"], json=submission, headers=headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["tags"], ["dynamic programming"])
        self.assertEqual(agent.get(queue_url, headers=headers).json["jobs"], [])
        self.assertEqual(self.client.get(api_url).json["difficulty"], "medium")
        self.assertIn(b"<dd>dynamic programming</dd>", self.client.get(job["problem_url"]).data)
        all_problems = self.client.get(f"/contests/{contest['id']}/problems")
        self.assertEqual(all_problems.status_code, 200)
        self.assertIn(b"<dt>Difficulty</dt><dd>Medium</dd>", all_problems.data)
        self.assertIn(b"<dt>Tags</dt><dd>dynamic programming</dd>", all_problems.data)
        self.assertIn(b"A route has checkpoints", all_problems.data)

        updated = self.client.patch(f"/admin{api_url}", headers=self.write_headers,
                                    json={"statement_html": "<p>Edited statement.</p>"})
        self.assertIsNone(updated.json["difficulty"])
        new_job, = agent.get(queue_url, headers=headers).json["jobs"]
        self.assertNotEqual(new_job["statement_sha256"], job["statement_sha256"])
        self.assertEqual(agent.patch(job["update_url"], json=submission, headers=headers).status_code, 409)

        shutil.copyfile(PDF, self.data / "second-classification.pdf")
        other = next(row["id"] for row in self.client.get("/api/contests").json if row["id"] != contest["id"])
        response = self.client.patch(f"/admin/api/contests/{other}/problems/A", headers=self.write_headers,
                                     json={"statement_html": "<p>Another finished statement.</p>"})
        self.assertEqual(response.status_code, 200)
        with patch("app.monotonic", side_effect=[0, 5]):
            batch = agent.get(queue_url, headers=headers).json
        self.assertEqual([row["contest_id"] for row in batch["jobs"]], [contest["id"]])
        self.assertEqual(batch["next_cursor"], f"{contest['id']}/~")
        next_batch = agent.get("/admin/agent", query_string={"queue": "classification", "format": "json",
                                                            "after": batch["next_cursor"]}, headers=headers).json
        self.assertEqual([row["contest_id"] for row in next_batch["jobs"]], [other])
        self.assertIsNone(next_batch["next_cursor"])

    def test_admin_can_manage_prompt_gallery_and_select_transcription_prompt(self):
        url = "/admin/agent/prompt"
        self.assertEqual(self.client.get(url).location, "/admin/login?next=edit_agent_prompt")
        self.sign_in()
        self.assertEqual(self.client.get("/admin/prompt").status_code, 404)
        page = self.client.get(url)
        self.assertIn(b"Prompt gallery", page.data)
        self.assertIn(b"Preserve the statement, constraints", page.data)

        new_url = f"{url}/new"
        self.assertIn(b"New prompt", self.client.get(new_url).data)
        formatting = "Use <h3> for headings.\n\nPreserve the exact sample whitespace."
        values = {"name": "Custom transcription", "purpose": "Contest formatting", "body": formatting}
        self.assertEqual(self.client.post(new_url, data=values).status_code, 403)
        values["csrf"] = self.write_headers["X-Archive-CSRF"]
        result = self.client.post(new_url, data=values)
        self.assertEqual(result.status_code, 303)
        gallery = self.client.get(result.location).get_data(as_text=True)
        self.assertIn("Prompt saved.", gallery)
        self.assertIn("Contest formatting", gallery)
        self.assertIn(formatting, unescape(gallery))
        edit_url = re.search(r'href="(/admin/agent/prompt/\d+)">Edit prompt</a>', gallery.split("Custom transcription", 1)[1])[1]
        self.assertIn("Custom transcription", self.client.get(edit_url).get_data(as_text=True))
        self.assertNotIn(formatting, self.client.get("/admin/agent?format=json").json["instructions"])

        values.update(name="Transcription v2", is_transcription_default="1")
        self.assertEqual(self.client.post(edit_url, data=values).status_code, 303)
        self.client = self.make_client()
        self.sign_in()
        gallery = self.client.get(url).get_data(as_text=True)
        self.assertIn("Transcription v2", gallery)
        self.assertNotIn("Custom transcription", gallery)
        prompt = self.client.get("/admin/agent").get_data(as_text=True)
        self.assertIn(formatting, unescape(prompt))
        interactive = "For interactive samples, interleave judge and contestant messages in chronological order."
        example = r'{"input":"\n12\n","output":"1 1 1\n\n1 1 1"}'
        self.assertIn(interactive, prompt)
        self.assertIn(example, unescape(prompt))
        self.assertIn("X-Archive-Agent-Token", prompt)
        self.assertIn('href="/admin/agent/prompt"', prompt)
        queue = self.client.get("/admin/agent?format=json").json
        self.assertIn(formatting, queue["instructions"])
        self.assertTrue(any(interactive in instruction and example in instruction for instruction in queue["instructions"]))
        self.assertNotIn("Preserve the statement, constraints", " ".join(queue["instructions"]))

        self.assertEqual(self.client.post(f"{edit_url}/delete").status_code, 403)
        response = self.client.post(f"{edit_url}/delete", data={"csrf": self.write_headers["X-Archive-CSRF"]})
        self.assertEqual(response.status_code, 303)
        gallery = self.client.get(response.location).get_data(as_text=True)
        self.assertIn("Prompt deleted.", gallery)
        self.assertNotIn("Transcription v2", gallery)
        self.assertEqual(self.client.get(edit_url).status_code, 404)
        self.assertIn("Preserve the statement, constraints",
                      " ".join(self.client.get("/admin/agent?format=json").json["instructions"]))

    def test_prompt_gallery_preserves_saved_formatting_from_previous_version(self):
        self.data = self.data / "legacy"
        self.data.mkdir()
        with sqlite3.connect(self.data / ".archive.sqlite3") as db:
            db.execute("CREATE TABLE agent_prompt (id INTEGER PRIMARY KEY, formatting TEXT NOT NULL)")
            db.execute("INSERT INTO agent_prompt VALUES (1, ?)", ("Existing custom instructions",))
        self.client = self.make_client()
        self.sign_in()
        gallery = self.client.get("/admin/agent/prompt").get_data(as_text=True)
        self.assertIn("Existing custom instructions", gallery)
        self.assertIn("Active for statement transcription", gallery)
        self.assertIn("Existing custom instructions",
                      self.client.get("/admin/agent?format=json").json["instructions"])

    def test_classification_prompt_is_seeded_for_existing_galleries_and_editable(self):
        self.data = self.data / "existing-gallery"
        self.data.mkdir()
        with sqlite3.connect(self.data / ".archive.sqlite3") as db:
            db.execute("""CREATE TABLE agent_prompts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                purpose TEXT NOT NULL, body TEXT NOT NULL, is_transcription_default INTEGER NOT NULL DEFAULT 0)""")
            db.execute("INSERT INTO agent_prompts VALUES (1, 'Existing', '', 'Existing workflow', 1)")
        self.client = self.make_client()
        self.sign_in()
        gallery = self.client.get("/admin/agent/prompt").get_data(as_text=True)
        self.assertIn("Tags and difficulty", gallery)
        self.assertIn("Active for tags and difficulty", gallery)

        url = "/admin/agent/prompt/2"
        instructions = "Prefer the primary algorithm and assign one topic tag."
        response = self.client.post(url, data={
            "csrf": self.write_headers["X-Archive-CSRF"], "name": "Tags and difficulty",
            "purpose": "Problem classification", "body": instructions, "is_classification_default": "1",
        })
        self.assertEqual(response.status_code, 303)
        queue = self.client.get("/admin/agent?queue=classification&format=json").json
        self.assertIn(instructions, queue["instructions"])
        self.assertIn("statement_sha256", " ".join(queue["instructions"]))
        self.assertIn(instructions, self.client.get("/admin/agent?queue=classification").get_data(as_text=True))
        self.assertIn("Existing workflow", self.client.get("/admin/agent?format=json").json["instructions"])

    def test_agent_prompt_provisions_a_persistent_token_without_configuration(self):
        with patch.dict("os.environ", {"ICPC_AGENT_TOKEN": ""}):
            self.client = self.make_client()
            self.sign_in()
            page = self.client.get("/admin/agent")
            prompt = unescape(page.get_data(as_text=True))
            token = re.search(r"-H 'X-Archive-Agent-Token: ([A-Za-z0-9_-]+)'", prompt)[1]
            self.assertNotIn("$ICPC_AGENT_TOKEN", prompt)
            self.assertNotIn(token, self.client.get("/admin/agent?format=json").get_data(as_text=True))
            fresh_client = self.make_client()
            response = fresh_client.get("/admin/agent?format=json", headers={"X-Archive-Agent-Token": token})
            self.assertEqual(response.status_code, 200)

    def test_agent_bearer_token_works_without_admin_session(self):
        shutil.copyfile(PDF, self.data / "booklet.pdf")
        with patch.dict("os.environ", {"ICPC_AGENT_TOKEN": "test-agent-token"}):
            client = self.make_client()
        url = "/admin/agent?format=json"
        headers = {"X-Archive-Agent-Token": "test-agent-token"}
        self.assertEqual(client.get(url, headers={"X-Archive-Agent-Token": "wrong-token"}).status_code, 401)
        response = client.get(url, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Set-Cookie", response.headers)
        self.assertIsNone(response.json["csrf_token"])
        self.assertIn("X-Archive-Agent-Token", response.json["instructions"][0])
        job, = response.json["jobs"]
        self.assertEqual(client.get(job["pdf_url"]).status_code, 401)
        with client.get(job["pdf_url"], headers=headers) as pdf:
            self.assertEqual(pdf.status_code, 200)
            self.assertEqual(len(PdfReader(BytesIO(pdf.data)).pages), 1)
        payload = {"statement_html": "<p>Finished by an agent.</p>", "source_sha256": job["source_sha256"]}
        self.assertEqual(client.patch(job["update_url"], json=payload).status_code, 401)
        self.assertEqual(client.patch(job["update_url"], json=payload, headers=headers).status_code, 200)
        self.assertEqual(client.get(url, headers=headers).json["jobs"], [])
        self.assertEqual(client.get("/admin/api/contests", headers=headers).status_code, 401)
        self.assertEqual(client.delete(f"/admin/api/contests/{job['contest_id']}", headers=headers).status_code, 401)
        self.assertNotIn(b"test-agent-token", client.get("/admin/agent", headers=headers).data)
        self.assertNotIn(b"test-agent-token", client.get(url, headers=headers).data)
        self.client = client
        self.sign_in()
        page = self.client.get("/admin/agent")
        prompt_page = unescape(page.get_data(as_text=True))
        self.assertIn("-H 'X-Archive-Agent-Token: test-agent-token'", prompt_page)
        self.assertNotIn("$ICPC_AGENT_TOKEN", prompt_page)
        self.assertTrue(page.cache_control.no_store)
        self.assertNotIn(b"test-agent-token", self.client.get(url).data)

    def test_problem_page_generates_and_reads_cached_html(self):
        shutil.copyfile(PDF, self.data / "booklet.pdf")
        self.sign_in()
        contest, = self.client.get("/api/contests").json
        url = f"/contests/{contest['id']}/problems/A"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"MathJax", response.data)
        self.assertIn(b"A route has checkpoints", response.data)
        self.assertIn(b'<table class="sample-table"', response.data)
        self.assertIn(b'<th scope="col">Sample input</th><th scope="col">Sample output</th>', response.data)
        self.assertIn(b"<pre><code>4</code></pre>", response.data)
        self.assertNotIn(b"SAMPLE PROBLEMSET", response.data)
        cached, = (self.data / ".problem-html").glob("*/problem-A.html")
        cached.write_text("<p>Edited statement</p>", encoding="utf-8")
        self.assertIn(b"<p>Edited statement</p>", self.client.get(url).data)
        cached.write_text("<p onload='bad()'>Unsafe</p>", encoding="utf-8")
        response = self.client.get(url)
        self.assertNotIn(b"onload", response.data)
        self.assertIn(b"A route has checkpoints", response.data)

        api_url = f"/api{url}"
        admin_url = f"/admin{api_url}"
        original = self.client.get(api_url).json
        self.assertEqual(original["title"], "Checkpoint Hops")
        self.assertEqual(original["pdf_url"], f"{api_url}/pdf")
        self.assertNotIn("<pre>4</pre>", original["statement_html"])
        self.assertEqual(original["samples"], [{"input": "4", "output": "5"}])
        self.assertFalse(original["finished_statement"])
        self.assertIsNone(original["time_limit"])
        header = {
            "problem_name": "Checkpoint Hops with Limits",
            "input_limit": "standard input",
            "output_limit": "results.out",
            "time_limit": "2 seconds",
            "memory_limit": "256 MB",
        }
        samples = [{"input": "\n  4 < 5\n", "output": "5\n"}, {"input": "", "output": None}]
        updated = {"statement_html": r"<p>New statement with \(n^2\).</p>", "samples": samples, **header}
        self.assertEqual(self.client.patch(admin_url, json=updated).status_code, 403)
        invalid = self.client.patch(admin_url, headers=self.write_headers,
                                    json={"statement_html": "<p onclick='bad()'>Unsafe</p>"})
        self.assertEqual(invalid.status_code, 400)
        invalid_header = self.client.patch(admin_url, headers=self.write_headers,
                                           json={**updated, "time_limit": [2]})
        self.assertEqual(invalid_header.status_code, 400)
        invalid_samples = self.client.patch(admin_url, headers=self.write_headers,
                                            json={**updated, "samples": [{"input": 4, "output": "5"}]})
        self.assertEqual(invalid_samples.status_code, 400)
        reply = self.client.patch(admin_url, headers=self.write_headers, json=updated)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json["statement_html"], updated["statement_html"])
        self.assertEqual(reply.json["samples"], samples)
        self.assertEqual(self.client.get(api_url).json, reply.json)
        for field, value in header.items():
            self.assertEqual(reply.json[field], value)
        page = self.client.get(url).data
        self.assertIn(updated["statement_html"].encode(), page)
        self.assertRegex(page, rb"<tr>\s*<td><pre><code>\n  4 &lt; 5\n</code></pre></td>\s*"
                               rb"<td><pre><code>5\n</code></pre></td>\s*</tr>")
        for value in header.values():
            self.assertIn(value.encode(), page)
        partial = self.client.patch(admin_url, headers=self.write_headers,
                                    json={"statement_html": updated["statement_html"], "output_limit": None})
        self.assertEqual(partial.status_code, 200)
        self.assertIsNone(partial.json["output_limit"])
        self.assertEqual(partial.json["time_limit"], "2 seconds")
        self.assertEqual(partial.json["samples"], samples)
        cleared = self.client.patch(admin_url, headers=self.write_headers,
                                    json={"statement_html": updated["statement_html"], "samples": []})
        self.assertEqual(cleared.json["samples"], [])
        self.assertEqual(self.client.get(api_url).json["samples"], [])

        ordered_html = ("<p>Before samples.</p><sample>1</sample><p>First explanation.</p>"
                        "<sample>2</sample><p>Second explanation.</p>")
        ordered = self.client.patch(admin_url, headers=self.write_headers,
                                    json={"statement_html": ordered_html, "samples": samples})
        self.assertEqual(ordered.status_code, 200)
        self.assertEqual(self.client.get(api_url).json["samples"], samples)
        page = self.client.get(url).get_data(as_text=True)
        for rendered in (page, self.client.get(url.rsplit("/", 1)[0]).get_data(as_text=True)):
            self.assertRegex(rendered, r"(?s)Sample input #1.*First explanation\..*Sample input #2.*Second explanation\.")
            self.assertEqual(rendered.count('class="sample-table"'), 2)
        for bad_html in ("<sample>2</sample><sample>1</sample>", "<sample>1</sample><sample>1</sample>",
                         "<sample>1</sample>", "<sample>1</sample><sample>3</sample>"):
            invalid = self.client.patch(admin_url, headers=self.write_headers, json={"statement_html": bad_html})
            self.assertEqual(invalid.status_code, 400)

    def test_problem_figures_crop_the_rotated_problem_pdf_and_render_inline(self):
        with pymupdf.open() as pdf:
            pdf.new_page()
            page = pdf.new_page(width=400, height=200)
            page.draw_rect((20, 20, 60, 60), color=(1, 0, 0), fill=(1, 0, 0))
            page.draw_rect((280, 100, 320, 140), color=(0, 0, 1), fill=(0, 0, 1))
            page.set_rotation(90)
            pdf.set_toc([[1, "Problem A: Diagram", 2]])
            pdf.save(self.data / "figure-contest.pdf")

        self.sign_in()
        endpoint = "/api/contests/figure-contest/problems/A"
        admin_url = f"/admin{endpoint}"
        image_url = f"{endpoint}/figures/1.svg"
        self.assertEqual(self.make_client().get(image_url).status_code, 401)
        figure = {"page": 1, "bbox": [0.65, 0, 0.95, 0.2], "alt": "Red <square>", "caption": "Figure 1"}
        html = "<p>Before the figure.</p><figure>1</figure><p>After the figure.</p>"
        for payload in [
            {"statement_html": html, "figures": [{**figure, "page": 2}]},
            {"statement_html": html, "figures": [{**figure, "bbox": [0.9, 0, 0.1, 1]}]},
            {"statement_html": html, "figures": []},
            {"statement_html": '<figure onclick="x()">1</figure>', "figures": [figure]},
        ]:
            self.assertEqual(self.client.patch(admin_url, headers=self.write_headers, json=payload).status_code, 400)

        reply = self.client.patch(admin_url, headers=self.write_headers, json={
            "statement_html": html, "figures": [figure],
        })
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json["figures"], [{**figure, "url": image_url}])
        self.assertEqual(self.client.get(endpoint).json, reply.json)

        for path in ("/contests/figure-contest/problems", "/contests/figure-contest/problems/A"):
            page = self.client.get(path).data
            self.assertIn(f'src="{image_url}"'.encode(), page)
            self.assertIn(b'alt="Red &lt;square&gt;"', page)
            self.assertIn(b"<figcaption>Figure 1</figcaption>", page)
            self.assertLess(page.index(b"Before the figure."), page.index(image_url.encode()))
            self.assertLess(page.index(image_url.encode()), page.index(b"After the figure."))
            self.assertNotIn(b"<figure>1</figure>", page)

        image = self.client.get(image_url)
        self.assertEqual(image.mimetype, "image/svg+xml")
        self.assertIn(b'viewBox="0 0 60 80"', image.data)
        self.assertIn(b"<path", image.data)
        self.assertNotIn(b"<image", image.data)
        with pymupdf.open(stream=image.data, filetype="svg") as svg:
            rendered = svg[0].get_pixmap()
            self.assertEqual(rendered.pixel(30, 40), (255, 0, 0))
        self.assertEqual(self.client.get(f"{endpoint}/figures/2.svg").status_code, 404)

    def test_open_contest_uses_curated_metadata_and_attribution(self):
        folder = self.data / "open"
        folder.mkdir()
        shutil.copyfile(PDF, folder / "nwerc-2025.pdf")
        self.sign_in()
        contest, = self.client.get("/api/contests").get_json()
        self.assertEqual(contest["id"], "nwerc-2025")
        self.assertIn("Northwestern Europe", contest["title"])
        self.assertIn(b"<dt>Contest date</dt><dd>2025-11-30</dd>",
                      self.client.get("/contests/nwerc-2025").data)
        self.assertEqual(contest["region"], "regional")
        self.assertEqual(contest["attribution"]["license"], "CC BY-SA 4.0")
        self.assertEqual(contest["attribution"]["url"], "https://2025.nwerc.eu/problem-set.pdf")

    def test_bulk_import_with_editable_unique_ids_and_persistence(self):
        self.sign_in()
        response = self.client.post("/admin/api/inspect", headers=self.write_headers, data={
            "files": [self.upload("first.pdf"), self.upload("second.pdf")],
        })
        self.assertEqual(response.status_code, 200)
        first, second = response.get_json()
        self.assertEqual(first["title"], "2025 ICPC World Finals")
        self.assertNotEqual(first["id"], second["id"])

        first.update(id="custom-id", date="2025-08-30")
        response = self.client.post("/admin/api/contests", headers=self.write_headers, data={
            "records": json.dumps([first, second]),
            "files": [self.upload("first.pdf"), self.upload("second.pdf")],
        })
        self.assertEqual(response.status_code, 201)

        response = self.client.patch("/admin/api/contests/custom-id", headers=self.write_headers, data={
            "id": "updated-id", "title": "Updated title", "year": "2025", "region": "World Finals",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<dt>Contest date</dt><dd>2025-08-30</dd>",
                      self.client.get("/contests/updated-id").data)
        details = {"id": "updated-id", "title": "Updated title", "year": "2025", "region": "World Finals"}
        for contest_date, status, expected in [("2025-02-29", 400, b"2025-08-30"),
                                               ("2025-09-01", 200, b"2025-09-01"),
                                               ("", 200, b"Unknown")]:
            response = self.client.patch("/admin/api/contests/updated-id", headers=self.write_headers,
                                         data={**details, "date": contest_date})
            self.assertEqual(response.status_code, status)
            self.assertIn(b"<dt>Contest date</dt><dd>" + expected + b"</dd>",
                          self.client.get("/contests/updated-id").data)
        response = self.client.delete("/admin/api/contests/updated-id", headers=self.write_headers)
        self.assertEqual(response.status_code, 204)

        self.client = self.make_client()
        self.sign_in()
        remaining, = self.client.get("/api/contests").get_json()
        self.assertEqual(remaining["id"], second["id"])

    def test_bulk_import_rolls_back_on_duplicate_id(self):
        self.sign_in()
        record = {"id": "duplicate", "title": "Contest", "year": "2025", "region": "Regional"}
        response = self.client.post("/admin/api/contests", headers=self.write_headers, data={
            "records": json.dumps([record, record]),
            "files": [self.upload("first.pdf"), self.upload("second.pdf")],
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/contests").get_json(), [])
        self.assertEqual(list((self.data / ".uploads").iterdir()), [])
