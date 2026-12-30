import { client } from "./api.js";
import { add, table } from "./table.js";
import { showResult, modelNames } from "./business-results.js";

const workflows = {
  storage: {
    title: "储能测算", action: "测算储能收益", api: "storageAnalysis",
    description: "对比固定窗口、预测调度与事后上限，分开看电费价差、磨损和需量变化。",
    files: ["prices.csv", "storage.json"],
  },
  backtest: {
    title: "电价回测", action: "运行滚动回测", api: "priceBacktest",
    description: "用过去的完整交易日预测下一天。可提前选定一个模型，回放它在测试期内的储能收益。",
    files: ["prices.csv", "storage.json"],
  },
  reconcile: {
    title: "结算对账", action: "核对账单", api: "reconcile",
    description: "按客户、交易日、时段和科目核对。差额按账单减系统计算，金额为正表示账单更高。",
    files: ["expected.csv", "statement.csv", "portfolio.json", "bills.csv"],
  },
  portfolio: {
    title: "零售组合", action: "核算组合毛利", api: "portfolio",
    description: "按户核算电费、购电成本、偏差与毛利。可用同一份组合输入核对客户应收。",
    files: ["portfolio.json", "bills.csv"],
  },
};
const priceFields = [
  ["交易日", "trade_date", "YYYY-MM-DD，连续交易日"],
  ["时段", "point_id / time", "从 1 开始，每天 24 或 96 点，也可提供时刻"],
  ["实时电价", "rt_price", "默认元/MWh，允许负价"],
  ["日前电价", "da_price", "预测时已知，默认元/MWh"],
];
const examplePath = (file) => "/api/v1/analysis/examples/" + file;
const formats = ".csv,.tsv,.xlsx,.json";
function button(parent, label, fn, style) {
  const b = add(parent, "button", label, style);
  b.type = "button";
  b.onclick = fn;
  return b;
}
function input(parent, label, value = "", type = "text") {
  const tag = add(parent, "label", label);
  const field = add(tag, "input");
  field.setAttribute("aria-label", label);
  field.type = type;
  if (type === "file") field.accept = value;
  else if (type !== "checkbox") field.value = value;
  if (type === "checkbox") tag.className = "biz-check";
  return field;
}
function select(parent, label, options) {
  const field = add(add(parent, "label", label), "select");
  field.setAttribute("aria-label", label);
  for (const [key, name] of Object.entries(options)) field.add(new Option(name, key));
  return field;
}
function fields(parent) {
  return add(parent, "div", "", "biz-fields");
}
function details(parent, text) {
  const panel = add(parent, "details");
  add(panel, "summary", text);
  return panel;
}
function encode(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(Error("读取文件失败，请重新选择"));
    reader.readAsDataURL(file);
  });
}
async function getFile(api, field, example, options = {}) {
  let file = field?.files[0];
  if (example) {
    const response = await fetch(examplePath(example));
    if (!response.ok) throw Error("示例暂时无法读取");
    file = new File([await response.blob()], example);
  }
  if (!file) throw Error("请选择" + field.parentNode.textContent);
  if (file.size > 8 * 1024 ** 2) throw Error("单文件上限为 8 MiB，较大文件请通过命令行处理");
  const result = await api.parseFile({ name: file.name, data: await encode(file), ...options });
  return result.data;
}
function records(data) {
  const rows = data?.records ?? data?.items ?? data;
  if (!Array.isArray(rows)) throw Error("请选择含有记录数组的文件");
  return rows;
}
function inputFormat(parent) {
  const options = details(parent, "表头、工作表与编码");
  const row = fields(options);
  const header = input(row, "表头行号", "1", "number");
  header.min = "1";
  const encoding = select(row, "文本编码", { "utf-8-sig": "UTF-8", gb18030: "GB18030", gbk: "GBK" });
  const sheet = input(options, "Excel 工作表名");
  sheet.placeholder = "可选，默认取首张表或标准化底稿";
  return () => ({
    header: Number(header.value), encoding: encoding.value, ...(sheet.value.trim() && { sheet: sheet.value.trim() }),
  });
}

function storageParameters(container) {
  const source = select(container, "储能参数", {
    manual: "手动填写", sample: "使用示例成本参数", custom: "读取参数 JSON",
  });
  const file = input(container, "储能参数 JSON", ".json", "file");
  const note = add(container, "small", "示例为 1 MW / 2 MWh，单位造价 1,000 元/kWh，运维 5 元/MWh。");
  const parent = add(container, "div", "", "biz-stack");
  source.onchange = () => {
    parent.hidden = source.value !== "manual";
    file.parentNode.hidden = source.value !== "custom";
    note.hidden = source.value !== "sample";
  };
  source.onchange();
  const main = fields(parent);
  const power = input(main, "功率 · MW", "1");
  const energy = input(main, "可用容量 · MWh", "2");
  const cost = input(main, "造价 · 元/kWh");
  cost.placeholder = "可选";
  const life = input(main, "循环寿命 · 次", "6000");
  const advanced = details(parent, "效率、磨损与需量");
  const extra = fields(advanced);
  const etaC = input(extra, "充电效率", "0.95");
  const etaD = input(extra, "放电效率", "0.95");
  const step = input(extra, "步长 · MWh", "0.1");
  const fraction = input(extra, "置换比例", "0.6");
  const om = input(extra, "运维 · 元/MWh", "0");
  const wear = input(extra, "磨损 · 元/MWh");
  wear.placeholder = "留空按造价推算";
  const demand = input(advanced, "需量费 · 元/kW/月", "0");
  add(advanced, "small", "需量费非零时，电价表需有 baseline_load_mw 列。");
  const periods = input(container, "保留逐时段调度明细", "", "checkbox");
  return async (api) => {
    const detail = periods.checked ? { include_periods: true } : {};
    if (source.value !== "manual") {
      const data = await getFile(api, file, source.value === "sample" && "storage.json");
      if (!data || typeof data !== "object" || Array.isArray(data)) throw Error("储能参数应为 JSON 对象");
      if (["records", "prices", "forecast_prices", "province", "start_date", "end_date", "source_id",
        "price_col", "forecast_col"].some((key) => Object.hasOwn(data, key)))
        throw Error("参数文件只填储能配置，电价和日期由所选数据来源提供");
      return { ...data, ...detail };
    }
    return {
      mode: "daily", power_mw: power.value, energy_max_mwh: energy.value,
      energy_step_mwh: step.value, eta_c: etaC.value, eta_d: etaD.value,
      replacement_fraction: fraction.value, cycle_life: life.value,
      om_var_cny_per_mwh: om.value, demand_charge_cny_per_kw_month: demand.value,
      ...(cost.value && { capex_cny_per_kwh: cost.value }),
      ...(wear.value && { wear_cost: wear.value }), ...detail,
    };
  };
}

function quantForm(form, kind) {
  const storage = kind === "storage";
  const source = select(form, "数据来源", { file: "本地电价表", store: "本机行情库" });
  const local = add(form, "div", "", "biz-stack");
  const file = input(local, "电价表 · CSV / TSV / XLSX / JSON", formats, "file");
  const format = inputFormat(local);
  const db = add(form, "div", "", "biz-stack");
  const province = input(db, "省份");
  province.placeholder = "例如 山东 或 SD";
  const dates = fields(db);
  const start = input(dates, "起始日期", "", "date");
  const end = input(dates, "结束日期", "", "date");
  const sourceID = input(db, "来源编号");
  sourceID.placeholder = "同一省份有多个来源时填写";
  source.onchange = () => {
    local.hidden = source.value !== "file";
    db.hidden = !local.hidden;
  };
  source.onchange();
  let buildOptions;
  if (storage) {
    const forecast = select(form, "计划采用的电价", {
      da_price: "日前价", forecast_price: "自有预测价列", none: "仅估事后上限",
    });
    const note = add(form, "small", "本地表中使用“预测电价”或 forecast_price 列。合成示例特意将其中三天的预测向后错开 3 小时。");
    forecast.onchange = () => { note.hidden = forecast.value !== "forecast_price"; };
    forecast.onchange();
    const params = storageParameters(form);
    buildOptions = async (api, sample) => {
      if (!sample && source.value === "store" && forecast.value === "forecast_price")
        throw Error("行情库未保存自有预测价列，请选择本地电价表，或改用日前价。");
      return { ...await params(api), forecast_col: forecast.value === "none" ? null : forecast.value };
    };
  } else {
    const days = input(form, "滚动训练天数", "14", "number");
    days.min = "7";
    const useDa = input(form, "使用预测时已知的日前价", "", "checkbox");
    useDa.checked = true;
    const predictions = input(form, "保留全部模型的逐点预测", "", "checkbox");
    const model = select(form, "同步回放储能策略", { "": "只评估预测误差", ...modelNames });
    const config = add(form, "div", "", "biz-stack");
    const params = storageParameters(config);
    model.onchange = () => { config.hidden = !model.value; };
    model.onchange();
    buildOptions = async (api) => ({
      train_days: Number(days.value), exog_cols: useDa.checked ? ["da_price"] : [],
      include_predictions: predictions.checked,
      ...(model.value && { storage_model: model.value, storage_params: await params(api) }),
    });
  }
  return async (api, sample) => {
    const options = await buildOptions(api, sample);
    if (sample || source.value === "file") {
      const data = await getFile(api, file, sample && "prices.csv", sample ? {} : format());
      return { ...options, records: records(data) };
    }
    const source_id = sourceID.value.trim();
    return {
      ...options, province: province.value.trim(), start_date: start.value, end_date: end.value,
      ...(source_id && { [storage ? "source_id" : "spot_source_id"]: source_id }),
    };
  };
}

async function readPortfolio(api, portfolio, pack, sample) {
  const body = await getFile(api, portfolio, sample && "portfolio.json");
  if (!body || typeof body !== "object" || Array.isArray(body)) throw Error("组合输入应为 JSON 对象");
  if (!sample && pack.files[0]) body.rule_pack = await getFile(api, pack);
  return body;
}

function reconciliationForm(form, run) {
  const source = select(form, "重算来源", {
    file: "重算科目表", run: "已有复盘快照", portfolio: "零售组合应收",
  });
  const fileBox = add(form, "div", "", "biz-stack");
  const expected = input(fileBox, "重算科目表", formats, "file");
  const expectedOptions = inputFormat(fileBox);
  const runBox = add(form, "div", "", "biz-stack");
  const runId = input(runBox, "复盘运行编号", run?.run_id || "");
  const bySlot = input(runBox, "拆分到每个时段及科目", "", "checkbox");
  if (run) {
    source.value = "run";
    add(runBox, "small", [run.market, run.delivery_date, run.interval_min + " 分钟", "教学复盘"].join(" · "));
  }
  const portfolioBox = add(form, "div", "", "biz-stack");
  const portfolio = input(portfolioBox, "组合输入 JSON", ".json", "file");
  const pack = input(portfolioBox, "另选规则包 JSON · 可选", ".json", "file");
  const transferNote = add(form, "small");
  const recent = new Option("本次组合应收", "recent");
  let transferred;
  source.onchange = () => {
    fileBox.hidden = source.value !== "file";
    runBox.hidden = source.value !== "run";
    portfolioBox.hidden = source.value !== "portfolio";
    transferNote.hidden = source.value !== "recent";
  };
  source.onchange();
  const statement = input(form, "外部账单 · CSV / TSV / XLSX / JSON", formats, "file");
  const actualOptions = inputFormat(form);
  const tolerances = fields(form);
  const amount = input(tolerances, "逐项容差 · 元", "0.01");
  const total = input(tolerances, "整单容差 · 元");
  total.placeholder = "可选";
  const qty = input(tolerances, "电量容差 · MWh", "0.001");
  const price = input(tolerances, "单价容差 · 元/MWh", "0.01");
  const account = input(form, "分户净差容差 · 元");
  account.placeholder = "可选，双方每行均须有客户编号";
  const product = input(form, "量价验算容差 · 元");
  product.placeholder = "可选，留空不验算";
  add(form, "small", "分别检查两张表的金额是否等于电量乘单价。含税费或分摊的合并科目建议留空。");
  const strict = input(form, "双方必须提供电量与单价", "", "checkbox");
  function setPortfolio(data) {
    if (!data && !transferred) return;
    transferred = data;
    if (data) {
      if (!recent.parentNode) source.add(recent);
      source.value = "recent";
      const { summary, rule_pack: rules } = data.report;
      transferNote.className = data.sample ? "biz-warn" : "";
      transferNote.textContent = [data.sample ? "合成示例" : "本次核算", summary.account_count + " 户",
        "应收 " + summary.billed_total_cny + " 元", rules.pack_id, rules.version].join(" · ");
    } else {
      const active = source.value === "recent";
      recent.remove();
      transferNote.textContent = "";
      if (!active) return;
      source.value = "portfolio";
    }
    source.onchange();
    source.dispatchEvent(new Event("input", { bubbles: true }));
  }
  async function prepare(api, sample) {
    const retail = source.value === "portfolio" || source.value === "recent";
    const body = {
      amount_tol: amount.value, qty_tol: qty.value, price_tol: price.value,
      require_details: strict.checked, ...(total.value && { total_tol: total.value }),
      ...(account.value && { account_tol: account.value }),
      ...(product.value.trim() && { product_tol: product.value.trim() }),
    };
    if (retail) {
      const config = !sample && source.value === "recent"
        ? transferred.body : await readPortfolio(api, portfolio, pack, sample);
      body.portfolio = { ...config, include_periods: false };
    } else if (!sample && source.value === "run") {
      body.run_id = runId.value.trim();
      body.by_slot = bySlot.checked;
    } else {
      body.expected_items = records(await getFile(api, expected, sample && "expected.csv", sample ? {} : expectedOptions()));
    }
    body.statement_items = records(await getFile(
      api, statement, sample && (retail ? "bills.csv" : "statement.csv"), sample ? {} : actualOptions(),
    ));
    return body;
  }
  return { prepare, setPortfolio, usesSample: () => source.value === "recent" && transferred?.sample };
}

function portfolioForm(form) {
  const portfolio = input(form, "含批发价和客户套餐的 JSON", ".json", "file");
  const pack = input(form, "另选规则包 JSON · 可选", ".json", "file");
  const threshold = input(form, "高偏差预警比例");
  threshold.placeholder = "沿用文件，未设置时为 0.10";
  const detail = input(form, "保留逐户分时费用", "", "checkbox");
  add(form, "small", "0.10 表示 10%。规则包仅供本地试算，未提供申报量时单独预警。");
  return async (api, sample) => {
    const body = await readPortfolio(api, portfolio, pack, sample);
    if (threshold.value.trim()) body.high_deviation_alert_ratio = threshold.value.trim();
    if (detail.checked) body.include_periods = true;
    return body;
  };
}

function examples(el, kind) {
  const info = workflows[kind];
  const panel = add(el, "article", "", "biz-intro");
  add(panel, "h3", "准备输入文件");
  add(panel, "p", info.description);
  const scroll = add(panel, "div", "", "biz-scroll");
  table(scroll, ["项目", "字段", "填写说明"], {
    storage: [...priceFields, ["预测电价", "forecast_price", "可选，使用事前生成的预测值"]],
    backtest: priceFields,
    reconcile: [
      ["科目编码", "item_code", "必填，可使用中文表头"],
      ["匹配维度", "account_id / trade_date / slot", "可选，两侧保持一致"],
      ["金额", "amount_cny", "单位为元，也可用电量乘单价"],
      ["电量与单价", "quantity_mwh / price_cny_mwh", "MWh 与元/MWh，可识别标注 kWh 的列"],
    ],
    portfolio: [
      ["批发电价", "wholesale_prices", "按时段排列，元/MWh"],
      ["客户清单", "accounts", "每户包含编号、套餐和实际电量"],
      ["时段类型", "slot_periods", "用于分时固定价套餐"],
      ["费用口径", "rule_pack", "选填，支持整期或逐时段考核"],
    ],
  }[kind]);
  if (kind === "storage" || kind === "backtest") {
    add(panel, "p", "可使用上表的中文或英文表头。以元/kWh 计价时请标明单位，例如“实时电价（元/kWh）”。");
    add(panel, "small", "运行示例会用合成电价和当前参数。选择“使用示例成本参数”可加入造价与运维。");
  }
  const links = add(panel, "div", "", "bar biz-links");
  add(links, "small", "下载合成样例");
  for (const file of info.files) {
    const a = add(links, "a", file);
    a.href = examplePath(file);
    a.download = file;
  }
}

function download(blob, filename) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1200);
}

export function showBusiness(root, back, run, initial = "storage") {
  root.replaceChildren();
  root.hidden = false;
  const top = add(root, "div", "", "bar biz-top");
  add(top, "h2", "现货研究与对账");
  add(top, "small", "本机处理 · 文件不入库");
  button(top, "返回工作台", back);
  const nav = add(root, "nav", "", "biz-nav");
  nav.setAttribute("aria-label", "业务分析");
  const panels = new Map();
  let current;

  function build(kind) {
    const info = workflows[kind];
    const area = add(root, "div", "", "biz-layout");
    const form = add(area, "form", "", "biz-form biz-stack");
    // 隐藏的其他来源即使留有未填完的数字，也不能阻止当前来源提交。
    form.noValidate = true;
    const output = add(area, "section", "", "biz-output");
    output.setAttribute("aria-label", "分析结果");
    const reconciliation = kind === "reconcile" ? reconciliationForm(form, run) : null;
    const prepare = reconciliation?.prepare ?? (kind === "portfolio" ? portfolioForm(form) : quantForm(form, kind));
    const buttons = add(form, "div", "", "bar");
    const submit = add(buttons, "button", info.action, "primary");
    const demo = button(buttons, "运行示例", () => execute(true));
    const status = add(form, "div", "", "biz-status");
    status.setAttribute("role", "status");
    const error = add(form, "div", "", "bad");
    error.setAttribute("role", "alert");
    let controller;
    function stop() {
      controller?.abort();
      submit.disabled = demo.disabled = false;
      status.textContent = "";
    }
    function reset() {
      stop();
      if (kind === "portfolio") panels.get("reconcile")?.setPortfolio(null);
      output.replaceChildren();
      examples(output, kind);
      error.textContent = "";
    }
    async function execute(sample) {
      reset();
      controller = new AbortController();
      const { signal } = controller;
      const api = client(signal);
      submit.disabled = demo.disabled = true;
      status.textContent = "正在读取与计算…";
      try {
        const body = await prepare(api, sample);
        if (signal.aborted) return;
        const report = await api[info.api](body);
        if (signal.aborted) return;
        output.replaceChildren();
        const toolbar = add(output, "div", "", "bar biz-output-head");
        const synthetic = sample || reconciliation?.usesSample();
        add(toolbar, "b", synthetic ? "合成示例 · " + info.title : info.title + "结果", synthetic ? "biz-warn" : "");
        if (kind === "portfolio") {
          button(toolbar, "核对本次应收", () => {
            activate("reconcile");
            panels.get("reconcile").setPortfolio({ body, report, sample });
            nav.scrollIntoView({ block: "start" });
          }, "primary");
        }
        button(toolbar, "下载 JSON", () => download(
          new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }), kind + ".json",
        ));
        const formats = kind === "reconcile" || kind === "portfolio" ? ["xlsx", "md"] : ["xlsx"];
        for (const fmt of formats) {
          const save = button(toolbar, fmt === "xlsx" ? "导出 Excel" : "导出 Markdown", async () => {
            save.disabled = true;
            error.textContent = "";
            try {
              const blob = await api.analysisExport(kind, body, fmt, report.source?.data_version);
              if (!signal.aborted) download(blob, kind + "." + fmt);
            } catch (e) {
              if (!signal.aborted) error.textContent = e.message;
            } finally {
              save.disabled = false;
            }
          });
        }
        showResult(output, kind, report);
        if (!area.hidden && matchMedia("(max-width: 880px)").matches) output.scrollIntoView({ block: "start" });
      } catch (e) {
        if (!signal.aborted) error.textContent = e.message;
      } finally {
        if (!signal.aborted) {
          status.textContent = "";
          submit.disabled = demo.disabled = false;
        }
      }
    }
    form.oninput = reset;
    form.onsubmit = (event) => { event.preventDefault(); execute(false); };
    reset();
    return { area, stop, setPortfolio: reconciliation?.setPortfolio };
  }

  function activate(kind) {
    if (current === kind) return;
    if (current) panels.get(current).area.hidden = true;
    current = kind;
    for (const b of nav.children) {
      b.classList.toggle("active", b.dataset.kind === kind);
      b.setAttribute("aria-pressed", b.dataset.kind === kind);
    }
    if (!panels.has(kind)) panels.set(kind, build(kind));
    panels.get(kind).area.hidden = false;
  }
  for (const [kind, info] of Object.entries(workflows)) {
    button(nav, info.title, () => activate(kind)).dataset.kind = kind;
  }
  activate(initial);
  return () => {
    for (const panel of panels.values()) panel.stop();
    root.replaceChildren();
  };
}
