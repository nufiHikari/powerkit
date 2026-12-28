import { client } from "./api.js";
import { add, table } from "./table.js";

const fields = {
  load_a: "A 区负荷 MW",
  load_b: "B 区负荷 MW",
  wind_cap: "风电容量 MW",
  line_cap: "联络线限额 MW",
  wind_bid: "风电报价 元/MWh",
  gas_bid: "燃气报价 元/MWh",
};
const battery = {
  power_mw: ["充放上限 MW", 40],
  energy_max_mwh: ["容量 MWh", 80],
  energy_min_mwh: ["能量下限 MWh", 0],
  initial_mwh: ["起止能量 MWh", 0],
  energy_step_mwh: ["步长 MWh", 1],
  dt_hours: ["时长 h", 1],
  eta_c: ["充电效率", 1],
  eta_d: ["放电效率", 1],
  wear_cost: ["放电磨损 元/MWh", 0],
  prices: ["实现价 元/MWh", "0,0,300,700,700,300"],
  forecast_prices: ["预测价 元/MWh", "0,0,300,700,700,300"],
};
const names = {
  fixed_window: "固定窗口",
  ex_ante_plan: "事前计划",
  hindsight_upper_bound: "事后上限",
};
function action(parent, label, fn, cls) {
  const b = add(parent, "button", label, cls);
  b.onclick = fn;
  return b;
}
function market(out, r) {
  add(
    out,
    "h3",
    "A → B 潮流 " +
      r.flow +
      " MW　·　含缺供惩罚总成本 " +
      amount(r.cost) +
      " 元",
  );
  table(
    add(out, "div", null, "lab-scroll"),
    ["区域", "增量价 元/MWh", "出力 MW", "缺供 MW", "成本 元"],
    [
      [
        "A",
        r.price_a,
        "风电 " + r.A.dispatch.wind + "　火电 " + r.A.dispatch.thermal,
        r.A.shed,
        amount(r.A.cost),
      ],
      ["B", r.price_b, "燃气 " + r.B.dispatch.gas, r.B.shed, amount(r.B.cost)],
    ],
  );
  add(
    out,
    "p",
    "发电成本 " +
      amount(r.generation_cost) +
      " 元。负潮流表示 B 向 A 送电。负荷增加 0.001 MW 计算右侧增量价，拐点处可能与求解器对偶价不同。",
  );
}
// 仅在视图中限制小数位，接口保留完整十进制文本。
const amount = new Intl.NumberFormat("zh-CN", {
  useGrouping: false,
  maximumFractionDigits: 2,
}).format;
const quantity = new Intl.NumberFormat("zh-CN", {
  useGrouping: false,
  maximumFractionDigits: 6,
}).format;
function storage(out, r) {
  const tabs = add(out, "nav"),
    detail = add(out, "div");
  for (const [key, plan] of Object.entries(r.strategies)) {
    const button = action(
      tabs,
      names[key] + " · " + amount(plan.net_revenue) + " 元",
      () => {
        for (const b of tabs.children)
          b.classList.toggle("active", b === button);
        detail.replaceChildren();
        add(
          detail,
          "p",
          "按实现价比较净收益。能量步长 " +
            r.energy_step_mwh +
            " MWh，转换损耗 " +
            quantity(plan.loss_mwh) +
            " MWh。条形表示段末能量占容量的比例。",
        );
        const body = table(
          add(detail, "div", null, "lab-scroll"),
          [
            "段",
            "实现价",
            "充 MW",
            "放 MW",
            "段末 MWh",
            "损耗 MWh",
            "现金流 元",
          ],
          plan.periods.map((x, i) => [
            i + 1,
            x.price,
            quantity(x.charge_mw),
            quantity(x.discharge_mw),
            x.soc_mwh,
            quantity(x.loss_mwh),
            amount(x.cash_flow),
          ]),
        );
        plan.periods.forEach((x, i) => {
          const bar = add(body.rows[i].cells[4], "meter");
          bar.max =
            r.params.energy_max_mwh === "0" ? 1 : r.params.energy_max_mwh;
          bar.value = x.soc_mwh;
          bar.setAttribute("aria-label", "段末能量 MWh");
        });
      },
    );
  }
  tabs.lastChild.click();
}
export function showLab(root, back) {
  root.hidden = false;
  if (root.childElementCount) return;
  const top = add(root, "div", null, "bar");
  add(top, "h3", "教学实验，非结算结果");
  action(top, "返回工作台", back);
  for (const [type, title] of [
    ["clearing", "01　双区域出清"],
    ["storage", "02　储能调度"],
  ]) {
    const panel = add(root, "article");
    add(panel, "h2", title);
    const isMarket = type === "clearing";
    add(
      panel,
      "p",
      isMarket
        ? "单小时无损联络线。A 区火电 120 MW，报价 300 元/MWh。B 区燃气 160 MW。缺供惩罚 10,000 元/MWh。"
        : "电价按时段用逗号分隔。固定窗口在前、后各三分之一时段充、放电。事前计划使用预测价，事后上限使用实现价。",
    );
    const presets = add(panel, "div", null, "bar");
    const grid = add(panel, "div", null, "lab-grid"),
      inputs = {};
    const run = action(panel, "运行实验", () => compute(), "primary");
    const out = add(panel, "div", null, "lab-output");
    out.setAttribute("aria-live", "polite");
    let seq = 0;
    for (const [key, v] of Object.entries(isMarket ? fields : battery)) {
      const label = add(grid, "label", isMarket ? v : v[0]);
      const input = (inputs[key] = add(label, "input"));
      input.name = key;
      if (!isMarket) input.value = v[1];
      input.oninput = () => {
        seq++;
        out.textContent = "参数已修改，请重新运行。";
        run.disabled = false;
      };
    }
    async function compute(preset) {
      const id = ++seq;
      run.disabled = true;
      out.textContent = "正在计算…";
      try {
        const params = {};
        for (const [k, input] of Object.entries(inputs)) {
          const v = input.value.trim();
          params[k] = k.endsWith("prices")
            ? v.split(/[,，]/).map((x) => x.trim())
            : v;
        }
        const r = await client().lab(type, preset ? { preset } : params);
        if (id !== seq) return;
        out.replaceChildren();
        if (preset)
          for (const [k, v] of Object.entries(r.params)) inputs[k].value = v;
        (isMarket ? market : storage)(out, r);
      } catch (e) {
        if (id === seq) out.textContent = e.message;
      } finally {
        if (id === seq) run.disabled = false;
      }
    }
    if (isMarket)
      for (const [key, label] of Object.entries({
        base: "基准",
        open: "扩容",
        negative: "负电价",
        shortage: "缺供",
      }))
        action(presets, label, () => compute(key));
    compute(isMarket ? "base" : null);
  }
}
