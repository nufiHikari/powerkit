export function add(parent, tag, text, cls = "") {
  const el = document.createElement(tag);
  el.textContent = text ?? "";
  el.className = cls;
  parent.append(el);
  return el;
}
export function value(row, key) {
  const v = row.display?.[key] ?? row[key] ?? "—";
  return [
    "spread_effect",
    "rt_deviation_cost",
    "delta_b_minus_a",
    "net_a",
    "net_b",
  ].includes(key) &&
    /^[\d.]+$/.test(v) &&
    /[1-9]/.test(v)
    ? "+" + v
    : v;
}
export function table(el, headers, rows, select) {
  const t = add(el, "table");
  const head = t.createTHead().insertRow();
  for (const h of headers) add(head, "th", h);
  const body = t.createTBody();
  rows.forEach((cells, i) => {
    const tr = body.insertRow();
    for (const cell of cells) add(tr, "td", cell);
    if (select) {
      tr.tabIndex = 0;
      tr.onclick = () => select(i);
      tr.onkeydown = (e) => {
        if (e.key === "Enter") tr.click();
      };
    }
  });
  if (!rows.length) add(el, "p", "暂无记录");
  return body;
}
const names = {
  slot: "时段",
  source_rows: "源行",
  q_contract: "合约量",
  q_da: "日前量",
  q_actual: "实际量",
  p_contract: "合约价",
  p_da: "日前价",
  p_rt: "实时价",
  contract_cost: "合约费",
  da_adjust_cost: "日前调整",
  rt_deviation_cost: "实时偏差费",
  total_cost: "总成本",
  ref_cost: "参考成本",
  spread_effect: "价差效应",
  rt_deviation_mwh: "偏差量",
  q_forecast: "预测量",
  q_da_a: "日前 A",
  q_da_b: "日前 B",
  cost_a: "成本 A",
  cost_b: "成本 B",
  delta_b_minus_a: "B − A",
  net_a: "缺口 A",
  net_b: "缺口 B",
  energy_mwh: "电量",
  price: "单价",
  amount: "金额",
  avg_load_mw: "负荷 MW",
};
export function renderLedgerTable(el, rows, select) {
  const keys = Object.keys(names).filter((k) => k in (rows[0] || {}));
  const body = table(
    el,
    keys.map((k) => names[k]),
    rows.map((r) => keys.map((k) => value(r, k))),
    (i) => select(rows[i].slot),
  );
  rows.forEach((r, i) => (body.rows[i].dataset.slot = r.slot));
}
export function renderTopRanking(el, result, select) {
  for (const [label, rows] of [
    ["按绝对价差效应（元）", result.top_spread],
    ["按绝对偏差量（MWh）", result.top_volume],
  ]) {
    add(el, "h3", label);
    renderLedgerTable(el, rows, select);
  }
}
export function renderIssuesTable(el, issues, select) {
  table(
    el,
    ["问题码", "节点", "源行", "问题", "修复提示"],
    issues.map((x) => [
      x.code,
      x.series_id,
      x.source_rows.join(", "),
      x.message,
      x.hint,
    ]),
    (i) => select(issues[i]),
  );
}
export function renderMetaPanel(el, d, run) {
  add(
    el,
    "pre",
    JSON.stringify(
      {
        ...d,
        ...(run && {
          run_id: run.run_id,
          params: run.params,
          assumptions: run.assumptions,
        }),
      },
      null,
      2,
    ),
  );
}
