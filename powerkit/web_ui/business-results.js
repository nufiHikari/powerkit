import { add, table } from "./table.js";

export const modelNames = {
  lag_1d: "昨日同时段", lag_7d: "上周同时段",
  similar_day_weighted: "相似日加权", ridge_regression: "岭回归",
};
const plans = { fixed_window: "固定窗口", ex_ante_plan: "预测调度", hindsight_upper_bound: "事后上限" };
const statuses = {
  matched: "已核字段一致", within_tolerance: "容差内", mismatch: "超差",
  missing_in_statement: "账单缺项", missing_in_expected: "系统缺项",
};
const contracts = {
  fixed_price: "固定价", tou_fixed: "分时固定", spot_passthrough: "现货联动", capped_spread: "封顶保底",
};
const risks = {
  high_deviation: "高偏差", negative_margin: "负毛利", collar_hit: "触及限价", missing_declaration: "缺申报",
};
const fmt = (v) => v == null ? "—" : String(v).replace(/^[+-]?\d+/, (i) => i.replace(/\B(?=(\d{3})+(?!\d))/g, ","));
const pct = (v) => v == null ? "—" : (Number(v) * 100).toFixed(1) + "%";

function metrics(root, rows) {
  const section = add(root, "div", "", "biz-metrics");
  for (const [label, value, tone] of rows) {
    const card = add(section, "article");
    add(card, "small", label);
    add(card, "b", value, tone);
  }
}
function panel(root, title) {
  const el = add(root, "article", "", "biz-panel");
  add(el, "h3", title);
  return el;
}
function marketNotes(el, source) {
  if (!source) return;
  const labels = { start: "时段起点", end: "时段终点" };
  const mapping = Object.entries(source.column_mapping).map(([key, original]) => original + " → " + key);
  if (mapping.length) add(el, "p", "识别表头　" + mapping.join("、"));
  if (source.time_label) add(el, "p", "时间按" + labels[source.time_label] + "解释");
  if (source.scaled_from_kwh.length)
    add(el, "p", source.scaled_from_kwh.join("、") + " 已乘 1,000，从元/kWh 换算为元/MWh。", "biz-warn");
}
function grid(el, labels, rows) {
  const scroll = add(el, "div", "", "biz-scroll");
  scroll.tabIndex = 0;
  const body = table(scroll, labels, rows);
  for (const row of body.rows) {
    for (const cell of row.cells) cell.dataset.label = labels[cell.cellIndex];
  }
  return body;
}
function paged(el, columns, items, row, filters = {}, detail = null) {
  const bar = add(el, "div", "", "bar biz-table-tools");
  const filter = add(bar, "select");
  filter.setAttribute("aria-label", "筛选明细");
  filter.add(new Option("全部记录", ""));
  for (const key of Object.keys(filters)) filter.add(new Option(key, key));
  filter.hidden = Object.keys(filters).length === 0;
  const query = add(bar, "input");
  query.type = "search";
  query.placeholder = "搜索明细";
  query.setAttribute("aria-label", "搜索明细");
  const stats = add(bar, "small");
  const prev = add(bar, "button", "上一页");
  const next = add(bar, "button", "下一页");
  const content = add(el, "div");
  let page, filtered;
  const size = matchMedia("(max-width: 560px)").matches ? 8 : 40;
  function paint() {
    content.replaceChildren();
    const last = Math.max(1, Math.ceil(filtered.length / size));
    stats.textContent = filtered.length + " 条 · " + (page + 1) + "/" + last;
    prev.disabled = page === 0;
    next.disabled = page + 1 >= last;
    const slice = filtered.slice(page * size, (page + 1) * size);
    const body = grid(content, columns, slice.map(row));
    slice.forEach((r, i) => {
      if ((r.status && !["matched", "within_tolerance"].includes(r.status)) ||
          r.passed === false || r.loss_day || Number(r.gross_margin_cny) < 0)
        body.rows[i].classList.add("biz-flag");
      if (detail) {
        const cell = body.rows[i].cells[0];
        const label = cell.textContent;
        cell.replaceChildren();
        const link = add(cell, "button", label, "biz-detail-link");
        link.type = "button";
        link.setAttribute("aria-label", detail.label + " " + label);
        link.onclick = () => detail.open(r);
      }
    });
  }
  function apply() {
    const text = query.value.trim().toLowerCase();
    const test = filters[filter.value];
    filtered = items.filter((item) =>
      (!test || test(item)) && (!text || row(item).join(" ").toLowerCase().includes(text)),
    );
    page = 0;
    paint();
  }
  query.oninput = filter.onchange = apply;
  prev.onclick = () => { page--; paint(); };
  next.onclick = () => { page++; paint(); };
  apply();
}

// 仅渲染所选日期的 24/96 个点。日期按自然日计算，不受浏览器本地时区影响。
function dayBrowser(root, title, choices, selected, start, count, draw, last = false) {
  const box = panel(root, title);
  const bar = add(box, "div", "", "bar biz-day-picker");
  const choice = add(bar, "select");
  choice.setAttribute("aria-label", title + "方案");
  for (const [key, label] of Object.entries(choices)) choice.add(new Option(label, key));
  choice.value = selected;
  const prev = add(bar, "button", "前一天");
  const date = add(bar, "input");
  date.type = "date";
  date.setAttribute("aria-label", title + "交易日");
  const startAt = Date.parse(start + "T00:00:00Z");
  const dayMs = 86400000;
  const day = (i) => new Date(startAt + i * dayMs).toISOString().slice(0, 10);
  date.min = start;
  date.max = day(count - 1);
  const next = add(bar, "button", "后一天");
  const content = add(box, "div");
  let index = last ? count - 1 : 0;
  function update(i) {
    if (Number.isInteger(i)) index = Math.max(0, Math.min(i, count - 1));
    date.value = day(index);
    prev.disabled = index === 0;
    next.disabled = index + 1 === count;
    content.replaceChildren();
    draw(content, choice.value, index, date.value);
  }
  choice.onchange = () => update(index);
  date.onchange = () => update((date.valueAsNumber - startAt) / dayMs);
  prev.onclick = () => update(index - 1);
  next.onclick = () => update(index + 1);
  update(index);
  return (i) => {
    choice.value = selected;
    update(i);
    date.focus({ preventScroll: true });
    box.scrollIntoView({ block: "start" });
  };
}

// 共享横轴的双序列折线图。滑块支持方向键逐点查看精确值。
function series(root, title, rows, keys, labels, unit, describe) {
  if (rows.length < 2) return;
  const el = panel(root, title);
  const data = rows.map((r) => keys.map((key) => Number(r[key])));
  const low = Math.min(...data.flat());
  const high = Math.max(...data.flat());
  const pad = (high - low || 1) * 0.1;
  const x = (i) => 10 + i * 770 / (rows.length - 1);
  const y = (v) => 10 + 180 * (high + pad - v) / (high - low + 2 * pad);
  const legend = add(el, "div", "", "bar biz-legend");
  labels.forEach((label, i) => add(legend, "span", "●  " + label, i ? "biz-blue" : "ok"));
  add(legend, "small", fmt(low) + " 至 " + fmt(high) + " " + unit);
  const draw = (parent, tag, attrs) => {
    const node = document.createElementNS(document.querySelector(".landscape").namespaceURI, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    parent.append(node);
    return node;
  };
  const svg = draw(el, "svg", { viewBox: "0 0 790 200", preserveAspectRatio: "none", "aria-label": title, role: "img" });
  [10, 55, 100, 145, 190].forEach((cy) => draw(svg, "line", { x1: 10, x2: 780, y1: cy, y2: cy, stroke: "#243553" }));
  if (low < 0 && high > 0) draw(svg, "line", { x1: 10, x2: 780, y1: y(0), y2: y(0), stroke: "#7385a1" });
  const colors = ["#4fd1a5", "#79bfff"];
  for (let j = 1; j >= 0; j--) {
    draw(svg, "polyline", {
      points: data.map((r, i) => x(i) + "," + y(r[j])).join(" "),
      fill: "none", stroke: colors[j], "stroke-width": 2.2, "stroke-linejoin": "round",
      "stroke-dasharray": j ? "6 4" : "none", "vector-effect": "non-scaling-stroke",
    });
  }
  const cursor = draw(svg, "line", { y1: 10, y2: 190, stroke: "#9db5ce", "stroke-dasharray": "2 3" });
  const marks = colors.map((color) => draw(svg, "circle", { r: 4, fill: color, stroke: "#142138" }));
  const axis = add(el, "div", "", "biz-axis");
  for (const i of [0, Math.floor(rows.length / 2), rows.length - 1])
    add(axis, "small", describe(rows[i]));
  const slider = add(el, "input", "", "biz-slider");
  slider.type = "range";
  slider.min = 0;
  slider.max = rows.length - 1;
  slider.setAttribute("aria-label", title + "，左右键逐点查看");
  const readout = add(el, "output", "", "biz-readout");
  function move(i) {
    slider.value = i;
    cursor.setAttribute("x1", x(i));
    cursor.setAttribute("x2", x(i));
    marks.forEach((mark, j) => {
      mark.setAttribute("cx", x(i));
      mark.setAttribute("cy", y(data[i][j]));
    });
    const values = labels.map((label, j) => label + " " + fmt(rows[i][keys[j]]) + " " + unit);
    readout.textContent = [describe(rows[i]), ...values].join("　");
    slider.setAttribute("aria-valuetext", readout.textContent);
  }
  function point(event) {
    const rect = svg.getBoundingClientRect();
    const raw = ((event.clientX - rect.left) * 790 / rect.width - 10) / 770;
    move(Math.round(Math.min(1, Math.max(0, raw)) * (rows.length - 1)));
  }
  svg.onpointermove = (e) => { if (e.pointerType === "mouse") point(e); };
  svg.onclick = point;
  slider.oninput = () => move(Number(slider.value));
  move(rows.length - 1);
}

function showStorage(root, report) {
  const { strategies, daily_breakdown: days, assumptions: a, spread_stats: prices } = report;
  const plan = strategies.ex_ante_plan;
  const proxy = report.forecast_mode === "perfect_proxy";
  metrics(root, [
    [proxy ? "事后净收益 · 元" : "计划净收益 · 元", fmt(plan.net_profit_cny), Number(plan.net_profit_cny) < 0 ? "bad" : "ok"],
    ["等效循环 · 次", fmt(plan.equivalent_full_cycles)],
    ["扣磨损后捕获率", proxy ? "—" : pct(plan.capture_ratio)],
    ["负电价 · 小时", fmt(prices.negative_price_hours)],
  ]);
  const info = panel(root, "策略比较");
  const scope = [report.source?.province, report.source?.source_id, a.start_date, a.total_days + " 天",
    report.source?.forecast_col && "计划电价列 " + report.source.forecast_col,
    a.power_mw + " MW / " + a.usable_capacity_mwh + " MWh",
    "综合放电成本 " + a.effective_wear_cost_cny_per_mwh + " 元/MWh"];
  add(info, "p", scope.filter(Boolean).join(" · "));
  marketNotes(info, report.source);
  grid(info, ["策略", "价差收益", "磨损及运维", "需量变化收益", "净收益", "年化净额", "回收期（年）"],
    Object.entries(strategies).map(([name, s]) => [
      proxy && name === "ex_ante_plan" ? "计划（实价代入）" : plans[name],
      fmt(s.gross_arbitrage_cny), fmt(s.wear_cost_cny), fmt(s.demand_shaving_cny),
      fmt(s.net_profit_cny), fmt(s.annualized_net_cny), fmt(s.simple_payback_years),
    ]));
  add(info, "small", "金额单位为元。净收益包含站用电和日历衰减，年化净额按所设税率折算。");
  for (const warning of report.warnings) add(info, "p", warning, "biz-warn");
  if (plan.demand_periods.length) {
    grid(panel(root, "计划策略的需量变化"), ["账期", "原需量 · MW", "调整后 · MW", "覆盖率", "节省 · 元"],
      plan.demand_periods.map((m) => [m.period, m.baseline_peak_mw, m.net_peak_mw, pct(m.coverage), fmt(m.demand_shaving_cny)]));
  }
  const schedule = plan.periods && a.start_date ? { label: "查看逐时段调度" } : null;
  if (days.length) {
    const day = (r) => r.trade_date || "第 " + r.day_index + " 天";
    const risk = report.daily_risk;
    series(root, "逐日套利收益 · 扣除磨损及运维", days, ["ex_ante_net_cny", "hindsight_net_cny"],
      [proxy ? "实价代入" : "预测调度", "事后上限"], "元", day);
    const detail = panel(root, "逐日明细");
    if (risk) {
      const period = risk.drawdown_end ? "（" + risk.drawdown_start + " 至 " + risk.drawdown_end + "）" : "";
      add(detail, "p", "计划套利亏损 " + risk.loss_days + " 天，最长连续亏损 " +
        risk.longest_loss_streak + " 天。单日最低 " + fmt(risk.worst_day_arbitrage_cny) +
        " 元（" + risk.worst_day + "），最大回撤 " + fmt(risk.max_drawdown_cny) + " 元" + period + "。");
      add(detail, "small", "回撤按日末累计套利收益相对历史高点的下降额计算，期初为零。仅扣除磨损和可变运维。");
    }
    paged(detail, ["交易日", "点数", "价差 · 元/MWh", "固定窗口 · 元", "计划 · 元", "事后上限 · 元",
      ...(risk ? ["累计计划套利 · 元", "日末回撤 · 元"] : []), "等效循环"],
      days, (r) => [day(r), r.slots, fmt(r.spread), fmt(r.fixed_net_cny), fmt(r.ex_ante_net_cny),
        fmt(r.hindsight_net_cny), ...(risk ? [fmt(r.cumulative_arbitrage_cny), fmt(r.drawdown_cny)] : []),
        r.ex_ante_cycles], { "亏损日": (r) => r.loss_day ?? Number(r.ex_ante_net_cny) < 0 }, schedule);
  }
  if (schedule) {
    const slots = Math.round(24 / Number(a.dt_hours));
    const names = { ...plans, ex_ante_plan: proxy ? "实价代入" : plans.ex_ante_plan };
    const showDay = dayBrowser(root, "逐时段调度", names, "ex_ante_plan", a.start_date, Math.ceil(plan.periods.length / slots),
      (box, name, day, date) => {
        const rows = strategies[name].periods.slice(day * slots, (day + 1) * slots);
        const points = rows.map((r, i) => ({ ...r, point: i + 1,
          charge: Number(Number(r.charge_mw).toFixed(6)), discharge: Number(Number(r.discharge_mw).toFixed(6)) }));
        series(box, date + " · 充放功率", points, ["charge", "discharge"], ["充电", "放电"], "MW",
          (r) => "第 " + r.point + " 点");
        grid(box, ["时段", "实价", "外部预测", "充电 MW", "放电 MW", "期末 MWh", "现金流 · 元"],
          points.map((r) => [r.point, fmt(r.price), fmt(r.forecast_price), fmt(r.charge), fmt(r.discharge),
            fmt(r.soc_mwh), fmt(Number(r.cash_flow).toFixed(4))]));
        add(box, "small", "电价单位为元/MWh。现金流扣除磨损和可变运维，调度功率显示到小数点后 6 位。");
      });
    schedule.open = (r) => showDay(r.day_index - 1);
  }
  add(root, "p", report.notice, "biz-footnote");
}

function showBacktest(root, r) {
  const best = r.leaderboard[0];
  metrics(root, [
    ["样本外天数", r.test_days], ["测试点数", fmt(r.test_points)],
    ["最低 MAE · 元/MWh", fmt(best.mae), "ok"], ["该模型区间覆盖率", pct(best.picp_80)],
  ]);
  const info = panel(root, "样本外预测误差");
  add(info, "p", r.test_start + " 至 " + r.test_end + " · 训练窗口 " + r.train_days +
    " 天 · 每天 " + r.slots_per_day + " 点 · 外生列 " + (r.exog_features_used.join("、") || "无"));
  marketNotes(info, r.source);
  for (const warning of r.warnings) add(info, "p", warning, "biz-warn");
  grid(info, ["模型", "MAE ↓", "RMSE", "sMAPE", "MASE", "区间覆盖率", "有效区间点数"],
    r.leaderboard.map((m) => [modelNames[m.model], fmt(m.mae), fmt(m.rmse),
      m.smape == null ? "—" : m.smape + "%", fmt(m.mase), pct(m.picp_80), fmt(m.band_points)]));
  add(info, "small", "按平均绝对误差（MAE）从小到大排列。P10–P90 区间使用此前的样本外残差校准，样本不足时留空。");
  if (r.ridge_fallback_dates.length)
    add(info, "p", "岭回归训练数据不足，以下日期改用昨日同时段预测　" + r.ridge_fallback_dates.join("、"), "biz-warn");
  function chart(box, name, rows) {
    series(box, rows[0].date + " · " + modelNames[name], rows, ["actual", "predicted"],
      ["实价", "预测"], "元/MWh", (row) => "第 " + row.slot + " 点");
  }
  if (r.predictions) {
    const names = Object.fromEntries(Object.keys(r.predictions).map((key) => [key, modelNames[key]]));
    dayBrowser(root, "样本外逐点预测", names, r.storage_model || r.best_model, r.test_start, r.test_days,
      (box, name, i) => {
        const rows = r.predictions[name].slice(i * r.slots_per_day, (i + 1) * r.slots_per_day);
        chart(box, name, rows);
        grid(box, ["时段", "实价", "预测", "预测减实价", "P10", "P50", "P90"],
          rows.map((v) => [v.slot, fmt(v.actual), fmt(v.predicted), fmt((v.predicted - v.actual).toFixed(4)),
            fmt(v.p10), fmt(v.p50), fmt(v.p90)]));
      }, true);
  } else chart(root, r.best_model, r.sample_predictions);
  add(root, "p", r.notice, "biz-footnote");
  if (r.storage) {
    add(root, "h3", "储能回放 · 预先选定" + modelNames[r.storage_model]);
    showStorage(root, r.storage);
  }
}

function showReconciliation(root, report) {
  const s = report.summary;
  const failures = s.mismatch + s.missing_in_statement + s.missing_in_expected;
  const title = !s.passed ? "未通过" : s.partial_checks ? "已核字段通过" : "通过";
  metrics(root, [
    ["对账结论", title, !s.passed ? "bad" : s.partial_checks ? "biz-warn" : "ok"],
    ["待核项 / 总项数", fmt(failures) + " / " + fmt(s.total_items)],
    ["净差额 · 元", fmt(s.net_diff_cny)], ["绝对差额合计 · 元", fmt(s.abs_diff_total_cny)],
  ]);
  const info = panel(root, "账单与重算结果");
  add(info, "p", "账单合计 " + fmt(s.statement_total_cny) + " 元，系统合计 " + fmt(s.expected_total_cny) +
    " 元。账单缺 " + s.missing_in_statement + " 项，系统缺 " + s.missing_in_expected +
    " 项，逐项容差内 " + s.within_tolerance + " 项。");
  if (s.total_within_tolerance === false)
    add(info, "p", "整单净差额 " + s.net_diff_raw + " 元超过容差 " + s.tolerances.total_tol + " 元。", "bad");
  if (s.accounts_over_tolerance)
    add(info, "p", s.accounts_over_tolerance + " 户净差额超过分户容差 " + s.tolerances.account_tol + " 元。", "bad");
  if (s.partial_checks)
    add(info, "p", s.partial_checks + " 项缺少可核对的电量或单价，详见明细。", "biz-warn");
  if (s.tolerances.product_tol != null)
    add(info, "p", "量价验算只计入原表同时提供量、价、金额的行。两侧共验算 " +
      s.product_checked_lines + " 行，" + s.product_mismatch_items + " 项超出 " +
      s.tolerances.product_tol + " 元容差。", s.product_mismatch_items ? "bad" : s.product_checked_lines ? "" : "biz-warn");
  if (report.run_id) add(info, "small", [report.market, report.delivery_date, report.run_id].join(" · "));
  if (report.portfolio_summary) {
    add(info, "small", ["组合应收", report.portfolio_summary.account_count + " 户",
      report.rule_pack.pack_id, report.rule_pack.version, "本地未核验参数"].join(" · "));
  }
  const mismatch = (row) => !["matched", "within_tolerance"].includes(row.status);
  paged(panel(root, "逐项明细 · 账单减系统"),
    ["客户", "科目", "状态", "差额 · 元", "系统金额", "账单金额", "日期", "时段", "源行（系统/账单）", "排查建议"],
    report.items, (row) => [
      row.account_id || "—", row.item_name === row.item_code ? row.item_code : row.item_name + " · " + row.item_code,
      statuses[row.status], fmt(row.amount_diff_raw), fmt(row.expected_amount), fmt(row.statement_amount),
      row.trade_date || "—", row.slot ?? "—",
      (row.expected_row ?? "—") + " / " + (row.statement_row ?? "—"), row.hint,
    ], {
      "仅待核项": mismatch,
      "仅缺项": (r) => r.status.startsWith("missing_"),
      "仅容差内": (r) => r.status === "within_tolerance",
      "量价未核全": (r) => r.unchecked_fields.length > 0,
      ...(s.tolerances.product_tol != null && { "量价验算超差": (r) => r.product_mismatch }),
    });
  if (report.by_account.length)
    paged(panel(root, "分户核对 · 元"),
      ["客户", "分户结论", "净差额", "绝对差额合计", "系统合计", "账单合计", "待核项 / 总项数"], report.by_account,
      (r) => [r.account_id || "未标户号", r.within_tolerance === false ? "分户净差超限" :
        r.failed_items ? "存在待核项" : r.partial_checks ? "已核字段通过" : "通过",
        fmt(r.net_diff_raw), fmt(r.abs_diff_total_raw), fmt(r.expected_total_cny), fmt(r.statement_total_cny),
        r.failed_items + " / " + r.total_items],
      { "仅待核客户": (r) => !r.passed, "仅分户净差超限": (r) => r.within_tolerance === false });
  const effects = report.items.filter((r) => r.status === "mismatch" &&
    r.diagnosis !== "product_mismatch" && r.qty_effect_cny != null);
  if (effects.length)
    paged(panel(root, "超差项归因 · 元"), ["客户", "日期", "时段", "科目", "电量影响", "单价影响", "剩余差额"],
      effects, (r) => [r.account_id || "—", r.trade_date || "—", r.slot || "—", r.item_name,
        fmt(r.qty_effect_cny), fmt(r.price_effect_cny), fmt(r.residual_cny)]);
  add(root, "p", report.notice, "biz-footnote");
}

function showPortfolio(root, report) {
  const s = report.summary;
  metrics(root, [
    ["组合毛利 · 元", fmt(s.gross_margin_cny), Number(s.gross_margin_cny) < 0 ? "bad" : "ok"],
    ["逐户应收 · 元", fmt(s.billed_total_cny)],
    ["负毛利户", s.negative_margin_accounts], ["高偏差户", s.high_deviation_accounts],
  ]);
  const info = panel(root, "客户明细");
  const pack = report.rule_pack;
  add(info, "p", s.account_count + " 户 · " + s.slot_count + " 时段 · " + fmt(s.total_actual_mwh) + " MWh · " +
    (pack.deviation_basis === "slot" ? "逐时段" : "整期") + "考核 · 免考核带 " + pct(pack.deviation_band_ratio));
  if (s.missing_declaration_accounts)
    add(info, "p", s.missing_declaration_accounts + " 户缺少申报曲线，偏差费用待核实。", "biz-warn");
  const fees = report.accounts[0].periods ? { label: "查看分时费用" } : null;
  paged(info, ["客户", "套餐", "用电量 · MWh", "应收 · 元", "批发成本", "偏差考核", "毛利 · 元", "风险"],
    report.accounts, (a) => [
      a.account_id + " · " + a.name, contracts[a.contract_type], fmt(a.actual_mwh), fmt(a.total_revenue_cny),
      fmt(a.wholesale_energy_cost_cny), fmt(a.deviation_penalty_cny), fmt(a.gross_margin_cny),
      a.risk_flags.map((f) => risks[f]).join("、") || "—",
    ], Object.fromEntries(Object.entries(risks).map(([flag, label]) => [label, (a) => a.risk_flags.includes(flag)])), fees);
  if (report.alerts.length)
    paged(panel(root, "需关注的客户"), ["客户", "类型", "说明"], report.alerts,
      (a) => [a.account_id + " · " + a.name, risks[a.type], a.message], {}, fees);
  if (fees) {
    const detail = panel(root, "逐户分时费用");
    add(detail, "p", "金额单位为元。整期考核不分摊到时段。整期考核或缺少申报时，时段考核费和考核后毛利留空。");
    const account = add(add(detail, "div", "", "bar biz-day-picker"), "select");
    account.setAttribute("aria-label", "查看分时费用的客户");
    report.accounts.forEach((r, i) => account.add(new Option(r.account_id + " · " + r.name, i)));
    const content = add(detail, "div");
    account.onchange = () => {
      content.replaceChildren();
      const rows = report.accounts[account.selectedIndex].periods;
      paged(content, ["时段", "类型", "实际 MWh", "申报 MWh", "应收", "考核前毛利", "偏差考核", "考核后毛利"],
        rows, (r) => [r.slot, r.period_type, fmt(r.actual_mwh), fmt(r.declared_mwh), fmt(r.total_revenue_cny),
          fmt(r.margin_before_penalty_cny), fmt(r.deviation_penalty_cny), fmt(r.gross_margin_cny)], {
          "考核前亏损": (r) => Number(r.margin_before_penalty_cny) < 0,
          "产生考核费": (r) => Number(r.deviation_penalty_cny) > 0,
        });
    };
    account.onchange();
    fees.open = (r) => {
      account.selectedIndex = report.accounts.findIndex((a) => a.account_id === r.account_id);
      account.onchange();
      account.focus({ preventScroll: true });
      detail.scrollIntoView({ block: "start" });
    };
  }
  add(root, "p", pack.market + " · " + pack.pack_id + " · " + pack.version + "　" + report.notice, "biz-footnote");
}

export function showResult(root, kind, report) {
  const renderer = { storage: showStorage, backtest: showBacktest, reconcile: showReconciliation, portfolio: showPortfolio };
  renderer[kind](root, report);
}
