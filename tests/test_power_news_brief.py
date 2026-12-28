import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from powerkit.datasource.news_brief import analyze, render_card
from powerkit.datasource.news_push import Muse, deliver
from powerkit.datasource.store import MarketDataStore
from powerkit.datasource.adapters.news_crawler import PowerNewsCrawlerAdapter
from powerkit.settings import Settings
from powerkit.web import create_app


class BriefTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = MarketDataStore(self.home / "market_data.sqlite3")
        self.sample = Path(__file__).resolve().parents[1] / "powerkit/samples/datasource/power_news_sample.html"

    def ingest(self):
        PowerNewsCrawlerAdapter(store=self.store, raw_file_path=self.sample).run_pipeline(
            "ALL", "2026-12-20", "2026-12-26")

    def test_context_and_scope(self):
        item = dict(title="预计最高负荷4500万千瓦", content=float("nan"))
        brief = analyze(item)
        self.assertEqual(brief["scope"], "仅有标题")
        self.assertFalse(brief["quote"])
        self.assertEqual(brief["facts"][0][0], "4500万千瓦")
        item["content"] = "电力现货价格低至-30.5元/兆瓦时。"
        self.assertEqual(analyze(item)["facts"][1][0], "-30.5元/兆瓦时")

    def test_card_api(self):
        with TestClient(create_app(Settings(home=self.home))) as client:
            self.assertEqual(client.get("/api/v1/news/unknown/card.png").status_code, 404)
            self.assertFalse(self.store.db_path.exists())
            self.ingest()
            row = client.get("/api/v1/news").json()["items"][0]
            url = "/api/v1/news/" + row["news_id"] + "/card.png"
            try:
                render_card(row)
            except OSError:
                self.assertEqual(client.get(url).status_code, 503)
                return
            res = client.get(url)
            self.assertEqual(res.headers["content-type"], "image/png")
            self.assertEqual(Image.open(BytesIO(res.content)).width, 1000)
            self.assertLess(len(res.content), 2 * 1024 * 1024)

    @patch("powerkit.datasource.news_push.subprocess.run")
    def test_image_and_fallback(self, run):
        self.ingest()
        with patch("powerkit.datasource.news_push.render_card", return_value=b"png"):
            deliver(self.store, Muse())
        args = run.call_args.args[0]
        self.assertIn("--image", args)
        self.assertFalse(Path(args[args.index("--image")+1]).exists())
        with patch("powerkit.datasource.news_push.render_card", side_effect=OSError):
            deliver(self.store, Muse("another"))
        self.assertNotIn("--image", run.call_args.args[0])
        self.assertEqual(run.call_count, 2)
