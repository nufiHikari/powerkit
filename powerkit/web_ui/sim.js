import { client } from "./api.js";
import { add } from "./table.js";

const DISCLAIMER = "教学仿真，非真实交易或结算依据";
const DRAFT_PREFIX = "powerkit-sim-draft:";

const STAGE_LABELS = {
  locked: "待进行",
  open: "进行中",
  done: "已完成",
};

const SESSION_STATUS = {
  in_progress: "进行中",
  completed: "已完成",
};

const STAGE_TITLES = {
  central: "月度集中竞价",
  rolling: "月度滚动撮合",
  day_ahead: "日前交易",
};

const PERIOD_KEYS = ["peak", "flat", "valley"];
const PERIOD_LABELS = {
  peak: "峰段",
  flat: "平段",
  valley: "谷段",
};

const SIDE_TEXT = {
  sell: "发电侧卖出",
  buy: "售电侧买入",
};

const SHORT_SIDE = {
  sell: "卖出",
  buy: "买入",
};

const CENTRAL_BID_STATUS = {
  active: "待出清",
  filled: "全部成交",
  partial: "部分成交",
  unmatched: "未成交",
  cancelled: "已撤销",
};

const ROLLING_ORDER_STATUS = {
  active: "挂单",
  partial: "部分成交",
  filled: "全部成交",
  cancelled: "已撤销",
};

const SESSION_TABS = [
  ["info", "基础信息"],
  ["tasks", "交易列表"],
  ["central", "月度集中竞价"],
  ["rolling", "月度滚动撮合"],
  ["day_ahead", "日前交易"],
  ["central_result", "出清结果"],
  ["rolling_result", "滚动结果"],
  ["day_ahead_result", "日前结果"],
  ["settlement", "结算报告"],
];

const DEFAULT_POWER_SEGMENTS = {
  coal_1: [
    { start_mw: "0", end_mw: "150", price_yuan_mwh: "240" },
    { start_mw: "150", end_mw: "300", price_yuan_mwh: "300" },
  ],
  wind_1: [{ start_mw: "0", end_mw: "100", price_yuan_mwh: "0" }],
};

const CHART_COLORS = [
  "#4da3ff",
  "#ffc369",
  "#4fd1a5",
  "#ff8787",
  "#c084fc",
  "#38bdf8",
];

const ui = {
  root: null,
  back: null,
  screen: "home",
  sessionId: "",
  tab: "tasks",
  busy: false,
  loading: false,
  tickInFlight: false,
  error: "",
  scenarios: [],
  sessions: [],
  selectedNodes: {},
  session: null,
  assets: null,
  market: null,
  central: null,
  rolling: null,
  dayAhead: null,
  settlement: null,
  // Central page UI & draft state
  centralState: {},
  centralRecordTab: "declarations",
  centralResultPeriod: "peak",
  // Rolling page UI & draft state
  rollingState: {},
  rollingRecordTab: "declarations",
  autoRefresh: true,
  lastTickLabel: "尚未推进",
  showDecomp: false,
  // Day-ahead page UI & draft state
  daState: {},
  // Settlement report tabs
  settlementReportTab: "monthly",
  settlementHourlyScope: "total",
};

let reqSeq = 0;
let rollingTimer = null;
let activeObservers = [];

function disconnectObservers() {
  for (const obs of activeObservers) {
    try {
      obs.disconnect();
    } catch {
      // ignore
    }
  }
  activeObservers = [];
}

function isReadonly() {
  return Boolean(
    ui.session?.status === "completed" || ui.session?.readonly === true,
  );
}

function draftKey(sessionId, stage) {
  return DRAFT_PREFIX + sessionId + ":" + stage;
}

function loadDraft(sessionId, stage) {
  if (!sessionId) return null;
  try {
    const raw = window.localStorage.getItem(draftKey(sessionId, stage));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

function saveDraft(sessionId, stage, payload) {
  if (!sessionId || isReadonly()) return;
  try {
    window.localStorage.setItem(
      draftKey(sessionId, stage),
      JSON.stringify(payload),
    );
  } catch {
    // ignore localStorage quota or sandbox errors
  }
}

function clearDraft(sessionId, stage) {
  if (!sessionId) return;
  try {
    window.localStorage.removeItem(draftKey(sessionId, stage));
  } catch {
    // ignore
  }
}

function clearAllDrafts(sessionId) {
  for (const stage of ["central", "rolling", "day_ahead"]) {
    clearDraft(sessionId, stage);
  }
}

function stopRollingTimer() {
  if (rollingTimer !== null) {
    clearInterval(rollingTimer);
    rollingTimer = null;
  }
}

function shouldRunRollingAutoTick() {
  return Boolean(
    ui.root &&
      !ui.root.hidden &&
      ui.root.isConnected &&
      ui.screen === "session" &&
      ui.tab === "rolling" &&
      ui.autoRefresh &&
      !isReadonly() &&
      ui.rolling?.status === "open",
  );
}

function syncRollingTimer() {
  if (!shouldRunRollingAutoTick()) {
    stopRollingTimer();
    return;
  }
  if (rollingTimer !== null) return;
  rollingTimer = setInterval(async () => {
    if (!shouldRunRollingAutoTick()) {
      stopRollingTimer();
      return;
    }
    if (ui.busy || ui.tickInFlight || !ui.sessionId) return;
    const sid = ui.sessionId;
    ui.tickInFlight = true;
    try {
      const api = client();
      const rolling = await api.simRollingTick(sid);
      if (ui.sessionId === sid && ui.tab === "rolling") {
        ui.rolling = rolling;
        ui.lastTickLabel = "第 " + rolling.step + " 轮自动更新";
        ui.error = "";
        paint();
      }
    } catch (e) {
      // 避免死循环重试且不覆盖当前表单
      ui.autoRefresh = false;
      stopRollingTimer();
      if (ui.sessionId === sid) {
        ui.error = e?.message || String(e);
        paint();
      }
    } finally {
      ui.tickInFlight = false;
    }
  }, 4000);
}

function btn(parent, label, onClick, cls = "", disabled = false) {
  const b = add(parent, "button", label, cls);
  b.type = "button";
  b.disabled = Boolean(disabled);
  b.onclick = onClick;
  return b;
}

function badge(parent, status, text) {
  return add(
    parent,
    "span",
    text ?? STAGE_LABELS[status] ?? status,
    "sim-badge " + status,
  );
}

function signedClass(val) {
  const num = Number(val);
  if (!Number.isFinite(num) || num === 0) return "";
  return num > 0 ? "is-positive" : "is-negative";
}

function cards(parent, items, opts = {}) {
  const gridCls = opts.hero ? "sim-cards sim-hero-cards" : "sim-cards";
  const grid = add(parent, "div", "", gridCls);
  for (const entry of items) {
    const [label, val, unit, itemOpts] = entry;
    const tone = itemOpts?.tone || opts.tone || "";
    const card = add(grid, "div", "", tone ? "sim-card " + tone : "sim-card");
    add(card, "small", unit ? label + " · " + unit : label);
    const valCls = itemOpts?.signed ? signedClass(val) : "";
    add(card, "b", String(val ?? "—"), valCls);
  }
  return grid;
}

function pageHead(parent, eyebrow, title, desc, rightFn) {
  const head = add(parent, "header", "", "sim-page-head");
  const mainBox = add(head, "div", "", "sim-page-head-main");
  if (eyebrow) add(mainBox, "span", eyebrow, "sim-eyebrow");
  add(mainBox, "h3", title, "sim-page-title");
  if (desc) add(mainBox, "p", desc, "sim-page-desc");
  if (rightFn) {
    const rightBox = add(head, "div", "", "sim-page-head-actions");
    rightFn(rightBox);
  }
  return head;
}

function panelBox(parent, variant, title, sub, rightFn) {
  const cls = variant
    ? "sim-panel sim-panel-accent " + variant
    : "sim-panel";
  const panel = add(parent, "section", "", cls);
  if (title || sub || rightFn) {
    const head = add(panel, "div", "", "sim-panel-head");
    const left = add(head, "div", "", "sim-panel-head-left");
    if (title) add(left, "h3", title, "sim-panel-title");
    if (sub) add(left, "p", sub, "sim-panel-sub");
    if (rightFn) {
      const right = add(head, "div", "", "sim-panel-head-right");
      rightFn(right);
    }
  }
  return panel;
}

function sectionBlock(parent, title, extraCls = "") {
  const cls = extraCls ? "sim-section-block " + extraCls : "sim-section-block";
  const block = add(parent, "div", "", cls);
  if (title) add(block, "h4", title, "sim-section-title");
  return block;
}

function stageStatusMap(sess) {
  const map = {};
  for (const st of sess?.stages || []) {
    map[st.stage] = st.status;
  }
  return map;
}

function navButton(parent, label, onClick, isActive, dotClass = "") {
  const b = btn(parent, label, onClick, isActive ? "active" : "", ui.busy);
  if (dotClass) {
    const dot = add(b, "span", "", "sim-nav-dot " + dotClass);
    dot.setAttribute("aria-hidden", "true");
  }
  return b;
}

function subTabs(parent, items, current, onSelect) {
  const bar = add(parent, "div", "", "sim-tabs");
  for (const [key, label] of items) {
    btn(
      bar,
      label,
      () => onSelect(key),
      current === key ? "active" : "",
      ui.busy,
    );
  }
  return bar;
}

function actionTable(parent, headers, rows, actions, scrollCls = "sim-scroll") {
  const wrap = add(parent, "div", "", scrollCls);
  const t = add(wrap, "table");
  const head = t.createTHead().insertRow();
  for (const h of headers) add(head, "th", h);
  const body = t.createTBody();
  rows.forEach((cells, i) => {
    const tr = body.insertRow();
    for (const cell of cells) add(tr, "td", String(cell ?? "—"));
    if (actions) {
      const td = add(tr, "td");
      const list = actions[i] || [];
      if (!list.length) {
        td.textContent = "—";
      } else {
        for (const [label, handler, disabled, btnCls] of list) {
          btn(
            td,
            label,
            handler,
            btnCls ?? "sim-btn-secondary",
            Boolean(disabled) || ui.busy,
          );
        }
      }
    }
  });
  if (!rows.length) add(wrap, "p", "暂无记录", "sim-muted");
  return body;
}

function sumDecimals(values) {
  if (!Array.isArray(values) || !values.length) return "0";
  let scale = 0;
  const parts = values.map((raw) => {
    const s = String(raw ?? "0").trim();
    if (!/^[-+]?\d+(?:\.\d+)?$/.test(s)) return ["0", ""];
    const dot = s.indexOf(".");
    if (dot < 0) return [s, ""];
    const frac = s.slice(dot + 1).replace(/0+$/, "");
    if (frac.length > scale) scale = frac.length;
    return [s.slice(0, dot), frac];
  });
  let total = 0n;
  for (const [intPart, fracPart] of parts) {
    const sign = intPart.startsWith("-") ? -1n : 1n;
    const digits = intPart.replace(/^[+-]/, "") || "0";
    const padded = digits + fracPart.padEnd(scale, "0");
    total += sign * BigInt(padded);
  }
  if (scale === 0) return total.toString();
  const neg = total < 0n ? "-" : "";
  const absStr = (total < 0n ? -total : total)
    .toString()
    .padStart(scale + 1, "0");
  const whole = absStr.slice(0, -scale);
  const frac = absStr.slice(-scale).replace(/0+$/, "");
  return frac ? neg + whole + "." + frac : neg + whole;
}

function sumSlotMwh96(mwArray) {
  if (!Array.isArray(mwArray) || !mwArray.length) return "0";
  // sum(MW) * 0.25
  const sumMw = Number(sumDecimals(mwArray));
  if (!Number.isFinite(sumMw)) return "0";
  return String(Math.round(sumMw * 250) / 1000);
}

// ---------------------------------------------------------------------------
// Canvas Charts (Pure DOM Canvas 2D)
// ---------------------------------------------------------------------------

function attachResponsiveCanvas(parent, title, drawFn) {
  const box = add(parent, "div", "", "sim-chart-box");
  if (title) add(box, "h4", title);
  const canvas = add(box, "canvas", "", "sim-canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) return box;

  const renderCanvas = () => {
    const w = Math.max(320, canvas.clientWidth || 720);
    const h = Math.max(180, canvas.clientHeight || 230);
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.font = "12px system-ui, sans-serif";
    drawFn(ctx, w, h);
  };

  if (typeof ResizeObserver === "function") {
    const obs = new ResizeObserver(() => renderCanvas());
    obs.observe(canvas);
    activeObservers.push(obs);
  }
  requestAnimationFrame(renderCanvas);
  return box;
}

function drawLineChart96(parent, title, labels, seriesList, unitText = "") {
  attachResponsiveCanvas(parent, title, (ctx, w, h) => {
    const validSeries = (seriesList || []).filter(
      (s) => Array.isArray(s.values) && s.values.length > 0,
    );
    if (!validSeries.length) {
      ctx.fillStyle = "#93a4c3";
      ctx.fillText("暂无曲线数据", 20, h / 2);
      return;
    }

    const padL = 56;
    const padR = 18;
    const padT = 28;
    const padB = 26;
    const plotW = Math.max(60, w - padL - padR);
    const plotH = Math.max(60, h - padT - padB);

    const nums = [];
    for (const s of validSeries) {
      for (const raw of s.values) {
        const v = Number(raw);
        if (Number.isFinite(v)) nums.push(v);
      }
    }
    let minV = nums.length ? Math.min(0, ...nums) : 0;
    let maxV = nums.length ? Math.max(...nums) : 1;
    if (maxV === minV) maxV = minV + 1;

    const n = Math.max(...validSeries.map((s) => s.values.length));
    const xAt = (i) => padL + (n <= 1 ? plotW / 2 : (i / (n - 1)) * plotW);
    const yAt = (v) => padT + ((maxV - v) / (maxV - minV)) * plotH;

    // Legend
    let lx = padL;
    validSeries.forEach((s, idx) => {
      const color = s.color || CHART_COLORS[idx % CHART_COLORS.length];
      ctx.fillStyle = color;
      const text = "● " + s.label + (unitText ? " (" + unitText + ")" : "");
      ctx.fillText(text, lx, 16);
      lx += ctx.measureText(text).width + 16;
    });

    // Grid lines
    for (const frac of [0, 0.5, 1]) {
      const val = minV + (maxV - minV) * frac;
      const yy = yAt(val);
      ctx.fillStyle = "#243553";
      ctx.fillRect(padL, yy, plotW, 1);
      ctx.fillStyle = "#93a4c3";
      ctx.fillText(String(Math.round(val * 100) / 100), 4, yy + 4);
    }

    // X labels
    ctx.fillStyle = "#93a4c3";
    const stepIdx = Math.max(1, Math.floor(n / 8));
    for (let i = 0; i < n; i += stepIdx) {
      const lbl = (labels && labels[i]) || String(i + 1);
      ctx.fillText(lbl, xAt(i) - 14, h - 7);
    }

    // Polylines
    validSeries.forEach((s, idx) => {
      const color = s.color || CHART_COLORS[idx % CHART_COLORS.length];
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      let started = false;
      s.values.forEach((raw, i) => {
        const v = Number(raw);
        if (!Number.isFinite(v)) return;
        const px = xAt(i);
        const py = yAt(v);
        if (!started) {
          ctx.moveTo(px, py);
          started = true;
        } else {
          ctx.lineTo(px, py);
        }
      });
      ctx.stroke();
    });
  });
}

function drawRollingMarketChart(parent, title, chartObj) {
  attachResponsiveCanvas(parent, title, (ctx, w, h) => {
    const labels = chartObj?.labels || ["初始"];
    const prices = chartObj?.avg_price_yuan_mwh || [null];
    const volumes = (chartObj?.volume_mwh || ["0"]).map((v) => Number(v) || 0);
    const n = labels.length;

    const padL = 56;
    const padR = 56;
    const padT = 28;
    const padB = 26;
    const plotW = Math.max(60, w - padL - padR);
    const plotH = Math.max(60, h - padT - padB);

    const maxVol = Math.max(1, ...volumes);
    const validPrices = prices
      .filter((p) => p !== null && p !== undefined)
      .map((p) => Number(p))
      .filter((p) => Number.isFinite(p));
    let minP = validPrices.length ? Math.min(...validPrices) * 0.95 : 0;
    let maxP = validPrices.length ? Math.max(...validPrices) * 1.05 : 500;
    if (maxP <= minP) maxP = minP + 10;

    ctx.fillStyle = "#4fd1a5";
    ctx.fillText("■ 成交量 (MWh)", padL, 16);
    ctx.fillStyle = "#ffc369";
    ctx.fillText("● 成交均价 (元/MWh)", padL + 125, 16);

    for (const frac of [0, 0.5, 1]) {
      const yy = padT + (1 - frac) * plotH;
      ctx.fillStyle = "#243553";
      ctx.fillRect(padL, yy, plotW, 1);
      ctx.fillStyle = "#93a4c3";
      const pVal = minP + (maxP - minP) * frac;
      ctx.fillText(String(Math.round(pVal)), 6, yy + 4);
      const vVal = maxVol * frac;
      ctx.fillText(String(Math.round(vVal)), w - padR + 6, yy + 4);
    }

    const colW = plotW / Math.max(1, n);
    const xCenter = (i) => padL + (i + 0.5) * colW;

    // Volume bars
    volumes.forEach((vol, i) => {
      if (vol <= 0) return;
      const barH = (vol / maxVol) * plotH;
      const barW = Math.min(34, colW * 0.55);
      ctx.fillStyle = "#4fd1a555";
      ctx.fillRect(xCenter(i) - barW / 2, padT + plotH - barH, barW, barH);
    });

    // Avg price polyline
    ctx.strokeStyle = "#ffc369";
    ctx.lineWidth = 2;
    ctx.beginPath();
    let started = false;
    prices.forEach((raw, i) => {
      if (raw === null || raw === undefined) return;
      const p = Number(raw);
      if (!Number.isFinite(p)) return;
      const px = xCenter(i);
      const py = padT + ((maxP - p) / (maxP - minP)) * plotH;
      if (!started) {
        ctx.moveTo(px, py);
        started = true;
      } else {
        ctx.lineTo(px, py);
      }
    });
    ctx.stroke();

    prices.forEach((raw, i) => {
      if (raw === null || raw === undefined) return;
      const p = Number(raw);
      if (!Number.isFinite(p)) return;
      const px = xCenter(i);
      const py = padT + ((maxP - p) / (maxP - minP)) * plotH;
      ctx.fillStyle = "#ffc369";
      ctx.beginPath();
      ctx.arc(px, py, 3.5, 0, Math.PI * 2);
      ctx.fill();
    });

    // X labels
    ctx.fillStyle = "#93a4c3";
    const xStep = Math.max(1, Math.ceil(n / 8));
    for (let i = 0; i < n; i += xStep) {
      ctx.fillText(labels[i] || "", xCenter(i) - 14, h - 7);
    }

    if (!validPrices.length && volumes.every((v) => v === 0)) {
      ctx.fillStyle = "#93a4c3";
      ctx.fillText("当前暂无成交记录（下单成交或推进轮次后自动绘制）", padL + 16, padT + plotH / 2);
    }
  });
}

function drawSupplyDemandChart(parent, title, supplyCurve, demandCurve, clearingPrice) {
  attachResponsiveCanvas(parent, title, (ctx, w, h) => {
    const sup = supplyCurve || [];
    const dem = demandCurve || [];
    if (!sup.length && !dem.length) {
      ctx.fillStyle = "#93a4c3";
      ctx.fillText("暂无供需曲线数据", 20, h / 2);
      return;
    }

    const padL = 56;
    const padR = 24;
    const padT = 28;
    const padB = 26;
    const plotW = Math.max(60, w - padL - padR);
    const plotH = Math.max(60, h - padT - padB);

    const maxX = Math.max(
      1,
      ...sup.map((x) => Number(x.cumulative_mwh) || 0),
      ...dem.map((x) => Number(x.cumulative_mwh) || 0),
    );
    const allPrices = [
      ...sup.map((x) => Number(x.price_yuan_mwh) || 0),
      ...dem.map((x) => Number(x.price_yuan_mwh) || 0),
    ];
    const minY = 0;
    const maxY = Math.max(100, ...allPrices) * 1.08;

    const xAt = (q) => padL + (q / maxX) * plotW;
    const yAt = (p) => padT + ((maxY - p) / (maxY - minY)) * plotH;

    ctx.fillStyle = "#4da3ff";
    ctx.fillText("● 供给曲线", padL, 16);
    ctx.fillStyle = "#ff8787";
    ctx.fillText("● 需求曲线", padL + 95, 16);
    if (clearingPrice != null) {
      ctx.fillStyle = "#4fd1a5";
      ctx.fillText("— 统一出清价 " + clearingPrice + " 元/MWh", padL + 190, 16);
    }

    for (const frac of [0, 0.5, 1]) {
      const pVal = minY + (maxY - minY) * frac;
      const yy = yAt(pVal);
      ctx.fillStyle = "#243553";
      ctx.fillRect(padL, yy, plotW, 1);
      ctx.fillStyle = "#93a4c3";
      ctx.fillText(String(Math.round(pVal)), 6, yy + 4);
    }

    const drawStep = (curve, color) => {
      if (!curve.length) return;
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      let prevCum = 0;
      curve.forEach((pt, idx) => {
        const p = Number(pt.price_yuan_mwh) || 0;
        const cum = Number(pt.cumulative_mwh) || 0;
        if (idx === 0) {
          ctx.moveTo(xAt(0), yAt(p));
        } else {
          ctx.lineTo(xAt(prevCum), yAt(p));
        }
        ctx.lineTo(xAt(cum), yAt(p));
        prevCum = cum;
      });
      ctx.stroke();
    };

    drawStep(sup, "#4da3ff");
    drawStep(dem, "#ff8787");

    if (clearingPrice != null && Number.isFinite(Number(clearingPrice))) {
      const cy = yAt(Number(clearingPrice));
      ctx.strokeStyle = "#4fd1a5";
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(padL, cy);
      ctx.lineTo(padL + plotW, cy);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    ctx.fillStyle = "#93a4c3";
    for (const frac of [0, 0.5, 1]) {
      const qVal = Math.round(maxX * frac);
      ctx.fillText(qVal + " MWh", xAt(qVal) - 18, h - 7);
    }
  });
}

// ---------------------------------------------------------------------------
// Form & Draft State Initialization
// ---------------------------------------------------------------------------

function ensureCentralState(sessionId, data) {
  const assets = data?.assets || [];
  if (!assets.length) return null;
  let st = ui.centralState[sessionId];
  if (!st) {
    const draft = loadDraft(sessionId, "central");
    const grid = {};
    for (const a of assets) {
      grid[a.asset_id] = {};
      for (const p of PERIOD_KEYS) {
        const savedSegs = draft?.grid?.[a.asset_id]?.[p];
        grid[a.asset_id][p] = [0, 1, 2].map((idx) => ({
          quantity_mwh: String(savedSegs?.[idx]?.quantity_mwh ?? ""),
          price_yuan_mwh: String(savedSegs?.[idx]?.price_yuan_mwh ?? ""),
        }));
      }
    }
    const firstAid = assets[0].asset_id;
    st = {
      selectedAsset:
        draft?.selectedAsset && grid[draft.selectedAsset]
          ? draft.selectedAsset
          : firstAid,
      selectedPeriod: PERIOD_KEYS.includes(draft?.selectedPeriod)
        ? draft.selectedPeriod
        : "peak",
      grid,
    };
    ui.centralState[sessionId] = st;
  } else {
    for (const a of assets) {
      if (!st.grid[a.asset_id]) {
        st.grid[a.asset_id] = {};
        for (const p of PERIOD_KEYS) {
          st.grid[a.asset_id][p] = [0, 1, 2].map(() => ({
            quantity_mwh: "",
            price_yuan_mwh: "",
          }));
        }
      }
    }
    if (!st.grid[st.selectedAsset]) st.selectedAsset = assets[0].asset_id;
  }
  return st;
}

function ensureRollingState(sessionId, data) {
  const assets = data?.assets || [];
  if (!assets.length) return null;
  const defDir = data?.default_direction || (data?.role === "seller" ? "buy" : "sell");
  let st = ui.rollingState[sessionId];
  if (!st) {
    const draft = loadDraft(sessionId, "rolling");
    const rows = {};
    for (const a of assets) {
      rows[a.asset_id] = {};
      for (const p of PERIOD_KEYS) {
        const saved = draft?.rows?.[a.asset_id]?.[p];
        rows[a.asset_id][p] = {
          direction:
            saved?.direction === "buy" || saved?.direction === "sell"
              ? saved.direction
              : defDir,
          quantity_mwh: String(saved?.quantity_mwh ?? ""),
          price_yuan_mwh: String(saved?.price_yuan_mwh ?? ""),
        };
      }
    }
    const firstAid = assets[0].asset_id;
    st = {
      selectedAsset:
        draft?.selectedAsset && rows[draft.selectedAsset]
          ? draft.selectedAsset
          : firstAid,
      selectedPeriod: PERIOD_KEYS.includes(draft?.selectedPeriod)
        ? draft.selectedPeriod
        : "peak",
      rows,
    };
    ui.rollingState[sessionId] = st;
  } else {
    for (const a of assets) {
      if (!st.rows[a.asset_id]) {
        st.rows[a.asset_id] = {};
        for (const p of PERIOD_KEYS) {
          st.rows[a.asset_id][p] = {
            direction: defDir,
            quantity_mwh: "",
            price_yuan_mwh: "",
          };
        }
      }
    }
    if (!st.rows[st.selectedAsset]) st.selectedAsset = assets[0].asset_id;
  }
  return st;
}

function cloneSegments(segs) {
  return (segs || []).map((s) => ({
    start_mw: String(s.start_mw ?? ""),
    end_mw: String(s.end_mw ?? ""),
    price_yuan_mwh: String(s.price_yuan_mwh ?? ""),
  }));
}

function defaultUnitSegments(unit) {
  const preset = DEFAULT_POWER_SEGMENTS[unit.asset_id];
  if (preset) return cloneSegments(preset);
  return [
    {
      start_mw: "0",
      end_mw: String(unit.capacity_mw ?? "100"),
      price_yuan_mwh: "280",
    },
  ];
}

function ensureDayAheadState(sessionId, da, forceFromSubmission = false) {
  if (!da || !sessionId) return null;
  let st = ui.daState[sessionId];
  const draft = !forceFromSubmission && da.status === "open"
    ? loadDraft(sessionId, "day_ahead")
    : null;

  if (da.role === "power") {
    const units = da.requirements?.units || [];
    if (!units.length) return null;
    const subMap = {};
    for (const item of da.submission?.units || []) {
      subMap[item.asset_id] = item.segments || [];
    }
    if (!st || forceFromSubmission || da.status === "done") {
      const powerUnits = {};
      for (const u of units) {
        const draftSegs = draft?.powerUnits?.[u.asset_id];
        if (Array.isArray(draftSegs) && draftSegs.length) {
          powerUnits[u.asset_id] = cloneSegments(draftSegs);
        } else if (subMap[u.asset_id]) {
          powerUnits[u.asset_id] = cloneSegments(subMap[u.asset_id]);
        } else {
          powerUnits[u.asset_id] = defaultUnitSegments(u);
        }
      }
      st = {
        selectedUnit:
          draft?.selectedUnit && powerUnits[draft.selectedUnit]
            ? draft.selectedUnit
            : st?.selectedUnit && powerUnits[st.selectedUnit]
              ? st.selectedUnit
              : units[0].asset_id,
        powerUnits,
      };
      ui.daState[sessionId] = st;
    }
    return st;
  }

  // seller
  const customers = da.requirements?.customers || [];
  if (!customers.length) return null;
  const subCustMap = {};
  for (const item of da.submission?.customers || []) {
    subCustMap[item.asset_id] = item.load_96_mw || [];
  }
  if (!st || forceFromSubmission || da.status === "done") {
    const sellerCustomers = {};
    for (const c of customers) {
      const draftArr = draft?.sellerCustomers?.[c.asset_id];
      const source =
        Array.isArray(draftArr) && draftArr.length === 96
          ? draftArr
          : subCustMap[c.asset_id] ||
            c.typical_load_96_mw ||
            Array.from({ length: 96 }, () => "0");
      sellerCustomers[c.asset_id] = Array.from({ length: 96 }, (_, idx) =>
        String(source[idx] ?? "0"),
      );
    }
    st = {
      selectedCustomer:
        draft?.selectedCustomer && sellerCustomers[draft.selectedCustomer]
          ? draft.selectedCustomer
          : st?.selectedCustomer && sellerCustomers[st.selectedCustomer]
            ? st.selectedCustomer
            : customers[0].asset_id,
      sellerCustomers,
    };
    ui.daState[sessionId] = st;
  }
  return st;
}

// ---------------------------------------------------------------------------
// Data Fetching & Task Runner
// ---------------------------------------------------------------------------

function resetSessionViews() {
  stopRollingTimer();
  ui.assets = null;
  ui.market = null;
  ui.central = null;
  ui.rolling = null;
  ui.dayAhead = null;
  ui.settlement = null;
  ui.lastTickLabel = "尚未推进";
  ui.showDecomp = false;
  ui.settlementHourlyScope = "total";
}

async function fetchHome(api) {
  const [sc, ss] = await Promise.all([api.scenarios(), api.simSessions()]);
  ui.scenarios = sc.items || [];
  ui.sessions = ss.items || [];
}

async function fetchSessionAndTab(api, sessionId, tab, forceSyncDa = false) {
  if (tab === "info") {
    const [sess, assets, market] = await Promise.all([
      api.simSession(sessionId),
      api.simAssets(sessionId),
      api.simMarket(sessionId),
    ]);
    ui.session = sess;
    ui.assets = assets;
    ui.market = market;
  } else if (tab === "tasks") {
    ui.session = await api.simSession(sessionId);
  } else if (tab === "central" || tab === "central_result") {
    const [sess, central] = await Promise.all([
      api.simSession(sessionId),
      api.simCentral(sessionId),
    ]);
    ui.session = sess;
    ui.central = central;
  } else if (tab === "rolling" || tab === "rolling_result") {
    const [sess, rolling] = await Promise.all([
      api.simSession(sessionId),
      api.simRolling(sessionId),
    ]);
    ui.session = sess;
    ui.rolling = rolling;
  } else if (tab === "day_ahead" || tab === "day_ahead_result") {
    const [sess, da] = await Promise.all([
      api.simSession(sessionId),
      api.simDayAhead(sessionId),
    ]);
    ui.session = sess;
    ui.dayAhead = da;
    ensureDayAheadState(sessionId, da, forceSyncDa);
  } else if (tab === "settlement") {
    const sess = await api.simSession(sessionId);
    ui.session = sess;
    ui.settlement = sess.settlement_ready
      ? await api.simSettlement(sessionId)
      : null;
  }

  if (ui.session?.status === "completed") {
    clearAllDrafts(sessionId);
  }
}

async function runTask(work, isLoad = false) {
  const seq = ++reqSeq;
  ui.busy = true;
  ui.loading = isLoad;
  ui.error = "";
  paint();
  try {
    await work(client());
  } catch (e) {
    if (seq === reqSeq) ui.error = e?.message || String(e);
  } finally {
    if (seq === reqSeq) {
      ui.busy = false;
      ui.loading = false;
      paint();
    }
  }
}

function goHome() {
  stopRollingTimer();
  ui.screen = "home";
  runTask((api) => fetchHome(api), true);
}

function startSession(scenarioId, role, nodeCount) {
  stopRollingTimer();
  runTask(async (api) => {
    const sess = await api.simStart(scenarioId, role, Number(nodeCount || 2));
    resetSessionViews();
    ui.session = sess;
    ui.sessionId = sess.session_id;
    ui.screen = "session";
    ui.tab = "tasks";
  }, true);
}

function openSession(sessionId, tab = "tasks") {
  stopRollingTimer();
  if (ui.sessionId !== sessionId) resetSessionViews();
  ui.sessionId = sessionId;
  ui.screen = "session";
  ui.tab = tab;
  runTask((api) => fetchSessionAndTab(api, sessionId, tab), true);
}

function switchTab(tab) {
  if (tab !== "rolling") stopRollingTimer();
  ui.tab = tab;
  runTask((api) => fetchSessionAndTab(api, ui.sessionId, tab), true);
}

function renderMethodology(parent, items) {
  if (!Array.isArray(items) || !items.length) return;
  const box = add(parent, "div", "", "sim-note");
  add(box, "h4", "测算规则与口径说明");
  const ul = add(box, "ul");
  for (const line of items) add(ul, "li", line);
}

// ---------------------------------------------------------------------------
// Screen: Home (我的仿真)
// ---------------------------------------------------------------------------

function renderHome(main) {
  pageHead(
    main,
    "训练入口",
    "我的仿真",
    "新建训练，或从历史记录继续上次的交易。" +
      DISCLAIMER +
      "。",
  );

  const stepsStrip = add(main, "div", "", "sim-home-steps");
  for (const [num, title, desc] of [
    ["1", "选场景与节点数", "确认交易月份、96 点粒度与 1–5 节点网络规模"],
    ["2", "选角色开始", "按发电企业或售电企业身份进入三阶段仿真"],
    ["3", "复盘交易结果", "查看各阶段成交明细与最终结算报表"],
  ]) {
    const item = add(stepsStrip, "div", "", "sim-home-step");
    add(item, "span", num, "sim-home-step-num");
    const txt = add(item, "div");
    add(txt, "strong", title);
    add(txt, "span", desc);
  }

  if (ui.loading && !ui.scenarios.length) {
    add(main, "p", "正在加载仿真场景…", "sim-muted");
  }

  for (const sc of ui.scenarios) {
    const panel = panelBox(
      main,
      "sim-panel-form",
      sc.title,
      sc.description,
    );

    const minN = sc.min_nodes ?? 1;
    const maxN = sc.max_nodes ?? 5;
    const defN = sc.default_nodes ?? 2;
    if (!ui.selectedNodes[sc.scenario_id]) {
      ui.selectedNodes[sc.scenario_id] = defN;
    }

    const cfgRow = add(panel, "div", "", "sim-config-bar");
    add(
      cfgRow,
      "span",
      "交易月份：" +
        sc.month +
        "　·　折算天数：" +
        sc.days +
        " 天　·　96 点（15 分钟）粒度",
      "sim-muted",
    );

    const nodeLabel = add(cfgRow, "label", "电网节点数：", "sim-inline-label");
    const nodeSelect = add(nodeLabel, "select");
    nodeSelect.name = "node_count";
    for (let n = minN; n <= maxN; n++) {
      const opt = new Option(
        n + " 节点（" + ["A", "B", "C", "D", "E"].slice(0, n).join("/") + "）",
        String(n),
      );
      nodeSelect.add(opt);
    }
    nodeSelect.value = String(ui.selectedNodes[sc.scenario_id]);
    nodeSelect.disabled = ui.busy;
    nodeSelect.onchange = () => {
      ui.selectedNodes[sc.scenario_id] = Number(nodeSelect.value);
    };

    const roleGrid = add(panel, "div", "", "sim-grid");
    for (const r of sc.roles || []) {
      const roleCls =
        r.role === "seller"
          ? "sim-role-card role-seller"
          : "sim-role-card role-power";
      const box = add(roleGrid, "div", "", roleCls);
      const roleHead = add(box, "div", "", "sim-actions");
      add(roleHead, "h4", r.label);
      add(
        roleHead,
        "span",
        r.tag,
        "sim-role-pill " + (r.role === "seller" ? "role-seller" : "role-power"),
      );
      add(box, "p", r.description);
      add(box, "small", r.summary);
      const actions = add(box, "div", "", "sim-actions");
      const btnText =
        r.role === "power"
          ? "以发电企业开始"
          : r.role === "seller"
            ? "以售电企业开始"
            : "以" + r.label + "开始";
      btn(
        actions,
        btnText,
        () =>
          startSession(
            sc.scenario_id,
            r.role,
            ui.selectedNodes[sc.scenario_id] || defN,
          ),
        "primary",
        ui.busy,
      );
    }
  }

  const hist = panelBox(
    main,
    "sim-panel-records",
    "我的仿真记录",
    "点击任意场次继续训练或进入只读结算复盘",
    (right) => {
      btn(right, "刷新", () => goHome(), "sim-btn-secondary", ui.busy);
    },
  );

  const wrap = add(hist, "div", "", "sim-scroll");
  const tbl = add(wrap, "table");
  const theadRow = tbl.createTHead().insertRow();
  for (const h of [
    "场景",
    "角色",
    "节点数",
    "场次序号",
    "状态",
    "当前阶段",
    "合约电量 MWh",
    "创建时间",
  ]) {
    add(theadRow, "th", h);
  }
  const tbody = tbl.createTBody();
  ui.sessions.forEach((s) => {
    const tr = tbody.insertRow();
    tr.tabIndex = 0;
    tr.onclick = () => {
      if (!ui.busy) {
        openSession(
          s.session_id,
          s.status === "completed" ? "settlement" : "tasks",
        );
      }
    };
    tr.onkeydown = (e) => {
      if (e.key === "Enter" && !ui.busy) {
        openSession(
          s.session_id,
          s.status === "completed" ? "settlement" : "tasks",
        );
      }
    };
    add(tr, "td", s.scenario_title);
    const roleTd = add(tr, "td");
    add(
      roleTd,
      "span",
      s.role_label,
      "sim-role-pill " + (s.role === "seller" ? "role-seller" : "role-power"),
    );
    add(
      tr,
      "td",
      (s.node_count ?? 2) +
        " 节点" +
        (Array.isArray(s.node_ids) ? " (" + s.node_ids.join("/") + ")" : ""),
    );
    add(tr, "td", "第 " + s.attempt_no + " 次");
    const statusTd = add(tr, "td");
    badge(
      statusTd,
      s.status === "completed" ? "done" : "open",
      s.status === "completed"
        ? "已完成（只读历史）"
        : SESSION_STATUS[s.status] || s.status,
    );
    add(
      tr,
      "td",
      s.current_stage
        ? STAGE_TITLES[s.current_stage] || s.current_stage
        : "全部完成",
    );
    add(tr, "td", String(s.contract?.quantity_mwh ?? "0"));
    add(tr, "td", s.created_at);
  });
  if (!ui.sessions.length) {
    add(wrap, "p", "暂无记录", "sim-muted");
  }
}

// ---------------------------------------------------------------------------
// Tab: 基础信息 (info)
// ---------------------------------------------------------------------------

// Keep the original inputs mounted when changing the visible range.
function rangePicker(parent, apply) {
  const group = add(parent, "div", "", "sim-ranges");
  group.setAttribute("role", "group");
  group.setAttribute("aria-label", "显示时段");
  for (const [label, start, end] of [
    ["全天", 0, 96],
    ["00–06 时", 0, 24],
    ["06–12 时", 24, 48],
    ["12–18 时", 48, 72],
    ["18–24 时", 72, 96],
  ]) {
    const control = btn(group, label, () => {
      for (const item of group.children)
        item.setAttribute("aria-pressed", String(item === control));
      apply(start, end);
    });
    control.setAttribute("aria-pressed", String(end - start === 96));
  }
}

function renderWide96Table(parent, labels, seriesRows) {
  const headers = ["项目 / 时段", ...labels];
  const rows = seriesRows.map(([title, arr]) => [
    title,
    ...labels.map((_, idx) => (arr && arr[idx] != null ? arr[idx] : "—")),
  ]);
  const output = add(parent, "div");
  const draw = (start, end) => {
    output.replaceChildren();
    const slice = ([title, ...values]) => [title, ...values.slice(start, end)];
    actionTable(output, slice(headers), rows.map(slice), null, "sim-wide-scroll");
  };
  if (labels.length === 96) {
    rangePicker(parent, draw);
    parent.append(output);
  }
  draw(0, labels.length);
}

function renderInfo(main) {
  pageHead(
    main,
    "基础档案",
    "基础信息",
    "查看本方资产 / 代理客户参数，以及全网节点、联络线与 96 点市场预测信息",
  );

  const assets = ui.assets;
  const market = ui.market;
  if (!assets || !market) {
    add(main, "p", "正在读取基础信息…", "sim-muted");
    return;
  }

  const labels = market.labels || [];
  const nodeIds = market.node_ids || [];

  const assetPanel = panelBox(
    main,
    "sim-panel-stats",
    "我的资产 · " + assets.label + "（" + assets.tag + "）",
    assets.description,
  );

  if (assets.role === "power") {
    cards(
      assetPanel,
      [
        ["电网节点数", assets.node_count + " 节点", nodeIds.join("/")],
        ["在运机组数", (assets.assets || []).length, "台"],
        ["总装机容量", assets.total_capacity_mw, "MW"],
        ["月度可发电额度", assets.monthly_quota_mwh, "MWh"],
      ],
      { tone: "tone-cyan" },
    );
    const paramBlock = sectionBlock(assetPanel, "机组台账与成本参数");
    actionTable(
      paramBlock,
      [
        "机组名称",
        "资产ID",
        "节点",
        "类型",
        "装机 MW",
        "月度额度 MWh",
        "煤耗系数 a/b/c (吨/MWh)",
        "碳排 元/MWh",
        "污染 元/MWh",
        "空载成本 元/小时",
      ],
      (assets.assets || []).map((u) => [
        u.name,
        u.asset_id,
        u.node,
        u.type_label || u.type,
        u.capacity_mw,
        u.monthly_quota_mwh,
        [u.fuel_a, u.fuel_b, u.fuel_c].join(" / "),
        u.co2_yuan_per_mwh,
        u.pollution_yuan_per_mwh,
        u.no_load_cost_yuan_per_hour,
      ]),
    );

    const windUnits = (assets.assets || []).filter((u) =>
      Array.isArray(u.forecast_mw_96),
    );
    if (windUnits.length) {
      const windBlock = sectionBlock(
        assetPanel,
        "新能源机组 96 点可用出力预测（MW）",
      );
      renderWide96Table(
        windBlock,
        labels,
        windUnits.map((u) => [
          u.name + "（节点 " + u.node + "）",
          u.forecast_mw_96,
        ]),
      );
    }
  } else {
    cards(
      assetPanel,
      [
        ["电网节点数", assets.node_count + " 节点", nodeIds.join("/")],
        ["代理用户数", (assets.assets || []).length, "户"],
        ["月度总需求额度", assets.monthly_quota_mwh, "MWh"],
        ["典型日用电量", assets.typical_day_mwh, "MWh"],
        ["固定零售电价", assets.retail_price_yuan_mwh, "元/MWh"],
      ],
      { tone: "tone-cyan" },
    );
    const custBlock = sectionBlock(assetPanel, "代理客户需求与输配电价");
    actionTable(
      custBlock,
      [
        "客户名称",
        "客户ID",
        "所属节点",
        "月度需求 MWh",
        "典型日用电 MWh",
        "输配电价 元/MWh",
      ],
      (assets.assets || []).map((u) => [
        u.name,
        u.asset_id,
        u.node,
        u.monthly_demand_mwh,
        sumSlotMwh96(u.typical_load_96_mw),
        u.delivery_price_yuan_mwh,
      ]),
    );

    const loadBlock = sectionBlock(
      assetPanel,
      "代理客户 96 点典型负荷曲线（MW）",
    );
    renderWide96Table(loadBlock, labels, [
      ...(assets.assets || []).map((u) => [
        u.name + "（节点 " + u.node + "）",
        u.typical_load_96_mw,
      ]),
      ["客户合计负荷 MW", assets.typical_day_mw_96],
    ]);
  }

  const marketPanel = panelBox(
    main,
    "sim-panel-market",
    "市场与网络信息（" +
      market.node_count +
      " 节点 · " +
      market.intervals +
      " 点 × " +
      market.slot_minutes +
      " 分钟）",
    "申报价格范围：" +
      market.price_min +
      " – " +
      market.price_max +
      " 元/MWh　·　缺供惩罚价：" +
      market.shortage_price_yuan_mwh +
      " 元/MWh",
  );

  const subGrid = add(marketPanel, "div", "", "sim-grid");

  const nodeBox = sectionBlock(subGrid, "节点与燃料基准价");
  actionTable(
    nodeBox,
    ["节点 ID", "燃煤基准价 元/吨"],
    (market.nodes || []).map((n) => [
      n.node_id,
      n.fuel_price_yuan_per_ton,
    ]),
  );

  const lineBox = sectionBlock(subGrid, "链式联络线稳定极限");
  const lines = market.line_limits || [];
  if (!lines.length) {
    add(lineBox, "div", "当前为单节点场景（1 节点），无跨区联络线约束。", "sim-note");
  } else {
    actionTable(
      lineBox,
      ["联络线", "送端 → 受端", "反向极限 MW", "正向极限 MW"],
      lines.map((l) => [
        l.line_id,
        l.from_node + " → " + l.to_node,
        l.min_mw,
        l.max_mw,
      ]),
    );
  }

  const periodBox = sectionBlock(subGrid, "峰平谷时段划分与电量权重");
  actionTable(
    periodBox,
    ["时段", "覆盖小时 (0–23h)", "分解权重占比"],
    (market.period_definitions || []).map((p) => [
      p.label,
      (p.hours || []).join(", "),
      p.weight,
    ]),
  );

  drawLineChart96(
    marketPanel,
    "96 点市场价格预测与总负荷预测趋势",
    labels,
    [
      { label: "价格预测 (元/MWh)", values: market.price_forecast_96, color: "#ffc369" },
      { label: "系统基础总负荷 (MW)", values: market.total_load_forecast_96, color: "#4da3ff" },
    ],
  );

  const forecastBlock = sectionBlock(
    marketPanel,
    "96 点市场预测与分解权重明细表（可横向滚动）",
  );
  const forecastRows = [
    ["价格预测 元/MWh", market.price_forecast_96],
    ["系统基础总负荷 MW", market.total_load_forecast_96],
  ];
  for (const nid of nodeIds) {
    forecastRows.push([
      "节点 " + nid + " 基础负荷 MW",
      market.node_load_forecast_96?.[nid],
    ]);
    const ren = market.node_renewable_forecast_96?.[nid] || {};
    if (Array.isArray(ren.player_wind)) {
      forecastRows.push(["节点 " + nid + " 本主体风电预测 MW", ren.player_wind]);
    }
    if (Array.isArray(ren.npc_wind)) {
      forecastRows.push(["节点 " + nid + " 市场风电预测 MW", ren.npc_wind]);
    }
  }
  forecastRows.push(["中长期合约分解权重", market.contract_weights_96]);
  renderWide96Table(forecastBlock, labels, forecastRows);

  add(marketPanel, "p", market.notice || assets.notice || DISCLAIMER, "sim-note");
}

// ---------------------------------------------------------------------------
// Tab: 交易列表 (tasks)
// ---------------------------------------------------------------------------

function renderTasks(main) {
  const sess = ui.session;
  const readonly = isReadonly();
  pageHead(
    main,
    "训练流程",
    "交易任务与结果入口",
    sess
      ? "电网规模：" +
          (sess.node_count ?? 2) +
          " 节点（" +
          (sess.node_ids || ["A", "B"]).join("/") +
          "） · 96 点（15 分钟）现货与结算 · " +
          (readonly
            ? "当前场次已完成，处于只读历史查看模式。"
            : "按顺序解锁各阶段并查看独立结果页。")
      : "按阶段顺序推进交易流程并查看独立结果与合约汇总",
    (right) => {
      if (sess?.settlement_ready) {
        btn(
          right,
          "查看结算报告",
          () => switchTab("settlement"),
          "primary",
          ui.busy,
        );
      }
    },
  );

  if (!sess) {
    add(main, "p", "正在读取交易列表…", "sim-muted");
    return;
  }

  const stagePanel = panelBox(
    main,
    "sim-panel-form",
    "三阶段交易任务",
    "依次完成月度集中竞价、月度滚动撮合与日前交易",
  );

  const resultTabMap = {
    central: ["central_result", "出清结果"],
    rolling: ["rolling_result", "滚动结果"],
    day_ahead: ["day_ahead_result", "日前结果"],
  };

  const stageGrid = add(stagePanel, "div", "", "sim-grid");
  (sess.stages || []).forEach((st, idx) => {
    const card = add(stageGrid, "div", "", "sim-task-card is-" + st.status);
    const top = add(card, "div", "", "sim-actions");
    add(top, "h4", idx + 1 + " " + st.title);
    badge(top, st.status);
    const actions = add(card, "div", "", "sim-actions");
    btn(
      actions,
      readonly ? "查看阶段详情" : "进入阶段",
      () => switchTab(st.stage),
      st.status === "open" && !readonly ? "primary" : "sim-btn-secondary",
      ui.busy,
    );
    const resTarget = resultTabMap[st.stage];
    if (resTarget) {
      btn(
        actions,
        "查看" + resTarget[1],
        () => switchTab(resTarget[0]),
        st.status === "done" ? "sim-btn-secondary" : "sim-btn-ghost",
        ui.busy,
      );
    }
  });

  const contractPanel = panelBox(
    main,
    "sim-panel-result",
    "中长期净合约汇总与结算入口",
    "汇集中长期集中竞价与滚动撮合成交电量及金额",
  );
  const c = sess.contract || {};
  cards(
    contractPanel,
    [
      ["净合约总电量", c.quantity_mwh ?? "0", "MWh"],
      ["净合约总金额", c.amount_yuan ?? "0", "元"],
      ["集中竞价成交量", c.central_quantity_mwh ?? "0", "MWh"],
      ["滚动撮合净成交量", c.rolling_quantity_mwh ?? "0", "MWh"],
    ],
    { tone: "tone-gold" },
  );

  if (c.by_asset && Object.keys(c.by_asset).length) {
    const allocBlock = sectionBlock(contractPanel, "按资产 / 客户合约分配");
    actionTable(
      allocBlock,
      [
        "资产 / 客户 ID",
        "集中竞价 MWh",
        "集中竞价金额 元",
        "滚动撮合净 MWh",
        "滚动撮合净金额 元",
        "合计合约 MWh",
        "合计合约金额 元",
      ],
      Object.entries(c.by_asset).map(([aid, item]) => [
        aid,
        item.central_quantity_mwh,
        item.central_amount_yuan,
        item.rolling_quantity_mwh,
        item.rolling_amount_yuan,
        item.quantity_mwh,
        item.amount_yuan,
      ]),
    );
  }

  const actions = add(contractPanel, "div", "", "sim-actions");
  btn(
    actions,
    "查看结算报告",
    () => switchTab("settlement"),
    sess.settlement_ready ? "primary" : "sim-btn-secondary",
    ui.busy,
  );
  if (!sess.settlement_ready) {
    add(actions, "span", "完成日前交易出清后可生成月度综合结算报告", "sim-muted");
  }
}

// ---------------------------------------------------------------------------
// Tab: 月度集中竞价 (central)
// ---------------------------------------------------------------------------

function renderCentral(main) {
  const data = ui.central;
  pageHead(
    main,
    "交易阶段 1 / 3",
    "月度集中竞价",
    data
      ? "峰/平/谷 × 资产/客户 × 最多 " +
          (data.max_segments_per_asset_period || 3) +
          " 段报价 · 申报方向：" +
          (SIDE_TEXT[data.side] || data.side)
      : "峰/平/谷 × 资产/客户 × 最多 3 段报价",
    (right) => {
      if (data) badge(right, data.status);
      btn(
        right,
        "查看出清结果页",
        () => switchTab("central_result"),
        data?.status === "done" ? "primary" : "sim-btn-secondary",
        ui.busy,
      );
    },
  );

  if (!data) {
    add(main, "p", "正在读取月度集中竞价…", "sim-muted");
    return;
  }

  const readonly = isReadonly();
  const editable = data.status === "open" && !readonly;
  const st = ensureCentralState(ui.sessionId, data);

  // Panel 1: Quota overview (Stats variant)
  const quotaPanel = panelBox(
    main,
    "sim-panel-stats",
    "月度额度概览",
    "各资产 / 客户月度可申报总额度与峰平谷参考上限",
  );
  const q = data.quota || {};
  cards(
    quotaPanel,
    [
      ["月度总额度", q.monthly_mwh, "MWh"],
      ["已申报占用额度", q.used_mwh, "MWh"],
      ["剩余可用总额度", q.available_mwh, "MWh"],
      ["电网节点数", data.node_count + " 节点", ""],
    ],
    { tone: "tone-cyan" },
  );

  const quotaBlock = sectionBlock(quotaPanel, "资产 / 客户月度额度与峰平谷参考上限");
  actionTable(
    quotaBlock,
    [
      "资产名称",
      "资产ID",
      "节点",
      "月度额度 MWh",
      "已用额度 MWh",
      "剩余额度 MWh",
      "峰段参考上限 MWh",
      "平段参考上限 MWh",
      "谷段参考上限 MWh",
    ],
    (data.assets || []).map((a) => {
      const qa = q.by_asset?.[a.asset_id] || {};
      return [
        a.name,
        a.asset_id,
        a.node,
        a.monthly_quota_mwh,
        qa.used_mwh ?? "0",
        qa.available_mwh ?? a.monthly_quota_mwh,
        a.period_limits?.peak ?? "—",
        a.period_limits?.flat ?? "—",
        a.period_limits?.valley ?? "—",
      ];
    }),
  );

  const declarations = data.records?.declarations || [];
  const activeByKey = {};
  for (const r of declarations) {
    if (r.status !== "cancelled") {
      activeByKey[r.asset_id + ":" + r.period + ":" + r.segment] = r;
    }
  }

  // Panel 2: Declaration Workbench (Form variant)
  if (editable && st) {
    const formPanel = panelBox(
      main,
      "sim-panel-form",
      "分段申报工作台",
      "选择资产与峰/平/谷时段，可逐段提交或一次提交该组 3 段，完成后执行出清",
    );

    const selBar = add(formPanel, "div", "", "sim-actions");
    const assetLbl = add(selBar, "label", "选择资产 / 客户：", "sim-inline-label");
    const assetSel = add(assetLbl, "select");
    for (const a of data.assets || []) {
      assetSel.add(
        new Option(
          a.name + " (" + a.asset_id + " · 节点 " + a.node + ")",
          a.asset_id,
        ),
      );
    }
    assetSel.value = st.selectedAsset;
    assetSel.disabled = ui.busy;
    assetSel.onchange = () => {
      st.selectedAsset = assetSel.value;
      saveDraft(ui.sessionId, "central", st);
      paint();
    };

    subTabs(
      formPanel,
      PERIOD_KEYS.map((p) => [p, PERIOD_LABELS[p]]),
      st.selectedPeriod,
      (p) => {
        st.selectedPeriod = p;
        saveDraft(ui.sessionId, "central", st);
        paint();
      },
    );

    const curAid = st.selectedAsset;
    const curPeriod = st.selectedPeriod;
    const curAssetMeta = (data.assets || []).find((a) => a.asset_id === curAid);
    const curAssetQuota = q.by_asset?.[curAid] || {};
    add(
      formPanel,
      "div",
      "当前选择：" +
        (curAssetMeta?.name || curAid) +
        " · " +
        PERIOD_LABELS[curPeriod] +
        "　｜　本资产剩余月度额度：" +
        (curAssetQuota.available_mwh ?? "0") +
        " MWh　｜　本时段参考额度：" +
        (curAssetMeta?.period_limits?.[curPeriod] ?? "—") +
        " MWh",
      "sim-context-strip",
    );

    const segRows = st.grid[curAid][curPeriod];
    const wrap = add(formPanel, "div", "", "sim-scroll");
    const tbl = add(wrap, "table");
    const head = tbl.createTHead().insertRow();
    for (const h of [
      "分段",
      "申报电量 MWh",
      "申报价格 元/MWh",
      "当前段状态",
      "单段操作",
    ]) {
      add(head, "th", h);
    }
    const tbody = tbl.createTBody();
    segRows.forEach((segForm, idx) => {
      const segNo = idx + 1;
      const existing = activeByKey[curAid + ":" + curPeriod + ":" + segNo];
      const tr = tbody.insertRow();
      add(tr, "td", "第 " + segNo + " 段");

      const qTd = add(tr, "td");
      const qInp = add(qTd, "input", "", "sim-compact-input");
      qInp.placeholder = "电量 MWh";
      qInp.value = existing ? existing.quantity_mwh : segForm.quantity_mwh;
      qInp.disabled = Boolean(existing) || ui.busy;
      qInp.oninput = () => {
        segForm.quantity_mwh = qInp.value;
        saveDraft(ui.sessionId, "central", st);
      };

      const pTd = add(tr, "td");
      const pInp = add(pTd, "input", "", "sim-compact-input");
      pInp.placeholder = "0 – 1500";
      pInp.value = existing ? existing.price_yuan_mwh : segForm.price_yuan_mwh;
      pInp.disabled = Boolean(existing) || ui.busy;
      pInp.oninput = () => {
        segForm.price_yuan_mwh = pInp.value;
        saveDraft(ui.sessionId, "central", st);
      };

      add(
        tr,
        "td",
        existing
          ? "已申报 (" + existing.bid_id + ")"
          : "未申报",
      );

      const opTd = add(tr, "td");
      if (existing) {
        btn(
          opTd,
          "撤销本段",
          () =>
            runTask(async (api) => {
              await api.simCancelBid(ui.sessionId, existing.bid_id);
              await fetchSessionAndTab(api, ui.sessionId, "central");
            }),
          "sim-btn-danger",
          ui.busy,
        );
      } else {
        btn(
          opTd,
          "提交本段",
          () =>
            runTask(async (api) => {
              await api.simBid(ui.sessionId, {
                asset_id: curAid,
                period: curPeriod,
                segment: segNo,
                quantity_mwh: segForm.quantity_mwh.trim(),
                price_yuan_mwh: segForm.price_yuan_mwh.trim(),
              });
              segForm.quantity_mwh = "";
              segForm.price_yuan_mwh = "";
              saveDraft(ui.sessionId, "central", st);
              await fetchSessionAndTab(api, ui.sessionId, "central");
            }),
          "sim-btn-secondary",
          ui.busy,
        );
      }
    });

    const hasActiveBid = declarations.some((b) => b.status === "active");
    const formActions = add(formPanel, "div", "", "sim-actions");
    btn(
      formActions,
      "一次提交该组 3 段",
      () =>
        runTask(async (api) => {
          const errors = [];
          let submitted = 0;
          for (let idx = 0; idx < 3; idx++) {
            const segNo = idx + 1;
            if (activeByKey[curAid + ":" + curPeriod + ":" + segNo]) continue;
            const qVal = segRows[idx].quantity_mwh.trim();
            const pVal = segRows[idx].price_yuan_mwh.trim();
            if (!qVal && !pVal) continue;
            try {
              await api.simBid(ui.sessionId, {
                asset_id: curAid,
                period: curPeriod,
                segment: segNo,
                quantity_mwh: qVal,
                price_yuan_mwh: pVal,
              });
              segRows[idx].quantity_mwh = "";
              segRows[idx].price_yuan_mwh = "";
              submitted += 1;
            } catch (err) {
              errors.push("第" + segNo + "段：" + (err?.message || String(err)));
            }
          }
          saveDraft(ui.sessionId, "central", st);
          await fetchSessionAndTab(api, ui.sessionId, "central");
          if (errors.length) {
            throw new Error(errors.join("；"));
          }
          if (submitted === 0) {
            throw new Error("请至少填写一个未申报分段的电量与价格");
          }
        }),
      "primary",
      ui.busy,
    );

    btn(
      formActions,
      "出清并发布结果",
      () =>
        runTask(async (api) => {
          await api.simClearCentral(ui.sessionId);
          clearDraft(ui.sessionId, "central");
          ui.tab = "central_result";
          await fetchSessionAndTab(api, ui.sessionId, "central_result");
        }),
      "sim-btn-secondary",
      !hasActiveBid || ui.busy,
    );
    if (!hasActiveBid) {
      add(formActions, "span", "提交至少一笔有效申报后可执行集中竞价出清", "sim-muted");
    }
  }

  // Panel 3: Position Statistics (持仓统计)
  const pos = data.position || {};
  const posPanel = panelBox(
    main,
    "sim-panel-stats",
    "集中竞价持仓统计",
    "汇总本阶段已申报、已成交电量与均价分布",
  );
  cards(
    posPanel,
    [
      ["已申报电量", pos.declared_mwh ?? "0", "MWh"],
      ["已成交电量", pos.filled_mwh ?? "0", "MWh", { tone: "tone-green" }],
      ["未成交电量", pos.unfilled_mwh ?? "0", "MWh"],
      ["已成交金额", pos.filled_amount_yuan ?? "0", "元", { tone: "tone-gold" }],
      [
        "成交均价",
        pos.filled_avg_price_yuan_mwh ?? "—",
        pos.filled_avg_price_yuan_mwh ? "元/MWh" : "",
      ],
    ],
    { tone: "tone-cyan" },
  );

  const posGrid = add(posPanel, "div", "", "sim-grid");
  const posPeriodBox = sectionBlock(posGrid, "按时段持仓汇总");
  actionTable(
    posPeriodBox,
    ["时段", "已申报 MWh", "已成交 MWh", "未成交 MWh", "成交金额 元", "成交均价"],
    PERIOD_KEYS.map((p) => {
      const item = pos.by_period?.[p] || {};
      return [
        PERIOD_LABELS[p],
        item.declared_mwh ?? "0",
        item.filled_mwh ?? "0",
        item.unfilled_mwh ?? "0",
        item.filled_amount_yuan ?? "0",
        item.filled_avg_price_yuan_mwh ?? "—",
      ];
    }),
  );

  const posAssetBox = sectionBlock(posGrid, "按资产 / 客户持仓汇总");
  actionTable(
    posAssetBox,
    ["资产", "已申报 MWh", "已成交 MWh", "未成交 MWh", "成交金额 元", "成交均价"],
    (data.assets || []).map((a) => {
      const item = pos.by_asset?.[a.asset_id] || {};
      return [
        a.name,
        item.declared_mwh ?? "0",
        item.filled_mwh ?? "0",
        item.unfilled_mwh ?? "0",
        item.filled_amount_yuan ?? "0",
        item.filled_avg_price_yuan_mwh ?? "—",
      ];
    }),
  );

  // Panel 4: Record Tabs (申报列表 / 撤销记录 / 已成交)
  const recPanel = panelBox(
    main,
    "sim-panel-records",
    "集中竞价申报与成交记录",
    "按状态切换查看申报单、撤销记录与已成交明细",
  );
  const recs = data.records || {};
  subTabs(
    recPanel,
    [
      ["declarations", "申报列表 (" + (recs.declarations?.length || 0) + ")"],
      ["cancellations", "撤销记录 (" + (recs.cancellations?.length || 0) + ")"],
      ["completed", "已成交 (" + (recs.completed?.length || 0) + ")"],
    ],
    ui.centralRecordTab,
    (k) => {
      ui.centralRecordTab = k;
      paint();
    },
  );

  const activeList = recs[ui.centralRecordTab] || [];
  const allowCancelCol = ui.centralRecordTab === "declarations" && editable;
  const headers = [
    "编号",
    "资产",
    "节点",
    "时段",
    "段号",
    "方向",
    "申报电量 MWh",
    "报价 元/MWh",
    "已成交 MWh",
    "状态",
    "金额 元",
  ];
  if (allowCancelCol) headers.push("操作");
  actionTable(
    recPanel,
    headers,
    activeList.map((b) => [
      b.bid_id,
      b.asset_name,
      b.node,
      PERIOD_LABELS[b.period] || b.period,
      "第" + b.segment + "段",
      SHORT_SIDE[b.side] || b.side,
      b.quantity_mwh,
      b.price_yuan_mwh,
      b.filled_mwh,
      CENTRAL_BID_STATUS[b.status] || b.status,
      b.amount_yuan,
    ]),
    allowCancelCol
      ? activeList.map((b) =>
          b.status === "active"
            ? [
                [
                  "撤销",
                  () =>
                    runTask(async (api) => {
                      await api.simCancelBid(ui.sessionId, b.bid_id);
                      await fetchSessionAndTab(api, ui.sessionId, "central");
                    }),
                  false,
                  "sim-btn-danger",
                ],
              ]
            : [],
        )
      : null,
  );
}

// ---------------------------------------------------------------------------
// Tab: 出清结果 (central_result — Independent Result Page)
// ---------------------------------------------------------------------------

function renderCentralResult(main) {
  const data = ui.central;
  pageHead(
    main,
    "交易结果",
    "月度集中竞价 · 出清结果",
    "峰 / 平 / 谷独立统一出清价格、供需累计曲线与成交明细",
    (right) => {
      if (data) badge(right, data.status);
      btn(
        right,
        "前往月度集中竞价",
        () => switchTab("central"),
        "sim-btn-secondary",
        ui.busy,
      );
    },
  );

  if (!data) {
    add(main, "p", "正在读取集中竞价出清结果…", "sim-muted");
    return;
  }

  const r = data.result;
  if (!r) {
    const empty = panelBox(main, "sim-panel-result", "月度集中竞价 · 出清结果");
    add(empty, "div", "尚未出清：请先在“月度集中竞价”页面提交申报并执行出清。", "sim-note");
    btn(empty, "前往月度集中竞价", () => switchTab("central"), "primary", ui.busy);
    return;
  }

  const summaryPanel = panelBox(
    main,
    "sim-panel-result",
    "出清核心指标总览",
    "全市场与本方三时段汇总成交结果",
  );
  cards(
    summaryPanel,
    [
      ["全市场总成交电量", r.summary?.matched_mwh ?? "0", "MWh"],
      ["全市场总成交金额", r.summary?.matched_amount_yuan ?? "0", "元"],
      ["本方总成交电量", r.own?.filled_mwh ?? "0", "MWh", { tone: "tone-green" }],
      ["本方总成交金额", r.own?.amount_yuan ?? "0", "元", { tone: "tone-gold" }],
      [
        "本方综合成交均价",
        r.own?.avg_price_yuan_mwh ?? "—",
        r.own?.avg_price_yuan_mwh ? "元/MWh" : "",
        { tone: "tone-cyan" },
      ],
    ],
    { hero: true, tone: "tone-gold" },
  );

  const periodSummaryBlock = sectionBlock(summaryPanel, "峰 / 平 / 谷分时段统一出清汇总");
  actionTable(
    periodSummaryBlock,
    [
      "时段",
      "统一出清价 元/MWh",
      "全市场成交电量 MWh",
      "全市场成交金额 元",
      "本方成交电量 MWh",
      "本方成交金额 元",
    ],
    PERIOD_KEYS.map((p) => {
      const pr = r.periods?.[p] || {};
      return [
        PERIOD_LABELS[p],
        pr.clearing_price_yuan_mwh ?? "无成交",
        pr.matched_mwh ?? "0",
        pr.matched_amount_yuan ?? "0",
        pr.own?.filled_mwh ?? "0",
        pr.own?.amount_yuan ?? "0",
      ];
    }),
  );

  const detailPanel = panelBox(
    main,
    "sim-panel-market",
    "分时段供需累计曲线与成交明细",
    "切换峰 / 平 / 谷时段查看供需阶梯曲线及逐笔成交",
  );
  subTabs(
    detailPanel,
    PERIOD_KEYS.map((p) => [p, PERIOD_LABELS[p]]),
    ui.centralResultPeriod,
    (p) => {
      ui.centralResultPeriod = p;
      paint();
    },
  );

  const curP = ui.centralResultPeriod;
  const pRes = r.periods?.[curP] || {};
  cards(
    detailPanel,
    [
      [
        PERIOD_LABELS[curP] + "出清价",
        pRes.clearing_price_yuan_mwh ?? "无成交",
        pRes.clearing_price_yuan_mwh ? "元/MWh" : "",
        { tone: "tone-gold" },
      ],
      ["时段市场成交量", pRes.matched_mwh ?? "0", "MWh"],
      ["本方时段成交量", pRes.own?.filled_mwh ?? "0", "MWh", { tone: "tone-green" }],
      ["本方时段成交额", pRes.own?.amount_yuan ?? "0", "元"],
    ],
    { tone: "tone-cyan" },
  );

  drawSupplyDemandChart(
    detailPanel,
    PERIOD_LABELS[curP] + "供需阶梯曲线与统一出清价",
    pRes.supply_curve,
    pRes.demand_curve,
    pRes.clearing_price_yuan_mwh,
  );

  const curveGrid = add(detailPanel, "div", "", "sim-grid");
  const supBox = sectionBlock(curveGrid, "卖方供给曲线（价格升序）");
  actionTable(
    supBox,
    ["报价 元/MWh", "电量 MWh", "累计电量 MWh"],
    (pRes.supply_curve || []).map((c) => [
      c.price_yuan_mwh,
      c.quantity_mwh,
      c.cumulative_mwh,
    ]),
  );

  const demBox = sectionBlock(curveGrid, "买方需求曲线（价格降序）");
  actionTable(
    demBox,
    ["报价 元/MWh", "电量 MWh", "累计电量 MWh"],
    (pRes.demand_curve || []).map((c) => [
      c.price_yuan_mwh,
      c.quantity_mwh,
      c.cumulative_mwh,
    ]),
  );

  const tradesBlock = sectionBlock(detailPanel, PERIOD_LABELS[curP] + "出清成交记录");
  actionTable(
    tradesBlock,
    ["成交编号", "出清价 元/MWh", "成交电量 MWh", "买方主体", "买方资产", "卖方主体", "卖方资产"],
    (pRes.trades || []).map((t) => [
      t.trade_id,
      t.price_yuan_mwh,
      t.quantity_mwh,
      t.buyer_name,
      t.buyer_asset_id,
      t.seller_name,
      t.seller_asset_id,
    ]),
  );
}

// ---------------------------------------------------------------------------
// Tab: 月度滚动撮合 (rolling)
// ---------------------------------------------------------------------------

function renderRolling(main) {
  const data = ui.rolling;
  const readonly = isReadonly();
  const editable = data?.status === "open" && !readonly;

  pageHead(
    main,
    "交易阶段 2 / 3",
    "月度滚动撮合",
    data
      ? "连续双边盘口 · 峰/平/谷分段撮合 · 当前轮次：第 " +
          data.step +
          " 轮（" +
          ui.lastTickLabel +
          "）"
      : "连续双边盘口 · 峰/平/谷分段撮合",
    (right) => {
      if (data) badge(right, data.status);
      btn(
        right,
        "查看滚动结果页",
        () => switchTab("rolling_result"),
        data?.status === "done" ? "primary" : "sim-btn-secondary",
        ui.busy,
      );
    },
  );

  if (!data) {
    add(main, "p", "正在读取月度滚动撮合…", "sim-muted");
    return;
  }

  const st = ensureRollingState(ui.sessionId, data);

  const topPanel = panelBox(
    main,
    "sim-panel-stats",
    "行情推进与电量分解工具条",
    "控制自动刷新频率、手动推进盘口轮次或查看月度额度 96 点分解曲线",
    (right) => {
      if (editable) {
        const autoLbl = add(right, "label", "", "sim-inline-label");
        const autoChk = add(autoLbl, "input");
        autoChk.type = "checkbox";
        autoChk.checked = ui.autoRefresh;
        autoChk.disabled = ui.busy;
        autoChk.onchange = () => {
          ui.autoRefresh = autoChk.checked;
          syncRollingTimer();
        };
        add(autoLbl, "span", "自动刷新（每 4 秒）");

        btn(
          right,
          "推进一轮行情",
          () =>
            runTask(async (api) => {
              ui.rolling = await api.simRollingTick(ui.sessionId);
              ui.lastTickLabel = "第 " + ui.rolling.step + " 轮手动更新";
            }),
          "sim-btn-secondary",
          ui.busy,
        );
      }

      btn(
        right,
        ui.showDecomp ? "收起电量分解曲线" : "查看电量分解曲线",
        () => {
          ui.showDecomp = !ui.showDecomp;
          paint();
        },
        "sim-btn-ghost",
        ui.busy,
      );
    },
  );

  if (data.status === "locked") {
    add(topPanel, "div", "请先完成月度集中竞价出清后再进入滚动撮合。", "sim-note");
  }

  // Decomposition Curve Viewer
  if (ui.showDecomp && data.decomposition_curve) {
    const dc = data.decomposition_curve;
    const dcBox = sectionBlock(
      topPanel,
      "月度额度 96 点电量分解曲线（按典型日负荷权重）",
    );
    cards(
      dcBox,
      PERIOD_KEYS.map((p) => [
        PERIOD_LABELS[p] + "权重占比",
        dc.period_shares?.[p] ?? "—",
        "",
      ]),
      { tone: "tone-cyan" },
    );
    const dcSeries = [
      { label: "本角色总额度分解", values: dc.total_mwh_by_slot, color: "#ffc369" },
      ...Object.values(dc.by_asset || {}).map((a, idx) => ({
        label: a.name,
        values: a.mwh_by_slot,
        color: CHART_COLORS[idx % CHART_COLORS.length],
      })),
    ];
    drawLineChart96(dcBox, "96 点月度额度分解电量（MWh）", dc.labels, dcSeries, "MWh");
    renderWide96Table(dcBox, dc.labels || [], [
      ["总额度分解 MWh", dc.total_mwh_by_slot],
      ...Object.values(dc.by_asset || {}).map((a) => [
        a.name + " (" + a.monthly_quota_mwh + " MWh)",
        a.mwh_by_slot,
      ]),
    ]);
  }

  if (!st) return;

  // Period Tabs + Asset Selector + Quota + Order Books + Market Chart
  const marketPanel = panelBox(
    main,
    "sim-panel-market",
    "分时段实时盘口与行情图表",
    "按资产与峰/平/谷切换查看买卖档位、成交统计及均价走势",
    (right) => {
      const assetLbl = add(right, "label", "当前资产 / 客户：", "sim-inline-label");
      const assetSel = add(assetLbl, "select");
      for (const a of data.assets || []) {
        assetSel.add(
          new Option(
            a.name + " (" + a.asset_id + " · 节点 " + a.node + ")",
            a.asset_id,
          ),
        );
      }
      assetSel.value = st.selectedAsset;
      assetSel.disabled = ui.busy;
      assetSel.onchange = () => {
        st.selectedAsset = assetSel.value;
        saveDraft(ui.sessionId, "rolling", st);
        paint();
      };
    },
  );

  subTabs(
    marketPanel,
    PERIOD_KEYS.map((p) => [p, PERIOD_LABELS[p]]),
    st.selectedPeriod,
    (p) => {
      st.selectedPeriod = p;
      saveDraft(ui.sessionId, "rolling", st);
      paint();
    },
  );

  const curAid = st.selectedAsset;
  const curP = st.selectedPeriod;
  const assetQuota = data.quota?.by_asset?.[curAid]?.periods?.[curP] || {};
  cards(
    marketPanel,
    [
      [
        PERIOD_LABELS[curP] + "资产额度上限",
        assetQuota.period_limit_mwh ?? "0",
        "MWh",
      ],
      ["当前可卖额度", assetQuota.sell?.available_mwh ?? "0", "MWh", { tone: "tone-green" }],
      ["当前可买额度", assetQuota.buy?.available_mwh ?? "0", "MWh", { tone: "tone-cyan" }],
      [
        "已占用卖/买额度",
        (assetQuota.sell?.used_mwh ?? "0") + " / " + (assetQuota.buy?.used_mwh ?? "0"),
        "MWh",
      ],
    ],
    { tone: "tone-cyan" },
  );

  // Order book tables with level, price, quantity, order_count (包数)
  const book = data.books?.[curP] || { bids: [], asks: [] };
  const bookGrid = add(marketPanel, "div", "", "sim-grid");

  const bidBox = sectionBlock(
    bookGrid,
    PERIOD_LABELS[curP] + "买盘档位（价格降序）",
    "sim-book-bid",
  );
  actionTable(
    bidBox,
    ["档位", "电量 MWh", "买价 元/MWh", "包数"],
    (book.bids || []).map((lvl, idx) => [
      "买 " + (idx + 1),
      lvl.quantity_mwh,
      lvl.price_yuan_mwh,
      lvl.order_count,
    ]),
  );

  const askBox = sectionBlock(
    bookGrid,
    PERIOD_LABELS[curP] + "卖盘档位（价格升序）",
    "sim-book-ask",
  );
  actionTable(
    askBox,
    ["档位", "电量 MWh", "卖价 元/MWh", "包数"],
    (book.asks || []).map((lvl, idx) => [
      "卖 " + (idx + 1),
      lvl.quantity_mwh,
      lvl.price_yuan_mwh,
      lvl.order_count,
    ]),
  );

  const pStats = data.stats?.by_period?.[curP] || {};
  const statsBlock = sectionBlock(marketPanel, PERIOD_LABELS[curP] + "市场成交概况");
  cards(
    statsBlock,
    [
      ["买方挂单主体数", pStats.buyer_count ?? 0, "家"],
      ["卖方挂单主体数", pStats.seller_count ?? 0, "家"],
      ["累计成交量", pStats.total_quantity_mwh ?? "0", "MWh", { tone: "tone-green" }],
      ["成交均价", pStats.avg_price_yuan_mwh ?? "—", pStats.avg_price_yuan_mwh ? "元/MWh" : "", { tone: "tone-gold" }],
      ["最高成交价", pStats.high_price_yuan_mwh ?? "—", pStats.high_price_yuan_mwh ? "元/MWh" : ""],
      ["最低成交价", pStats.low_price_yuan_mwh ?? "—", pStats.low_price_yuan_mwh ? "元/MWh" : ""],
      ["最新成交价", pStats.last_price_yuan_mwh ?? "—", pStats.last_price_yuan_mwh ? "元/MWh" : ""],
    ],
    { tone: "tone-cyan" },
  );

  drawRollingMarketChart(
    marketPanel,
    PERIOD_LABELS[curP] + "滚动撮合均价与成交量走势",
    data.market_chart?.by_period?.[curP] || data.market_chart,
  );

  // Declaration Zone (峰 / 平 / 谷 3-row table for selected asset + 全部提交)
  const ownDecls = data.records?.declarations || [];
  if (editable) {
    const curAssetObj = (data.assets || []).find((a) => a.asset_id === curAid);
    const formPanel = panelBox(
      main,
      "sim-panel-form",
      "滚动挂单申报工作台 · " + (curAssetObj?.name || curAid) + "（峰 / 平 / 谷）",
      "选择买卖方向并输入电量与限价，可单笔提交或一次全部提交，最后完成滚动撮合收盘",
    );

    const wrap = add(formPanel, "div", "", "sim-scroll");
    const tbl = add(wrap, "table");
    const head = tbl.createTHead().insertRow();
    for (const h of [
      "时段",
      "交易方向",
      "申报电量 MWh",
      "申报价格 元/MWh",
      "该方向剩余可申报 MWh",
      "单笔提交",
    ]) {
      add(head, "th", h);
    }
    const tbody = tbl.createTBody();

    for (const p of PERIOD_KEYS) {
      const rowState = st.rows[curAid][p];
      const pQuota = data.quota?.by_asset?.[curAid]?.periods?.[p] || {};
      const remAvail = pQuota[rowState.direction]?.available_mwh ?? "0";

      const tr = tbody.insertRow();
      add(tr, "td", PERIOD_LABELS[p]);

      const dirTd = add(tr, "td");
      const dirSel = add(dirTd, "select");
      dirSel.add(new Option("卖出 (sell)", "sell"));
      dirSel.add(new Option("买入 (buy)", "buy"));
      dirSel.value = rowState.direction;
      dirSel.disabled = ui.busy;
      dirSel.onchange = () => {
        rowState.direction = dirSel.value;
        saveDraft(ui.sessionId, "rolling", st);
        paint();
      };

      const qTd = add(tr, "td");
      const qInp = add(qTd, "input", "", "sim-compact-input");
      qInp.placeholder = "电量 MWh";
      qInp.value = rowState.quantity_mwh;
      qInp.disabled = ui.busy;
      qInp.oninput = () => {
        rowState.quantity_mwh = qInp.value;
        saveDraft(ui.sessionId, "rolling", st);
      };

      const pTd = add(tr, "td");
      const pInp = add(pTd, "input", "", "sim-compact-input");
      pInp.placeholder = "0 – 1500";
      pInp.value = rowState.price_yuan_mwh;
      pInp.disabled = ui.busy;
      pInp.oninput = () => {
        rowState.price_yuan_mwh = pInp.value;
        saveDraft(ui.sessionId, "rolling", st);
      };

      add(tr, "td", remAvail);

      const actTd = add(tr, "td");
      btn(
        actTd,
        "提交",
        () =>
          runTask(async (api) => {
            await api.simRollingOrder(ui.sessionId, {
              asset_id: curAid,
              period: p,
              direction: rowState.direction,
              quantity_mwh: rowState.quantity_mwh.trim(),
              price_yuan_mwh: rowState.price_yuan_mwh.trim(),
            });
            rowState.quantity_mwh = "";
            rowState.price_yuan_mwh = "";
            saveDraft(ui.sessionId, "rolling", st);
            await fetchSessionAndTab(api, ui.sessionId, "rolling");
          }),
        "sim-btn-secondary",
        ui.busy,
      );
    }

    const actions = add(formPanel, "div", "", "sim-actions");
    btn(
      actions,
      "全部提交",
      () =>
        runTask(async (api) => {
          const errs = [];
          let count = 0;
          for (const p of PERIOD_KEYS) {
            const rowState = st.rows[curAid][p];
            const qVal = rowState.quantity_mwh.trim();
            const pVal = rowState.price_yuan_mwh.trim();
            if (!qVal && !pVal) continue;
            try {
              await api.simRollingOrder(ui.sessionId, {
                asset_id: curAid,
                period: p,
                direction: rowState.direction,
                quantity_mwh: qVal,
                price_yuan_mwh: pVal,
              });
              rowState.quantity_mwh = "";
              rowState.price_yuan_mwh = "";
              count += 1;
            } catch (err) {
              errs.push(PERIOD_LABELS[p] + "：" + (err?.message || String(err)));
            }
          }
          saveDraft(ui.sessionId, "rolling", st);
          await fetchSessionAndTab(api, ui.sessionId, "rolling");
          if (errs.length) throw new Error(errs.join("；"));
          if (count === 0) throw new Error("请至少填写一个时段的申报电量与价格");
        }),
      "primary",
      ui.busy,
    );

    btn(
      actions,
      "完成滚动撮合",
      () =>
        runTask(async (api) => {
          stopRollingTimer();
          await api.simCloseRolling(ui.sessionId);
          clearDraft(ui.sessionId, "rolling");
          ui.tab = "rolling_result";
          await fetchSessionAndTab(api, ui.sessionId, "rolling_result");
        }),
      "sim-btn-secondary",
      !ownDecls.length || ui.busy,
    );
    if (!ownDecls.length) {
      add(actions, "span", "提交至少一笔滚动委托后可完成滚动撮合阶段", "sim-muted");
    }
  }

  // Record Tabs (申报列表 / 撤销记录 / 已成交)
  const recPanel = panelBox(
    main,
    "sim-panel-records",
    "滚动撮合委托与成交记录",
    "按状态查看本方挂单、撤单记录与撮合成交明细",
  );
  const recs = data.records || {};
  subTabs(
    recPanel,
    [
      ["declarations", "申报列表 (" + (recs.declarations?.length || 0) + ")"],
      ["cancellations", "撤销记录 (" + (recs.cancellations?.length || 0) + ")"],
      ["completed", "已成交 (" + (recs.completed?.length || 0) + ")"],
    ],
    ui.rollingRecordTab,
    (k) => {
      ui.rollingRecordTab = k;
      paint();
    },
  );

  if (ui.rollingRecordTab === "completed") {
    const compList = recs.completed || [];
    actionTable(
      recPanel,
      [
        "成交编号",
        "成交时间步",
        "方向",
        "资产",
        "时段",
        "成交价 元/MWh",
        "成交电量 MWh",
        "成交金额 元",
        "对手方",
      ],
      compList.map((t) => [
        t.trade_id,
        "第 " + t.step + " 轮",
        SHORT_SIDE[t.side] || t.side,
        t.asset_name || t.asset_id,
        PERIOD_LABELS[t.period] || t.period,
        t.price_yuan_mwh,
        t.quantity_mwh,
        t.amount_yuan,
        t.counterparty,
      ]),
    );
  } else {
    const ordList = recs[ui.rollingRecordTab] || [];
    const allowCancel = ui.rollingRecordTab === "declarations" && editable;
    const headers = [
      "委托编号",
      "轮次",
      "资产",
      "时段",
      "方向",
      "申报电量 MWh",
      "限价 元/MWh",
      "已成交 MWh",
      "剩余 MWh",
      "状态",
      "成交均价",
    ];
    if (allowCancel) headers.push("操作");
    actionTable(
      recPanel,
      headers,
      ordList.map((o) => [
        o.order_id,
        "第 " + o.step + " 轮",
        o.asset_name || o.asset_id,
        PERIOD_LABELS[o.period] || o.period,
        SHORT_SIDE[o.side] || o.side,
        o.quantity_mwh,
        o.price_yuan_mwh,
        o.filled_mwh,
        o.remaining_mwh,
        ROLLING_ORDER_STATUS[o.status] || o.status,
        o.avg_fill_price_yuan_mwh ?? "—",
      ]),
      allowCancel
        ? ordList.map((o) =>
            o.status === "active" || o.status === "partial"
              ? [
                  [
                    "撤单",
                    () =>
                      runTask(async (api) => {
                        await api.simCancelOrder(ui.sessionId, o.order_id);
                        await fetchSessionAndTab(api, ui.sessionId, "rolling");
                      }),
                    false,
                    "sim-btn-danger",
                  ],
                ]
              : [],
          )
        : null,
    );
  }
}

// ---------------------------------------------------------------------------
// Tab: 滚动结果 (rolling_result — Independent Result Page)
// ---------------------------------------------------------------------------

function renderRollingResult(main) {
  const data = ui.rolling;
  pageHead(
    main,
    "交易结果",
    "月度滚动撮合 · 滚动结果",
    "全阶段滚动撮合收盘汇总、均价与成交量走势及本方成交明细",
    (right) => {
      if (data) badge(right, data.status);
      btn(
        right,
        "前往月度滚动撮合",
        () => switchTab("rolling"),
        "sim-btn-secondary",
        ui.busy,
      );
    },
  );

  if (!data) {
    add(main, "p", "正在读取滚动撮合结果…", "sim-muted");
    return;
  }

  const r = data.result;
  if (!r) {
    const empty = panelBox(main, "sim-panel-result", "月度滚动撮合 · 滚动结果");
    add(empty, "div", "尚未完成：请先在“月度滚动撮合”页面提交委托并执行收盘。", "sim-note");
    btn(empty, "前往月度滚动撮合", () => switchTab("rolling"), "primary", ui.busy);
    return;
  }

  const summaryPanel = panelBox(
    main,
    "sim-panel-result",
    "滚动撮合收盘总览（共推进 " + r.final_step + " 轮）",
    "本方滚动委托、成交统计与累计中长期净合约仓位",
  );
  cards(
    summaryPanel,
    [
      ["本方委托总笔数", r.own?.order_count ?? 0, "笔"],
      ["本方成交笔数", r.own?.trade_count ?? 0, "笔"],
      ["本方滚动成交量", r.own?.filled_mwh ?? "0", "MWh", { tone: "tone-green" }],
      ["本方滚动成交额", r.own?.amount_yuan ?? "0", "元", { tone: "tone-gold" }],
      [
        "本方滚动均价",
        r.own?.avg_price_yuan_mwh ?? "—",
        r.own?.avg_price_yuan_mwh ? "元/MWh" : "",
        { tone: "tone-cyan" },
      ],
      ["累计中长期净合约量", r.contract?.quantity_mwh ?? "0", "MWh"],
      ["累计中长期净合约额", r.contract?.amount_yuan ?? "0", "元"],
    ],
    { hero: true, tone: "tone-gold" },
  );

  drawRollingMarketChart(
    summaryPanel,
    "全阶段滚动撮合均价与成交量走势",
    data.market_chart,
  );

  const detailPanel = panelBox(
    main,
    "sim-panel-records",
    "分时段 / 分资产汇总与成交明细",
    "查看峰平谷市场成交概况、各资产成交及逐笔记录",
  );

  const grid = add(detailPanel, "div", "", "sim-grid");
  const pBox = sectionBlock(grid, "按时段市场与本方成交汇总");
  actionTable(
    pBox,
    ["时段", "市场成交笔数", "市场成交量 MWh", "市场均价", "本方成交量 MWh", "本方成交额 元"],
    PERIOD_KEYS.map((p) => {
      const mp = r.periods?.[p] || {};
      const op = r.own?.by_period?.[p] || {};
      return [
        PERIOD_LABELS[p],
        mp.trade_count ?? 0,
        mp.total_quantity_mwh ?? "0",
        mp.avg_price_yuan_mwh ?? "—",
        op.filled_mwh ?? "0",
        op.amount_yuan ?? "0",
      ];
    }),
  );

  const aBox = sectionBlock(grid, "按资产 / 客户本方滚动成交汇总");
  actionTable(
    aBox,
    ["资产", "成交笔数", "成交电量 MWh", "成交金额 元", "成交均价"],
    (data.assets || []).map((a) => {
      const oa = r.own?.by_asset?.[a.asset_id] || {};
      return [
        a.name,
        oa.trade_count ?? 0,
        oa.filled_mwh ?? "0",
        oa.amount_yuan ?? "0",
        oa.avg_price_yuan_mwh ?? "—",
      ];
    }),
  );

  const tradeBlock = sectionBlock(detailPanel, "本方滚动成交明细");
  actionTable(
    tradeBlock,
    ["成交编号", "轮次", "时段", "方向", "资产", "成交价 元/MWh", "电量 MWh", "金额 元", "对手方"],
    (data.records?.completed || []).map((t) => [
      t.trade_id,
      "第 " + t.step + " 轮",
      PERIOD_LABELS[t.period] || t.period,
      SHORT_SIDE[t.side] || t.side,
      t.asset_name || t.asset_id,
      t.price_yuan_mwh,
      t.quantity_mwh,
      t.amount_yuan,
      t.counterparty,
    ]),
  );
}

// ---------------------------------------------------------------------------
// Tab: 日前交易 (day_ahead)
// ---------------------------------------------------------------------------

function renderDayAhead(main) {
  const data = ui.dayAhead;
  const req = data?.requirements || {};
  pageHead(
    main,
    "交易阶段 3 / 3",
    "日前交易",
    data
      ? data.node_count +
          " 节点 · " +
          (req.intervals || 96) +
          " 点 × " +
          (req.slot_minutes || 15) +
          " 分钟 · " +
          (data.role === "power"
            ? "发电侧：按机组提交严格递增的连续容量分段报价（适用全天 96 点）"
            : "售电侧：按代理客户分别申报 96 点负荷曲线（0 – " +
              (req.max_load_mw || "5000") +
              " MW）")
      : "多节点 96 点日前申报与出清",
    (right) => {
      if (data) badge(right, data.status);
      btn(
        right,
        "查看日前结果页",
        () => switchTab("day_ahead_result"),
        data?.status === "done" ? "primary" : "sim-btn-secondary",
        ui.busy,
      );
    },
  );

  if (!data) {
    add(main, "p", "正在读取日前交易…", "sim-muted");
    return;
  }

  const readonly = isReadonly();
  const editable = data.status === "open" && !readonly;
  const st = ensureDayAheadState(ui.sessionId, data, false);
  const labels = req.labels || [];

  if (data.status === "locked") {
    const lockPanel = panelBox(main, "sim-panel-stats", "阶段尚未解锁");
    add(lockPanel, "div", "请先完成月度滚动撮合收盘后再进入日前交易。", "sim-note");
  }

  if (Array.isArray(req.price_forecast_96) && req.price_forecast_96.length) {
    const marketPanel = panelBox(
      main,
      "sim-panel-market",
      "日前市场 96 点价格预测参考",
      "辅助制定发电报价阶梯或核对代理客户峰谷负荷分布",
    );
    drawLineChart96(
      marketPanel,
      "日前市场 96 点价格预测参考曲线（元/MWh）",
      labels,
      [{ label: "价格预测", values: req.price_forecast_96, color: "#ffc369" }],
      "元/MWh",
    );
    renderWide96Table(marketPanel, labels, [["价格预测 元/MWh", req.price_forecast_96]]);
  }

  // Declaration Workbench Panel
  const workPanel = panelBox(
    main,
    "sim-panel-form",
    data.role === "power" ? "发电侧机组容量分段申报工作台" : "售电侧客户 96 点负荷申报工作台",
    editable
      ? "编辑并保存全部机组 / 客户申报后，点击出清并发布结果"
      : "当前阶段处于非编辑状态，以下展示已保存申报数据",
  );

  if (data.role === "power" && st) {
    const units = req.units || [];
    subTabs(
      workPanel,
      units.map((u) => [
        u.asset_id,
        u.name + "（节点 " + u.node + " · " + u.capacity_mw + " MW）",
      ]),
      st.selectedUnit,
      (uid) => {
        st.selectedUnit = uid;
        if (editable) saveDraft(ui.sessionId, "day_ahead", st);
        paint();
      },
    );

    const curUnit = units.find((u) => u.asset_id === st.selectedUnit) || units[0];
    if (curUnit) {
      const maxSegs = curUnit.max_segments || 10;
      const unitBox = sectionBlock(
        workPanel,
        curUnit.name +
          "（" +
          curUnit.asset_id +
          " · 节点 " +
          curUnit.node +
          " · 装机 " +
          curUnit.capacity_mw +
          " MW · 最小出力 " +
          curUnit.min_output_mw +
          " MW · 最多 " +
          maxSegs +
          " 段）",
      );

      renderWide96Table(unitBox, labels, [
        [curUnit.name + " 96点可用出力上限 MW", curUnit.availability_mw_96],
      ]);

      const segs = st.powerUnits[curUnit.asset_id] || [];
      if (editable) {
        const wrap = add(unitBox, "div", "", "sim-scroll");
        const tbl = add(wrap, "table");
        const head = tbl.createTHead().insertRow();
        for (const h of [
          "段号",
          "起始出力 MW",
          "终止出力 MW",
          "报价 元/MWh",
          "操作",
        ]) {
          add(head, "th", h);
        }
        const tbody = tbl.createTBody();
        segs.forEach((seg, idx) => {
          const tr = tbody.insertRow();
          add(tr, "td", "第 " + (idx + 1) + " 段");
          for (const key of ["start_mw", "end_mw", "price_yuan_mwh"]) {
            const td = add(tr, "td");
            const inp = add(td, "input", "", "sim-compact-input");
            inp.value = seg[key];
            inp.disabled = ui.busy;
            inp.oninput = () => {
              seg[key] = inp.value;
              saveDraft(ui.sessionId, "day_ahead", st);
            };
          }
          const opTd = add(tr, "td");
          btn(
            opTd,
            "删除",
            () => {
              segs.splice(idx, 1);
              saveDraft(ui.sessionId, "day_ahead", st);
              paint();
            },
            "sim-btn-danger",
            ui.busy || segs.length <= 1,
          );
        });

        const unitActions = add(unitBox, "div", "", "sim-actions");
        btn(
          unitActions,
          "新增一段",
          () => {
            const lastEnd = segs.length ? segs[segs.length - 1].end_mw : "0";
            segs.push({
              start_mw: String(lastEnd ?? "0"),
              end_mw: String(curUnit.capacity_mw ?? ""),
              price_yuan_mwh: "",
            });
            saveDraft(ui.sessionId, "day_ahead", st);
            paint();
          },
          "sim-btn-secondary",
          ui.busy || segs.length >= maxSegs,
        );
      } else {
        const subSegs =
          (data.submission?.units || []).find(
            (u) => u.asset_id === curUnit.asset_id,
          )?.segments || [];
        actionTable(
          unitBox,
          ["段号", "起始出力 MW", "终止出力 MW", "申报价格 元/MWh"],
          subSegs.map((seg, idx) => [
            "第 " + (idx + 1) + " 段",
            seg.start_mw,
            seg.end_mw,
            seg.price_yuan_mwh,
          ]),
        );
      }
    }
  } else if (data.role === "seller" && st) {
    const customers = req.customers || [];
    subTabs(
      workPanel,
      customers.map((c) => [
        c.asset_id,
        c.name + "（节点 " + c.node + " · 月需求 " + c.monthly_demand_mwh + " MWh）",
      ]),
      st.selectedCustomer,
      (cid) => {
        st.selectedCustomer = cid;
        if (editable) saveDraft(ui.sessionId, "day_ahead", st);
        paint();
      },
    );

    const curCust =
      customers.find((c) => c.asset_id === st.selectedCustomer) || customers[0];
    if (curCust) {
      const custBox = sectionBlock(workPanel, "");
      const custLoads = st.sellerCustomers[curCust.asset_id] || [];
      const hdr = add(custBox, "div", "", "sim-actions");
      add(
        hdr,
        "h4",
        curCust.name +
          "（" +
          curCust.asset_id +
          " · 节点 " +
          curCust.node +
          " · 输配电价 " +
          curCust.delivery_price_yuan_mwh +
          " 元/MWh · 典型日 " +
          sumSlotMwh96(curCust.typical_load_96_mw) +
          " MWh）",
      );
      if (editable) {
        btn(
          hdr,
          "填入典型负荷曲线",
          () => {
            st.sellerCustomers[curCust.asset_id] = Array.from(
              { length: 96 },
              (_, idx) => String(curCust.typical_load_96_mw?.[idx] ?? "0"),
            );
            saveDraft(ui.sessionId, "day_ahead", st);
            paint();
          },
          "sim-btn-secondary",
          ui.busy,
        );

        rangePicker(custBox, (start, end) => {
          Array.from(slotGrid.children).forEach((label, i) => {
            label.hidden = i < start || i >= end;
          });
          slotGrid.scrollTop = 0;
        });
        const slotGrid = add(custBox, "div", "", "sim-slot-grid");
        for (let i = 0; i < 96; i++) {
          const lbl = add(
            slotGrid,
            "label",
            (i + 1) + " · " + (labels[i] || "") + " (MW)",
          );
          const inp = add(lbl, "input");
          inp.inputMode = "decimal";
          inp.value = custLoads[i] ?? "0";
          inp.disabled = ui.busy;
          inp.oninput = () => {
            custLoads[i] = inp.value;
            saveDraft(ui.sessionId, "day_ahead", st);
          };
        }
      } else {
        const subSeries =
          (data.submission?.customers || []).find(
            (c) => c.asset_id === curCust.asset_id,
          )?.load_96_mw || [];
        renderWide96Table(custBox, labels, [
          ["已申报 96 点负荷 MW", subSeries],
          ["典型日 96 点负荷 MW", curCust.typical_load_96_mw],
        ]);
      }
    }
  }

  const submitDayAheadForm = () =>
    runTask(async (api) => {
      let payload;
      if (data.role === "power") {
        const units = req.units || [];
        payload = {
          units: units.map((u) => ({
            asset_id: u.asset_id,
            segments: (st.powerUnits[u.asset_id] || []).map((seg) => ({
              start_mw: String(seg.start_mw ?? "").trim(),
              end_mw: String(seg.end_mw ?? "").trim(),
              price_yuan_mwh: String(seg.price_yuan_mwh ?? "").trim(),
            })),
          })),
        };
      } else {
        const customers = req.customers || [];
        payload = {
          customers: customers.map((c) => ({
            asset_id: c.asset_id,
            load_96_mw: Array.from({ length: 96 }, (_, idx) =>
              String(st.sellerCustomers[c.asset_id]?.[idx] ?? "").trim(),
            ),
          })),
        };
      }
      await api.simSubmitDayAhead(ui.sessionId, payload);
      clearDraft(ui.sessionId, "day_ahead");
      await fetchSessionAndTab(api, ui.sessionId, "day_ahead", true);
    });

  if (editable) {
    const actions = add(workPanel, "div", "", "sim-actions");
    if (data.role === "seller") {
      btn(
        actions,
        "提交当前客户及全部客户负荷",
        submitDayAheadForm,
        "primary",
        ui.busy,
      );
      btn(actions, "提交全部客户", submitDayAheadForm, "sim-btn-secondary", ui.busy);
    } else {
      btn(actions, "提交申报", submitDayAheadForm, "primary", ui.busy);
    }
    btn(
      actions,
      "出清并发布结果",
      () =>
        runTask(async (api) => {
          await api.simClearDayAhead(ui.sessionId);
          clearDraft(ui.sessionId, "day_ahead");
          ui.tab = "day_ahead_result";
          await fetchSessionAndTab(api, ui.sessionId, "day_ahead_result", true);
        }),
      "sim-btn-secondary",
      !data.submission || ui.busy,
    );
    if (!data.submission) {
      add(actions, "span", "请先提交日前申报并校验通过后，再执行日前市场出清", "sim-muted");
    }
  }

  // Saved submission summary panel
  const subPanel = panelBox(
    main,
    "sim-panel-records",
    "已保存日前申报摘要",
    "展示后端已校验保存的最新日前申报快照",
  );
  const subBox = add(subPanel, "div", "", "sim-note");
  if (!data.submission) {
    add(subBox, "p", "尚未提交日前申报。", "sim-muted");
  } else if (data.role === "power") {
    for (const item of data.submission.units || []) {
      const desc = (item.segments || [])
        .map(
          (s) =>
            "[" +
            s.start_mw +
            "–" +
            s.end_mw +
            " MW @ " +
            s.price_yuan_mwh +
            " 元/MWh]",
        )
        .join("，");
      add(subBox, "p", item.asset_id + "：" + desc);
    }
  } else {
    for (const item of data.submission.customers || []) {
      add(
        subBox,
        "p",
        item.asset_id +
          "：96 点折合日申报电量 " +
          sumSlotMwh96(item.load_96_mw) +
          " MWh",
      );
    }
  }
}

// ---------------------------------------------------------------------------
// Tab: 日前结果 (day_ahead_result — Independent Result Page)
// ---------------------------------------------------------------------------

function renderDayAheadResult(main) {
  const data = ui.dayAhead;
  pageHead(
    main,
    "交易结果",
    "日前交易 · 日前结果",
    data
      ? data.node_count + " 节点网络 · 96 点节点边际电价、负荷、联络线潮流与中标明细"
      : "96 点多节点日前出清结果",
    (right) => {
      if (data) badge(right, data.status);
      btn(
        right,
        "前往日前交易",
        () => switchTab("day_ahead"),
        "sim-btn-secondary",
        ui.busy,
      );
    },
  );

  if (!data) {
    add(main, "p", "正在读取日前市场出清结果…", "sim-muted");
    return;
  }

  const r = data.result;
  if (!r) {
    const empty = panelBox(main, "sim-panel-result", "日前交易 · 日前结果");
    add(empty, "div", "尚未出清：请先在“日前交易”页面提交申报并执行多节点日前出清。", "sim-note");
    btn(empty, "前往日前交易", () => switchTab("day_ahead"), "primary", ui.busy);
    return;
  }

  const summaryPanel = panelBox(
    main,
    "sim-panel-result",
    "日前市场出清核心指标（" + data.node_count + " 节点网络）",
    "各节点日均边际电价、系统调度总费用与本方日总中标 / 申报电量",
  );

  const sum = r.summary || {};
  const avgPrices = sum.avg_prices_yuan_mwh || {};
  const nodeIds = Object.keys(avgPrices);
  const lineIds = Object.keys(r.curves?.flows_mw || {});

  const cardItems = [
    ...nodeIds.map((nid) => ["节点 " + nid + " 均价", avgPrices[nid], "元/MWh", { tone: "tone-gold" }]),
    ["系统总调度费用", sum.total_yuan, "元"],
    ["系统总负荷电量", sum.total_load_mwh, "MWh", { tone: "tone-cyan" }],
    ["跨线绝对潮流电量", sum.total_flow_abs_mwh, "MWh"],
    ["系统总缺供电量", sum.shortage_mwh, "MWh"],
  ];
  if (data.role === "power") {
    cardItems.push(["本企业总中标电量", sum.player?.total_award_mwh ?? "0", "MWh", { tone: "tone-green" }]);
    for (const [aid, val] of Object.entries(sum.player?.award_by_unit || {})) {
      cardItems.push([aid + " 中标电量", val, "MWh"]);
    }
  } else {
    cardItems.push(["本企业总申报电量", sum.player?.declared_load_mwh ?? "0", "MWh", { tone: "tone-green" }]);
    for (const [cid, val] of Object.entries(sum.player?.by_customer_mwh || {})) {
      cardItems.push([cid + " 申报电量", val, "MWh"]);
    }
  }
  cards(summaryPanel, cardItems, { hero: true, tone: "tone-gold" });

  // 96-point Canvas charts in dedicated chart panel
  const chartPanel = panelBox(
    main,
    "sim-panel-market",
    "96 点节点边际电价与电网潮流曲线",
    "可视化对比各节点分时电价、系统总负荷及跨区联络线潮流",
  );
  drawLineChart96(
    chartPanel,
    "96 点各节点日前边际电价曲线（元/MWh）",
    r.labels,
    nodeIds.map((nid, idx) => ({
      label: "节点 " + nid + " 电价",
      values: r.curves?.prices_yuan_mwh?.[nid] || [],
      color: CHART_COLORS[idx % CHART_COLORS.length],
    })),
    "元/MWh",
  );

  const flowAndLoadSeries = [
    {
      label: "系统总负荷",
      values: r.curves?.total_load_mw || [],
      color: "#4da3ff",
    },
    ...lineIds.map((lid, idx) => ({
      label: "联络线 " + lid + " 潮流",
      values: r.curves?.flows_mw?.[lid] || [],
      color: CHART_COLORS[(idx + 1) % CHART_COLORS.length],
    })),
  ];
  drawLineChart96(
    chartPanel,
    "96 点系统总负荷与联络线潮流曲线（MW）",
    r.labels,
    flowAndLoadSeries,
    "MW",
  );

  // 96-row complete clearing table in dedicated records panel
  const tablePanel = panelBox(
    main,
    "sim-panel-records",
    "96 时段节点电价、负荷、潮流与出清结果明细表",
    "完整展示全天 96 个 15 分钟时段的节点电价、线路潮流与中标 / 申报出力",
  );
  const playerUnits =
    data.role === "power" ? (data.requirements?.units || []) : [];
  const playerCustomers =
    data.role === "seller" ? (data.requirements?.customers || []) : [];

  const headers = [
    "时段",
    "时间",
    ...nodeIds.map((nid) => "节点" + nid + "电价"),
    ...nodeIds.map((nid) => "节点" + nid + "负荷MW"),
    ...lineIds.map((lid) => "线路" + lid + "潮流MW"),
    ...nodeIds.map((nid) => "节点" + nid + "缺供MW"),
    "时段总费用 元",
    ...(data.role === "power"
      ? playerUnits.map((u) => u.name + "中标MW")
      : [
          "本方总申报MW",
          ...playerCustomers.map((c) => c.name + "申报MW"),
        ]),
  ];

  const rows = (r.rows || []).map((row) => {
    const unitMap = {};
    for (const u of row.player?.units || []) unitMap[u.asset_id] = u.award_mw;
    const custMap = {};
    for (const c of row.player?.customers || []) custMap[c.asset_id] = c.load_mw;

    return [
      row.slot,
      row.time,
      ...nodeIds.map((nid) => row.prices_yuan_mwh?.[nid] ?? "—"),
      ...nodeIds.map((nid) => row.loads_mw?.[nid] ?? "—"),
      ...lineIds.map((lid) => row.flows_mw?.[lid] ?? "—"),
      ...nodeIds.map((nid) => row.shortage_mw?.[nid] ?? "0"),
      row.total_cost_yuan,
      ...(data.role === "power"
        ? playerUnits.map((u) => unitMap[u.asset_id] ?? "0")
        : [
            row.player?.load_mw ?? "0",
            ...playerCustomers.map((c) => custMap[c.asset_id] ?? "0"),
          ]),
    ];
  });

  actionTable(tablePanel, headers, rows);
  renderMethodology(tablePanel, r.methodology);
  add(tablePanel, "p", r.notice || DISCLAIMER, "sim-note");
}

// ---------------------------------------------------------------------------
// Tab: 结算报告 (settlement — Independent Result Page)
// ---------------------------------------------------------------------------

function renderSettlementSummaryTable(parent, reportObj, role) {
  const rows = reportObj?.rows || [];
  const tot = reportObj?.total;
  const allEntries = [
    ...rows.map((r) => ({ label: r.asset_name + " (" + r.asset_id + " · 节点" + r.node + ")", data: r })),
    ...(tot ? [{ label: "公司合计", data: tot }] : []),
  ];

  const commonHeaders = [
    "资产 / 客户",
    "合约电量 MWh",
    "合约金额 元",
    "日前电量 MWh",
    "实际电量 MWh",
    "日前现货电费 元",
    "中长期差价电费 元",
    "实时偏差电费 元",
  ];
  const roleHeaders =
    role === "power"
      ? ["燃料成本 元", "环保成本 元", "空载成本 元"]
      : ["零售收入 元", "输配代收收入 元", "输配代付成本 元"];
  const tailHeaders = ["总收入 元", "总成本 元", "利润 元", "度电利润 元/MWh"];

  actionTable(
    parent,
    [...commonHeaders, ...roleHeaders, ...tailHeaders],
    allEntries.map(({ label, data }) => [
      label,
      data.contract_quantity_mwh,
      data.contract_amount_yuan,
      data.da_mwh,
      data.actual_mwh,
      data.spot_amount_yuan,
      data.difference_yuan,
      data.rt_deviation_yuan,
      ...(role === "power"
        ? [data.fuel_cost_yuan, data.environment_cost_yuan, data.no_load_cost_yuan]
        : [data.retail_income_yuan, data.delivery_income_yuan, data.delivery_cost_yuan]),
      data.total_income_yuan,
      data.total_cost_yuan,
      data.profit_yuan,
      data.unit_profit_yuan_mwh,
    ]),
  );
}

function renderSettlement(main) {
  const ready = Boolean(ui.session?.settlement_ready);
  const data = ui.settlement;

  pageHead(
    main,
    "结算与对账",
    "月度综合结算报告",
    data
      ? data.role_label +
          " · " +
          data.month +
          "（" +
          data.days +
          " 天 · " +
          data.node_count +
          " 节点） · " +
          (data.notice || DISCLAIMER)
      : "全月收益成本总览、完整科目明细与月 / 日 / 分时三层对账报表",
    (right) => {
      if (ready) {
        badge(right, "done", "已生成");
        btn(
          right,
          "重新计算结算",
          () =>
            runTask(async (api) => {
              ui.settlement = await api.simCalculateSettlement(ui.sessionId);
            }),
          "primary",
          !ui.session?.settlement_ready || ui.busy,
        );
      } else {
        badge(right, "locked", "待解锁");
      }
    },
  );

  if (!ready) {
    const panel = panelBox(main, "sim-panel-result", "月度综合结算报告");
    add(panel, "div", "尚未完成：请先在“日前交易”完成申报与出清后再查看结算报告。", "sim-note");
    btn(panel, "前往日前交易", () => switchTab("day_ahead"), "primary", ui.busy);
    return;
  }

  if (!data) {
    add(main, "p", "正在生成结算报告…", "sim-muted");
    return;
  }

  const heroPanel = panelBox(
    main,
    "sim-panel-result",
    "月度收益与利润总览",
    "汇总中长期合约、现货电费、偏差费用与全月净利润表现",
  );

  cards(
    heroPanel,
    [
      ["净合约电量", data.contract_quantity_mwh, "MWh", { tone: "tone-cyan" }],
      ["净合约金额", data.contract_amount_yuan, "元", { tone: "tone-cyan" }],
      ["全月实际电量", data.total_actual_mwh, "MWh"],
      ["全月总收入", data.revenue_yuan, "元", { tone: "tone-green" }],
      ["全月总成本", data.cost_yuan, "元"],
      ["月度净利润", data.profit_yuan, "元", { tone: "tone-gold", signed: true }],
      [
        "单位电量利润",
        data.unit_profit_yuan_mwh,
        "元/MWh",
        { tone: "tone-gold", signed: true },
      ],
    ],
    { hero: true, tone: "tone-gold" },
  );

  const comp = data.components || {};
  const compPanel = panelBox(
    main,
    "sim-panel-stats",
    "结算科目明细表（全月完整科目）",
    "列示合约、现货、偏差及角色专属成本/收入各科目汇总",
  );
  actionTable(
    compPanel,
    ["结算科目", "数值", "单位"],
    [
      ["中长期合约电量 (contract_volume_mwh)", comp.contract_volume_mwh, "MWh"],
      ["中长期合约金额 (contract_amount_yuan)", comp.contract_amount_yuan, "元"],
      ["中长期差价电费 (difference_yuan)", comp.difference_yuan, "元"],
      ["日前现货电费 (spot_amount_yuan)", comp.spot_amount_yuan, "元"],
      ["实时偏差电费 (rt_deviation_yuan)", comp.rt_deviation_yuan, "元"],
      ["燃料成本 (fuel_cost_yuan)", comp.fuel_cost_yuan, "元"],
      ["环保成本 (environment_cost_yuan)", comp.environment_cost_yuan, "元"],
      ["空载成本 (no_load_cost_yuan)", comp.no_load_cost_yuan, "元"],
      ["零售电费收入 (retail_income_yuan)", comp.retail_income_yuan, "元"],
      ["输配代收收入 (delivery_income_yuan)", comp.delivery_income_yuan, "元"],
      ["输配代付成本 (delivery_cost_yuan)", comp.delivery_cost_yuan, "元"],
      ["总收入 (total_income_yuan)", comp.total_income_yuan, "元"],
      ["总成本 (total_cost_yuan)", comp.total_cost_yuan, "元"],
      ["月度净利润 (profit_yuan)", comp.profit_yuan, "元"],
      ["总实际电量 (total_actual_mwh)", comp.total_actual_mwh, "MWh"],
      ["度电利润 (unit_profit_yuan_mwh)", comp.unit_profit_yuan_mwh, "元/MWh"],
    ],
  );

  // Report Tabs (月结算 / 日结算 / 分时结算 96 时段)
  const repPanel = panelBox(
    main,
    "sim-panel-records",
    "分层对账结算报表",
    "切换月结算、典型日结算与 96 时段分时对账明细",
  );
  subTabs(
    repPanel,
    [
      ["monthly", "月结算（基于公司与资产全月汇总）"],
      ["daily", "日结算（典型日基于机组 / 客户）"],
      ["hourly", "分时结算（典型日 96 时段明细）"],
    ],
    ui.settlementReportTab,
    (k) => {
      ui.settlementReportTab = k;
      paint();
    },
  );

  const reports = data.reports || {};
  if (ui.settlementReportTab === "monthly") {
    renderSettlementSummaryTable(repPanel, reports.monthly, data.role);
  } else if (ui.settlementReportTab === "daily") {
    renderSettlementSummaryTable(repPanel, reports.daily, data.role);
  } else {
    const hourly = reports.hourly || [];
    const monthlyRows = reports.monthly?.rows || [];
    const scopeBar = add(repPanel, "div", "", "sim-actions");
    const scopeLbl = add(scopeBar, "label", "查看范围：", "sim-inline-label");
    const scopeSel = add(scopeLbl, "select");
    scopeSel.add(new Option("公司汇总（全部资产/客户）", "total"));
    for (const r of monthlyRows) {
      scopeSel.add(
        new Option(r.asset_name + " (" + r.asset_id + " · 节点" + r.node + ")", r.asset_id),
      );
    }
    if (
      ui.settlementHourlyScope !== "total" &&
      !monthlyRows.some((r) => r.asset_id === ui.settlementHourlyScope)
    ) {
      ui.settlementHourlyScope = "total";
    }
    scopeSel.value = ui.settlementHourlyScope;
    scopeSel.onchange = () => {
      ui.settlementHourlyScope = scopeSel.value;
      paint();
    };

    const nodeIds = Object.keys(hourly[0]?.prices_yuan_mwh || {});
    const headers = [
      "时段",
      "时间",
      ...nodeIds.map((nid) => "节点" + nid + "日前价"),
      "实时价",
      "合约分解 MWh",
      "日前电量 MWh",
      "实际电量 MWh",
      "日前现货 元",
      "差价电费 元",
      "实时偏差 元",
      ...(data.role === "power"
        ? ["燃料成本 元", "环保成本 元", "空载成本 元"]
        : ["零售收入 元", "输配代收 元", "输配代付 元"]),
      "总收入 元",
      "总成本 元",
      "利润 元",
    ];

    const hRows = hourly.map((slotItem) => {
      const target =
        ui.settlementHourlyScope === "total"
          ? slotItem.total || {}
          : (slotItem.rows || []).find(
              (x) => x.asset_id === ui.settlementHourlyScope,
            ) || {};
      return [
        slotItem.slot,
        slotItem.time,
        ...nodeIds.map((nid) => slotItem.prices_yuan_mwh?.[nid] ?? "—"),
        slotItem.rt_price_yuan_mwh,
        target.contract_mwh ?? target.contract_quantity_mwh ?? "0",
        target.da_mwh ?? "0",
        target.actual_mwh ?? "0",
        target.spot_amount_yuan ?? "0.00",
        target.difference_yuan ?? "0.00",
        target.rt_deviation_yuan ?? "0.00",
        ...(data.role === "power"
          ? [
              target.fuel_cost_yuan ?? "0.00",
              target.environment_cost_yuan ?? "0.00",
              target.no_load_cost_yuan ?? "0.00",
            ]
          : [
              target.retail_income_yuan ?? "0.00",
              target.delivery_income_yuan ?? "0.00",
              target.delivery_cost_yuan ?? "0.00",
            ]),
        target.total_income_yuan ?? "0.00",
        target.total_cost_yuan ?? "0.00",
        target.profit_yuan ?? "0.00",
      ];
    });
    actionTable(repPanel, headers, hRows);
  }

  renderMethodology(repPanel, data.methodology);
  add(repPanel, "p", DISCLAIMER, "sim-note");
}

// ---------------------------------------------------------------------------
// Session Header Bar & 4-Step Stepper
// ---------------------------------------------------------------------------

function renderSessionBar(main, s) {
  const readonly = isReadonly();
  const bar = add(
    main,
    "div",
    "",
    readonly ? "sim-session-bar is-readonly" : "sim-session-bar",
  );
  add(bar, "strong", s.scenario_title, "sim-session-title");
  const meta = add(bar, "div", "", "sim-session-meta");
  add(
    meta,
    "span",
    s.role_label + "（" + s.role_tag + "）",
    "sim-role-pill " + (s.role === "seller" ? "role-seller" : "role-power"),
  );
  add(
    meta,
    "span",
    (s.node_count ?? 2) +
      " 节点" +
      (Array.isArray(s.node_ids) ? " (" + s.node_ids.join("/") + ")" : ""),
    "sim-meta-chip",
  );
  add(meta, "span", "第 " + s.attempt_no + " 次", "sim-meta-chip");
  badge(
    meta,
    s.status === "completed" ? "done" : "open",
    SESSION_STATUS[s.status] || s.status,
  );
  if (readonly) {
    add(bar, "span", "已完成历史场次 · 只读", "sim-readonly-banner");
  }
}

function renderStepper(main, s) {
  const stageMap = stageStatusMap(s);
  const steps = [
    {
      num: "1",
      key: "central",
      related: ["central", "central_result"],
      label: "月度集中竞价",
      state: stageMap.central || "locked",
      stateText: STAGE_LABELS[stageMap.central || "locked"] || "待进行",
    },
    {
      num: "2",
      key: "rolling",
      related: ["rolling", "rolling_result"],
      label: "月度滚动撮合",
      state: stageMap.rolling || "locked",
      stateText: STAGE_LABELS[stageMap.rolling || "locked"] || "待进行",
    },
    {
      num: "3",
      key: "day_ahead",
      related: ["day_ahead", "day_ahead_result"],
      label: "日前交易",
      state: stageMap.day_ahead || "locked",
      stateText: STAGE_LABELS[stageMap.day_ahead || "locked"] || "待进行",
    },
    {
      num: "4",
      key: "settlement",
      related: ["settlement"],
      label: "结算报告",
      state: s.settlement_ready ? "done" : "locked",
      stateText: s.settlement_ready ? "可查看" : "待解锁",
    },
  ];

  const stepper = add(main, "div", "", "sim-stepper");
  stepper.setAttribute("aria-label", "仿真流程进度");
  for (const step of steps) {
    const isCurrent = step.related.includes(ui.tab);
    const cls =
      "sim-step is-" + step.state + (isCurrent ? " is-current" : "");
    const item = add(stepper, "div", "", cls);
    item.tabIndex = ui.busy ? -1 : 0;
    if (isCurrent) item.setAttribute("aria-current", "step");
    item.setAttribute("aria-disabled", String(ui.busy));
    item.setAttribute("role", "button");
    item.onclick = () => {
      if (!ui.busy) switchTab(step.key);
    };
    item.onkeydown = (e) => {
      if ((e.key === "Enter" || e.key === " ") && !ui.busy) {
        e.preventDefault();
        switchTab(step.key);
      }
    };
    add(item, "span", step.num, "sim-step-num");
    const body = add(item, "div", "", "sim-step-body");
    add(body, "span", step.label, "sim-step-label");
    add(body, "span", step.stateText, "sim-step-state");
  }
}

// ---------------------------------------------------------------------------
// Root Paint & Entry Point
// ---------------------------------------------------------------------------

function paint() {
  const root = ui.root;
  if (!root) return;
  disconnectObservers();
  root.replaceChildren();

  const head = add(root, "div", "", "sim-head");
  const brand = add(head, "div", "", "sim-head-brand");
  add(brand, "h2", "电力交易仿真");
  add(brand, "span", "仿真工作区", "sim-head-tag");
  add(head, "span", DISCLAIMER, "sim-muted");
  btn(
    head,
    "返回工作台",
    () => {
      stopRollingTimer();
      if (ui.back) ui.back();
    },
    "sim-btn-ghost",
    false,
  );

  const layout = add(root, "div", "", "sim-layout");
  const nav = add(layout, "nav", "", "sim-nav");
  nav.setAttribute("aria-label", "仿真导航");

  const stageMap = stageStatusMap(ui.session);
  const tabTitleByKey = Object.fromEntries(SESSION_TABS);

  // Group 1: 训练入口
  const entryGroup = add(nav, "div", "", "sim-nav-group");
  add(entryGroup, "div", "训练入口", "sim-nav-group-label");
  navButton(entryGroup, "我的仿真", () => goHome(), ui.screen === "home");

  if (ui.screen === "session") {
    for (const key of ["info", "tasks"]) {
      navButton(
        entryGroup,
        tabTitleByKey[key],
        () => switchTab(key),
        ui.tab === key,
      );
    }

    // Group 2: 交易阶段
    const stageGroup = add(nav, "div", "", "sim-nav-group");
    add(stageGroup, "div", "交易阶段", "sim-nav-group-label");
    for (const key of ["central", "rolling", "day_ahead"]) {
      const stStatus = stageMap[key] || "locked";
      navButton(
        stageGroup,
        tabTitleByKey[key],
        () => switchTab(key),
        ui.tab === key,
        "is-" + stStatus,
      );
    }

    // Group 3: 结果与结算
    const resultGroup = add(nav, "div", "", "sim-nav-group");
    add(resultGroup, "div", "结果与结算", "sim-nav-group-label");
    const resultReadyMap = {
      central_result: stageMap.central === "done",
      rolling_result: stageMap.rolling === "done",
      day_ahead_result: stageMap.day_ahead === "done",
      settlement: Boolean(ui.session?.settlement_ready),
    };
    for (const key of [
      "central_result",
      "rolling_result",
      "day_ahead_result",
      "settlement",
    ]) {
      navButton(
        resultGroup,
        tabTitleByKey[key],
        () => switchTab(key),
        ui.tab === key,
        resultReadyMap[key] ? "is-ready" : "is-empty",
      );
    }
  }

  const main = add(layout, "div", "", "sim-content");
  if (ui.error) {
    const err = add(main, "p", ui.error, "sim-error");
    err.setAttribute("role", "alert");
  }

  if (ui.screen === "home") {
    stopRollingTimer();
    renderHome(main);
    return;
  }

  if (ui.session) {
    renderSessionBar(main, ui.session);
    renderStepper(main, ui.session);
  }

  if (ui.tab === "info") renderInfo(main);
  else if (ui.tab === "tasks") renderTasks(main);
  else if (ui.tab === "central") renderCentral(main);
  else if (ui.tab === "central_result") renderCentralResult(main);
  else if (ui.tab === "rolling") renderRolling(main);
  else if (ui.tab === "rolling_result") renderRollingResult(main);
  else if (ui.tab === "day_ahead") renderDayAhead(main);
  else if (ui.tab === "day_ahead_result") renderDayAheadResult(main);
  else if (ui.tab === "settlement") renderSettlement(main);

  syncRollingTimer();
}

export function showSimulation(root, back) {
  stopRollingTimer();
  ui.root = root;
  ui.back = back;
  ui.error = "";
  root.replaceChildren();
  root.hidden = false;
  if (ui.screen === "session" && ui.sessionId) {
    runTask((api) => fetchSessionAndTab(api, ui.sessionId, ui.tab), true);
  } else {
    ui.screen = "home";
    runTask((api) => fetchHome(api), true);
  }
}
