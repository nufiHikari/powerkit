"""约束四个板块的导入方向和按需加载行为。"""

from __future__ import annotations

import ast
import subprocess
import sys
import unittest
from importlib import import_module
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "powerkit"


def _imports(py):
    package = ".".join(py.parent.relative_to(ROOT.parent).parts)
    tree = ast.parse(py.read_text(encoding="utf-8"), str(py))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield base
            for alias in node.names:
                yield f"{base}.{alias.name}"
        elif isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # 公开门面中的惰性导出也可形成跨板块依赖。
            if node.value.startswith(("powerkit.", "..")) and all(
                part.isidentifier() for part in node.value.lstrip(".").split(".")
            ):
                yield resolve_name(node.value, package)


class ArchitectureBoundaryTests(unittest.TestCase):
    def test_business_packages_do_not_import_simulation_or_one_another(self):
        packages = ("quant", "settle", "intel", "sim")
        for package in packages:
            forbidden = {f"powerkit.{other}" for other in packages if other != package}
            if package != "sim":
                forbidden |= {
                    "powerkit.engine.simulation",
                    "powerkit.sim_service",
                    "powerkit.sim_scenarios",
                }
            for py in (ROOT / package).rglob("*.py"):
                with self.subTest(file=py.name, package=package):
                    found = {
                        mod
                        for mod in _imports(py)
                        if any(mod == blocked or mod.startswith(blocked + ".") for blocked in forbidden)
                    }
                    self.assertEqual(found, set())

    def test_news_crawler_has_no_eager_teaching_storage_bridge(self):
        self._in_fresh_process("""
import sys
from powerkit.datasource.adapters.news_crawler import sync_news_to_notices
assert not ({"powerkit.notices", "powerkit.storage", "powerkit.sim_service"} & sys.modules.keys())
""")

    def test_cli_and_web_only_load_heavy_dependencies_on_demand(self):
        self._in_fresh_process("""
import sys
from powerkit.cli import build_parser
from powerkit import quant, settle, datasource
parser = build_parser()
assert "powerkit.service" not in sys.modules
heavy = {"numpy", "pandas", "openpyxl", "bs4", "PIL", "powerkit.datasource.adapters.news_crawler"}
assert not (heavy & sys.modules.keys()), heavy & sys.modules.keys()
from powerkit.web import create_app
from powerkit.settings import Settings
from pathlib import Path
from tempfile import TemporaryDirectory
with TemporaryDirectory() as home:
    app = create_app(Settings(Path(home)))
    assert not list(Path(home).iterdir())
    assert not (heavy & sys.modules.keys()), heavy & sys.modules.keys()
""")

    def _in_fresh_process(self, program):
        job = subprocess.run(
            [sys.executable, "-c", program],
            cwd=ROOT.parent,
            text=True,
            capture_output=True,
            timeout=40,
        )
        self.assertEqual(job.returncode, 0, job.stderr or job.stdout)

    def test_facade_exports_resolve_once_and_are_discoverable(self):
        for package in ("intel", "sim", "quant", "settle", "datasource", "datasource.adapters"):
            module = import_module(f"powerkit.{package}")
            with self.subTest(package=package):
                self.assertTrue(module.__all__)
                self.assertEqual(len(module.__all__), len(set(module.__all__)))
                self.assertLessEqual(set(module.__all__), set(dir(module)))
                for name in module.__all__:
                    obj = getattr(module, name)
                    self.assertIsNotNone(obj, name)
                    self.assertIs(getattr(module, name), obj, name)
                with self.assertRaises(AttributeError):
                    getattr(module, "_nonexistent_public_symbol")


if __name__ == "__main__":
    unittest.main()
