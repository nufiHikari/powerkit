from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples"


class PowerCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-cli-")
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.power_home = self.root / "power-home"
        self.env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "POWER_HOME": str(self.power_home),
            "PYTHONPATH": str(REPO),
            "PYTHONNOUSERSITE": "1",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }

    def test_read_commands(self):
        run = json.loads(self._cli("demo", "review24", "--json").stdout)
        ds = run["dataset_id"]
        for args, key in [
            (["samples"], "items"), (["datasets", "--market", "JS"], "items"),
            (["dataset", ds], "meta"), (["issues", ds], "total"),
            (["rows", ds, "--slot", "19"], "items"),
            (["runs", "--dataset", ds], "items"), (["run-show", run["run_id"]], "result"),
        ]:
            with self.subTest(args=args):
                response = self._cli(*args, "--json")
                self.assertEqual(response.returncode, 0, response.stderr)
                self.assertEqual(len(response.stdout.splitlines()), 1)
                self.assertIn(key, json.loads(response.stdout))
                human = self._cli(*args)
                self.assertEqual(human.returncode, 0)
                self.assertTrue(human.stdout.strip())

    def test_read_errors(self):
        for args in [("dataset", "missing"), ("run-show", "missing"),
                     ("datasets", "--market", "X"), ("datasets", "--limit", "bad")]:
            response = self._cli(*args, "--json")
            self.assertEqual(response.returncode, 2)
            self.assertEqual(len(response.stdout.splitlines()), 1)
            self.assertIn("error", json.loads(response.stdout))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _cli(self, *args: str, cwd: Path = REPO) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "powerkit.cli", *args],
            cwd=cwd,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
        )

    def _json(self, *args: str, expected_code: int | None = None):
        result = self._cli(*args)
        if expected_code is not None:
            self.assertEqual(
                result.returncode,
                expected_code,
                f"args={args}\nstdout={result.stdout}\nstderr={result.stderr}",
            )
        text = result.stdout.strip()
        self.assertTrue(text, f"stdout 为空: stderr={result.stderr}")
        self.assertEqual(
            len(text.splitlines()),
            1,
            f"--json 下 stdout 必须是单个 JSON 对象: {text!r}",
        )
        return json.loads(text), result

    def _meta_file(self, name: str, mutate=None) -> Path:
        meta = json.loads((SAMPLES / name / "meta.json").read_text(encoding="utf-8"))
        if mutate:
            mutate(meta)
        path = self.root / f"{name}-{os.urandom(4).hex()}.json"
        path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return path

    def _assert_stock_side_effects_absent(self) -> None:
        for name in (".env", "alerts.json", "alert_state.json", "watchlists.json", "outputs"):
            self.assertFalse((self.home / name).exists(), name)

    def test_demo_review24_json_matches_hand_values_and_reuses(self) -> None:
        payload, result = self._json("demo", "review24", "--json", expected_code=0)
        self.assertEqual(result.stderr, "")
        self.assertEqual(payload["operation"], "review")
        self.assertEqual(payload["model_id"], "same_point_demo_v1")
        self.assertEqual(payload["engine_version"], "1.0.0")
        self.assertEqual(payload["source_kind"], "synthetic")
        self.assertIs(payload["is_simulation"], True)
        self.assertEqual(payload["params"], {})
        self.assertTrue(payload["run_id"].startswith("run_"))
        self.assertTrue(payload["dataset_id"].startswith("ds_"))
        self.assertFalse(payload["reused"])
        self.assertEqual(payload["market"], "JS")
        self.assertEqual(payload["portfolio_id"], "DEMO_01")
        self.assertEqual(payload["delivery_date"], "2026-12-20")
        self.assertEqual(payload["interval_min"], 60)
        summary = payload["result"]["summary"]
        self.assertEqual(summary["slot_count"], 24)
        self.assertEqual(summary["q_contract"], "240")
        self.assertEqual(summary["q_da"], "242")
        self.assertEqual(summary["q_actual"], "243")
        self.assertEqual(summary["contract_cost"], "84000")
        self.assertEqual(summary["da_adjust_cost"], "800")
        self.assertEqual(summary["rt_deviation_cost"], "600")
        self.assertEqual(summary["total_cost"], "85400")
        self.assertEqual(summary["ref_cost"], "85200")
        self.assertEqual(summary["spread_effect"], "200")
        self.assertEqual(summary["display"]["total_cost"], "85400.00")
        self.assertEqual(summary["display"]["ref_cost"], "85200.00")
        self.assertEqual(summary["display"]["spread_effect"], "200.00")
        self.assertEqual(summary["display"]["avg_cost"], "351.4403")
        self.assertEqual(
            [
                (item["slot"], item["spread_effect"], item["source_rows"])
                for item in payload["result"]["top_spread"]
            ],
            [(19, "200", [20])],
        )
        self.assertEqual(
            [
                (item["slot"], item["rt_deviation_mwh"], item["source_rows"])
                for item in payload["result"]["top_volume"]
            ],
            [(19, "1", [20])],
        )
        self.assertIn("教学测算，未核验省级结算", payload["assumptions"]["notice"])

        again, _ = self._json("demo", "review24", "--json", expected_code=0)
        self.assertTrue(again["reused"])
        self.assertEqual(again["run_id"], payload["run_id"])
        self.assertEqual(again["dataset_id"], payload["dataset_id"])
        self.assertEqual(again["result"], payload["result"])
        self.assertTrue((self.power_home / "power.sqlite3").exists())
        self._assert_stock_side_effects_absent()

    def test_demo_review96_and_broken96(self) -> None:
        payload, _ = self._json("demo", "review96", "--json", expected_code=0)
        self.assertEqual(payload["operation"], "review")
        summary = payload["result"]["summary"]
        self.assertEqual(summary["slot_count"], 96)
        self.assertEqual(summary["total_cost"], "85400")
        self.assertEqual(summary["ref_cost"], "85200")
        self.assertEqual(summary["spread_effect"], "200")
        slots = payload["result"]["slots"]
        self.assertEqual(len(slots), 96)
        for index in range(72, 76):
            slot = slots[index]
            self.assertEqual(slot["slot"], index + 1)
            self.assertEqual(slot["total_cost"], "1225")
            self.assertEqual(slot["spread_effect"], "50")
        self.assertEqual(
            [item["slot"] for item in payload["result"]["top_spread"]],
            [73, 74, 75],
        )

        broken, _ = self._json("demo", "broken96", "--json", expected_code=3)
        self.assertEqual(broken["status"], "invalid")
        self.assertTrue(broken["dataset_id"].startswith("ds_"))
        self.assertEqual(broken["error_count"], 2)
        self.assertEqual(broken["row_count"], 96)
        self.assertNotIn("run_id", broken)
        self.assertEqual(
            [
                (item["code"], item["slot"], item["source_rows"])
                for item in broken["issues"]
            ],
            [
                ("DUPLICATE_SLOT", 18, [19, 97]),
                ("MISSING_SLOT", 35, []),
            ],
        )
        again, _ = self._json("demo", "broken96", "--json", expected_code=3)
        self.assertTrue(again["reused"])
        self.assertEqual(again["dataset_id"], broken["dataset_id"])

    def test_demo_plan24_and_grid96(self) -> None:
        payload, _ = self._json("demo", "plan24", "--json", expected_code=0)
        self.assertEqual(payload["operation"], "compare")
        self.assertEqual(payload["model_id"], "same_point_demo_v1")
        self.assertEqual(
            payload["params"],
            {
                "scenarios": [
                    {"id": "base", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
                    {"id": "low_rt", "load_factor": "1", "da_shift": "0", "rt_shift": "-400"},
                ]
            },
        )
        scenarios = payload["result"]["scenarios"]
        self.assertEqual([item["id"] for item in scenarios], ["base", "low_rt"])
        base, low_rt = scenarios
        self.assertEqual((base["cost_a"], base["cost_b"], base["delta_b_minus_a"]), ("85400", "85200", "-200"))
        self.assertEqual((base["net_a"], base["net_b"], base["abs_a"], base["abs_b"]), ("1", "0", "1", "0"))
        self.assertEqual((base["display"]["cost_a"], base["display"]["cost_b"], base["display"]["delta_b_minus_a"]), ("85400.00", "85200.00", "-200.00"))
        self.assertEqual((low_rt["cost_a"], low_rt["cost_b"], low_rt["delta_b_minus_a"]), ("85000", "85200", "200"))
        self.assertEqual((low_rt["net_a"], low_rt["net_b"], low_rt["abs_a"], low_rt["abs_b"]), ("1", "0", "1", "0"))
        self.assertEqual(payload["result"]["worst_by_plan"]["a"]["cost"], "85400")
        self.assertEqual(payload["result"]["worst_by_plan"]["a"]["scenario_id"], "base")
        self.assertEqual(payload["result"]["worst_by_plan"]["b"]["cost"], "85200")
        self.assertEqual(payload["result"]["worst_by_plan"]["b"]["scenario_id"], "base")
        self.assertEqual(payload["result"]["worst_by_plan"]["b"]["display_cost"], "85200.00")
        self.assertEqual(len(base["slots"]), 24)
        self.assertEqual(len(low_rt["slots"]), 24)

        grid, _ = self._json("demo", "grid96", "--json", expected_code=0)
        self.assertEqual(grid["operation"], "check")
        self.assertEqual(grid["model_id"], "energy_check_v1")
        series = grid["result"]["series"]
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]["series_id"], "节点A")
        self.assertEqual(series[0]["total_mwh"], "2400")
        self.assertEqual(series[0]["total_amount"], "720000")
        self.assertEqual(series[0]["display"]["total_amount"], "720000.00")
        self.assertEqual(len(series[0]["slots"]), 96)
        self.assertEqual(grid["result"]["notice"], "单价金额检查，合约信息不足")
        self.assertEqual(grid["assumptions"]["check_notice"], "单价金额检查，合约信息不足")
        self.assertIs(grid["is_simulation"], True)

    def test_ingest_and_run_review_share_service_and_reuse(self) -> None:
        ingested, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/review24/data.csv",
            "--meta",
            "powerkit/samples/review24/meta.json",
            "--json",
            expected_code=0,
        )
        self.assertEqual(ingested["status"], "valid")
        self.assertEqual(ingested["row_count"], 24)
        self.assertEqual(ingested["error_count"], 0)
        self.assertEqual(ingested["issues"], [])
        self.assertFalse(ingested["reused"])
        dataset_id = ingested["dataset_id"]
        again, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/review24/data.csv",
            "--meta",
            "powerkit/samples/review24/meta.json",
            "--json",
            expected_code=0,
        )
        self.assertTrue(again["reused"])
        self.assertEqual(again["dataset_id"], dataset_id)

        run, _ = self._json(
            "run", "--dataset", dataset_id, "--operation", "review", "--json", expected_code=0
        )
        self.assertEqual(run["operation"], "review")
        self.assertEqual(run["dataset_id"], dataset_id)
        self.assertFalse(run["reused"])
        self.assertEqual(run["result"]["summary"]["total_cost"], "85400")
        rerun, _ = self._json(
            "run", "--dataset", dataset_id, "--operation", "review", "--json", expected_code=0
        )
        self.assertTrue(rerun["reused"])
        self.assertEqual(rerun["run_id"], run["run_id"])

        demo, _ = self._json("demo", "review24", "--json", expected_code=0)
        self.assertTrue(demo["reused"])
        self.assertEqual(demo["dataset_id"], dataset_id)
        self.assertEqual(demo["run_id"], run["run_id"])
        self.assertEqual(demo["result"], run["result"])
        self._assert_stock_side_effects_absent()

    def test_ingest_and_run_plan_compare_with_params(self) -> None:
        ingested, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/plan24/data.csv",
            "--meta",
            "powerkit/samples/plan24/meta.json",
            "--json",
            expected_code=0,
        )
        dataset_id = ingested["dataset_id"]
        run, _ = self._json(
            "run",
            "--dataset",
            dataset_id,
            "--operation",
            "compare",
            "--params",
            "powerkit/samples/plan24/params.json",
            "--json",
            expected_code=0,
        )
        self.assertEqual(run["operation"], "compare")
        self.assertEqual(run["result"]["scenarios"][0]["cost_a"], "85400")
        self.assertEqual(run["result"]["scenarios"][0]["cost_b"], "85200")
        self.assertEqual(run["result"]["scenarios"][0]["delta_b_minus_a"], "-200")
        self.assertEqual(run["result"]["scenarios"][1]["cost_a"], "85000")
        self.assertEqual(run["result"]["scenarios"][1]["delta_b_minus_a"], "200")
        self.assertEqual(run["params"]["scenarios"][1]["rt_shift"], "-400")

        demo, _ = self._json("demo", "plan24", "--json", expected_code=0)
        self.assertTrue(demo["reused"])
        self.assertEqual(demo["dataset_id"], dataset_id)
        self.assertEqual(demo["run_id"], run["run_id"])
        self.assertEqual(demo["result"], run["result"])

        missing, _ = self._json(
            "run", "--dataset", dataset_id, "--operation", "compare", "--json", expected_code=2
        )
        self.assertEqual(missing["error"]["code"], "INVALID_PARAMS")

        bad_params = self._root_params_file({"scenarios": [{"id": "base", "load_factor": "2", "da_shift": "0", "rt_shift": "0"}]})
        invalid, _ = self._json(
            "run",
            "--dataset",
            dataset_id,
            "--operation",
            "compare",
            "--params",
            str(bad_params),
            "--json",
            expected_code=2,
        )
        self.assertEqual(invalid["error"]["code"], "INVALID_PARAMS")
        self.assertTrue(
            any(item["field"] == "scenarios.base" for item in invalid["error"]["details"])
        )

    def _root_params_file(self, payload: dict) -> Path:
        path = self.root / f"params-{os.urandom(4).hex()}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_ingest_gridcheck_check_and_wrong_operation(self) -> None:
        ingested, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/grid96/data.csv",
            "--meta",
            "powerkit/samples/grid96/meta.json",
            "--json",
            expected_code=0,
        )
        dataset_id = ingested["dataset_id"]
        run, _ = self._json(
            "run", "--dataset", dataset_id, "--operation", "check", "--json", expected_code=0
        )
        series = run["result"]["series"][0]
        self.assertEqual(series["total_mwh"], "2400")
        self.assertEqual(series["total_amount"], "720000")
        self.assertEqual(run["result"]["notice"], "单价金额检查，合约信息不足")

        wrong, _ = self._json(
            "run", "--dataset", dataset_id, "--operation", "review", "--json", expected_code=3
        )
        self.assertEqual(wrong["error"]["code"], "WRONG_KIND")
        self.assertEqual(wrong["error"]["dataset_id"], dataset_id)

        demo, _ = self._json("demo", "grid96", "--json", expected_code=0)
        self.assertTrue(demo["reused"])
        self.assertEqual(demo["dataset_id"], dataset_id)
        self.assertEqual(demo["run_id"], run["run_id"])

        broken_ingest, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/broken96/data.csv",
            "--meta",
            "powerkit/samples/broken96/meta.json",
            "--json",
            expected_code=3,
        )
        self.assertEqual(broken_ingest["status"], "invalid")
        self.assertEqual(broken_ingest["error_count"], 2)
        broken_id = broken_ingest["dataset_id"]
        blocked, _ = self._json(
            "run", "--dataset", broken_id, "--operation", "review", "--json", expected_code=3
        )
        self.assertEqual(blocked["error"]["code"], "INVALID_DATASET")
        self.assertEqual(blocked["error"]["dataset_id"], broken_id)

    def test_invalid_inputs_and_error_exit_codes(self) -> None:
        missing, _ = self._json(
            "ingest",
            "--csv",
            str(self.root / "no-such.csv"),
            "--meta",
            "powerkit/samples/review24/meta.json",
            "--json",
            expected_code=2,
        )
        self.assertEqual(missing["error"]["code"], "INVALID_FILE")
        self.assertNotIn("no-such.csv", missing["error"]["message"])

        bad_json = self.root / "bad.json"
        bad_json.write_text("{not json", encoding="utf-8")
        bad_meta, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/review24/data.csv",
            "--meta",
            str(bad_json),
            "--json",
            expected_code=2,
        )
        self.assertEqual(bad_meta["error"]["code"], "INVALID_META")

        missing_field_meta = self._meta_file("review24", lambda m: m.pop("market"))
        missing_field, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/review24/data.csv",
            "--meta",
            str(missing_field_meta),
            "--json",
            expected_code=2,
        )
        self.assertEqual(missing_field["error"]["code"], "INVALID_META")
        self.assertTrue(
            any(item["field"] == "market" for item in missing_field["error"]["details"])
        )

        late_meta = self._meta_file(
            "plan24", lambda m: m.__setitem__("as_of", "2026-12-20T00:00:00+08:00")
        )
        lookahead, _ = self._json(
            "ingest",
            "--csv",
            "powerkit/samples/plan24/data.csv",
            "--meta",
            str(late_meta),
            "--json",
            expected_code=2,
        )
        self.assertEqual(lookahead["error"]["code"], "LOOKAHEAD")

        unknown_sample, _ = self._json("demo", "unknown", "--json", expected_code=2)
        self.assertEqual(unknown_sample["error"]["code"], "NOT_FOUND")

        no_dataset, _ = self._json(
            "run", "--dataset", "ds_missing", "--operation", "review", "--json", expected_code=2
        )
        self.assertEqual(no_dataset["error"]["code"], "NOT_FOUND")

        no_params_file, _ = self._json(
            "run",
            "--dataset",
            "ds_missing",
            "--operation",
            "compare",
            "--params",
            str(self.root / "missing-params.json"),
            "--json",
            expected_code=2,
        )
        self.assertEqual(no_params_file["error"]["code"], "INVALID_FILE")

        bad_operation = self._cli(
            "run", "--dataset", "ds_missing", "--operation", "bogus", "--json"
        )
        self.assertEqual(bad_operation.returncode, 2)
        self.assertIn("invalid choice", bad_operation.stderr)

    def test_help_and_version(self) -> None:
        help_result = self._cli("--help")
        self.assertEqual(help_result.returncode, 0)
        for word in (
            "web",
            "ingest",
            "run",
            "demo",
            "sim-start",
            "sim-rolling-tick",
            "sim-settlement-calc",
            "sim-demo",
        ):
            self.assertIn(word, help_result.stdout)
        version_result = self._cli("--version")
        self.assertEqual(version_result.returncode, 0)
        self.assertIn("0.1.0", version_result.stdout)


if __name__ == "__main__":
    unittest.main()
