import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from powerkit.cli import main
from powerkit.engine.clearing import solve_market
from powerkit.models import PowerInputError
from powerkit.settings import Settings
from powerkit.web import create_app


class ClearingTests(unittest.TestCase):
    def test_presets(self):
        for preset, expected in {
            "base": ("30", "57000", "300", "600"),
            "open": ("100", "36000", "600", "600"),
            "negative": ("40", "-4000", "-50", "-50"),
            "shortage": ("10", "605000", "300", "10000"),
        }.items():
            r = solve_market({"preset": preset})
            self.assertEqual(
                tuple(r[k] for k in ("flow", "cost", "price_a", "price_b")), expected
            )
        self.assertEqual(r["B"]["shed"], "50")
        self.assertEqual(r["generation_cost"], "105000")

    def test_merit_order_and_reverse(self):
        r = solve_market({"load_a": 50, "load_b": 0, "wind_bid": 800, "gas_bid": 100})
        self.assertEqual(r["flow"], "-30")
        self.assertEqual(r["A"]["dispatch"], {"thermal": "20", "wind": "0"})

    def test_flat_cost(self):
        self.assertEqual(solve_market({"gas_bid": 300})["flow"], "0")

    def test_bounds(self):
        self.assertEqual(solve_market({"load_a": 10000})["price_a"], "10000")
        for p in (
            {"load_b": -1},
            {"wind_cap": 10001},
            {"gas_bid": 10000},
            {"wind_bid": -1001},
            {"preset": []},
            {"line_cap": "NaN"},
            {"load_a": True},
            {"load_b": "1e3"},
        ):
            with self.assertRaises(PowerInputError):
                solve_market(p)

    def test_cli_script(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            script = Path(tmp) / "check.py"
            self.assertEqual(
                main(
                    [
                        "learn-clearing",
                        "--preset",
                        "negative",
                        "--export-pypsa",
                        str(script),
                        "--json",
                    ]
                ),
                0,
            )
            self.assertEqual(json.loads(out.getvalue())["cost"], "-4000")
            content = script.read_text()
            compile(content, str(script), "exec")
            self.assertIn("marginal_cost=-50", content)

    def test_lab_api(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            TestClient(create_app(Settings(home=Path(tmp)))) as c,
        ):
            self.assertEqual(c.get("/learn.js").status_code, 200)
            url = "/api/v1/lab/clearing"
            self.assertEqual(
                c.post(url, json={"preset": "open"}).json()["cost"], "36000"
            )
            self.assertEqual(c.post(url, json={"unknown": 0}).status_code, 422)
            self.assertEqual(
                c.post(
                    url, json={}, headers={"Origin": "https://example.org"}
                ).status_code,
                403,
            )
            self.assertFalse((Path(tmp) / "power.sqlite3").exists())
