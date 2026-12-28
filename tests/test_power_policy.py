import base64
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient
import httpx

from powerkit.datasource.profiles import PROVINCE_PROFILES
from powerkit.policy import collect, library, provincial
from powerkit.settings import Settings
from powerkit.web import create_app

REPO = Path(__file__).resolve().parents[1]


def _make_docx(paragraphs: list[str]) -> bytes:
    buf = io.BytesIO()
    body_xml = "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return buf.getvalue()


class PolicyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.client = TestClient(create_app(Settings(home=self.home)))
        self.addCleanup(self.client.close)

    def insert(self, key, content, *, url="https://www.ndrc.gov.cn/a", title="江苏虚拟电厂管理办法",
               published="2025-01-02", province="JS", source="国家发展改革委", number="发改能源〔2025〕123号"):
        with closing(sqlite3.connect(self.home / "policy.sqlite3")) as db, db:
            db.executescript(collect.SCHEMA)
            db.execute(
                """INSERT INTO documents(id,url,title,published,province,source,number,body,attachments)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (key, url, title, published, province, source, number, content, "[]"),
            )

    def test_history_search_compare(self):
        self.assertEqual(self.client.get("/api/v1/policies").json()["total"], 0)
        self.assertFalse((self.home / "policy.sqlite3").exists())
        self.insert("a", "第一条 适用范围")
        self.insert("b", "〔附件第2页〕\n第二条 自公布之日起施行，储能可参与。")
        result = library.search(self.home, q="查询江苏省2025年以来虚拟电厂相关政策")
        self.assertEqual(result["total"], 1)
        self.assertIn("附件第2页", library.search(self.home, q="储能")["items"][0]["snippet"])
        self.assertEqual(library.search(self.home, q="发改能源[2025]123号")["total"], 1)
        self.assertEqual(library.search(self.home, history=True)["total"], 2)
        doc = self.client.get("/api/v1/policies/gov-b").json()
        self.assertTrue(doc["clues"])
        self.assertTrue(doc["related"][0]["same_url"])
        diff = self.client.get("/api/v1/policies/gov-a?compare=gov-b").json()
        self.assertIn("-第一条 适用范围", diff["lines"])
        self.assertEqual(self.client.get("/api/v1/policies?limit=0").status_code, 422)
        self.assertEqual(self.client.get("/api/v1/policies?start=2025-02-30").status_code, 422)
        self.assertEqual(self.client.get("/api/v1/policies/gov-missing").status_code, 404)
        self.assertEqual(self.client.get("/policy.js").status_code, 200)
        self.assertEqual(
            self.client.post("/api/v1/policies/collect", json={"url": "file:///tmp"}).status_code,
            422,
        )

    def test_official_only_and_pdf(self):
        base = collect.SOURCES["ndrc"]
        html = '<li><a href="./202401/t20240101_123.html">电力市场交易通知</a><span>2024/01/01</span></li>'
        links = list(collect.listing(html, base))
        self.assertEqual(len(links), 1)
        self.assertIsNone(collect.official(base, "//untrusted.example.com/test.pdf"))

        def handler(req):
            if req.url.path.endswith(".pdf"):
                return httpx.Response(200, content=b"%PDF-test")
            return httpx.Response(200, text='<div class="TRS_Editor">通知正文</div><a href="./1.pdf">办法</a>')

        with httpx.Client(transport=httpx.MockTransport(handler)) as client, patch.object(
            collect, "pdf_text", return_value="〔附件第1页〕内容"
        ):
            item = collect.parse_document(client, *links[0])
            self.assertIn("附件第1页", item[-2])
            self.assertEqual(json.loads(item[-1])[0]["state"], "已提取")

    def test_all_31_provinces_and_regulators_covered(self):
        catalogs = {**collect.SOURCES, **collect.LISTS}
        covered = {
            ex["province"] for ex in provincial.EXCHANGES.values() if ex["province"] != "NATIONAL"
        }
        self.assertEqual(set(PROVINCE_PROFILES.keys()), covered)
        self.assertEqual(len(provincial.EXCHANGES), 35)
        self.assertEqual(len(provincial.LISTS), 36)
        self.assertIn("hzj_zcfg", provincial.LISTS)
        self.assertIn("hdj_zcfg", provincial.LISTS)
        self.assertIn("gsb_zcfg", provincial.LISTS)
        self.assertIn("gzb_zcfg", provincial.LISTS)
        self.assertIn("nfj_scjg", provincial.LISTS)
        self.assertIn("xbj_gfxwj", provincial.LISTS)
        self.assertIn("hunb_tz", provincial.LISTS)
        for ex in provincial.EXCHANGES.values():
            self.assertTrue(ex["regulators"])
            for office in ex["regulators"]:
                self.assertIn(office, provincial.OFFICES)
            if ex["province"] != "NATIONAL":
                resolved = provincial.resolve_sources(ex["province"], catalogs)
                self.assertTrue(resolved, ex["id"])
        # sources API 惰性只读不建库
        resp = self.client.get("/api/v1/policies/sources")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["total"], 35)
        self.assertEqual(data["covered_provinces"], 31)
        self.assertFalse((self.home / "policy.sqlite3").exists())

    def test_nbsp_meta_title_recovery_and_non_market_skip(self):
        base = provincial.LISTS["hbj_tzgg"]
        list_html = (
            '<li><a href="./202612/t20261225_315086.html">'
            "国家能源局华北监管局 内蒙古自治区能源局 内蒙古自治区发展和改革委员会 关于印发..."
            "</a><span>2026-12-25</span></li>"
            '<li><a href="./202612/t20261220_314000.html">'
            "国家能源局华北监管局关于印发..."
            "</a><span>2026-12-20</span></li>"
        )
        links = list(collect.listing(list_html, base))
        self.assertEqual(len(links), 2)

        detail_market = (
            '<html><head>'
            '<meta name="ArticleTitle"\xa0content="国家能源局华北监管局 内蒙古自治区能源局 '
            '内蒙古自治区发展和改革委员会关于印发2027年版内蒙古电力多边交易市场和蒙东电力市场中长期交易实施细则的通知">'
            '<meta name="PubDate"\xa0content="2026-12-25 20:54">'
            '</head><body><div class="wrapper_detail_text">通知正文</div>'
            '<a href="./P020261225771604936294.pdf">细则附件.pdf</a></body></html>'
        )
        detail_other = (
            '<html><head>'
            '<meta name="ArticleTitle"\xa0content="国家能源局华北监管局关于印发年度财务管理制度的通知">'
            '<meta name="PubDate"\xa0content="2026-12-20 10:00">'
            '</head><body><div class="wrapper_detail_text">财务制度</div></body></html>'
        )

        def handler(req):
            if req.url.path.endswith("/"):
                return httpx.Response(200, text=list_html)
            if "315086" in req.url.path:
                return httpx.Response(200, text=detail_market)
            if "314000" in req.url.path:
                return httpx.Response(200, text=detail_other)
            if req.url.path.endswith(".pdf"):
                return httpx.Response(200, content=b"%PDF-1.4 mock")
            return httpx.Response(404)

        mock_client = httpx.Client(transport=httpx.MockTransport(handler))
        with patch.object(collect.httpx, "Client", return_value=mock_client), patch.object(
            collect, "pdf_text", return_value="〔附件第1页〕中长期交易实施细则"
        ), patch.object(collect.time, "sleep"):
            report = collect.collect(self.home, pages=1, start_page=1, source="hbj_tzgg")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["added"], 1)
        self.assertEqual(report["skipped"], 1)
        found = library.search(self.home, province="MG", q="中长期")
        self.assertEqual(found["total"], 1)
        self.assertIn("蒙东", found["items"][0]["title"])

    def test_regional_policy_matches_member_provinces(self):
        self.insert(
            "hz",
            "备用辅助服务交易细则正文",
            url="https://hzj.nea.gov.cn/dtyw/tzgg/202612/t20261211_1.html",
            title="国家能源局华中监管局关于印发《湖北、江西、重庆电力备用辅助服务交易实施细则》的通知",
            province="NATIONAL",
            source="华中能源监管局",
        )
        self.assertEqual(library.search(self.home, province="HB")["total"], 1)
        self.assertEqual(library.search(self.home, province="CQ")["total"], 1)
        self.assertEqual(library.search(self.home, province="JX")["total"], 1)
        self.assertEqual(library.search(self.home, province="GD")["total"], 0)
        # 交易中心全名查询归一化
        self.assertEqual(library.search(self.home, q="湖北电力交易中心辅助服务")["total"], 1)

    def test_exchange_import_cli_web_snapshots_and_security(self):
        # 1. API 导入两份不同标题无 URL 文件 -> 均正常显示（不误标为 historical）
        r1 = self.client.post(
            "/api/v1/policies/import",
            json={
                "exchange_id": "gd_px",
                "filename": "广东现货规则_2026-01-10.txt",
                "data": base64.b64encode("第一条 广东现货市场出清规则，自公布之日起施行。".encode("utf-8")).decode("ascii"),
            },
        )
        self.assertEqual(r1.status_code, 201)
        id1 = r1.json()["ids"][0]

        html_doc = "<html><head><title>广东中长期细则</title></head><body><article>第一条 中长期合同电量约束</article></body></html>"
        r2 = self.client.post(
            "/api/v1/policies/import",
            json={
                "exchange_id": "gd_px",
                "filename": "midlong.html",
                "data": base64.b64encode(html_doc.encode("utf-8")).decode("ascii"),
                "published": "2026-03-01",
            },
        )
        self.assertEqual(r2.status_code, 201)
        listed = self.client.get("/api/v1/policies?kind=exchange&exchange=gd_px").json()
        self.assertEqual(listed["total"], 2)

        # 2. 同标题导入修订版 -> 形成快照支持 compare
        r3 = self.client.post(
            "/api/v1/policies/import",
            json={
                "exchange_id": "gd_px",
                "filename": "广东现货规则_v2.txt",
                "title": "广东现货规则",
                "published": "2026-06-01",
                "data": base64.b64encode("第一条 广东现货市场出清规则（修订版），节点边际电价上限调整。".encode("utf-8")).decode("ascii"),
            },
        )
        self.assertEqual(r3.status_code, 201)
        id3 = r3.json()["ids"][0]
        latest_only = self.client.get("/api/v1/policies?kind=exchange&exchange=gd_px").json()
        self.assertEqual(latest_only["total"], 2)
        with_hist = self.client.get("/api/v1/policies?kind=exchange&exchange=gd_px&history=1").json()
        self.assertEqual(with_hist["total"], 3)
        diff = self.client.get(f"/api/v1/policies/{id1}?compare={id3}").json()
        self.assertTrue(any("修订版" in line for line in diff["lines"]))

        # 3. DOCX 导入
        docx_bytes = _make_docx(["山东电力市场零售结算实施细则", "第一条 零售用户按月结算。"])
        r_docx = self.client.post(
            "/api/v1/policies/import",
            json={
                "exchange_id": "sd_px",
                "filename": "sd_retail.docx",
                "data": base64.b64encode(docx_bytes).decode("ascii"),
                "published": "2026-05-01",
            },
        )
        self.assertEqual(r_docx.status_code, 201)
        self.assertEqual(
            self.client.get("/api/v1/policies?exchange=sd_px").json()["total"], 1
        )

        # 4. PDF 导入（mock pdf_text）
        with patch.object(collect, "pdf_text", return_value="〔附件第1页〕江苏现货市场实施细则"):
            r_pdf = self.client.post(
                "/api/v1/policies/import",
                json={
                    "exchange_id": "js_px",
                    "filename": "js_spot.pdf",
                    "data": base64.b64encode(b"%PDF-1.4 sample").decode("ascii"),
                },
            )
        self.assertEqual(r_pdf.status_code, 201)
        self.assertIn(
            "附件第1页",
            self.client.get("/api/v1/policies?exchange=js_px&q=实施细则").json()["items"][0]["snippet"],
        )

        # 5. 安全校验：拒绝 file_path、跨站 Origin、未知 exchange_id
        self.assertEqual(
            self.client.post(
                "/api/v1/policies/import",
                json={"exchange_id": "gd_px", "file_path": "/etc/passwd"},
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/policies/import",
                headers={"Origin": "https://evil.example"},
                json={
                    "exchange_id": "gd_px",
                    "filename": "a.txt",
                    "data": base64.b64encode(b"x").decode("ascii"),
                },
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/policies/import",
                json={
                    "exchange_id": "unknown_px",
                    "filename": "a.txt",
                    "data": base64.b64encode(b"x").decode("ascii"),
                },
            ).status_code,
            422,
        )

        # 6. CLI sources 与 import
        txt_file = self.home / "sx_rule.txt"
        txt_file.write_text("山西电力现货市场交易实施细则 2026-04-01 正文", encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(self.home),
            "POWER_HOME": str(self.home),
            "PYTHONPATH": str(REPO),
            "PYTHONNOUSERSITE": "1",
        }
        src_proc = subprocess.run(
            [sys.executable, "-m", "powerkit.policy", "sources", "--province", "SX"],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(src_proc.returncode, 0, src_proc.stderr)
        self.assertEqual(json.loads(src_proc.stdout)["total"], 1)

        imp_proc = subprocess.run(
            [sys.executable, "-m", "powerkit.policy", "import", "--exchange", "sx_px", "--file", str(txt_file)],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(imp_proc.returncode, 0, imp_proc.stderr)
        self.assertEqual(json.loads(imp_proc.stdout)["imported"], 1)

    def test_publish_isolates_exchange_documents_from_muse(self):
        self.insert("gov1", "公开官方政策正文内容")
        collect.import_exchange_file(
            self.home,
            exchange_id="gd_px",
            filename="internal_notice.txt",
            data="仅供本地账户使用的交易中心内部导出文件".encode("utf-8"),
            published="2026-05-01",
        )
        export_dir = self.home / "muse-export"
        export_dir.mkdir()
        with closing(sqlite3.connect(self.home / "policy.sqlite3")) as db:
            collect.publish(db, export_dir)
        exported_db = export_dir / "policy.sqlite3"
        self.assertTrue(exported_db.is_file())
        with closing(sqlite3.connect(exported_db)) as target:
            tables = {
                row[0]
                for row in target.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertIn("documents", tables)
            self.assertNotIn("exchange_documents", tables)
            bodies = [row[0] for row in target.execute("SELECT body FROM documents").fetchall()]
            self.assertEqual(bodies, ["公开官方政策正文内容"])

    def test_static_policy_frontend_offline_gate(self):
        for path in ("/policy.js", "/api.js"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "http://", "https://"):
                self.assertNotIn(forbidden, res.text, f"{path} contains {forbidden}")
