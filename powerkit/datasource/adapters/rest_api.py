"""Phase 3 商业订阅 REST API 适配器预留槽位（澄脉数据 / LXE-Data 等）。

严禁自动读取 .env 文件：Token 仅通过显式构造函数参数 api_token 或
环境变量 POWER_API_TOKEN 传入。
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import pandas as pd

from powerkit.datasource.adapters.local_csv import normalize_spot_dataframe
from powerkit.datasource.base import BasePowerDataAdapter, audit_spot_dataframe
from powerkit.datasource.profiles import normalize_province
from powerkit.datasource.store import MarketDataStore


def _extract_by_path(payload: Any, dotted_path: str | None) -> Any:
    if not dotted_path:
        return payload
    cursor = payload
    for segment in dotted_path.split("."):
        if isinstance(cursor, dict) and segment in cursor:
            cursor = cursor[segment]
        else:
            raise ValueError(f"API 响应缺少字段路径：{dotted_path!r}")
    return cursor


class RestAPIAdapter(BasePowerDataAdapter):
    """通用商业电力市场 REST API 适配器（预留 Token 鉴权）。"""

    source_id = "commercial_api"
    target_table = "market_spot_prices"

    def __init__(
        self,
        store: MarketDataStore | None = None,
        *,
        source_id: str | None = None,
        base_url: str = "https://api.example.invalid",
        endpoint: str = "/v1/spot/prices",
        api_token: str | None = None,
        auth_header: str = "Authorization",
        auth_scheme: str = "Bearer",
        require_token: bool = True,
        records_path: str | None = "data",
        field_mapping: dict[str, str] | None = None,
        price_unit: str | None = None,
        hourly_mode: str = "expand_96",
        price_bounds: tuple[float, float] | None = None,
        http_client: httpx.Client | None = None,
        timeout: float = 20.0,
    ) -> None:
        super().__init__(store=store, source_id=source_id)
        self.base_url = base_url.rstrip("/")
        self.endpoint = "/" + endpoint.lstrip("/")
        self._explicit_token = api_token
        self.auth_header = auth_header
        self.auth_scheme = auth_scheme
        self.require_token = require_token
        self.records_path = records_path
        self.field_mapping = dict(field_mapping or {})
        self.price_unit = price_unit
        self.hourly_mode = hourly_mode
        self.price_bounds = price_bounds
        self.http_client = http_client
        self.timeout = timeout

    def _resolve_token(self) -> str | None:
        token = self._explicit_token if self._explicit_token is not None else os.environ.get("POWER_API_TOKEN")
        if token is not None:
            token = token.strip() or None
        return token

    def _headers(self) -> dict[str, str]:
        token = self._resolve_token()
        if self.require_token and not token:
            raise RuntimeError("缺少商业 API Token，请显式传入 api_token 参数或设置 POWER_API_TOKEN 环境变量")
        headers = {"Accept": "application/json"}
        if token:
            headers[self.auth_header] = f"{self.auth_scheme} {token}" if self.auth_scheme else token
        return headers

    def fetch(self, province: str, start_date: str, end_date: str, **kwargs: Any) -> dict[str, Any]:
        prov_code = normalize_province(province)
        headers = self._headers()
        url = f"{self.base_url}{self.endpoint}"
        params = {
            "province": prov_code,
            "start_date": start_date,
            "end_date": end_date,
            **{k: v for k, v in kwargs.items() if k in ("node", "granularity")},
        }
        if self.http_client is not None:
            resp = self.http_client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
        else:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(url, params=params, headers=headers)
                resp.raise_for_status()
                payload = resp.json()
        return {"payload": payload, "province": prov_code}

    def normalize(self, raw_data: Any) -> pd.DataFrame:
        if isinstance(raw_data, dict) and "payload" in raw_data:
            payload = raw_data["payload"]
            province = str(raw_data.get("province", "GD"))
        else:
            payload = raw_data
            province = "GD"

        records = _extract_by_path(payload, self.records_path)
        if not isinstance(records, list):
            raise ValueError(f"API 返回记录集不是数组：{type(records).__name__}")
        raw_df = pd.DataFrame(records)
        if self.field_mapping and not raw_df.empty:
            raw_df = raw_df.rename(columns=self.field_mapping)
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
