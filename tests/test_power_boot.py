from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PROXY_FREE_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _fetch(url: str, timeout: float = 2.0):
    with PROXY_FREE_OPENER.open(url, timeout=timeout) as response:
        return response.status, response.read(), dict(response.headers)


def _clean_env(home: Path) -> dict[str, str]:
    return {
        "PATH": f"{Path(sys.executable).parent}:{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "POWER_HOME": str(home / "power-home"),
        "PYTHONPATH": str(REPO),
        "PYTHONNOUSERSITE": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


def _wait_health(process: subprocess.Popen, base_url: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stderr = process.stderr.read() if process.stderr else ""
            raise AssertionError(f"服务提前退出: {process.returncode}\n{stderr}")
        try:
            status, body, _ = _fetch(f"{base_url}/api/v1/health", timeout=1.0)
            if status == 200:
                return json.loads(body.decode("utf-8"))
        except Exception as exc:  # pragma: no cover - 仅用于轮询重试
            last_error = exc
        time.sleep(0.15)
    raise AssertionError(f"等待服务启动超时: {last_error}")


def _stop(process: subprocess.Popen) -> None:
    with process:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


class PowerBootTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="power-boot-"))
        self.home = self.temp / "home"
        self.home.mkdir()
        self.env = _clean_env(self.home)

    def tearDown(self) -> None:
        shutil.rmtree(self.temp, ignore_errors=True)

    def _stock_side_effects(self) -> list[str]:
        forbidden = []
        for name in (".env", "alerts.json", "alert_state.json", "watchlists.json"):
            if (self.home / name).exists():
                forbidden.append(name)
        if (self.home / "outputs").exists():
            forbidden.append("outputs")
        return forbidden

    def test_power_import_has_no_stock_dependencies(self) -> None:
        code = (
            "import json, sys\n"
            "import powerkit.cli, powerkit.settings, powerkit.web\n"
            "from powerkit.web import create_app\n"
            "from powerkit.settings import Settings\n"
            "from pathlib import Path\n"
            "app = create_app(Settings(home=Path(sys.argv[1])))\n"
            "mods = sorted(m for m in sys.modules if m == 'tvdot' or m.startswith('tvdot.'))\n"
            "bad = [m for m in ('yfinance', 'openai', 'litellm') if m in sys.modules]\n"
            "print(json.dumps({'tvdot': mods, 'bad': bad, 'routes': sorted(r.path for r in app.routes)}))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.temp / "power-home")],
            cwd=REPO,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout.strip())
        self.assertEqual(payload["tvdot"], [])
        self.assertEqual(payload["bad"], [])
        self.assertIn("/api/v1/health", payload["routes"])
        self.assertEqual(self._stock_side_effects(), [])
        self.assertFalse((self.temp / "power-home").exists())

    def test_web_start_health_static_and_shutdown_are_isolated(self) -> None:
        port = _free_port()
        process = subprocess.Popen(
            [sys.executable, "-m", "powerkit.cli", "web", "--host", "127.0.0.1", "--port", str(port)],
            cwd=REPO,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            health = _wait_health(process, base)
            self.assertEqual(
                health,
                {
                    "status": "ok",
                    "product": "PowerDesk",
                    "version": "0.1.0",
                    "schema_version": 1,
                },
            )
            status, html, headers = _fetch(f"{base}/")
            self.assertEqual(status, 200)
            text = html.decode("utf-8")
            self.assertIn("PowerDesk", text)
            self.assertIn("教学测算", text)
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)
            self.assertIn("text/html", headers.get("content-type", ""))

            status, css, _ = _fetch(f"{base}/styles.css")
            self.assertEqual(status, 200)
            self.assertIn("--bg", css.decode("utf-8"))

            status, js, _ = _fetch(f"{base}/app.js")
            self.assertEqual(status, 200)
            self.assertIn("export", js.decode("utf-8"))
        finally:
            _stop(process)
        self.assertEqual(self._stock_side_effects(), [])
        self.assertFalse((self.temp / "power-home" / "power.sqlite3").exists())

    def test_start_power_script_serves_power_app(self) -> None:
        port = _free_port()
        script = REPO / "start_power.sh"
        self.assertTrue(os.access(script, os.X_OK))
        process = subprocess.Popen(
            ["bash", str(script), "--host", "127.0.0.1", "--port", str(port)],
            cwd=REPO,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            health = _wait_health(process, f"http://127.0.0.1:{port}")
            self.assertEqual(health["product"], "PowerDesk")
            self.assertEqual(health["schema_version"], 1)
        finally:
            _stop(process)
        self.assertEqual(self._stock_side_effects(), [])

    def test_port_in_use_reports_message_and_keeps_listener(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = int(listener.getsockname()[1])
        try:
            result = subprocess.run(
                [sys.executable, "-m", "powerkit.cli", "web", "--host", "127.0.0.1", "--port", str(port)],
                cwd=REPO,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("已被占用", result.stderr)
            self.assertIn("不会结束占用进程", result.stderr)
            self.assertEqual(listener.getsockname()[1], port)
            self.assertNotEqual(listener.fileno(), -1)
        finally:
            listener.close()

    def test_settings_read_only_explicit_power_environment(self) -> None:
        from powerkit.settings import Settings

        (self.home / ".env").write_text("POWER_PORT=9999\nPOWER_HOST=0.0.0.0\n", encoding="utf-8")
        settings = Settings.from_env({"POWER_HOME": str(self.temp / "custom")})
        self.assertEqual(settings.home, self.temp / "custom")
        self.assertEqual(settings.db_path, self.temp / "custom" / "power.sqlite3")
        self.assertEqual(settings.host, "127.0.0.1")
        self.assertEqual(settings.port, 7861)
        with self.assertRaises(ValueError):
            Settings.from_env({"POWER_PORT": "eighty"})
        with self.assertRaises(ValueError):
            Settings.from_env({"POWER_PORT": "70000"})

    def test_project_is_standalone_without_stock_code(self) -> None:
        self.assertFalse((REPO / "tvdot").exists())
        self.assertFalse((REPO / "start_web.sh").exists())
        pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        self.assertNotIn("tvdot", pyproject)
        self.assertNotIn("yfinance", pyproject)
        self.assertTrue(
            (REPO / "powerkit" / "samples" / "review24" / "data.csv").exists()
        )
        self.assertEqual(self._stock_side_effects(), [])

    def test_packaging_and_ignore_entries_present(self) -> None:
        pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
        requirements = (REPO / "requirements.txt").read_text(encoding="utf-8")
        gitignore = (REPO / ".gitignore").read_text(encoding="utf-8")
        self.assertIn('name = "powerkit"', pyproject)
        self.assertIn('powerkit = "powerkit.cli:main"', pyproject)
        self.assertIn('packages = ["powerkit"]', pyproject)
        self.assertIn("pydantic>=2,<3", pyproject)
        self.assertIn("openpyxl>=3.1,<4", pyproject)
        self.assertIn("pydantic>=2,<3", requirements)
        self.assertIn("openpyxl>=3.1,<4", requirements)
        self.assertNotIn("yfinance", requirements)
        self.assertNotIn("tvdot", requirements)
        self.assertIn(".venv-power/", gitignore)
        self.assertIn("/review.xlsx", gitignore)
        self.assertIn("/review.md", gitignore)


if __name__ == "__main__":
    unittest.main()
