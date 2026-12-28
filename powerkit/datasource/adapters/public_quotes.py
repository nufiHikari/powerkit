"""公开行情与人工校核适配器（兰木达 / 电查查 / 官方公众区）。

仅处理无需企业 U-Key、无需绕过认证或验证码的公开数据或人工导出文件。
"""

from __future__ import annotations

from collections.abc import Callable
from html.parser import HTMLParser
import json
from typing import Any

import httpx
import pandas as pd

from powerkit.datasource.adapters.local_csv import (
    LocalCSVAdapter,
    normalize_spot_dataframe,
)
from powerkit.datasource.base import BasePowerDataAdapter, audit_spot_dataframe
from powerkit.datasource.profiles import normalize_province
from powerkit.datasource.store import MarketDataStore


class _SimpleHTMLTableParser(HTMLParser):
    """基于标准库提取公开静态页面中的首个 HTML 表格。"""

    def __init__(self) -> None:
        super().__init__()
        self._in_cell = False
        self._current_cell: list[str] = []
        self._current_row: list[str] = []
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._current_row = []
        elif tag in ("td", "th"):
            self._in_cell = True
            self._current_cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._in_cell:
            self._in_cell = False
            self._current_row.append("".join(self._current_cell).strip())
        elif tag == "tr" and self._current_row:
            self.rows.append(self._current_row)
            self._current_row = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell.append(data)


def parse_html_table_records(html: str) -> list[dict[str, str]]:
    parser = _SimpleHTMLTableParser()
    parser.feed(html)
    if len(parser.rows) < 2:
        return []
    headers = parser.rows[0]
    records: list[dict[str, str]] = []
    for row in parser.rows[1:]:
        padded = row + [""] * (len(headers) - len(row))
        records.append(dict(zip(headers, padded[: len(headers)])))
    return records


class ManualImportAdapter(LocalCSVAdapter):
    """人工校核导入适配器（兼容兰木达周/月报、电查查校核表、交易公告摘录）。"""

    source_id = "manual_import"
    target_table = "market_spot_prices"

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        prov_code = normalize_province(province)
        if "records" in kwargs and kwargs["records"] is not None:
            return {
                "df": pd.DataFrame(kwargs["records"]),
                "province": prov_code,
                "start_date": start_date,
                "end_date": end_date,
            }
        if "payload" in kwargs and kwargs["payload"] is not None:
            payload = kwargs["payload"]
            if isinstance(payload, dict):
                for key in ("data", "records", "rows", "items"):
                    if isinstance(payload.get(key), list):
                        payload = payload[key]
                        break
                else:
                    payload = [payload]
            return {
                "df": pd.DataFrame(payload),
                "province": prov_code,
                "start_date": start_date,
                "end_date": end_date,
            }
        return super().fetch(prov_code, start_date, end_date, **kwargs)


class WebScraperAdapter(BasePowerDataAdapter):
    """公开静态行情网页/JSON 解析基座（支持注入 fetcher 与 row_extractor）。"""

    source_id = "public_web"
    target_table = "market_spot_prices"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        source_id: str | None = None,
        url: str | None = None,
        fetcher: Callable[[str, str, str], Any] | None = None,
        row_extractor: Callable[[Any], list[dict[str, Any]]] | None = None,
        http_client: httpx.Client | None = None,
        price_unit: str | None = None,
        hourly_mode: str = "expand_96",
        price_bounds: tuple[float, float] | None = None,
        timeout: float = 20.0,
    ) -> None:
        super().__init__(store=store, source_id=source_id)
        self.url = url
        self.fetcher = fetcher
        self.row_extractor = row_extractor
        self.http_client = http_client
        self.price_unit = price_unit
        self.hourly_mode = hourly_mode
        self.price_bounds = price_bounds
        self.timeout = timeout

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        prov_code = normalize_province(province)
        if "raw_html" in kwargs and kwargs["raw_html"] is not None:
            raw = kwargs["raw_html"]
        elif "raw_payload" in kwargs and kwargs["raw_payload"] is not None:
            raw = kwargs["raw_payload"]
        elif self.fetcher is not None:
            raw = self.fetcher(prov_code, start_date, end_date)
        else:
            url = kwargs.get("url", self.url)
            if not url:
                raise ValueError("必须提供公开 url、fetcher、raw_html 或 raw_payload")
            params = {"province": prov_code, "start_date": start_date, "end_date": end_date}
            if self.http_client is not None:
                resp = self.http_client.get(url, params=params)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")
                raw = resp.json() if "json" in content_type.lower() else resp.text
            else:
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.get(url, params=params)
                    resp.raise_for_status()
                    content_type = resp.headers.get("content-type", "")
                    raw = resp.json() if "json" in content_type.lower() else resp.text
        return {"raw": raw, "province": prov_code}

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, dict) and "raw" in raw_data:
            raw = raw_data["raw"]
            province = str(raw_data.get("province", "GD"))
        else:
            raw = raw_data
            province = "GD"

        if self.row_extractor is not None:
            records = self.row_extractor(raw)
        elif isinstance(raw, list):
            records = raw
        elif isinstance(raw, dict):
            records = []
            for key in ("data", "records", "rows", "items"):
                if isinstance(raw.get(key), list):
                    records = raw[key]
                    break
            if not records:
                records = [raw]
        elif isinstance(raw, str):
            stripped = raw.strip()
            if stripped.startswith(("{", "[")):
                parsed = json.loads(stripped)
                return self.normalize({"raw": parsed, "province": province})
            records = parse_html_table_records(raw)
        else:
            raise TypeError(f"无法解析公开行情数据：{type(raw).__name__}")

        raw_df = pd.DataFrame(records)
        return normalize_spot_dataframe(
            raw_df,
            default_province=province,
            source_id=self.source_id,
            price_unit=self.price_unit,
            hourly_mode=self.hourly_mode,
        )

    def _audit(self, df: pd.DataFrame) -> tuple[bool, list[str], bool]:
        expected = 96 if self.hourly_mode == "expand_96" else 24
        return audit_spot_dataframe(
            df,
            price_bounds=self.price_bounds,
            expected_points_per_day=expected,
        )

    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        is_valid, notes, _ = self._audit(df)
        return is_valid, notes
