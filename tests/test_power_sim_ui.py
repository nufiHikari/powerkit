from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from fastapi.testclient import TestClient

from powerkit.settings import Settings
from powerkit.sim_service import SimulationService
from powerkit.web import create_app

REPO = Path(__file__).resolve().parents[1]


class SimUiStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="power-sim-ui-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "power-home"
        self.client = TestClient(create_app(Settings(home=self.home)))
        self.addCleanup(self.client.close)

    def test_static_assets_and_v2_ui_wiring(self) -> None:
        index_res = self.client.get("/")
        self.assertEqual(index_res.status_code, 200)
        self.assertIn("text/html", index_res.headers["content-type"])
        html = index_res.text
        self.assertIn('id="sim"', html)
        self.assertIn('<section id="sim" hidden></section>', html)
        self.assertNotIn("sim.js", html)

        app_res = self.client.get("/app.js")
        self.assertEqual(app_res.status_code, 200)
        self.assertIn("javascript", app_res.headers["content-type"])
        app_js = app_res.text
        self.assertIn("showSimulation", app_js)
        self.assertIn("./sim.js", app_js)
        self.assertIn("电力交易仿真", app_js)
        self.assertIn("sim-mode", app_js)

        api_res = self.client.get("/api.js")
        self.assertEqual(api_res.status_code, 200)
        api_js = api_res.text
        for method in (
            "scenarios:",
            "simSessions:",
            "simStart:",
            "node_count",
            "simSession:",
            "simAssets:",
            "simMarket:",
            "simCentral:",
            "simBid:",
            "simCancelBid:",
            "simClearCentral:",
            "simRolling:",
            "simRollingOrder:",
            "simCancelOrder:",
            "simRollingTick:",
            "simCloseRolling:",
            "simDayAhead:",
            "simSubmitDayAhead:",
            "simClearDayAhead:",
            "simSettlement:",
            "simCalculateSettlement:",
        ):
            self.assertIn(method, api_js)

        sim_res = self.client.get("/sim.js")
        self.assertEqual(sim_res.status_code, 200)
        self.assertIn("javascript", sim_res.headers["content-type"])
        sim_js = sim_res.text
        for token in (
            "export function showSimulation",
            "simStart",
            "simSessions",
            "simSession",
            "simAssets",
            "simMarket",
            "simCentral",
            "simBid",
            "simCancelBid",
            "simClearCentral",
            "simRolling",
            "simRollingOrder",
            "simCancelOrder",
            "simRollingTick",
            "simCloseRolling",
            "simDayAhead",
            "simSubmitDayAhead",
            "simClearDayAhead",
            "simSettlement",
            "simCalculateSettlement",
            "localStorage",
            "powerkit-sim-draft:",
            "已完成历史场次 · 只读",
            "电网节点数",
            "峰段",
            "平段",
            "谷段",
            "一次提交该组 3 段",
            "持仓统计",
            "申报列表",
            "撤销记录",
            "已成交",
            "自动刷新（每 4 秒）",
            "查看电量分解曲线",
            "全部提交",
            "包数",
            "96 点",
            "填入典型负荷曲线",
            "重新计算结算",
            "月结算",
            "日结算",
            "分时结算",
            "尚未出清",
            "尚未完成",
            "教学仿真，非真实交易或结算依据",
            "我的仿真",
            "基础信息",
            "交易列表",
            "月度集中竞价",
            "月度滚动撮合",
            "日前交易",
            "出清结果",
            "滚动结果",
            "日前结果",
            "结算报告",
            "返回工作台",
            "训练入口",
            "交易阶段",
            "结果与结算",
            "sim-nav-group",
            "sim-nav-group-label",
            "sim-session-bar",
            "sim-page-head",
            "sim-stepper",
            "sim-panel-head",
            "sim-panel-form",
            "sim-panel-stats",
            "sim-panel-records",
            "sim-panel-result",
            "sim-home-steps",
            "sim-config-bar",
            "sim-role-card",
            "is-positive",
            "is-negative",
        ):
            self.assertIn(token, sim_js)

        for name, text in (("app.js", app_js), ("api.js", api_js), ("sim.js", sim_js)):
            for forbidden in (
                "innerHTML",
                "outerHTML",
                "insertAdjacentHTML",
                "eval(",
                "http://",
                "https://",
            ):
                self.assertNotIn(forbidden, text, f"{name} must not contain {forbidden}")

        css_res = self.client.get("/styles.css")
        self.assertEqual(css_res.status_code, 200)
        self.assertIn("text/css", css_res.headers["content-type"])
        css = css_res.text
        for selector in (
            "#sim",
            ".sim-head",
            ".sim-layout",
            ".sim-nav",
            ".sim-panel",
            ".sim-cards",
            ".sim-card",
            ".sim-grid",
            ".sim-form",
            ".sim-actions",
            ".sim-scroll",
            ".sim-error",
            ".sim-muted",
            ".sim-badge",
            ".sim-note",
            ".sim-tabs",
            ".sim-readonly-banner",
            ".sim-wide-scroll",
            ".sim-chart-box",
            ".sim-canvas",
            ".sim-slot-grid",
            "body.sim-mode",
            ".sim-nav-group",
            ".sim-nav-group-label",
            ".sim-nav-dot",
            ".sim-session-bar",
            ".sim-role-pill",
            ".sim-stepper",
            ".sim-step",
            ".sim-page-head",
            ".sim-eyebrow",
            ".sim-page-title",
            ".sim-panel-head",
            ".sim-panel-title",
            ".sim-panel-sub",
            ".sim-panel-accent",
            ".sim-panel-form",
            ".sim-panel-stats",
            ".sim-panel-records",
            ".sim-panel-result",
            ".sim-home-steps",
            ".sim-config-bar",
            ".sim-role-card",
            ".is-positive",
            ".is-negative",
        ):
            self.assertIn(selector, css)
        self.assertNotIn("http://", css)
        self.assertNotIn("https://", css)
        self.assertFalse((self.home / "power.sqlite3").exists())

    def test_sim_api_coexists_with_ui_routes(self) -> None:
        scenarios = self.client.get("/api/v1/sim/scenarios")
        self.assertEqual(scenarios.status_code, 200)
        self.assertEqual(scenarios.json()["total"], 1)
        self.assertFalse((self.home / "power.sqlite3").exists())

        sessions = self.client.get("/api/v1/sim/sessions")
        self.assertEqual(sessions.status_code, 200)
        self.assertEqual(sessions.json()["total"], 0)

    def test_completed_readonly_session_recalculate_enabled_and_forms_hidden(self) -> None:
        svc = SimulationService(settings=Settings(home=self.home))
        demo_power = svc.run_demo("power", node_count=2)
        demo_seller = svc.run_demo("seller", node_count=3)
        open_sess = svc.create_session("monthly_2026_01", "power", node_count=2)

        fixtures = {
            "scenarios": svc.list_scenarios(),
            "sessions": svc.list_sessions(),
            "by_id": {
                sid: {
                    "session": svc.get_session(sid),
                    "assets": svc.assets(sid),
                    "market": svc.market(sid),
                    "central": svc.central(sid),
                    "rolling": svc.rolling(sid),
                    "day_ahead": svc.day_ahead(sid),
                    "settlement": (
                        svc.settlement(sid)
                        if svc.get_session(sid)["settlement_ready"]
                        else None
                    ),
                }
                for sid in (
                    demo_power["session_id"],
                    demo_seller["session_id"],
                    open_sess["session_id"],
                )
            },
            "power_completed_id": demo_power["session_id"],
            "seller_completed_id": demo_seller["session_id"],
            "open_id": open_sess["session_id"],
        }

        fixture_path = self.home / "ui-fixtures.json"
        fixture_path.write_text(
            json.dumps(fixtures, ensure_ascii=False), encoding="utf-8"
        )
        sim_module_url = (REPO / "powerkit" / "web_ui" / "sim.js").as_uri()

        node_script = """
import fs from "node:fs";

const fixtures = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const calls = [];

class FakeElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.textContent = "";
    this.className = "";
    this.disabled = false;
    this.hidden = false;
    this.value = "";
    this.type = "";
    this.name = "";
    this.checked = false;
    this.tabIndex = -1;
    this.onclick = null;
    this.onchange = null;
    this.oninput = null;
    this.onkeydown = null;
    this.attrs = {};
    this.dataset = {};
    this.clientWidth = 720;
    this.clientHeight = 230;
  }
  get isConnected() {
    return true;
  }
  append(...nodes) {
    for (const n of nodes) {
      const child = typeof n === "string" ? new FakeElement("TEXT") : n;
      if (typeof n === "string") child.textContent = n;
      child.parentNode = this;
      this.children.push(child);
    }
  }
  add(opt) {
    this.append(opt);
  }
  replaceChildren(...nodes) {
    this.children = [];
    this.append(...nodes);
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  createTHead() {
    const th = new FakeElement("THEAD");
    this.append(th);
    return th;
  }
  createTBody() {
    const tb = new FakeElement("TBODY");
    this.append(tb);
    return tb;
  }
  insertRow() {
    const tr = new FakeElement("TR");
    this.append(tr);
    return tr;
  }
  getContext() {
    return {
      setTransform() {},
      clearRect() {},
      fillText() {},
      fillRect() {},
      measureText(t) { return { width: String(t).length * 7 }; },
      beginPath() {},
      moveTo() {},
      lineTo() {},
      stroke() {},
      arc() {},
      fill() {},
      setLineDash() {},
    };
  }
  findAll(pred, acc = []) {
    if (pred(this)) acc.push(this);
    for (const c of this.children) c.findAll(pred, acc);
    return acc;
  }
}

globalThis.window = globalThis;
globalThis.devicePixelRatio = 1;
globalThis.requestAnimationFrame = () => 0;
globalThis.Option = class Option extends FakeElement {
  constructor(text, value) {
    super("OPTION");
    this.textContent = String(text ?? "");
    this.value = String(value ?? "");
  }
};
const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};
globalThis.document = {
  createElement: (tag) => new FakeElement(tag),
};

globalThis.fetch = async (url, opts = {}) => {
  const method = opts.method || "GET";
  calls.push({ method, url });
  const path = url.replace(/^\\/api\\/v1\\//, "");
  let payload = null;
  if (path === "sim/scenarios") payload = fixtures.scenarios;
  else if (path === "sim/sessions" && method === "GET") payload = fixtures.sessions;
  else {
    const m = path.match(/^sim\\/sessions\\/([^/]+)(?:\\/(.+))?$/);
    if (!m) throw new Error("unexpected url: " + url);
    const b = fixtures.by_id[decodeURIComponent(m[1])];
    const sub = m[2] || "";
    if (!sub) payload = b.session;
    else if (sub === "assets") payload = b.assets;
    else if (sub === "market") payload = b.market;
    else if (sub === "central") payload = b.central;
    else if (sub === "rolling") payload = b.rolling;
    else if (sub === "day-ahead") payload = b.day_ahead;
    else if (sub === "settlement" || sub === "settlement/calculate") payload = b.settlement;
    else throw new Error("unexpected subroute: " + sub);
  }
  return { ok: true, status: 200, json: async () => structuredClone(payload) };
};

const { showSimulation } = await import(process.argv[3]);
const flush = () => new Promise((r) => setTimeout(r, 15));

const root = new FakeElement("SECTION");
showSimulation(root, () => {});
await flush();

// Verify Home renders page head, 3-step guide, config bar, role cards, and NO stepper
const hasClass = (el, cls) => String(el.className || "").split(/\\s+/).includes(cls);
if (root.findAll((el) => hasClass(el, "sim-page-head")).length < 1) {
  throw new Error("home missing sim-page-head");
}
if (root.findAll((el) => hasClass(el, "sim-home-steps")).length !== 1) {
  throw new Error("home missing sim-home-steps");
}
if (root.findAll((el) => hasClass(el, "sim-config-bar")).length < 1) {
  throw new Error("home missing sim-config-bar");
}
if (root.findAll((el) => hasClass(el, "sim-role-card")).length < 2) {
  throw new Error("home missing sim-role-card elements");
}
if (root.findAll((el) => hasClass(el, "sim-stepper")).length !== 0) {
  throw new Error("home must not render sim-stepper");
}

// Click completed power session row in history table (opens directly on settlement tab)
const findButton = (label) =>
  root.findAll((el) => el.tagName === "BUTTON" && el.textContent === label)[0];

for (const completedId of [fixtures.power_completed_id, fixtures.seller_completed_id]) {
  findButton("我的仿真").onclick();
  await flush();
  const targetIdx = fixtures.sessions.items.findIndex((s) => s.session_id === completedId);
  const rows = root.findAll((el) => el.tagName === "TR" && typeof el.onclick === "function");
  rows[targetIdx].onclick();
  await flush();

  // 0. Grouped sidebar nav (3 groups), compact session bar, 4-step stepper, and page head present
  const navGroups = root.findAll((el) => hasClass(el, "sim-nav-group"));
  if (navGroups.length !== 3) {
    throw new Error(`expected 3 nav groups on session page, got ${navGroups.length}`);
  }
  const groupLabels = root
    .findAll((el) => hasClass(el, "sim-nav-group-label"))
    .map((el) => el.textContent);
  for (const expectedLbl of ["训练入口", "交易阶段", "结果与结算"]) {
    if (!groupLabels.includes(expectedLbl)) {
      throw new Error(`missing nav group label ${expectedLbl}`);
    }
  }
  if (root.findAll((el) => hasClass(el, "sim-session-bar")).length !== 1) {
    throw new Error("missing sim-session-bar on session page");
  }
  if (root.findAll((el) => hasClass(el, "sim-step")).length !== 4) {
    throw new Error("expected 4 steps in sim-stepper on session page");
  }
  if (root.findAll((el) => hasClass(el, "sim-page-head")).length !== 1) {
    throw new Error("missing sim-page-head on session page");
  }

  // 1. Readonly banner present & 重新计算结算 enabled and clickable
  const banners = root.findAll((el) => el.textContent === "已完成历史场次 · 只读");
  if (banners.length !== 1) throw new Error("missing readonly banner");

  const recalcBtn = findButton("重新计算结算");
  if (!recalcBtn || recalcBtn.disabled) {
    throw new Error("recalculate button missing or disabled on completed session");
  }
  const beforeCalcCount = calls.filter((c) => c.url.endsWith("/settlement/calculate")).length;
  recalcBtn.onclick();
  await flush();
  const afterCalcCount = calls.filter((c) => c.url.endsWith("/settlement/calculate")).length;
  if (afterCalcCount !== beforeCalcCount + 1) {
    throw new Error("clicking recalculate did not POST /settlement/calculate");
  }

  // 2. Central, Rolling, Day-Ahead tabs expose zero <input> elements and zero write buttons
  const forbiddenWriteButtons = [
    "一次提交该组 3 段",
    "提交本段",
    "撤销",
    "全部提交",
    "撤单",
    "推进一轮行情",
    "完成滚动撮合",
    "提交申报",
    "提交全部客户",
    "提交当前客户及全部客户负荷",
    "出清并发布结果",
  ];
  for (const tabLabel of ["月度集中竞价", "月度滚动撮合", "日前交易"]) {
    findButton(tabLabel).onclick();
    await flush();
    const inputs = root.findAll((el) => el.tagName === "INPUT");
    if (inputs.length !== 0) {
      throw new Error(`completed session ${completedId} exposed ${inputs.length} inputs on ${tabLabel}`);
    }
    for (const badBtn of forbiddenWriteButtons) {
      if (findButton(badBtn)) {
        throw new Error(`completed session exposed write button ${badBtn} on ${tabLabel}`);
      }
    }
  }
}

// 3. In-progress session exposes editable inputs and submit button on open central stage
findButton("我的仿真").onclick();
await flush();
const openIdx = fixtures.sessions.items.findIndex((s) => s.session_id === fixtures.open_id);
const histRows = root.findAll((el) => el.tagName === "TR" && typeof el.onclick === "function");
histRows[openIdx].onclick();
await flush();
findButton("月度集中竞价").onclick();
await flush();
const openInputs = root.findAll((el) => el.tagName === "INPUT");
if (openInputs.length < 6 || !findButton("一次提交该组 3 段")) {
  throw new Error("open session did not render editable 3-segment central inputs");
}
console.log("DOM_SMOKE_OK");
"""
        script_path = self.home / "dom-smoke.mjs"
        script_path.write_text(node_script, encoding="utf-8")
        proc = subprocess.run(
            [
                "node",
                str(script_path),
                str(fixture_path),
                sim_module_url,
            ],
            cwd=REPO,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"stdout={proc.stdout}\nstderr={proc.stderr}",
        )
        self.assertIn("DOM_SMOKE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
