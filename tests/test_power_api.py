import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from powerkit.models import PowerStorageBusyError
from powerkit.service import PowerService, load_sample_files
from powerkit.settings import Settings, MAX_JSON_BYTES, MAX_CSV_BYTES
from powerkit.web import create_app

D = "/api/v1/datasets"
S = "/api/v1/samples"
R = "/api/v1/runs"


class ApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.client = TestClient(create_app(Settings(home=self.home)))
        self.addCleanup(self.client.close)

    def check(self, response, status, code=None):
        self.assertEqual(response.status_code, status, response.text[:300])
        data = response.json()
        if status >= 400:
            self.assertIn("details", data["error"])
            if code:
                self.assertEqual(data["error"]["code"], code)
        return data

    def sample(self, name, status=201):
        return self.check(self.client.post(f"{S}/{name}/import"), status)["dataset_id"]

    def test_lazy_resources(self):
        for path in ("/", "/styles.css", "/app.js", "/api.js", "/charts.js", "/table.js", "/sim.js"):
            self.assertEqual(self.client.get(path).status_code, 200)
        for path in ("/unknown.js", "/missing", "/api/v1/missing"):
            self.check(self.client.get(path), 404, "NOT_FOUND")
        self.check(self.client.post(S), 405, "METHOD_NOT_ALLOWED")
        self.assertEqual(self.check(self.client.get(S), 200)["total"], 5)
        self.check(self.client.get(S + "?bad=x"), 422)
        self.assertFalse((self.home / "power.sqlite3").exists())

    def test_offline_module_graph(self):
        html = self.client.get("/").text
        self.assertIn('type="module"', html)
        self.assertIn('id="sim"', html)
        for path in ("app.js", "api.js", "charts.js", "table.js", "sim.js"):
            response = self.client.get("/" + path)
            self.assertIn("javascript", response.headers["content-type"])
            self.assertIn("export", response.text)
            self.assertNotIn("innerHTML", response.text)
            self.assertNotIn("https://", response.text)
            self.assertNotIn("http://", response.text)
        self.assertFalse((self.home / "power.sqlite3").exists())

    def test_upload(self):
        meta, csv, _ = load_sample_files("broken96")
        body = dict(meta=meta, csv_text=csv)
        batch = self.check(self.client.post(D, json=body), 201)
        self.assertEqual((batch["status"], batch["error_count"]), ("invalid", 2))
        self.assertTrue(self.check(self.client.post(D, json=body), 200)["reused"])
        path = D + "/" + batch["dataset_id"]
        self.assertEqual(self.client.get(path + "/issues").json()["total"], 2)
        for key in ("url", "path", "file"):
            self.check(self.client.post(D, json={**body, key: "x"}), 422)
        meta, csv, _ = load_sample_files("plan24")
        meta["available_at"] = "2026-12-19T11:00:00+08:00"
        self.check(self.client.post(D, json=dict(meta=meta, csv_text=csv)), 422, "LOOKAHEAD")

    def test_limits(self):
        for length, status in [("-1", 422), ("x", 422), (str(MAX_JSON_BYTES+1), 413)]:
            self.check(self.client.post(D, headers={"Content-Length": length}), status)
        chunks = (b"x" * 1048576 for _ in range(13))
        self.check(self.client.post(D, content=chunks), 413, "LIMIT_EXCEEDED")
        body = dict(meta={}, csv_text="x" * (MAX_CSV_BYTES+1))
        self.check(self.client.post(D, json=body), 413)

    def test_origin(self):
        path = S + "/review24/import"
        for headers in [{"Origin": "http://evil.example"}, {"Origin": "null"},
                        {"Origin": "http://testserver:81"}, {"Sec-Fetch-Site": "cross-site"}]:
            self.check(self.client.post(path, headers=headers), 403, "FORBIDDEN_ORIGIN")
        self.check(self.client.post(path, headers={"Origin": "http://testserver"}, json={}), 201)
        self.check(self.client.post(path, json={"x": 1}), 422)

    def test_queries(self):
        ds = self.sample("review24")
        self.assertEqual(self.sample("review24", 200), ds)
        self.check(self.client.post(S + "/unknown/import"), 404)
        path = D + "/" + ds
        self.assertIn("series", self.check(self.client.get(path), 200))
        self.assertEqual(self.client.get(D + "?market=JS").json()["total"], 1)
        self.assertEqual(self.client.get(D + "?status=invalid").json()["total"], 0)
        for url in (D+"?x=1", D+"?limit=1.5", path+"/rows?slot=1_9", R):
            self.check(self.client.get(url), 422)
        self.check(self.client.get(D+"/missing"), 404)
        rows = self.check(self.client.get(path+"/rows?slot=19"), 200)
        self.assertEqual(rows["items"][0]["source_row"], 20)
        with patch.object(PowerService, "list_datasets", side_effect=PowerStorageBusyError("忙")):
            self.check(self.client.get(D), 503, "DATABASE_BUSY")

    def test_blocked(self):
        for name, code in [("grid96", "WRONG_KIND"), ("broken96", "INVALID_DATASET")]:
            path = f"{D}/{self.sample(name)}/runs"
            self.check(self.client.post(path, json={"operation": "review"}), 409, code)

    def test_snapshots_and_cli(self):
        for name, op in [("plan24", "compare"), ("review24", "review")]:
            ds = self.sample(name)
            path = f"{D}/{ds}/runs"
            body = dict(operation=op, params=load_sample_files(name)[2])
            self.check(self.client.post(path, json=dict(body, extra=True)), 422)
            run = self.check(self.client.post(path, json=body), 201)
            self.assertTrue(self.check(self.client.post(path, json=body), 200)["reused"])
            if op == "compare":
                meta, csv, _ = load_sample_files("review24")
                csv = csv.replace("13,600", "90,900")
                self.check(self.client.post(D, json=dict(meta=meta, csv_text=csv)), 201)
            else:
                summary = run["result"]["summary"]
                self.assertEqual([summary[k] for k in ("total_cost", "ref_cost", "spread_effect")],
                                 ["85400", "85200", "200"])
            with patch("powerkit.engine.settlement.review_day", side_effect=AssertionError):
                stored = self.check(self.client.get(R+"/"+run["run_id"]), 200)
                self.assertEqual(stored, {k: v for k, v in run.items() if k != "reused"})
            cli = subprocess.check_output(
                [sys.executable, "-m", "powerkit.cli", "demo", name, "--json"],
                env=dict(os.environ, POWER_HOME=str(self.home / "cli")))
            expected = json.loads(cli)
            for key in ("result", "assumptions"):
                self.assertEqual(run[key], expected[key])

    def test_concurrent(self):
        def submit(path, body):
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: self.client.post(path, json=body), range(4)))
            self.assertEqual(sorted(r.status_code for r in results), [200, 200, 200, 201])
            return results[0].json()

        ds = submit(S+"/review24/import", {})["dataset_id"]
        submit(f"{D}/{ds}/runs", {"operation": "review"})
        self.assertEqual(self.client.get(D).json()["total"], 1)
        self.assertEqual(self.client.get(R+"?dataset_id="+ds).json()["total"], 1)
