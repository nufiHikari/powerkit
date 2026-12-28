import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from powerkit.datasource.adapters.news_crawler import parse_html_news_list
from powerkit.datasource.news_push import Muse, deliver
from powerkit.datasource.store import MarketDataStore


class MuseTests(unittest.TestCase):
    def test_publish_date_ignores_policy_effective_date(self):
        rows = parse_html_news_list(
            '<li><a href="https://example.org/html/20261223/12.shtml">'
            '市场新规自2027年2月1日起实施</a><span>2026-12-23</span></li>'
        )
        self.assertEqual(rows[0]["publish_date"], "2026-12-23")

    def test_optional_config(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            self.assertIsNone(Muse.load(home))
            path = home / "muse.json"
            path.write_text(json.dumps({"enabled": True}))
            self.assertEqual(Muse.load(home), Muse())
            path.write_text(json.dumps({"enabled": False}))
            self.assertIsNone(Muse.load(home))

    @patch("powerkit.datasource.news_push.subprocess.run")
    def test_history_retry_limit_and_duplicate(self, run):
        import pandas as pd

        with tempfile.TemporaryDirectory() as directory:
            store = MarketDataStore(Path(directory) / "test.sqlite3")
            bot = Muse("6f1c2d4e-0b7a-4c3e-9f5d-2a8b1e0c7d93")

            def row(n):
                return dict(news_id=str(n), source_id="sample", province="JS", category="policy",
                            title=f"政策公告{n}", publish_date="2026-12-27", published_at=f"2026-12-27 0{n}:00:00",
                            url=f"https://example.org/{n}", content="短消息正文" if n == 1 else None, summary=None, doc_number=None,
                            content_hash="hash", fetched_at="2026-12-27")

            store.upsert_news(pd.DataFrame([row(0)]))
            deliver(store, bot, initialize=True)
            self.assertEqual(deliver(store, bot), 0)
            run.assert_not_called()
            store.upsert_news(pd.DataFrame([row(n) for n in range(1, 7)]))
            run.side_effect = subprocess.TimeoutExpired("musegadget", 45)
            with self.assertRaises(subprocess.TimeoutExpired):
                deliver(store, bot)
            run.side_effect = None
            deliver(store, bot, initialize=True)
            self.assertEqual(deliver(store, bot), 6)
            args = run.call_args.args[0]
            self.assertEqual(args[:4], ["musegadget", "send-user-msg", "--session-id", bot.session_id])
            self.assertEqual(args[-1], "-")
            message = run.call_args.kwargs["input"]
            self.assertIn("新增 6 条", message)
            self.assertEqual(message.count("https://"), 5)
            self.assertNotIn("政策公告0", message)
            self.assertEqual(deliver(store, bot), 0)
            self.assertEqual(run.call_count, 2)
