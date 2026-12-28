import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from powerkit.settings import Settings
from powerkit.web import create_app


class CleanerApiTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.client = TestClient(create_app(Settings(home=self.home)))
        self.addCleanup(self.client.close)

    def test_repair(self):
        c = self.client
        self.assertEqual(c.get("/clean.js").status_code, 200)
        self.assertIn("review_v1", c.get("/api/v1/clean/presets").json()["items"])
        old = c.post("/api/v1/samples/broken96/import", json={}).json()["dataset_id"]
        body = {
            "source": {"dataset_id": old},
            "recipe": {"preset": "review_v1", "fill": "linear"},
        }
        url = "/api/v1/clean/"
        self.assertEqual(c.post(url + "inspect", json=body).json()["gaps"], [[35]])
        r = c.post(url + "preview", json=body).json()
        self.assertEqual(r["counts"]["去重"], 1)
        self.assertFalse(r["issue"])
        self.assertEqual(
            len(c.post(url + "export", json=body).content.splitlines()), 97
        )
        saved = c.post(url + "import", json=body).json()
        self.assertEqual(saved["status"], "valid")
        self.assertNotEqual(old, saved["dataset_id"])
        self.assertEqual(c.get("/api/v1/datasets/" + old).json()["status"], "invalid")

    def test_blocked(self):
        body = {"source": {"sample": "broken96"}, "recipe": {"preset": "review_v1"}}
        self.assertEqual(
            self.client.post("/api/v1/clean/import", json=body).status_code, 422
        )
        self.assertFalse((self.home / "power.sqlite3").exists())
        self.assertEqual(
            self.client.post(
                "/api/v1/clean/preview",
                json=body,
                headers={"origin": "http://example.org"},
            ).status_code,
            403,
        )
