from __future__ import annotations

import copy
import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import unittest

from powerkit.ingest.validate import validate_import, validate_meta
from powerkit.models import PowerInputError, PowerLimitError
from powerkit.service import PowerService
from powerkit.settings import MAX_CSV_BYTES, MAX_RECORDS, Settings

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples"
FIXTURES = REPO / "tests" / "fixtures" / "power"


def load_sample(name: str) -> tuple[dict, str]:
    base = SAMPLES / name
    meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
    data = (base / "data.csv").read_text(encoding="utf-8")
    return meta, data


def make_csv(header: list[str] | tuple[str, ...], rows: list[list[object]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


REVIEW_HEADER = [
    "slot",
    "q_contract",
    "p_contract",
    "q_da",
    "p_da",
    "q_actual",
    "p_rt",
]
PLAN_HEADER = [
    "slot",
    "q_contract",
    "p_contract",
    "q_forecast",
    "q_da_a",
    "q_da_b",
    "p_da_est",
    "p_rt_est",
]


def review_rows_base() -> list[list[object]]:
    return [
        [slot, "10", "350", "10", "400", "10", "400"]
        for slot in range(1, 25)
    ]


def issue_codes(result) -> list[str]:
    return [issue["code"] for issue in (i.to_dict() for i in result.issues)]


class StandardIngestTests(unittest.TestCase):
    def test_review24_valid_with_normalized_values(self) -> None:
        meta, data = load_sample("review24")
        result = validate_import(meta, data)
        self.assertEqual(result.status, "valid")
        self.assertEqual(result.row_count, 24)
        self.assertEqual(result.series_ids, ("DEMO_POINT",))
        self.assertEqual(result.allowed_operations, ("review",))
        self.assertEqual(result.error_count, 0)
        self.assertEqual(result.info_count, 0)
        self.assertEqual(len(result.fingerprint), 64)
        first = result.observations[0]
        self.assertEqual(first.source_row, 2)
        self.assertEqual(first.slot, 1)
        self.assertEqual(
            first.normalized,
            {
                "slot": 1,
                "q_contract": "10",
                "p_contract": "350",
                "q_da": "10",
                "p_da": "400",
                "q_actual": "10",
                "p_rt": "400",
            },
        )
        special = result.observations[18]
        self.assertEqual(special.source_row, 20)
        self.assertEqual(special.slot, 19)
        self.assertEqual(special.raw["q_da"], "12")
        self.assertEqual(special.normalized["q_da"], "12")

    def test_review96_valid_and_15_minute_slots(self) -> None:
        meta, data = load_sample("review96")
        result = validate_import(meta, data)
        self.assertEqual(result.status, "valid")
        self.assertEqual(result.row_count, 96)
        self.assertEqual(result.observations[0].slot, 1)
        self.assertEqual(result.observations[-1].slot, 96)
        self.assertEqual(result.observations[-1].source_row, 97)
        slot73 = result.observations[72]
        self.assertEqual(slot73.slot, 73)
        self.assertEqual(slot73.normalized["q_contract"], "2.5")
        self.assertEqual(slot73.normalized["q_da"], "3")
        self.assertEqual(slot73.normalized["q_actual"], "3.25")
        self.assertEqual(slot73.normalized["p_rt"], "600")

    def test_plan24_valid_and_plan_extra_actual_columns_rejected(self) -> None:
        meta, data = load_sample("plan24")
        result = validate_import(meta, data)
        self.assertEqual(result.status, "valid")
        self.assertEqual(result.allowed_operations, ("compare",))
        self.assertEqual(result.row_count, 24)

        with_actual = make_csv(
            [*PLAN_HEADER, "q_actual", "p_rt"],
            [
                [
                    slot,
                    "10",
                    "350",
                    "10",
                    "10",
                    "10",
                    "400",
                    "400",
                    "10",
                    "400",
                ]
                for slot in range(1, 25)
            ],
        )
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(meta, with_actual)
        self.assertEqual(ctx.exception.code, "INVALID_CSV")
        self.assertEqual(ctx.exception.details[1]["columns"], ["q_actual", "p_rt"])

        # 复盘表头不能冒充事前计划文件
        review_meta = json.loads((SAMPLES / "review24" / "meta.json").read_text())
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(meta, make_csv(REVIEW_HEADER, review_rows_base()))
        self.assertEqual(ctx.exception.code, "INVALID_CSV")
        self.assertTrue(
            any(
                item.get("problem") == "missing"
                for item in ctx.exception.details
            )
        )

    def test_plan_lookahead_and_as_of_constraints(self) -> None:
        meta, data = load_sample("plan24")

        late = copy.deepcopy(meta)
        late["as_of"] = "2026-12-20T00:00:00+08:00"
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(late, data)
        self.assertEqual(ctx.exception.code, "LOOKAHEAD")
        self.assertEqual(ctx.exception.status_code, 422)

        boundary_ok = copy.deepcopy(meta)
        boundary_ok["as_of"] = "2026-12-19T23:59:59+08:00"
        self.assertEqual(validate_import(boundary_ok, data).status, "valid")

        earlier = copy.deepcopy(meta)
        earlier["available_at"] = "2026-12-19T11:00:00+08:00"
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(earlier, data)
        self.assertEqual(ctx.exception.code, "LOOKAHEAD")

        equal = copy.deepcopy(meta)
        equal["available_at"] = "2026-12-19T10:00:00+08:00"
        self.assertEqual(validate_import(equal, data).status, "valid")

        naive = copy.deepcopy(meta)
        naive["as_of"] = "2026-12-19T10:00:00"
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(naive, data)
        self.assertEqual(ctx.exception.code, "INVALID_META")
        self.assertTrue(any(item["field"] == "as_of" for item in ctx.exception.details))

        missing = copy.deepcopy(meta)
        missing.pop("as_of")
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(missing, data)
        self.assertEqual(ctx.exception.code, "INVALID_META")
        self.assertTrue(
            any(
                item["field"] == "as_of" and item["problem"] == "missing"
                for item in ctx.exception.details
            )
        )

    def test_meta_missing_extra_and_invalid_values(self) -> None:
        meta, data = load_sample("review24")
        cases: list[tuple[str, dict, str | None]] = []
        m = copy.deepcopy(meta)
        m.pop("market")
        cases.append(("missing_market", m, "market"))
        m = copy.deepcopy(meta)
        m["extra_field"] = 1
        cases.append(("extra", m, "extra_field"))
        m = copy.deepcopy(meta)
        m["as_of"] = "2026-12-21T09:00:00+08:00"
        cases.append(("as_of_extra_for_review", m, "as_of"))
        for name, mutate in (
            ("schema_version", 2),
            ("interval_min", 30),
            ("interval_min_bool", True),
            ("label", "middle"),
            ("quantity_unit", "GWh"),
            ("price_unit", "USD/MWh"),
            ("timezone", "UTC"),
            ("source_kind", "guess"),
            ("model_id", "other_model"),
            ("portfolio_id", "A/B"),
            ("source_label", "   "),
            ("delivery_date", "2026-02-30"),
            ("available_at", "2026-12-21T09:00:00"),
        ):
            m = copy.deepcopy(meta)
            field = "interval_min" if name == "interval_min_bool" else name
            m[field] = mutate
            cases.append((name, m, field))
        m = copy.deepcopy(meta)
        m["market"] = "US"
        cases.append(("market_enum", m, "market"))

        for name, candidate, expected_field in cases:
            with self.subTest(name=name):
                with self.assertRaises(PowerInputError) as ctx:
                    validate_import(candidate, data)
                self.assertEqual(ctx.exception.code, "INVALID_META")
                fields = {item["field"] for item in ctx.exception.details}
                self.assertIn(expected_field, fields)

        with self.assertRaises(PowerInputError) as ctx:
            validate_import("not-an-object", data)
        self.assertEqual(ctx.exception.code, "INVALID_META")

    def test_public_file_requires_source_url_and_version(self) -> None:
        meta, data = load_sample("review24")
        public = copy.deepcopy(meta)
        public["source_kind"] = "public_file"
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(public, data)
        fields = {item["field"] for item in ctx.exception.details}
        self.assertIn("source_url", fields)
        self.assertIn("source_version", fields)

        public["source_url"] = "https://example.org/market-rule"
        public["source_version"] = "2026-12-01"
        result = validate_import(public, data)
        self.assertEqual(result.status, "valid")
        self.assertEqual(result.meta.source_kind, "public_file")
        self.assertEqual(result.meta.source_url, "https://example.org/market-rule")
        self.assertEqual(result.meta.source_version, "2026-12-01")

        bad_url = copy.deepcopy(public)
        bad_url["source_url"] = "file:///etc/passwd"
        with self.assertRaises(PowerInputError) as ctx:
            validate_import(bad_url, data)
        self.assertTrue(
            any(item["field"] == "source_url" for item in ctx.exception.details)
        )

    def test_csv_bom_crlf_normalized_fingerprint(self) -> None:
        meta, data = load_sample("review24")
        lf_result = validate_import(meta, data)
        alt = "\ufeff" + data.replace("\n", "\r\n")
        crlf_result = validate_import(meta, alt)
        self.assertEqual(lf_result.source_digest, crlf_result.source_digest)
        self.assertEqual(lf_result.fingerprint, crlf_result.fingerprint)
        self.assertEqual(crlf_result.status, "valid")
        self.assertEqual(
            [obs.normalized for obs in lf_result.observations],
            [obs.normalized for obs in crlf_result.observations],
        )

    def test_same_data_different_meta_gets_different_fingerprint(self) -> None:
        meta, data = load_sample("review24")
        base = validate_import(meta, data)
        changed = copy.deepcopy(meta)
        changed["market"] = "GD"
        other_market = validate_import(changed, data)
        self.assertNotEqual(base.fingerprint, other_market.fingerprint)
        changed_unit = copy.deepcopy(meta)
        changed_unit["quantity_unit"] = "kWh"
        changed_unit["price_unit"] = "CNY/kWh"
        unit_rows = [
            [slot, "10000", "0.35", "10000", "0.4", "10000", "0.4"]
            for slot in range(1, 25)
        ]
        other_unit = validate_import(
            changed_unit, make_csv(REVIEW_HEADER, unit_rows)
        )
        self.assertEqual(other_unit.status, "valid")
        self.assertNotEqual(base.fingerprint, other_unit.fingerprint)
        changed_time = copy.deepcopy(meta)
        changed_time["available_at"] = "2026-12-21T10:00:00+08:00"
        self.assertNotEqual(base.fingerprint, validate_import(changed_time, data).fingerprint)

    def test_csv_header_errors_rejected(self) -> None:
        meta, _ = load_sample("review24")
        bad_inputs = {
            "empty": "",
            "blank_line": "\n",
            "missing_column": make_csv(
                ["slot", "q_contract", "p_contract", "q_da", "p_da", "q_actual"],
                [[1, "10", "350", "10", "400", "10"]],
            ),
            "extra_column": make_csv(
                [*REVIEW_HEADER, "extra"],
                [[1, "10", "350", "10", "400", "10", "400", "x"]],
            ),
            "duplicate_column": make_csv(
                ["slot", "q_contract", "p_contract", "q_da", "p_da", "p_da", "q_actual", "p_rt"],
                [[1, "10", "350", "10", "400", "400", "10", "400"]],
            ),
            "order_changed": make_csv(
                ["slot", "q_contract", "p_contract", "p_da", "q_da", "q_actual", "p_rt"],
                [[1, "10", "350", "400", "10", "10", "400"]],
            ),
            "unclosed_quote": ",".join(REVIEW_HEADER)
            + '\n1,"10,350,10,400,10,400\n',
            "char_after_quote": ",".join(REVIEW_HEADER)
            + '\n1,"10"x,350,10,400,10,400\n',
        }
        for name, text in bad_inputs.items():
            with self.subTest(name=name):
                with self.assertRaises(PowerInputError) as ctx:
                    validate_import(meta, text)
                self.assertEqual(ctx.exception.code, "INVALID_CSV")
        for bad in (None, 123, ["a"]):
            with self.assertRaises(PowerInputError) as ctx:
                validate_import(meta, bad)  # type: ignore[arg-type]
            self.assertEqual(ctx.exception.code, "INVALID_CSV")

    def test_file_size_and_record_limits(self) -> None:
        meta, _ = load_sample("review24")
        with self.assertRaises(PowerLimitError) as ctx:
            validate_import(meta, "x" * (MAX_CSV_BYTES + 1))
        self.assertEqual(ctx.exception.status_code, 413)
        self.assertEqual(ctx.exception.code, "LIMIT_EXCEEDED")

        rows = [
            [slot, "10", "350", "10", "400", "10", "400"]
            for slot in range(1, MAX_RECORDS + 2)
        ]
        text = make_csv(REVIEW_HEADER, rows)
        self.assertLess(len(text.encode("utf-8")), MAX_CSV_BYTES)
        with self.assertRaises(PowerLimitError) as ctx:
            validate_import(meta, text)
        self.assertEqual(ctx.exception.code, "LIMIT_EXCEEDED")

    def test_units_kw_and_cny_per_kwh_normalized(self) -> None:
        meta, _ = load_sample("review24")
        meta = copy.deepcopy(meta)
        meta["quantity_unit"] = "kW"
        meta["price_unit"] = "CNY/kWh"
        rows = [
            [slot, "10000", "0.35", "10000", "0.4", "10000", "0.4"]
            for slot in range(1, 25)
        ]
        result = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(result.status, "valid")
        self.assertEqual(
            result.observations[0].normalized,
            {
                "slot": 1,
                "q_contract": "10",
                "p_contract": "350",
                "q_da": "10",
                "p_da": "400",
                "q_actual": "10",
                "p_rt": "400",
            },
        )

    def test_numeric_error_does_not_count_as_missing(self) -> None:
        meta, _ = load_sample("review24")
        rows = review_rows_base()
        rows[4][3] = "abc"  # slot 5, q_da, source line 6
        result = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(result.status, "invalid")
        self.assertEqual(issue_codes(result), ["BAD_NUMBER"])
        issue = result.issues[0]
        self.assertEqual((issue.slot, issue.field, issue.source_rows), (5, "q_da", (6,)))
        self.assertIsNone(result.observations[4].normalized["q_da"])
        self.assertEqual(result.observations[4].slot, 5)

    def test_negative_quantity_error_but_zero_and_negative_price_info(self) -> None:
        meta, _ = load_sample("review24")
        rows = review_rows_base()
        rows[0][1] = "-1"
        negative = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(negative.status, "invalid")
        self.assertEqual(issue_codes(negative), ["NEGATIVE_TOTAL"])
        self.assertEqual(negative.issues[0].slot, 1)
        self.assertEqual(negative.issues[0].field, "q_contract")
        self.assertIsNone(negative.observations[0].normalized["q_contract"])

        rows = review_rows_base()
        rows[0][1] = "0"
        rows[1][6] = "-50"
        info_only = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(info_only.status, "valid")
        self.assertEqual(info_only.error_count, 0)
        self.assertEqual(info_only.info_count, 2)
        self.assertEqual(
            [(issue.code, issue.severity, issue.slot, issue.field) for issue in info_only.issues],
            [
                ("ZERO_VALUE", "info", 1, "q_contract"),
                ("NEGATIVE_PRICE", "info", 2, "p_rt"),
            ],
        )
        self.assertEqual(info_only.observations[0].normalized["q_contract"], "0")
        self.assertEqual(info_only.observations[1].normalized["p_rt"], "-50")

    def test_duplicate_reports_all_rows_and_missing(self) -> None:
        meta, _ = load_sample("review24")
        rows = review_rows_base()
        rows[9] = copy.deepcopy(rows[8])  # slot 10 replaced by slot 9
        result = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(result.status, "invalid")
        duplicate = [issue for issue in result.issues if issue.code == "DUPLICATE_SLOT"]
        missing = [issue for issue in result.issues if issue.code == "MISSING_SLOT"]
        self.assertEqual(len(duplicate), 1)
        self.assertEqual(duplicate[0].slot, 9)
        self.assertEqual(duplicate[0].source_rows, (10, 11))
        self.assertEqual([(issue.slot, issue.source_rows) for issue in missing], [(10, ())])
        self.assertEqual(result.error_count, 2)

    def test_bad_slot_does_not_occupy_legal_slot(self) -> None:
        meta, _ = load_sample("review24")
        rows = review_rows_base()
        rows[18][0] = "25"  # slot 19 row, source line 20
        result = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(result.status, "invalid")
        bad_slot = [issue for issue in result.issues if issue.code == "BAD_SLOT"]
        missing = [issue for issue in result.issues if issue.code == "MISSING_SLOT"]
        self.assertEqual(len(bad_slot), 1)
        self.assertEqual(bad_slot[0].source_rows, (20,))
        self.assertIsNone(bad_slot[0].slot)
        self.assertEqual([(issue.slot, issue.source_rows) for issue in missing], [(19, ())])
        self.assertIsNone(result.observations[18].slot)
        self.assertIsNone(result.observations[18].normalized)

    def test_broken96_sample_has_only_duplicate_and_missing(self) -> None:
        meta, data = load_sample("broken96")
        result = validate_import(meta, data)
        self.assertEqual(result.status, "invalid")
        self.assertEqual(result.allowed_operations, ())
        self.assertEqual(result.row_count, 96)
        detail = [
            (issue.code, issue.severity, issue.slot, issue.source_rows)
            for issue in result.issues
        ]
        self.assertEqual(
            detail,
            [
                ("DUPLICATE_SLOT", "error", 18, (19, 97)),
                ("MISSING_SLOT", "error", 35, ()),
            ],
        )
        self.assertEqual(len(result.observations), 96)

    def test_no_full_file_content_in_issue_messages(self) -> None:
        meta, _ = load_sample("review24")
        rows = review_rows_base()
        secret = "TOP_SECRET_VALUE_" + "X" * 60
        rows[0][1] = secret
        result = validate_import(meta, make_csv(REVIEW_HEADER, rows))
        self.assertEqual(result.status, "invalid")
        issue = result.issues[0]
        self.assertEqual(issue.code, "BAD_NUMBER")
        self.assertNotIn(secret, issue.message)
        self.assertNotIn(secret, issue.hint)


class GridCheckIngestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.meta, self.data = load_sample("grid96")

    def test_grid96_valid_and_constant_values(self) -> None:
        result = validate_import(self.meta, self.data)
        self.assertEqual(result.status, "valid")
        self.assertEqual(result.row_count, 96)
        self.assertEqual(result.series_ids, ("节点A",))
        self.assertEqual(result.allowed_operations, ("check",))
        first = result.observations[0]
        self.assertEqual(first.source_row, 2)
        self.assertEqual(first.slot, 1)
        self.assertEqual(
            first.normalized,
            {
                "node": "节点A",
                "slot": 1,
                "energy_mwh": "25",
                "avg_load_mw": "100",
                "price": "300",
            },
        )
        last = result.observations[-1]
        self.assertEqual(last.slot, 96)
        self.assertEqual(last.raw["时段"], "24:00")
        self.assertEqual(last.normalized["energy_mwh"], "25")

    def test_gridcheck_meta_constraints(self) -> None:
        for field, value in (
            ("interval_min", 60),
            ("label", "index"),
            ("quantity_unit", "MWh"),
            ("price_unit", "CNY/kWh"),
            ("price_point", "节点A"),
            ("model_id", "same_point_demo_v1"),
        ):
            with self.subTest(field=field):
                meta = copy.deepcopy(self.meta)
                meta[field] = value
                with self.assertRaises(PowerInputError) as ctx:
                    validate_import(meta, self.data)
                self.assertEqual(ctx.exception.code, "INVALID_META")
                self.assertTrue(
                    any(item["field"] == field for item in ctx.exception.details)
                )

    def test_gridcheck_date_scope_and_bad_date(self) -> None:
        lines = self.data.splitlines()
        lines[1] = lines[1].replace("2026-12-20", "2026-12-21", 1)
        mismatch = validate_import(self.meta, "\n".join(lines) + "\n")
        self.assertEqual(mismatch.status, "invalid")
        codes = issue_codes(mismatch)
        self.assertIn("MIXED_SCOPE", codes)
        mixed = next(issue for issue in mismatch.issues if issue.code == "MIXED_SCOPE")
        self.assertEqual(mixed.source_rows, (2,))
        self.assertEqual(mixed.field, "交易日期")
        self.assertIn("MISSING_SLOT", codes)

        lines = self.data.splitlines()
        lines[1] = lines[1].replace("2026-12-20", "2026-13-40", 1)
        bad_date = validate_import(self.meta, "\n".join(lines) + "\n")
        self.assertEqual(bad_date.status, "invalid")
        self.assertIn("BAD_DATE", issue_codes(bad_date))

    def test_gridcheck_fixture_issues_and_info_preserved(self) -> None:
        fixture = (FIXTURES / "gridcheck_issues.csv").read_text(encoding="utf-8")
        result = validate_import(self.meta, fixture)
        self.assertEqual(result.status, "invalid")
        self.assertEqual(result.row_count, 96)
        rows = [
            (issue.code, issue.severity, issue.slot, issue.source_rows, issue.field)
            for issue in result.issues
        ]
        self.assertEqual(
            rows,
            [
                ("BAD_NUMBER", "error", 7, (8,), "平均负荷"),
                ("BAD_NUMBER", "error", 22, (24,), "平均负荷"),
                ("ZERO_VALUE", "info", 61, (62,), "平均负荷"),
                ("NEGATIVE_PRICE", "info", 71, (72,), "结算价格"),
                ("BAD_SLOT", "error", None, (82,), "时段"),
                ("DUPLICATE_SLOT", "error", 18, (19, 20), "slot"),
                ("MISSING_SLOT", "error", 35, (), "slot"),
                ("MISSING_SLOT", "error", 81, (), "slot"),
            ],
        )
        self.assertEqual(result.error_count, 6)
        self.assertEqual(result.info_count, 2)
        # 零负荷与负价行被保留且可读
        zero_row = result.observations[60]
        self.assertEqual(zero_row.source_row, 62)
        self.assertEqual(zero_row.normalized["energy_mwh"], "0")
        neg_row = result.observations[70]
        self.assertEqual(neg_row.source_row, 72)
        self.assertEqual(neg_row.normalized["price"], "-50")

    def test_gridcheck_nodes_are_separate_series(self) -> None:
        meta = copy.deepcopy(self.meta)
        fixture = (FIXTURES / "gridcheck_nodes.csv").read_text(encoding="utf-8")
        result = validate_import(meta, fixture)
        self.assertEqual(result.status, "valid")
        self.assertEqual(result.row_count, 192)
        self.assertEqual(result.series_ids, ("节点A", "节点B"))
        self.assertEqual(result.error_count, 0)
        slots_a = {i.slot for i in result.observations if i.series_id == "节点A"}
        slots_b = {i.slot for i in result.observations if i.series_id == "节点B"}
        self.assertEqual(len(slots_a), 96)
        self.assertEqual(len(slots_b), 96)
        self.assertEqual(slots_a, slots_b)

    def test_gridcheck_bad_node_and_bad_quantity(self) -> None:
        lines = self.data.splitlines()
        lines[1] = lines[1].replace("节点A", "", 1)
        result = validate_import(self.meta, "\n".join(lines) + "\n")
        self.assertEqual(result.status, "invalid")
        self.assertIn("BAD_TEXT", issue_codes(result))

        lines = self.data.splitlines()
        lines[1] = lines[1].replace(",100,", ",-100,", 1)
        result = validate_import(self.meta, "\n".join(lines) + "\n")
        self.assertEqual(result.status, "invalid")
        self.assertIn("NEGATIVE_TOTAL", issue_codes(result))


class IngestServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-ingest-")
        self.service = PowerService(Settings(home=Path(self.temp.name)))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_samples_import_list_and_gridcheck_check_operation(self) -> None:
        samples = self.service.list_samples()
        self.assertEqual(
            [item["name"] for item in samples],
            ["review24", "review96", "plan24", "broken96", "grid96"],
        )
        summary = self.service.import_sample("grid96")
        dataset = self.service.get_dataset(summary["dataset_id"])
        self.assertEqual(dataset["status"], "valid")
        self.assertEqual(dataset["allowed_operations"], ["check"])
        self.assertEqual(dataset["series"], ["节点A"])
        run = self.service.run(dataset["dataset_id"], "check", {})
        self.assertEqual(run["operation"], "check")
        self.assertEqual(run["model_id"], "energy_check_v1")
        self.assertEqual(run["engine_version"], "1.0.0")
        self.assertEqual(run["source_kind"], "synthetic")
        self.assertIs(run["is_simulation"], True)
        self.assertEqual(run["params"], {})
        self.assertIn("教学测算，未核验省级结算", run["assumptions"]["notice"])
        series = run["result"]["series"]
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]["series_id"], "节点A")
        self.assertEqual(series[0]["total_mwh"], "2400")
        self.assertEqual(series[0]["total_amount"], "720000")
        self.assertEqual(series[0]["display"]["total_amount"], "720000.00")
        self.assertEqual(len(series[0]["slots"]), 96)
        self.assertEqual(series[0]["slots"][0]["amount"], "7500")
        self.assertEqual(series[0]["slots"][0]["display"]["amount"], "7500.00")
        self.assertEqual(run["result"]["notice"], "单价金额检查，合约信息不足")

    def test_gridcheck_nodes_check_totals(self) -> None:
        meta, _ = load_sample("grid96")
        data = (FIXTURES / "gridcheck_nodes.csv").read_text(encoding="utf-8")
        summary = self.service.import_dataset(meta, data)
        run = self.service.run(summary["dataset_id"], "check", {})
        series = run["result"]["series"]
        self.assertEqual([item["series_id"] for item in series], ["节点A", "节点B"])
        for item in series:
            self.assertEqual(item["total_mwh"], "2400")
            self.assertEqual(item["total_amount"], "720000")
            self.assertEqual(item["display"]["total_amount"], "720000.00")

    def test_invalid_dataset_cannot_run_or_check(self) -> None:
        summary = self.service.import_sample("broken96")
        self.assertEqual(summary["status"], "invalid")
        with self.assertRaises(Exception) as ctx:
            self.service.run(summary["dataset_id"], "review", {})
        self.assertEqual(ctx.exception.code, "INVALID_DATASET")
        self.assertEqual(ctx.exception.status_code, 409)

    def test_issue_filtering_and_row_queries(self) -> None:
        summary = self.service.import_sample("broken96")
        dataset_id = summary["dataset_id"]
        issues = self.service.list_issues(dataset_id, limit=500)
        self.assertEqual(issues["total"], 2)
        only_missing = self.service.list_issues(dataset_id, code="MISSING_SLOT")
        self.assertEqual(only_missing["total"], 1)
        self.assertEqual(only_missing["items"][0]["slot"], 35)
        page = self.service.list_issues(dataset_id, offset=1, limit=1)
        self.assertEqual(len(page["items"]), 1)
        self.assertEqual(page["items"][0]["code"], "MISSING_SLOT")

        rows = self.service.list_rows(dataset_id, limit=10)
        self.assertEqual(rows["total"], 96)
        self.assertEqual(len(rows["items"]), 10)
        self.assertEqual(rows["quantity_unit"], "MWh")
        self.assertEqual(rows["price_unit"], "CNY/MWh")
        dup = self.service.list_rows(dataset_id, series_id="DEMO_POINT", slot=18)
        self.assertEqual(dup["total"], 2)
        self.assertEqual(
            [item["source_row"] for item in dup["items"]],
            [19, 97],
        )
        self.assertEqual(
            [item["normalized"]["slot"] for item in dup["items"]],
            [18, 18],
        )
        missing = self.service.list_rows(dataset_id, slot=35)
        self.assertEqual(missing["total"], 0)
        with self.assertRaises(PowerInputError):
            self.service.list_rows(dataset_id, slot=97)
        with self.assertRaises(PowerInputError):
            self.service.list_rows(dataset_id, offset=-1)
        with self.assertRaises(PowerInputError):
            self.service.list_issues(dataset_id, limit=0)

    def test_gridcheck_wrong_operation_rejected(self) -> None:
        summary = self.service.import_sample("grid96")
        with self.assertRaises(Exception) as ctx:
            self.service.run(summary["dataset_id"], "review", {})
        self.assertEqual(ctx.exception.code, "WRONG_KIND")
        self.assertEqual(ctx.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
