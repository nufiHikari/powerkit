from __future__ import annotations

from decimal import Decimal
import unittest

from powerkit.timegrid import (
    SlotError,
    canonical_shanghai_text,
    delivery_midnight,
    parse_aware_datetime,
    parse_decimal_param,
    parse_decimal_text,
    parse_slot,
    price_to_cny_per_mwh,
    quantity_to_mwh,
    slot_count,
    slot_time_range,
)


class TimeGridTests(unittest.TestCase):
    def test_slot_count_only_hourly_or_quarter_hour(self) -> None:
        self.assertEqual(slot_count(60), 24)
        self.assertEqual(slot_count(15), 96)
        for bad in (30, 5, 0, -15, 60.0, "60"):
            with self.assertRaises(ValueError):
                slot_count(bad)  # type: ignore[arg-type]

    def test_index_slots(self) -> None:
        self.assertEqual(parse_slot("1", "index", 60), 1)
        self.assertEqual(parse_slot(" 19 ", "index", 60), 19)
        self.assertEqual(parse_slot("96", "index", 15), 96)
        for bad in ("0", "25", "97", "1.0", "+1", "-1", "01a", "", "  "):
            with self.assertRaises(SlotError, msg=bad):
                parse_slot(bad, "index", 60)
        with self.assertRaises(SlotError):
            parse_slot("1", "index", 30)

    def test_start_label(self) -> None:
        self.assertEqual(parse_slot("00:00", "start", 15), 1)
        self.assertEqual(parse_slot("23:45", "start", 15), 96)
        self.assertEqual(parse_slot("00:00", "start", 60), 1)
        self.assertEqual(parse_slot("23:00", "start", 60), 24)
        self.assertEqual(parse_slot("18:00", "start", 60), 19)
        for bad in ("24:00", "23:30", "00:10", "1:00", "00:60", "25:00", "18:01", ""):
            with self.assertRaises(SlotError, msg=bad):
                parse_slot(bad, "start", 60)
        with self.assertRaises(SlotError):
            parse_slot("24:00", "start", 15)

    def test_end_label_and_literal_24_00(self) -> None:
        self.assertEqual(parse_slot("00:15", "end", 15), 1)
        self.assertEqual(parse_slot("24:00", "end", 15), 96)
        self.assertEqual(parse_slot("18:15", "end", 15), 73)
        self.assertEqual(parse_slot("01:00", "end", 60), 1)
        self.assertEqual(parse_slot("19:00", "end", 60), 19)
        self.assertEqual(parse_slot("24:00", "end", 60), 24)
        for bad in ("00:00", "00:10", "20:17", "00:60", "24:15", "24:01", "1:00"):
            with self.assertRaises(SlotError, msg=bad):
                parse_slot(bad, "end", 15)
        with self.assertRaises(SlotError):
            parse_slot("00:00", "end", 60)

    def test_slot_ranges_cross_midnight_for_last_slot(self) -> None:
        self.assertEqual(slot_time_range(1, 60), ("00:00", "01:00"))
        self.assertEqual(slot_time_range(19, 60), ("18:00", "19:00"))
        self.assertEqual(slot_time_range(73, 15), ("18:00", "18:15"))
        self.assertEqual(slot_time_range(96, 15), ("23:45", "24:00"))
        with self.assertRaises(ValueError):
            slot_time_range(0, 60)
        with self.assertRaises(ValueError):
            slot_time_range(25, 60)

    def test_decimal_text_limits_and_rejections(self) -> None:
        self.assertEqual(parse_decimal_text(" 10 "), Decimal("10"))
        self.assertEqual(parse_decimal_text("-400"), Decimal("-400"))
        self.assertEqual(parse_decimal_text("+1.5"), Decimal("1.5"))
        self.assertEqual(parse_decimal_text("0.000001"), Decimal("0.000001"))
        self.assertEqual(
            parse_decimal_text("1234567890.123456"),
            Decimal("1234567890.123456"),
        )
        for bad in (
            "",
            "   ",
            "1e3",
            "1E3",
            "1,000",
            "NaN",
            "nan",
            "Infinity",
            "-inf",
            "10 MWh",
            "12345678901",
            "1.1234567",
            ".5",
            "5.",
            "1_000",
            "0x10",
            "１２",
        ):
            with self.assertRaises(ValueError, msg=bad):
                parse_decimal_text(bad)

    def test_decimal_param_accepts_string_or_integer_only(self) -> None:
        self.assertEqual(parse_decimal_param("0.25", field_label="系数"), Decimal("0.25"))
        self.assertEqual(parse_decimal_param(3, field_label="系数"), Decimal("3"))
        for bad in (1.5, True, None, [1], {"a": 1}, "1e2", float("nan")):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_decimal_param(bad)

    def test_unit_conversions(self) -> None:
        self.assertEqual(quantity_to_mwh(Decimal("10"), "MWh", 60), Decimal("10"))
        self.assertEqual(quantity_to_mwh(Decimal("1000"), "kWh", 60), Decimal("1"))
        self.assertEqual(quantity_to_mwh(Decimal("100"), "MW", 60), Decimal("100"))
        self.assertEqual(quantity_to_mwh(Decimal("100"), "MW", 15), Decimal("25"))
        self.assertEqual(quantity_to_mwh(Decimal("1000"), "kW", 15), Decimal("0.25"))
        self.assertEqual(quantity_to_mwh(Decimal("1"), "kW", 60), Decimal("0.001"))
        self.assertEqual(price_to_cny_per_mwh(Decimal("400"), "CNY/MWh"), Decimal("400"))
        self.assertEqual(price_to_cny_per_mwh(Decimal("0.4"), "CNY/kWh"), Decimal("400"))
        self.assertEqual(price_to_cny_per_mwh(Decimal("-0.05"), "CNY/kWh"), Decimal("-50"))
        with self.assertRaises(ValueError):
            quantity_to_mwh(Decimal("1"), "GWh", 60)
        with self.assertRaises(ValueError):
            price_to_cny_per_mwh(Decimal("1"), "USD/MWh")

    def test_timezone_aware_datetime_and_delivery_midnight(self) -> None:
        parsed = parse_aware_datetime("2026-12-19T09:00:00+08:00")
        self.assertEqual(canonical_shanghai_text(parsed), "2026-12-19T09:00:00+08:00")
        utc = parse_aware_datetime("2026-12-19T01:00:00Z")
        self.assertEqual(canonical_shanghai_text(utc), "2026-12-19T09:00:00+08:00")
        for bad in ("2026-12-19T09:00:00", "2026-12-19", "", "bad"):
            with self.assertRaises(ValueError, msg=bad):
                parse_aware_datetime(bad)
        midnight = delivery_midnight("2026-12-20")
        self.assertEqual(midnight.isoformat(), "2026-12-20T00:00:00+08:00")
        self.assertEqual(midnight.utcoffset().total_seconds(), 8 * 3600)  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()
