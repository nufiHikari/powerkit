from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from powerkit.ingest.validate import validate_import, validate_meta
from powerkit.models import PowerInputError, decimal_text
from powerkit.service import PowerService, load_sample_files
from powerkit.settings import Settings


class BoundaryTests(unittest.TestCase):
    def test_exact_decimal_output(self):
        raw = "1524157875323881726.870921383936"
        self.assertEqual(decimal_text(Decimal(raw)), raw)
        self.assertEqual(decimal_text(Decimal("1200.000")), "1200")

    def test_large_scenario_cost(self):
        meta, csv, params = load_sample_files("plan24")
        n = 9999999999
        csv = csv.replace("1,10,350,10,10,10,400,400",
                          f"1,10,350,{n},10,10,400,{n}", 1)
        params["scenarios"][1]["load_factor"] = str(n)
        with tempfile.TemporaryDirectory() as home:
            service = PowerService(Settings(Path(home)))
            dataset = service.import_dataset(meta, csv)
            run = service.run(dataset["dataset_id"], "compare", params)
        scenario = run["result"]["scenarios"][1]
        expected = 3500 + (n * n - 10) * (n - 400)
        self.assertEqual(scenario["slots"][0]["cost_a"], str(expected))
        self.assertEqual(scenario["display"]["cost_a"], scenario["cost_a"] + ".00")

    def test_long_slot_is_row_error(self):
        meta, csv, _ = load_sample_files("plan24")
        result = validate_import(meta, csv.replace("\n1,", "\n" + "9" * 5000 + ",", 1))
        self.assertEqual(result.status, "invalid")
        self.assertIn("BAD_SLOT", [issue.code for issue in result.issues])

    def test_timezone_overflow_is_metadata_error(self):
        meta, _, _ = load_sample_files("plan24")
        for field in ("available_at", "as_of"):
            with self.subTest(field=field), self.assertRaises(PowerInputError) as error:
                validate_meta({**meta, field: "9999-12-31T23:59:59Z"})
            self.assertEqual(error.exception.code, "INVALID_META")
            self.assertEqual(error.exception.details[0]["field"], field)
