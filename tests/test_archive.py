import json
import shutil
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from app import create_app


PDF = Path(__file__).resolve().parents[1] / "data/examples/2025-icpc-world-finals.pdf"
WRITE_HEADERS = {"X-Archive-Request": "1"}


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.client = self.make_client()
        self.pdf = PDF.read_bytes()

    def make_client(self):
        app = create_app(self.data)
        app.testing = True
        return app.test_client()

    def upload(self, name):
        return BytesIO(self.pdf), name

    def test_home_and_empty_catalog(self):
        public = self.client.get("/")
        admin = self.client.get("/admin/")
        self.assertEqual(public.status_code, 200)
        self.assertEqual(admin.status_code, 200)
        self.assertNotIn(b'data-upload=', public.data)
        self.assertIn(b'data-upload="bulk"', admin.data)
        self.assertEqual(self.client.get("/api/contests").get_json(), [])

    def test_writes_use_admin_routes(self):
        response = self.client.post("/api/contests", headers=WRITE_HEADERS)
        self.assertEqual(response.status_code, 405)
        response = self.client.post("/admin/api/contests")
        self.assertEqual(response.status_code, 403)

    def test_discovers_and_serves_pdfs_from_data_directory(self):
        shutil.copyfile(PDF, self.data / PDF.name)
        contest, = self.client.get("/api/contests").get_json()
        self.assertEqual(contest["title"], "2025 ICPC World Finals")
        with self.client.get(f"/api/contests/{contest['id']}/pdf?download=1") as response:
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertEqual(response.data, self.pdf)

    def test_bulk_import_with_editable_unique_ids_and_persistence(self):
        response = self.client.post("/admin/api/inspect", headers=WRITE_HEADERS, data={
            "files": [self.upload("first.pdf"), self.upload("second.pdf")],
        })
        self.assertEqual(response.status_code, 200)
        first, second = response.get_json()
        self.assertEqual(first["title"], "2025 ICPC World Finals")
        self.assertNotEqual(first["id"], second["id"])

        first["id"] = "custom-id"
        response = self.client.post("/admin/api/contests", headers=WRITE_HEADERS, data={
            "records": json.dumps([first, second]),
            "files": [self.upload("first.pdf"), self.upload("second.pdf")],
        })
        self.assertEqual(response.status_code, 201)

        response = self.client.patch("/admin/api/contests/custom-id", headers=WRITE_HEADERS, data={
            "id": "updated-id", "title": "Updated title", "year": "2025", "region": "World Finals",
        })
        self.assertEqual(response.status_code, 200)
        response = self.client.delete("/admin/api/contests/updated-id", headers=WRITE_HEADERS)
        self.assertEqual(response.status_code, 204)

        remaining, = self.make_client().get("/api/contests").get_json()
        self.assertEqual(remaining["id"], second["id"])

    def test_bulk_import_rolls_back_on_duplicate_id(self):
        record = {"id": "duplicate", "title": "Contest", "year": "2025", "region": "Regional"}
        response = self.client.post("/admin/api/contests", headers=WRITE_HEADERS, data={
            "records": json.dumps([record, record]),
            "files": [self.upload("first.pdf"), self.upload("second.pdf")],
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/api/contests").get_json(), [])
        self.assertEqual(list((self.data / ".uploads").iterdir()), [])
