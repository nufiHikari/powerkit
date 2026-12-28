from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
import pandas as pd

from powerkit.datasource.adapters.news_crawler import (
    NEWS_SOURCE_PRESETS,
    PowerNewsCrawlerAdapter,
    classify_news_category,
    detect_antibot_challenge,
    extract_doc_number,
    extract_html_article_detail,
    infer_news_province,
    parse_feed_xml,
    parse_html_news_list,
    parse_news_json,
    sync_news_to_notices,
)
from powerkit.datasource.store import MarketDataStore
from powerkit.storage import PowerStorage

REPO = Path(__file__).resolve().parents[1]
SAMPLE_HTML = REPO / "powerkit" / "samples" / "datasource" / "power_news_sample.html"


class DatasourceNewsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="power-ds-news-")
        self.home = Path(self.temp.name)
        self.db_path = self.home / "market_data.sqlite3"
        self.store = MarketDataStore(db_path=self.db_path)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_html_parsing_bjx_cpnn_chinapower_and_noise_filter(self) -> None:
        cpnn_html = """
        <html><body>
          <nav><a href="/about.html">网站简介</a><a href="/links.html">友情链接</a></nav>
          <ul>
            <li><i class="fl"></i>
              <a href="./202612/t20261225_1935398.html" title="《电力法（修订草案）》征求意见解读">《电力法（修订草案）》征求意见解读</a>
              <b class="fr">2026-12-25</b><!--发布时间2026-12-25 19:07-->
            </li>
            <li><a href="/zhengcefagui/zhengcewenjian/2026-12-22/280863.html">关于印发电力市场计量结算基本规则的通知 发改能源(2026)99号</a></li>
            <li><a href="/no-date.html">没有日期的导航链接应该被剔除</a></li>
            <li><a href="javascript:void(0)">脚本链接应忽略</a></li>
          </ul>
          <a href="/xw/gnxw/20261221/286959.html">2027年全国能源工作会议在京召开</a>
        </body></html>
        """
        rows = parse_html_news_list(cpnn_html, base_url="https://www.cpnn.com.cn/news/hy/")
        self.assertEqual(len(rows), 3)
        by_url = {r["url"]: r for r in rows}

        r1 = by_url["https://www.cpnn.com.cn/news/hy/202612/t20261225_1935398.html"]
        self.assertEqual(r1["publish_date"], "2026-12-25")
        self.assertEqual(r1["published_at"], "2026-12-25 19:07:00")

        r2 = by_url["https://www.cpnn.com.cn/zhengcefagui/zhengcewenjian/2026-12-22/280863.html"]
        self.assertEqual(r2["publish_date"], "2026-12-22")
        self.assertEqual(r2["doc_number"], "发改能源〔2026〕99号")

        r3 = by_url["https://www.cpnn.com.cn/xw/gnxw/20261221/286959.html"]
        self.assertEqual(r3["publish_date"], "2026-12-21")

    def test_rss_atom_and_json_parsers(self) -> None:
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>Power</title>
          <item>
            <title>广东电力现货市场运行周报</title>
            <link>https://example.invalid/gd-weekly</link>
            <pubDate>Fri, 25 Dec 2026 08:30:00 +0800</pubDate>
            <description><![CDATA[<p>本周平均出清价 320 元/MWh。</p>]]></description>
          </item>
        </channel></rss>"""
        rss_rows = parse_feed_xml(rss_xml)
        self.assertEqual(len(rss_rows), 1)
        self.assertEqual(rss_rows[0]["publish_date"], "2026-12-25")
        self.assertEqual(rss_rows[0]["published_at"], "2026-12-25 08:30:00")
        self.assertIn("320", rss_rows[0]["summary"])

        atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>山西新能源参与现货市场通知</title>
            <link rel="alternate" href="https://example.invalid/sx-notice"/>
            <updated>2026-12-24T12:00:00Z</updated>
            <summary>晋能监管〔2026〕12号 正式发布。</summary>
          </entry>
        </feed>"""
        atom_rows = parse_feed_xml(atom_xml)
        self.assertEqual(len(atom_rows), 1)
        self.assertEqual(atom_rows[0]["published_at"], "2026-12-24 20:00:00")
        self.assertEqual(atom_rows[0]["doc_number"], "晋能监管〔2026〕12号")

        json_rows = parse_news_json({
            "items": [
                {
                    "标题": "山东现货负电价复盘",
                    "链接": "/news/2026-12-23/sd.html",
                    "日期": "2026-12-23",
                    "摘要": "午间出现连续 2 小时负电价",
                }
            ]
        }, base_url="https://example.invalid/")
        self.assertEqual(len(json_rows), 1)
        self.assertEqual(json_rows[0]["url"], "https://example.invalid/news/2026-12-23/sd.html")

    def test_province_doc_number_and_category_classification(self) -> None:
        self.assertEqual(infer_news_province("昆明电力交易中心公布2027年服务费收费标准"), "YN")
        self.assertEqual(infer_news_province("广州电力交易中心月度竞价结果公告"), "GD")
        self.assertEqual(infer_news_province("江苏能源监管办推动现货市场转正式运行"), "JS")
        self.assertEqual(infer_news_province("蒙西电力现货市场价格分析"), "MG")
        self.assertEqual(infer_news_province("北京电力交易中心发布省间交易安排"), "NATIONAL")
        self.assertEqual(infer_news_province("广东与山东现货价格对比"), "NATIONAL")
        self.assertEqual(infer_news_province("年度展望", "仅山东单一省出现负电价"), "SD")

        self.assertEqual(extract_doc_number("国能发监管[2026]45号"), "国能发监管〔2026〕45号")
        self.assertEqual(classify_news_category("关于印发《电力现货市场规则》的通知"), "notice")
        self.assertEqual(classify_news_category("《电力法（修订草案）》解读"), "policy")
        self.assertEqual(classify_news_category("江苏电力现货市场转正式运行"), "spot")
        self.assertEqual(classify_news_category("湖南今冬明春预计最大用电负荷4500万千瓦"), "industry")

    def test_detail_extraction_and_antibot_compliance(self) -> None:
        list_url = "https://www.cpnn.com.cn/news/hy/"
        ok_detail_url = "https://www.cpnn.com.cn/news/hy/202612/t20261225_1.html"
        waf_detail_url = "https://www.cpnn.com.cn/news/hy/202612/t20261225_2.html"

        list_html = f"""
        <ul>
          <li><a href="{ok_detail_url}">江苏现货市场转正式运行规则说明</a><span>2026-12-25</span></li>
          <li><a href="{waf_detail_url}">广东现货市场运行公告</a><span>2026-12-25</span></li>
        </ul>
        """
        ok_detail_html = """
        <html><body>
          <header><p>顶部导航应该被忽略的内容文字</p></header>
          <p>来源：中国能源新闻网 时间：2026-12-25 14:30</p>
          <p>江苏电力现货市场自2026年12月24日起转入正式运行，发改能源规[2026]77号同步生效。</p>
          <p>日前与实时出清均按15分钟96点组织申报与结算。</p>
          <footer><p>版权所有 2026 示例站点</p></footer>
        </body></html>
        """
        waf_detail_html = '<html><body><script>var x = "Trace".concat("ID");</script><p>"Trace".concat("ID"): abc</p></body></html>'

        def handler(request: httpx.Request) -> httpx.Response:
            u = str(request.url)
            if u == list_url:
                return httpx.Response(200, text=list_html)
            if u == ok_detail_url:
                return httpx.Response(200, text=ok_detail_html)
            if u == waf_detail_url:
                return httpx.Response(200, text=waf_detail_html)
            return httpx.Response(404)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            adapter = PowerNewsCrawlerAdapter(
                store=self.store,
                preset="cpnn_industry",
                http_client=client,
                fetch_detail=True,
                max_detail_items=5,
            )
            res = adapter.run_pipeline("ALL", "2026-12-25", "2026-12-25")

        self.assertEqual(res["status"], "PARTIAL")
        self.assertEqual(res["record_count"], 2)
        self.assertTrue(any("详情页跳过" in note for note in res["audit_notes"]))

        df = self.store.query_news()
        by_url = {r["url"]: r for r in df.to_dict(orient="records")}
        self.assertIn("15分钟96点", by_url[ok_detail_url]["content"])
        self.assertEqual(by_url[ok_detail_url]["doc_number"], "发改能源规〔2026〕77号")
        self.assertEqual(by_url[ok_detail_url]["published_at"], "2026-12-25 14:30:00")
        self.assertTrue(pd.isna(by_url[waf_detail_url]["content"]))
        with closing(sqlite3.connect(self.db_path)) as conn:
            raw_content = conn.execute(
                "SELECT content FROM market_news WHERE url = ?",
                (waf_detail_url,),
            ).fetchone()[0]
        self.assertIsNone(raw_content)

        # 列表页直接触发 WAF -> FAILED 并记录账本
        def waf_list_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html><script>var arg1='acw_sc__v2';</script></html>")

        with httpx.Client(transport=httpx.MockTransport(waf_list_handler)) as client:
            fail_res = PowerNewsCrawlerAdapter(
                store=self.store,
                url="https://blocked.example.invalid/list",
                http_client=client,
            ).run_pipeline("ALL", "2026-12-25", "2026-12-25")
        self.assertEqual(fail_res["status"], "FAILED")
        self.assertEqual(fail_res["record_count"], 0)
        self.assertIn("反爬", fail_res["audit_notes"][0])
        self.assertIsNotNone(detect_antibot_challenge(403, "forbidden"))
        self.assertIsNotNone(detect_antibot_challenge(429, "too many requests"))
        self.assertIsNotNone(detect_antibot_challenge(200, "<div class='cf-turnstile'>请完成安全验证</div>"))

    def test_detail_long_policy_and_non_paragraph_layout(self) -> None:
        body = "电力市场计量结算规则。" * 900
        html = (
            '<div class="content">第一章 总则<br>办理时间：每日08时至17时。'
            f'<div>{body}</div><div>第五十六条 <strong>有效期五年。</strong></div>'
            '<script>推广脚本</script></div><p>网站运营：某某公司运营管理有限公司</p>'
            '<p>网站错误举报电话：123456789</p><p>服务热线：400-123-4567 在线投稿</p>'
        )
        result = extract_html_article_detail(html)
        self.assertEqual(result["content"], f"第一章 总则\n\n办理时间：每日08时至17时。\n\n{body}\n\n第五十六条 有效期五年。")
        fallback = extract_html_article_detail(
            f"<p>{body}</p><p>第五十六条 有效期五年。</p>"
            "<p>网站运营：某某公司运营管理有限公司</p>"
            "<p>网站错误举报电话：123456789</p><p>服务热线：400-123-4567 在线投稿</p>"
        )
        self.assertEqual(fallback["content"], f"{body}\n\n第五十六条 有效期五年。")

    def test_cross_source_filter_limit_and_detail_preservation(self) -> None:
        adapter = PowerNewsCrawlerAdapter(store=self.store, raw_file_path=SAMPLE_HTML)
        adapter.run_pipeline("ALL", "2026-12-20", "2026-12-25")
        row = self.store.query_news(limit=1).iloc[0].to_dict()
        base = dict(row, title="专项公告", category="notice", url="https://example.org/news?id=1",
                    content="全国统一电力市场规则。" * 12, content_hash="detail", source_id="a")
        entries = [
            base,
            dict(base, source_id="b", url=base["url"] + "&utm_source=x", content=None),
            dict(base, source_id="c", url="https://other.org/reprint", content="  " + base["content"]),
            dict(base, source_id="d", url="https://example.org/news?id=2", content="修订版" + base["content"]),
        ]
        self.store.upsert_news(pd.DataFrame(entries))
        self.store.upsert_news(pd.DataFrame([dict(base, content=None, content_hash="list")]))
        result = self.store.query_news(keyword="专项公告", limit=2)
        self.assertEqual(set(result.content), {base["content"], entries[-1]["content"]})
        self.assertEqual(self.store.query_news(source_id="a").iloc[0].content_hash, "detail")
        self.assertEqual(len(self.store.query_news(source_id="b")), 1)
        synced = sync_news_to_notices(entries, PowerStorage(self.home))
        self.assertEqual(synced["imported"], 2)

    def test_daily_job_continues_after_failure(self) -> None:
        from powerkit.datasource import daily_news

        with patch.object(daily_news.Muse, "load", return_value=None), patch.object(daily_news, "PowerNewsCrawlerAdapter") as adapter, patch("builtins.print"):
            pipeline = adapter.return_value.run_pipeline
            ok = {"status": "SUCCESS", "record_count": 1}
            pipeline.side_effect = [{"status": "FAILED", "record_count": 0}] + [ok] * (len(NEWS_SOURCE_PRESETS) - 1)
            self.assertEqual(daily_news.main(), 1)
            self.assertEqual(pipeline.call_count, len(NEWS_SOURCE_PRESETS))
            for call in adapter.call_args_list:
                preset = NEWS_SOURCE_PRESETS[call.kwargs["preset"]]
                self.assertEqual(call.kwargs["fetch_detail"], preset.supports_detail)
            pipeline.side_effect = None
            pipeline.return_value = ok
            self.assertEqual(daily_news.main(), 0)

    def test_sync_news_to_notices_dedup_and_revision_chain(self) -> None:
        adapter = PowerNewsCrawlerAdapter(store=self.store, raw_file_path=SAMPLE_HTML, source_id="sample_news")
        res = adapter.run_pipeline("ALL", "2026-12-20", "2026-12-25")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["record_count"], 6)

        teaching = PowerStorage(self.home)
        df = self.store.query_news()
        first = sync_news_to_notices(df, teaching)
        self.assertEqual(first["total_candidates"], 2)
        self.assertEqual(first["imported"], 2)
        self.assertEqual(first["reused"], 0)

        second = sync_news_to_notices(df, teaching)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(second["reused"], 2)

        # 修改同一文号公告摘要后同步 -> 新建记录并写入 supersedes_id
        revised_df = df.loc[df["doc_number"] == "发改能源规〔2026〕88号"].copy()
        revised_df["summary"] = "修订后的规则通知摘要"
        third = sync_news_to_notices(revised_df, teaching)
        self.assertEqual(third["imported"], 1)
        with closing(sqlite3.connect(teaching.db_path)) as conn:
            rows = conn.execute(
                "SELECT id, supersedes_id, summary FROM notices WHERE doc_number = ? ORDER BY rowid ASC",
                ("发改能源规〔2026〕88号",),
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0][1])
        self.assertEqual(rows[1][1], rows[0][0])
        self.assertEqual(rows[1][2], "修订后的规则通知摘要")

    def test_cli_ds_crawl_news_and_ds_news(self) -> None:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "POWER_HOME": str(self.home),
            "PYTHONPATH": str(REPO),
            "PYTHONNOUSERSITE": "1",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
        }

        def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-m", "powerkit.cli", *args],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )

        # 列出预设（离线）
        presets_proc = run_cli("ds-crawl-news", "--list-presets", "--json")
        self.assertEqual(presets_proc.returncode, 0, presets_proc.stderr)
        presets_payload = json.loads(presets_proc.stdout)
        self.assertEqual(presets_payload["total"], len(NEWS_SOURCE_PRESETS))

        # 参数互斥 -> 退出码 2
        bad_proc = run_cli("ds-crawl-news", "--preset", "bjx_spot", "--raw-file", str(SAMPLE_HTML), "--json")
        self.assertEqual(bad_proc.returncode, 2)

        # 离线抓取 + 同步 notices
        crawl_proc = run_cli(
            "ds-crawl-news",
            "--raw-file", str(SAMPLE_HTML),
            "--source-id", "offline_demo",
            "--start", "2026-12-20",
            "--end", "2026-12-25",
            "--sync-notices",
            "--json",
        )
        self.assertEqual(crawl_proc.returncode, 0, crawl_proc.stderr)
        crawl_payload = json.loads(crawl_proc.stdout)
        self.assertEqual(crawl_payload["status"], "SUCCESS")
        self.assertEqual(crawl_payload["record_count"], 6)
        self.assertEqual(crawl_payload["synced_notices"]["imported"], 2)

        # 查询与导出 JSON
        out_json = self.home / "news_export.json"
        query_proc = run_cli(
            "ds-news",
            "--province", "JS",
            "--include-national",
            "--out", str(out_json),
            "--json",
        )
        self.assertEqual(query_proc.returncode, 0, query_proc.stderr)
        query_payload = json.loads(query_proc.stdout)
        self.assertEqual(query_payload["total"], 3)
        self.assertTrue(out_json.exists())

        # 无匹配日期 -> FAILED 退出码 3
        empty_proc = run_cli(
            "ds-crawl-news",
            "--raw-file", str(SAMPLE_HTML),
            "--start", "2020-01-01",
            "--end", "2020-01-02",
            "--json",
        )
        self.assertEqual(empty_proc.returncode, 3)


class DatasourceNewsWebApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient
        from powerkit.settings import Settings
        from powerkit.web import create_app

        self.temp = tempfile.TemporaryDirectory(prefix="power-ds-news-web-")
        self.home = Path(self.temp.name)
        self.client = TestClient(create_app(Settings(home=self.home)))
        self.addCleanup(self.client.close)
        self.addCleanup(self.temp.cleanup)

    def test_static_news_assets_and_lazy_readonly_endpoints(self) -> None:
        html = self.client.get("/").text
        self.assertIn('id="news"', html)
        self.assertIn('id="startNews"', html)
        for path in ("/", "/app.js", "/api.js", "/news.js"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "http://", "https://"):
                self.assertNotIn(forbidden, res.text, f"{path} must not contain {forbidden}")

        news_js = self.client.get("/news.js").text
        self.assertIn("export function showNews", news_js)

        presets = self.client.get("/api/v1/news/presets")
        self.assertEqual(presets.status_code, 200)
        self.assertEqual(presets.json()["total"], len(NEWS_SOURCE_PRESETS))
        self.assertEqual(self.client.get("/api/v1/news").json(), {"items": [], "total": 0})
        self.assertEqual(self.client.get("/api/v1/news/ledger").json(), {"items": [], "total": 0})
        # 只读接口不得提前建库
        self.assertFalse((self.home / "market_data.sqlite3").exists())
        self.assertFalse((self.home / "power.sqlite3").exists())

    def test_web_crawl_security_sample_sync_and_mock_preset(self) -> None:
        from unittest.mock import patch

        # 跨站拦截 403
        blocked_origin = self.client.post(
            "/api/v1/news/crawl",
            json={"sample": True},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(blocked_origin.status_code, 403)
        self.assertEqual(blocked_origin.json()["error"]["code"], "FORBIDDEN_ORIGIN")

        # 禁止任意 url 与 raw_file（防 SSRF / 本地文件读取）
        for field in ("url", "raw_file"):
            bad = self.client.post("/api/v1/news/crawl", json={field: "https://example.invalid"})
            self.assertEqual(bad.status_code, 422)
            self.assertEqual(bad.json()["error"]["code"], "INVALID_PARAMS")

        # 离线样例采集 + 同步至 notices
        crawl = self.client.post(
            "/api/v1/news/crawl",
            json={"sample": True, "sync_notices": True},
        )
        self.assertEqual(crawl.status_code, 200, crawl.text)
        data = crawl.json()
        self.assertEqual(data["status"], "SUCCESS")
        self.assertEqual(data["record_count"], 6)
        self.assertEqual(data["synced_notices"]["imported"], 2)

        # 省份 + 全国联合检索与关键词过滤
        js_res = self.client.get("/api/v1/news?province=JS&include_national=true")
        self.assertEqual(js_res.status_code, 200)
        self.assertEqual(js_res.json()["total"], 3)
        bad_query = self.client.get("/api/v1/news?include_national=maybe")
        self.assertEqual(bad_query.status_code, 422)

        ledger = self.client.get("/api/v1/news/ledger?limit=5")
        self.assertEqual(ledger.status_code, 200)
        self.assertEqual(ledger.json()["total"], 1)

        # Mock 预设公网抓取（零真实外网请求）
        def mock_get(self, url, headers=None):
            return httpx.Response(
                200,
                text='<ul><li><a href="https://news.bjx.com.cn/html/20261226/999999.shtml">山东现货市场模拟运行简报</a><span>2026-12-26</span></li></ul>',
                request=httpx.Request("GET", url),
            )

        with patch("httpx.Client.get", mock_get):
            preset_res = self.client.post(
                "/api/v1/news/crawl",
                json={"preset": "bjx_spot", "fetch_detail": False},
            )
        self.assertEqual(preset_res.status_code, 200, preset_res.text)
        self.assertEqual(preset_res.json()["status"], "SUCCESS")
        self.assertEqual(preset_res.json()["record_count"], 1)


if __name__ == "__main__":
    unittest.main()