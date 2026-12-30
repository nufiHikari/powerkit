"""可选的 Chromium 交互回归。使用本机安装的 PowerDesk、临时数据目录和内存中的 HTTP 请求。"""

import shutil
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from playwright.sync_api import sync_playwright

from powerkit.settings import Settings
from powerkit.web import create_app


class BusinessBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = cls.enterClassContext(sync_playwright())
        local = shutil.which("google-chrome") or shutil.which("chromium")
        cls.browser = pw.chromium.launch(executable_path=local)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.api = self.enterContext(TestClient(create_app(Settings(home))))
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 960}, locale="zh-CN")
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.route("**/*", self.serve)
        self.page.set_default_timeout(15000)
        self.page.goto("http://testserver/")
        self.page.locator("#startBusiness").click()
        self.active = self.page.locator(".biz-layout:visible")

    def serve(self, route, request):
        # 所有资源、上传和下载都通过同一 ASGI 应用，阻止测试期间意外访问外站。
        url = urlsplit(request.url)
        if url.hostname != "testserver":
            self.errors.append(request.url)
            route.abort()
            return
        headers = {
            k: v for k, v in request.headers.items() if k in ("origin", "content-type", "sec-fetch-site")
        }
        response = self.api.request(
            request.method,
            url.path + ("?" + url.query if url.query else ""),
            headers=headers,
            content=request.post_data_buffer,
        )
        if response.is_error:
            self.errors.append((url.path, response.status_code, response.text[:200]))
        route.fulfill(status=response.status_code, body=response.content, headers=dict(response.headers))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def field(self, name):
        return self.active.get_by_label(name, exact=True)

    def click(self, name):
        self.page.locator("#business").get_by_role("button", name=name, exact=True).click()

    def sample(self, name):
        res = self.api.get("/api/v1/analysis/examples/" + name)
        res.raise_for_status()
        return {"name": name, "mimeType": res.headers["content-type"], "buffer": res.content}

    def check_result(self, *expected):
        self.active.locator(".biz-metrics").first.wait_for()
        text = self.active.inner_text()
        for value in expected:
            self.assertIn(value, text)
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))

    def check_export(self, sheet, cell, expected):
        with self.page.expect_download() as download:
            self.click("导出 Excel")
        with (
            download.value.path().open("rb") as stream,
            closing(load_workbook(stream, read_only=True)) as book,
        ):
            self.assertEqual(book[sheet][cell].value, expected)

    def test_price_shift_and_keyboard_navigation(self):
        self.field("储能参数").select_option("sample")
        self.field("保留逐时段调度明细").check()
        self.click("运行示例")
        self.check_result("20,610.55")
        self.field("计划采用的电价").select_option("forecast_price")
        self.assertEqual(self.active.locator(".biz-metrics").count(), 0)
        self.click("运行示例")
        self.check_result("15,176.86", "1,793.11", "计划套利亏损 3 天")
        self.field("筛选明细").first.select_option("亏损日")
        self.check_result("3 条 · 1/1")
        self.active.get_by_role("button", name="查看逐时段调度 2026-11-17").press("Enter")
        self.assertEqual(self.field("逐时段调度交易日").input_value(), "2026-11-17")
        self.active.locator(".biz-slider").last.press("Home")
        self.assertIn("第 1 点", self.active.locator(".biz-readout").last.inner_text())
        self.check_export("逐日套利", "L18", 1793.11)

    def test_out_of_sample_replay_on_mobile(self):
        self.page.set_viewport_size({"width": 360, "height": 800})
        self.click("电价回测")
        self.field("同步回放储能策略").select_option("ridge_regression")
        self.field("储能参数").select_option("sample")
        self.field("保留全部模型的逐点预测").check()
        self.click("运行示例")
        self.check_result("7,366.82")
        self.field("样本外逐点预测方案").select_option("lag_1d")
        self.click("前一天")
        self.assertEqual(self.field("样本外逐点预测交易日").input_value(), "2026-11-20")
        self.check_export("预测明细", "B2", "2026-11-15")

    def test_customer_fees_and_stale_transfer(self):
        self.click("零售组合")
        self.field("含批发价和客户套餐的 JSON").set_input_files(self.sample("portfolio.json"))
        self.field("保留逐户分时费用").check()
        self.click("核算组合毛利")
        self.check_result("-2,866")
        self.active.get_by_role("button", name="查看分时费用 A02 · 二号车间").first.click()
        self.assertEqual(self.field("查看分时费用的客户").input_value(), "1")
        self.assertNotIn("-2,866", self.active.inner_text())
        self.check_export("分时费用", "Q4", -2866)
        self.click("核对本次应收")
        self.assertEqual(self.field("重算来源").input_value(), "recent")
        self.field("外部账单 · CSV / TSV / XLSX / JSON").set_input_files(self.sample("bills.csv"))
        self.click("核对账单")
        self.check_result("已核字段通过", "0 / 3")
        self.field("双方必须提供电量与单价").check()
        self.click("核对账单")
        self.check_result("未通过", "3 / 3")
        self.click("零售组合")
        self.field("高偏差预警比例").fill("0.08")
        self.click("结算对账")
        self.assertEqual(self.field("重算来源").input_value(), "portfolio")
        self.assertEqual(self.active.locator(".biz-metrics").count(), 0)

    def test_zero_difference_does_not_mask_shared_product_error(self):
        self.page.set_viewport_size({"width": 360, "height": 800})
        self.click("结算对账")
        data = b"item_code,quantity_mwh,price_cny_mwh,amount_cny\nsale,2,300,650\nbuy,3,100,300\n"
        for field in ("重算科目表", "外部账单 · CSV / TSV / XLSX / JSON"):
            self.field(field).set_input_files(
                {"name": "both.csv", "mimeType": "text/csv", "buffer": data}
            )
        self.field("量价验算容差 · 元").fill("0.01")
        self.click("核对账单")
        self.check_result("未通过", "1 / 2")
        self.field("筛选明细").first.select_option("量价验算超差")
        self.check_result("系统金额减量价乘积为 50 元", "1 条 · 1/1")
        self.check_export("逐项明细", "AA3", 50)


if __name__ == "__main__":
    unittest.main()
