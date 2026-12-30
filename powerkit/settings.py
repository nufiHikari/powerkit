"""本地配置、路径和输入上限。电力入口不读取 .env 文件。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 7861
MAX_CSV_BYTES = 5 * 1024 * 1024
MAX_JSON_BYTES = 12 * 1024 * 1024
MAX_TABLE_ROWS = 150_000
MAX_TABLE_COLUMNS = 256
MAX_TABLE_CELLS = 8_000_000
MAX_RECORDS = 10_000
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 500


@dataclass(frozen=True)
class Settings:
    home: Path
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT

    @property
    def db_path(self) -> Path:
        return self.home / "power.sqlite3"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source = os.environ if env is None else env
        home_text = (source.get("POWER_HOME") or "").strip()
        home = Path(home_text).expanduser() if home_text else Path.home() / ".powerkit"
        host = (source.get("POWER_HOST") or "").strip() or DEFAULT_HOST
        port_text = (source.get("POWER_PORT") or "").strip()
        port = DEFAULT_PORT
        if port_text:
            try:
                port = int(port_text)
            except ValueError as exc:
                raise ValueError("POWER_PORT 必须是 1–65535 的整数") from exc
            if not 1 <= port <= 65535:
                raise ValueError("POWER_PORT 必须是 1–65535 的整数")
        return cls(home=home, host=host, port=port)
