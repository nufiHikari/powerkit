import { showPolicy } from "./policy.js";
import { showBusiness } from "./business.js";
import { showCleaner } from "./clean.js";
import { showLab } from "./learn.js";
import { showNews } from "./news.js";
import { showSimulation } from "./sim.js";
import { client } from "./api.js";
import { renderGridMatrix, renderLinkedCharts } from "./charts.js";
import {
  add,
  value,
  table,
  renderLedgerTable,
  renderTopRanking,
  renderIssuesTable,
  renderMetaPanel,
} from "./table.js";
const $ = (id) => document.getElementById(id);
const views = {
  check: "数据检查",
  compare: "日前比较",
  review: "交易复盘",
  history: "历史记录",
};
const operations = {
  review: "开始复盘",
  compare: "计算方案",
  check: "单价金额检查",
};
const defaults = () =>
  ["base", "low_rt"].map((id, i) => ({
    id,
    load_factor: "1",
    da_shift: "0",
    rt_shift: i ? "-400" : "0",
  }));
export const state = { phase: "empty", catalog: [], filters: {}, slot: 1 };
const s = state;
let requestSeq = 0,
  controller,
  closeBusiness,
  chart;
function button(parent, title, fn, cls) {
  const b = add($(parent), "button", title, cls);
  b.onclick = fn;
  return b;
}
function select(parent, label, entries, current, fn) {
  const l = add($(parent), "label", label);
  const el = add(l, "select");
  for (const [key, title] of entries) el.add(new Option(title, key));
  el.value = current;
  el.onchange = () => fn(el.value);
  return el;
}
function phase(name) {
  s.phase = document.body.dataset.state = name;
  $("status").textContent =
    {
      loading: "正在读取或计算…",
      result_dirty: "待重新计算",
      invalid_dataset: "存在阻断错误，请按提示修正后重新导入。",
      valid_ready: "数据已就绪，等待计算。",
    }[name] || "";
  $("samples").disabled = $("upload").disabled = name === "loading";
  const runId = name === "result_clean" ? s.run?.run_id : "";
  for (const id of ["download", "markdown"]) {
    $(id).dataset.runId = runId || "";
    $(id).disabled = !runId;
  }
}
for (const [id, format] of [["download", "xlsx"], ["markdown", "md"]]) {
  $(id).onclick = () => {
    const runId = $(id).dataset.runId;
    if (s.phase === "result_clean" && runId && runId === s.run?.run_id)
      location.assign(`/api/v1/runs/${encodeURIComponent(runId)}/export?format=${format}`);
  };
}
function clear() {
  document.body.classList.remove("sim-mode");
  closeBusiness?.();
  closeBusiness = null;
  $("business").hidden = true;
  $("clean").hidden = true;
  $("lab").hidden = true;
  $("sim").hidden = true;
  $("news").hidden = true;
  $("policy").hidden = true;
  chart?.destroy();
  chart = null;
  for (const id of [
    "tools",
    "context",
    "editor",
    "metrics",
    "plot",
    "detail",
    "tabs",
    "records",
    "error",
  ])
    $(id).replaceChildren();
  $("workspace").hidden = true;
  $("analysis").hidden = false;
  $("welcome").hidden = true;
}
async function request(work) {
  controller?.abort();
  const seq = ++requestSeq;
  controller = new AbortController();
  clear();
  phase("loading");
  for (const b of $("views").children) b.disabled = true;
  try {
    const apply = await work(client(controller.signal));
    if (seq === requestSeq) apply();
  } catch (e) {
    if (seq !== requestSeq) return;
    render();
    $("error").textContent = e.message;
  }
}
function filters() {
  $("filters").replaceChildren();
  if (!s.catalog.length) return;
  let list = s.catalog;
  for (const [key, label] of Object.entries({
    market: "市场",
    portfolio_id: "组合",
    delivery_date: "交付日",
    interval_min: "粒度",
  })) {
    const choices = [...new Set(s.catalog.map((d) => String(d[key])))];
    select(
      "filters",
      label,
      [
        ["", "全部"],
        ...choices.map((x) => [x, x + (key === "interval_min" ? " 分钟" : "")]),
      ],
      s.filters[key] || "",
      (v) => {
        s.filters[key] = v;
        openBatch("");
      },
    );
    if (s.filters[key])
      list = list.filter((d) => String(d[key]) === s.filters[key]);
  }
  select(
    "filters",
    "批次",
    [
      ["", list.length ? "选择批次" : "无匹配批次"],
      ...list.map((d) => [
        d.dataset_id,
        [
          d.delivery_date,
          d.kind,
          d.interval_min + "m",
          d.status,
          d.dataset_id.slice(-6),
        ].join(" · "),
      ]),
    ],
    s.d?.dataset_id || "",
    openBatch,
  );
}
function openBatch(id, create) {
  Object.assign(s, {
    d: null,
    run: null,
    dirty: false,
    slot: 1,
    scenario: 0,
    params: defaults(),
    tab: 0,
  });
  if (!id && !create) {
    controller?.abort();
    requestSeq++;
    render();
    return;
  }
  request(async (api) => {
    if (create) id = (await create(api)).dataset_id;
    const [d, rows, issues, catalog] = await Promise.all([
      api.dataset(id),
      api.rows(id),
      api.issues(id),
      create ? api.datasets() : s.catalog,
    ]);
    return () => {
      if (create) s.filters = {};
      const op = d.allowed_operations[0];
      Object.assign(s, {
        d,
        rows,
        issues,
        catalog,
        op,
        series: d.series[0],
        view: op || "check",
        tab: op ? 0 : 2,
      });
      localStorage.setItem("powerdesk.dataset", id);
      render();
    };
  });
}
function sample(name) {
  openBatch("", (api) => api.sample(name));
}
function showRun(run) {
  Object.assign(s, {
    run,
    dirty: false,
    view: run.operation,
    scenario: 0,
    tab: 0,
  });
  if (run.params.scenarios) s.params = structuredClone(run.params.scenarios);
  render();
}
function calculate() {
  const params = s.op === "compare" ? { scenarios: s.params } : {};
  request(async (api) => {
    const run = await api.run(s.d.dataset_id, s.op, params);
    return () => showRun(run);
  });
}
function switchView(key) {
  controller?.abort();
  requestSeq++;
  s.view = key;
  s.tab = s.op ? 0 : 2;
  render();
  if (key === "history") {
    const id = s.d.dataset_id;
    request(async (api) => {
      const { items } = await api.runs(id);
      return () => {
        render();
        table(
          $("records"),
          ["计算时间", "操作", "点击重开运行快照"],
          items.map((r) => [r.created_at, views[r.operation], r.run_id]),
          (i) =>
            request(async (a) => {
              const snap = await a.snapshot(items[i].run_id);
              return () => showRun(snap);
            }),
        );
      };
    });
  }
}
function editor() {
  select(
    "editor",
    "情景",
    s.params.map((p, i) => [i, p.id]),
    s.scenario,
    (v) => {
      s.scenario = +v;
      render();
    },
  );
  for (const [key, title] of Object.entries({
    load_factor: "负荷系数",
    da_shift: "日前平移",
    rt_shift: "实时平移",
  })) {
    const input = add(add($("editor"), "label", title), "input");
    input.value = s.params[s.scenario][key];
    input.oninput = () => {
      s.params[s.scenario][key] = input.value;
      if (!s.dirty) {
        s.dirty = true;
        s.run = null;
        s.tab = 0;
        phase("result_dirty");
        paint();
      }
    };
  }
}
function metric(title, v, unit = "元") {
  const card = add($("metrics"), "article");
  add(card, "small", title + " · " + unit);
  add(
    card,
    "b",
    String(v).replace(
      /^([+-]?)([0-9]+)(?=\.|$)/,
      (_, sign, digits) => sign + digits.replace(/\B(?=(\d{3})+(?!\d))/g, ","),
    ),
  );
}
function render() {
  clear();
  filters();
  const d = s.d;
  $("views").replaceChildren();
  const business = button("views", "现货研究与对账", () => launchBusiness());
  function launchBusiness(key) {
    clear();
    phase("business");
    for (const b of $("views").children) b.classList.toggle("active", b === business);
    const run = s.run?.operation === "review" ? s.run : null;
    closeBusiness = showBusiness($("business"), render, run, key);
  }
  $("startBusiness").onclick = () => business.click();
  for (const [key, label] of Object.entries(views)) {
    const b = button(
      "views",
      label,
      () => switchView(key),
      d && s.view === key ? "active" : "",
    );
    b.disabled = !d || !["check", "history", s.op].includes(key);
  }
  const cleaner = button("views", "快速数据清洗", () => launchCleaner());
  function launchCleaner(source) {
    clear();
    phase("clean");
    for (const b of $("views").children) b.classList.toggle("active", b === cleaner);
    showCleaner($("clean"), source, render, (dataset) => openBatch("", async () => dataset));
  }
  $("startClean").onclick = () => cleaner.click();
  const lab = button("views", "出清与储能实验", () => {
    clear();
    phase("lab");
    for (const b of $("views").children) b.classList.toggle("active", b === lab);
    showLab($("lab"), render);
  });
  const sim = button("views", "电力交易仿真", () => {
    clear();
    document.body.classList.add("sim-mode");
    phase("sim");
    for (const b of $("views").children) b.classList.toggle("active", b === sim);
    showSimulation($("sim"), render);
  });
  const policy = button("views", "电力政策知识库", () => {
    clear();
    phase("policy");
    for (const b of $("views").children) b.classList.toggle("active", b === policy);
    showPolicy($("policy"), render);
  });
  $("startPolicy").onclick = () => policy.click();
  const news = button("views", "市场资讯与公告", () => {
    clear();
    phase("news");
    for (const b of $("views").children) b.classList.toggle("active", b === news);
    showNews($("news"), render);
  });
  $("startLab").onclick = () => lab.click();
  $("startSim").onclick = () => sim.click();
  $("startNews").onclick = () => news.click();
  $("welcome").hidden = !!d;
  if (!d) return phase("empty");
  $("workspace").hidden = false;
  phase(
    !s.op
      ? "invalid_dataset"
      : s.dirty
        ? "result_dirty"
        : s.run
          ? "result_clean"
          : "valid_ready",
  );
  add(
    $("context"),
    "span",
    [d.market, d.portfolio_id, d.model_id].join(" · ") +
      " · " +
      d.price_point +
      " · 可得时间 " +
      (d.meta.available_at || "—"),
  );
  add(
    $("context"),
    "b",
    d.error_count +
      " 错误 / " +
      d.warning_count +
      " 警告 / " +
      d.info_count +
      " 提示",
    s.op ? "ok" : "bad",
  );
  if (s.view === "history") {
    $("analysis").hidden = true;
    return;
  }
  if (!s.op) button("tools", "去快速清洗修复", () => launchCleaner({dataset_id:d.dataset_id}), "primary");
  if (s.view === "compare") editor();
  if (d.series.length > 1)
    select(
      "tools",
      "节点",
      d.series.map((x) => [x, x]),
      s.series,
      (v) => {
        s.series = v;
        s.slot = 1;
        render();
      },
    );
  if (s.op === "check") add($("tools"), "span", "单价金额检查，合约信息不足");
  if (s.op === s.view || !s.op)
    button(
      "tools",
      operations[s.op] || "计算已阻断",
      calculate,
      "primary",
    ).disabled = !s.op;
  else button("tools", "进入" + views[s.op], () => switchView(s.op), "primary");
  if (s.view === "review" && s.run?.operation === "review")
    button("tools", "用本次复盘对账", () => launchBusiness("reconcile"));
  paint();
}
function paint() {
  chart?.destroy();
  chart = null;
  for (const id of ["metrics", "plot", "tabs", "records"])
    $(id).replaceChildren();
  const r = s.view === s.op ? s.run?.result : null;
  s.rowsHere = s.rows.filter((x) => !s.series || x.series_id === s.series);
  s.problems = s.issues.filter((x) => !x.series_id || x.series_id === s.series);
  const result =
    r?.scenarios?.[s.scenario] ||
    r?.series?.find((x) => x.series_id === s.series) ||
    r;
  s.slots = result?.slots;
  if (r?.summary) {
    const a = r.summary;
    metric("实际用电", a.q_actual, "MWh");
    metric("购电成本", a.display.total_cost);
    add(
      $("metrics").lastElementChild,
      "small",
      "均价 " + a.display.avg_cost + " 元/MWh",
    );
    metric("实时偏差费用", value(a, "rt_deviation_cost"));
    metric("价差效应", value(a, "spread_effect"));
    add(
      $("metrics").lastElementChild,
      "small",
      "参考成本 " + a.display.ref_cost + " 元",
    );
  } else if (r?.scenarios) {
    metric("方案 A", result.display.cost_a);
    metric("方案 B", result.display.cost_b);
    metric("B − A", value(result, "delta_b_minus_a"));
    metric(
      "净缺口 / 绝对敞口",
      "A " +
        value(result, "net_a") +
        " / " +
        result.abs_a +
        "　B " +
        value(result, "net_b") +
        " / " +
        result.abs_b,
      "MWh",
    );
  } else if (r?.series) {
    metric(result.node, result.total_mwh, "MWh");
    metric("单价金额", result.display.total_amount);
  }
  if (s.slots && !r.series)
    chart = renderLinkedCharts($("plot"), s.slots, s.slot, locate);
  else renderGridMatrix($("plot"), 1440 / s.d.interval_min, s.problems);
  [
    "逐时台账",
    "偏差排行",
    "数据问题 (" + s.issues.length + ")",
    "口径与来源",
  ].forEach((title, i) => {
    const b = button(
      "tabs",
      title,
      () => {
        s.tab = i;
        paint();
      },
      i === s.tab ? "active" : "",
    );
    if (i === 1) b.disabled = !r?.top_spread;
  });
  const el = $("records");
  if (s.tab === 0) {
    if (s.slots) renderLedgerTable(el, s.slots, jump);
    else {
      const body = table(
        el,
        ["源行", "时段", "原始输入"],
        s.rowsHere.map((x) => [x.source_row, x.slot, JSON.stringify(x.raw)]),
        (i) => jump(s.rowsHere[i].slot, [s.rowsHere[i].source_row]),
      );
      s.rowsHere.forEach((row, i) => (body.rows[i].dataset.slot = row.slot));
    }
  }
  if (s.tab === 1 && r) renderTopRanking(el, r, jump);
  if (s.tab === 2)
    renderIssuesTable(el, s.issues, (x) => {
      s.series = x.series_id || s.series;
      s.view = "check";
      render();
      jump(x.slot, x.source_rows);
    });
  if (s.tab === 3) renderMetaPanel(el, s.d, s.run);
  locate(s.slot);
}
function jump(slot, rows) {
  locate(slot, rows);
  $("analysis").scrollIntoView({ block: "nearest" });
}
function time(minutes) {
  return [Math.floor(minutes / 60), minutes % 60]
    .map((x) => String(x).padStart(2, "0"))
    .join(":");
}
function locate(slot, rows) {
  s.slot = slot;
  chart?.select(slot);
  for (const e of document.querySelectorAll("[data-slot]"))
    e.classList.toggle("selected", +e.dataset.slot === slot);
  const el = $("detail"),
    m = s.d.interval_min;
  el.replaceChildren();
  el.scrollTop = 0;
  add(
    el,
    "h3",
    slot
      ? time((slot - 1) * m) +
          " – " +
          time(slot * m) +
          "　 第 " +
          slot +
          " 时段"
      : "未对齐时段",
  );
  const matches = rows?.length
    ? s.rows.filter((x) => rows.includes(x.source_row))
    : s.rowsHere.filter((x) => x.slot === slot);
  add(
    el,
    "small",
    "源行 " + (matches.map((x) => x.source_row).join(", ") || "—"),
  );
  const x = s.slots?.[slot - 1];
  if (x?.total_cost) {
    add(
      el,
      "p",
      "合约　" +
        x.q_contract +
        " × " +
        x.p_contract +
        " = " +
        x.display.contract_cost,
    );
    add(
      el,
      "p",
      "日前　(" +
        x.q_da +
        " − " +
        x.q_contract +
        ") × " +
        x.p_da +
        " = " +
        x.display.da_adjust_cost,
    );
    add(
      el,
      "p",
      "实时　(" +
        x.q_actual +
        " − " +
        x.q_da +
        ") × " +
        x.p_rt +
        " = " +
        x.display.rt_deviation_cost,
    );
    add(
      el,
      "b",
      [
        x.display.contract_cost,
        x.display.da_adjust_cost,
        x.display.rt_deviation_cost,
      ].join(" + ") +
        " = " +
        x.display.total_cost,
    );
    add(el, "p", "相对日前全覆盖 " + value(x, "spread_effect") + " 元", "ok");
  } else if (x?.amount)
    add(
      el,
      "p",
      x.energy_mwh + " × " + x.price + " = " + x.display.amount + " 元",
    );
  else if (x)
    add(
      el,
      "p",
      "B − A　" +
        x.display.cost_b +
        " − " +
        x.display.cost_a +
        " = " +
        value(x, "delta_b_minus_a"),
    );
  for (const issue of s.problems.filter((i) => i.slot === slot))
    add(el, "p", issue.message + " " + issue.hint);
  for (const row of matches) {
    add(
      el,
      "small",
      "原始输入 · " + s.d.meta.quantity_unit + " / " + s.d.meta.price_unit,
    );
    add(el, "pre", JSON.stringify(row.raw));
    add(el, "small", "规范换算 · MWh / CNY/MWh");
    add(el, "pre", JSON.stringify(row.normalized));
  }
}
$("plot").onclick = (e) => {
  const b = e.target.closest("button");
  if (b) locate(+b.dataset.slot);
};
$("plot").onkeydown = (e) => {
  const max = 1440 / s.d.interval_min;
  const n = {
    ArrowLeft: Math.max(1, s.slot - 1),
    ArrowRight: Math.min(max, s.slot + 1),
    Home: 1,
    End: max,
    Enter: s.slot,
  }[e.key];
  if (!n) return;
  e.preventDefault();
  locate(n);
  $("plot").querySelector(".selected")?.focus({ preventScroll: true });
  if (e.key === "Enter") {
    s.tab = 0;
    paint();
    $("records")
      .querySelector(".selected")
      ?.scrollIntoView({ block: "nearest" });
  }
};
let previewSeq = 0;
$("upload").onclick = () => {
  $("preview").showModal();
  s.previousPhase = s.phase;
  s.phase = document.body.dataset.state = "preview";
};
$("cancel").onclick = () => $("preview").close();
$("preview").onclose = () => {
  if (s.phase === "preview") phase(s.previousPhase);
};
async function preview() {
  const seq = ++previewSeq;
  $("confirm").disabled = true;
  $("excerpt").textContent = "";
  const csv = $("csv").files[0],
    meta = $("meta").files[0];
  if (!csv || !meta) return;
  try {
    if (csv.size > 5 * 1024 * 1024 || meta.size > 12 * 1024 * 1024)
      throw Error("文件过大");
    const decode = async (file) =>
      new TextDecoder("utf-8", { fatal: true }).decode(
        await file.arrayBuffer(),
      );
    const [text, json] = await Promise.all([decode(csv), decode(meta)]);
    if (seq !== previewSeq) return;
    const data = JSON.parse(json);
    $("excerpt").textContent =
      text.slice(0, 2048).split("\n").slice(0, 6).join("\n") +
      "\n" +
      JSON.stringify(data, null, 2);
    $("confirm").disabled = false;
    $("confirm").onclick = () => {
      $("preview").close();
      openBatch("", (a) => a.upload(data, text));
    };
  } catch (e) {
    if (seq === previewSeq) $("excerpt").textContent = e.message;
  }
}
$("csv").onchange = $("meta").onchange = preview;
$("samples").onchange = (e) => {
  if (e.target.value) sample(e.target.value);
  e.target.value = "";
};
["体验复盘", "比较明日方案", "检查问题文件", "导入 CSV"].forEach((title, i) => {
  const name = ["review24", "plan24", "broken96"][i];
  const b = button("actions", "", () =>
    name ? sample(name) : $("upload").click(),
  );
  const icon = add(b, "span", "", "action-icon");
  icon.setAttribute("aria-hidden", "true");
  const svg = document.createElementNS(document.querySelector(".landscape").namespaceURI, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", [
    "M3 3v18h18M6 15l4-5 4 3 7-9",
    "M3 7h18l-4-4M21 17H3l4 4",
    "M15 15l6 6M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M10 7v3m0 3v.1",
    "M12 16V3m-5 5 5-5 5 5M3 15v5h18v-5",
  ][i]);
  svg.append(path);
  icon.append(svg);
  add(b, "b", title);
  add(
    b,
    "small",
    [
      "24 点 · 三段成本",
      "双情景 · 方案 A / B",
      "96 点 · 缺失与重复",
      "UTF-8 · CSV + JSON",
    ][i],
  );
});
request(async (a) => {
  const [samples, catalog] = await Promise.all([a.samples(), a.datasets()]);
  return () => {
    for (const item of samples.items)
      $("samples").add(new Option(item.name + " · " + item.title, item.name));
    s.catalog = catalog;
    const last = localStorage.getItem("powerdesk.dataset");
    openBatch(
      catalog.find((x) => x.dataset_id === last)?.dataset_id ||
        catalog[0]?.dataset_id,
    );
  };
});
