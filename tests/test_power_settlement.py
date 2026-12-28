from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP, localcontext
import json
from pathlib import Path
import random
import unittest

from powerkit.engine.settlement import review_day, settle_slot
from powerkit.ingest.validate import validate_import
from powerkit.models import ReviewRow

REPO = Path(__file__).resolve().parents[1]
SAMPLES = REPO / "powerkit" / "samples"


def sample_review_rows(name: str) -> list[ReviewRow]:
    base = SAMPLES / name
    meta = json.loads((base / "meta.json").read_text(encoding="utf-8"))
    data = (base / "data.csv").read_text(encoding="utf-8")
    result = validate_import(meta, data)
    rows = []
    for observation in result.observations:
        normalized = observation.normalized
        assert normalized is not None
        rows.append(
            ReviewRow(
                slot=int(normalized["slot"]),
                q_contract=Decimal(normalized["q_contract"]),
                p_contract=Decimal(normalized["p_contract"]),
                q_da=Decimal(normalized["q_da"]),
                p_da=Decimal(normalized["p_da"]),
                q_actual=Decimal(normalized["q_actual"]),
                p_rt=Decimal(normalized["p_rt"]),
                source_rows=(observation.source_row,),
            )
        )
    return rows


def d(value: str) -> Decimal:
    return Decimal(value)


class SingleSlotTests(unittest.TestCase):
    def _row(
        self,
        qd: str,
        qa: str,
        pr: str,
        qc: str = "10",
        pc: str = "350",
        pd: str = "400",
    ) -> ReviewRow:
        return ReviewRow(
            slot=19,
            q_contract=d(qc),
            p_contract=d(pc),
            q_da=d(qd),
            p_da=d(pd),
            q_actual=d(qa),
            p_rt=d(pr),
            source_rows=(20,),
        )

    def test_hand_calculated_cases(self) -> None:
        cases = [
            # name, Qd, Qa, Pr, contract, da_adj, rt_cost, total, ref, spread
            ("实时补买", "12", "13", "600", "3500", "800", "600", "4900", "4700", "200"),
            ("用电少于日前", "12", "11", "600", "3500", "800", "-600", "3700", "3900", "-200"),
            ("零偏差", "12", "12", "950", "3500", "800", "0", "4300", "4300", "0"),
            ("零价差", "12", "13", "400", "3500", "800", "400", "4700", "4700", "0"),
            ("负价补买", "12", "13", "-50", "3500", "800", "-50", "4250", "4700", "-450"),
            ("负价且用电偏少", "12", "11", "-50", "3500", "800", "50", "4350", "3900", "450"),
            ("日前减持", "8", "9", "600", "3500", "-800", "600", "3300", "3100", "200"),
        ]
        for name, qd, qa, pr, contract, da, rt, total, ref, spread in cases:
            with self.subTest(name=name):
                result = settle_slot(self._row(qd, qa, pr))
                self.assertEqual(result.slot, 19)
                self.assertEqual(result.contract_cost, d(contract))
                self.assertEqual(result.da_adjust_mwh, d(qd) - d("10"))
                self.assertEqual(result.da_adjust_cost, d(da))
                self.assertEqual(result.rt_deviation_mwh, d(qa) - d(qd))
                self.assertEqual(result.rt_deviation_cost, d(rt))
                self.assertEqual(result.total_cost, d(total))
                self.assertEqual(result.ref_cost, d(ref))
                self.assertEqual(result.spread_effect, d(spread))
                self.assertEqual(result.source_rows, (20,))
                self.assertEqual(
                    result.q_contract + result.da_adjust_mwh + result.rt_deviation_mwh,
                    result.q_actual,
                )
                self.assertEqual(result.total_cost - result.ref_cost, result.spread_effect)
                self.assertEqual(
                    result.spread_effect,
                    (result.q_actual - result.q_da) * (result.p_rt - result.p_da),
                )
                serialized = result.to_dict()
                self.assertEqual(serialized["total_cost"], Decimal(total).normalize().__format__("f"))
                self.assertEqual(serialized["display"]["total_cost"], f"{Decimal(total):.2f}")

    def test_negative_zero_is_not_negative_price(self) -> None:
        result = settle_slot(self._row("12", "12", "-0"))
        self.assertEqual(result.total_cost, d("4300"))
        self.assertEqual(result.spread_effect, d("0"))
        self.assertEqual(result.to_dict()["spread_effect"], "0")


class ReviewDayTests(unittest.TestCase):
    def test_review24_expected_totals_and_top_lists(self) -> None:
        rows = sample_review_rows("review24")
        result = review_day(rows)
        summary = result.summary
        self.assertEqual(summary.slot_count, 24)
        self.assertEqual(summary.q_contract, d("240"))
        self.assertEqual(summary.q_da, d("242"))
        self.assertEqual(summary.q_actual, d("243"))
        self.assertEqual(summary.da_adjust_mwh, d("2"))
        self.assertEqual(summary.rt_deviation_mwh, d("1"))
        self.assertEqual(summary.contract_cost, d("84000"))
        self.assertEqual(summary.da_adjust_cost, d("800"))
        self.assertEqual(summary.rt_deviation_cost, d("600"))
        self.assertEqual(summary.total_cost, d("85400"))
        self.assertEqual(summary.ref_cost, d("85200"))
        self.assertEqual(summary.spread_effect, d("200"))
        self.assertIsNotNone(summary.avg_cost)
        self.assertEqual(
            summary.avg_cost.quantize(d("0.0001"), rounding=ROUND_HALF_UP)
            if summary.avg_cost is not None
            else None,
            d("351.4403"),
        )
        display = summary.to_dict()["display"]
        self.assertEqual(display["total_cost"], "85400.00")
        self.assertEqual(display["ref_cost"], "85200.00")
        self.assertEqual(display["spread_effect"], "200.00")
        self.assertEqual(display["avg_cost"], "351.4403")
        self.assertEqual(
            [(item["slot"], item["spread_effect"], item["source_rows"]) for item in result.top_spread],
            [(19, "200", [20])],
        )
        self.assertEqual(
            [(item["slot"], item["rt_deviation_mwh"], item["source_rows"]) for item in result.top_volume],
            [(19, "1", [20])],
        )
        self.assertEqual(result.assumptions["notice"], "教学测算，未核验省级结算")
        self.assertEqual(result.assumptions["model_id"], "same_point_demo_v1")
        self.assertIs(result.assumptions["is_simulation"], True)
        for slot in result.slots:
            self.assertEqual(
                slot.q_contract + slot.da_adjust_mwh + slot.rt_deviation_mwh,
                slot.q_actual,
            )
            self.assertEqual(slot.total_cost - slot.ref_cost, slot.spread_effect)
            self.assertEqual(
                slot.total_cost,
                slot.contract_cost + slot.da_adjust_cost + slot.rt_deviation_cost,
            )
        self.assertEqual(len(result.slots), 24)
        self.assertEqual([slot.slot for slot in result.slots], list(range(1, 25)))

    def test_review96_matches_review24_and_15_minute_points(self) -> None:
        first = review_day(sample_review_rows("review24"))
        second = review_day(sample_review_rows("review96"))
        summary24 = first.summary
        summary96 = second.summary
        for field in (
            "q_contract",
            "q_da",
            "q_actual",
            "da_adjust_mwh",
            "rt_deviation_mwh",
            "contract_cost",
            "da_adjust_cost",
            "rt_deviation_cost",
            "total_cost",
            "ref_cost",
            "spread_effect",
        ):
            self.assertEqual(getattr(summary24, field), getattr(summary96, field), field)
        self.assertEqual(summary96.slot_count, 96)
        self.assertEqual(summary96.avg_cost, summary24.avg_cost)
        self.assertEqual(len(second.slots), 96)
        for slot_number in range(73, 77):
            slot = second.slots[slot_number - 1]
            self.assertEqual(slot.slot, slot_number)
            self.assertEqual(slot.contract_cost, d("875"))
            self.assertEqual(slot.da_adjust_cost, d("200"))
            self.assertEqual(slot.rt_deviation_cost, d("150"))
            self.assertEqual(slot.total_cost, d("1225"))
            self.assertEqual(slot.spread_effect, d("50"))
            self.assertEqual(slot.rt_deviation_mwh, d("0.25"))
        self.assertEqual(
            [item["slot"] for item in second.top_spread], [73, 74, 75]
        )
        self.assertEqual(
            [item["slot"] for item in second.top_volume], [73, 74, 75]
        )

    def test_zero_usage_avg_cost_is_none(self) -> None:
        rows = [
            ReviewRow(
                slot=slot,
                q_contract=d("0"),
                p_contract=d("350"),
                q_da=d("0"),
                p_da=d("400"),
                q_actual=d("0"),
                p_rt=d("-50"),
                source_rows=(slot + 1,),
            )
            for slot in range(1, 25)
        ]
        result = review_day(rows)
        self.assertIsNone(result.summary.avg_cost)
        self.assertIsNone(result.summary.to_dict()["avg_cost"])
        self.assertIsNone(result.summary.to_dict()["display"]["avg_cost"])
        self.assertEqual(result.summary.total_cost, d("0"))
        self.assertEqual(result.top_spread, ())
        self.assertEqual(result.top_volume, ())

    def test_all_zero_spread_has_empty_top_lists(self) -> None:
        rows = [
            ReviewRow(
                slot=slot,
                q_contract=d("10"),
                p_contract=d("350"),
                q_da=d("10"),
                p_da=d("400"),
                q_actual=d("10"),
                p_rt=d("600"),
                source_rows=(slot + 1,),
            )
            for slot in range(1, 25)
        ]
        result = review_day(rows)
        self.assertEqual(result.summary.spread_effect, d("0"))
        self.assertEqual(result.top_spread, ())
        self.assertEqual(result.top_volume, ())
        self.assertEqual(result.summary.total_cost, d("84000"))
        self.assertEqual(result.summary.ref_cost, d("84000"))

    def test_shuffled_rows_are_sorted_by_slot(self) -> None:
        rows = sample_review_rows("review24")
        reversed_rows = list(reversed(rows))
        expected = review_day(rows)
        actual = review_day(reversed_rows)
        self.assertEqual([slot.slot for slot in actual.slots], list(range(1, 25)))
        self.assertEqual(actual.to_dict(), expected.to_dict())

    def test_four_half_cent_amounts_sum_to_two_cents(self) -> None:
        rows = [
            ReviewRow(
                slot=slot,
                q_contract=d("0"),
                p_contract=d("0"),
                q_da=d("0"),
                p_da=d("0"),
                q_actual=d("0.005"),
                p_rt=d("1"),
                source_rows=(slot + 1,),
            )
            for slot in range(1, 5)
        ]
        result = review_day(rows)
        self.assertEqual(result.summary.total_cost, d("0.02"))
        self.assertEqual(result.summary.to_dict()["total_cost"], "0.02")
        self.assertEqual(result.summary.to_dict()["display"]["total_cost"], "0.02")
        self.assertEqual([slot.total_cost for slot in result.slots], [d("0.005")] * 4)
        self.assertEqual(
            [slot.to_dict()["display"]["total_cost"] for slot in result.slots],
            ["0.01"] * 4,
        )

    def test_fixed_seed_random_identities(self) -> None:
        rng = random.Random(20261222)

        def quantity() -> Decimal:
            if rng.random() < 0.25:
                return Decimal("0")
            return Decimal(rng.randint(0, 100000)) / Decimal(1000)

        def price() -> Decimal:
            picks = [Decimal("-100"), Decimal("0"), Decimal("400"), Decimal("600")]
            if rng.random() < 0.4:
                return rng.choice(picks)
            return Decimal(rng.randint(-100, 1000))

        rows = []
        for slot in range(1, 61):
            rows.append(
                ReviewRow(
                    slot=slot,
                    q_contract=quantity(),
                    p_contract=price(),
                    q_da=quantity(),
                    p_da=price(),
                    q_actual=quantity(),
                    p_rt=price(),
                    source_rows=(slot + 1,),
                )
            )
        with localcontext() as ctx:
            ctx.prec = 64
            for row in rows:
                slot = settle_slot(row)
                self.assertEqual(
                    row.q_contract + slot.da_adjust_mwh + slot.rt_deviation_mwh,
                    row.q_actual,
                )
                self.assertEqual(slot.total_cost - slot.ref_cost, slot.spread_effect)
                self.assertEqual(
                    slot.spread_effect,
                    (row.q_actual - row.q_da) * (row.p_rt - row.p_da),
                )
                self.assertEqual(
                    slot.total_cost,
                    slot.contract_cost + slot.da_adjust_cost + slot.rt_deviation_cost,
                )
        day = review_day(rows)
        self.assertEqual(day.summary.slot_count, 60)
        self.assertEqual(day.summary.total_cost, sum((r.total_cost for r in [settle_slot(x) for x in rows]), d("0")))
        self.assertEqual(day.summary.ref_cost, sum((r.ref_cost for r in [settle_slot(x) for x in rows]), d("0")))
        self.assertEqual(day.summary.spread_effect, day.summary.total_cost - day.summary.ref_cost)


if __name__ == "__main__":
    unittest.main()
