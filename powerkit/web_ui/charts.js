import { add } from "./table.js";
export function renderGridMatrix(el, slots, issues) {
  add(el, "h3", "时段质量 · " + slots + " 点");
  const grid = add(el, "div", "", "matrix");
  const types = {
    MISSING_SLOT: "缺失",
    DUPLICATE_SLOT: "重复",
    ZERO_VALUE: "零值",
    NEGATIVE_PRICE: "负价",
  };
  for (let i = 1; i <= slots; i++) {
    const list = issues.filter((x) => x.slot === i);
    const b = add(grid, "button", i);
    b.dataset.slot = i;
    for (const code of new Set(list.map((x) => x.code))) {
      add(b, "span", types[code] || "非法", types[code] ? code : "bad");
    }
    b.title = list.map((x) => x.message).join("\n") || "正常";
  }
}
export function renderLinkedCharts(el, data, selectedSlot, onSelect) {
  const comparison = "cost_a" in data[0];
  const groups = [
    [
      "电量 · MWh",
      comparison
        ? ["q_da_a", "q_da_b", "q_actual"]
        : ["q_contract", "q_da", "q_actual"],
      comparison ? ["日前 A", "日前 B", "模拟实际"] : ["合约", "日前", "实际"],
    ],
    ["电价 · CNY/MWh", ["p_da", "p_rt"], ["日前", "实时"]],
    [
      comparison ? "成本 B − A · 元" : "相对日前全覆盖 · 元",
      [comparison ? "delta_b_minus_a" : "spread_effect"],
      [],
    ],
  ];
  const colors = ["#4da3ff", "#ffc369", "#4fd1a5"];
  const canvas = add(el, "canvas");
  canvas.setAttribute("aria-label", "电量、电价与增减成本，共享全天时间轴");
  const ctx = canvas.getContext("2d");
  const n = data.length,
    h = 390;
  let width, step;
  function draw() {
    width = canvas.clientWidth;
    if (!width) return;
    const scale = devicePixelRatio;
    canvas.width = width * scale;
    canvas.height = h * scale;
    ctx.scale(scale, scale);
    ctx.font = width < 360 ? "10px system-ui" : "12px system-ui";
    step = (width - 72) / n;
    const x = (i) => 60 + (i + 0.5) * step;
    groups.forEach(([title, keys, labels], g) => {
      const top = g * 122 + 30;
      const vals = keys.map((k) => data.map((r) => Number(r[k])));
      const min = Math.min(0, ...vals.flat()),
        max = Math.max(0, ...vals.flat()) || (min ? 0 : 1);
      const y = (v) => top + (80 * (max - v)) / (max - min);
      ctx.fillStyle = "#dae6fa";
      ctx.fillText(title, 0, top - 15);
      labels.forEach((label, j) => {
        ctx.fillStyle = colors[j];
        ctx.fillText("● " + label, width - (width < 360 ? 48 : 64) * (labels.length - j), top - 15);
      });
      for (const v of new Set([min, 0, max])) {
        ctx.fillStyle = v ? "#263956" : "#526581";
        ctx.fillRect(60, y(v), step * n, 1);
        ctx.fillStyle = "#93a4c3";
        ctx.fillText(String(+v.toPrecision(4)), 0, y(v) + 3, 55);
      }
      ctx.fillStyle = "#4da3ff29";
      ctx.fillRect(x(selectedSlot - 1) - step / 2, top, step, 80);
      vals.forEach((vs, j) => {
        ctx.strokeStyle = ctx.fillStyle = colors[j];
        ctx.lineWidth = 2;
        ctx.setLineDash(j === 1 ? [5, 4] : []);
        ctx.beginPath();
        vs.forEach((v, i) => {
          if (g === 2) {
            ctx.fillStyle = v < 0 ? "#4fd1a5" : "#ff9676";
            ctx.fillRect(x(i) - 0.35 * step, y(0), step * 0.7, y(v) - y(0));
          } else ctx.lineTo(x(i), y(v));
        });
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(
          x(selectedSlot - 1),
          y(vs[selectedSlot - 1]),
          3,
          0,
          Math.PI * 2,
        );
        ctx.fillStyle = colors[j];
        ctx.fill();
      });
    });
    ctx.fillStyle = "#93a4c3";
    for (let i = 0; i < 24; i += width < 500 ? 6 : 3)
      ctx.fillText(
        String(i).padStart(2, "0") + ":00",
        x((i * n) / 24) - 12,
        h - 5,
      );
  }
  function point(e) {
    if (step)
      onSelect(
        Math.min(n, Math.max(1, Math.floor((e.offsetX - 60) / step) + 1)),
      );
  }
  canvas.onclick = point;
  canvas.onpointermove = (event) => {
    if (event.pointerType === "mouse") point(event);
  };
  const observer = new ResizeObserver(draw);
  observer.observe(canvas);
  return {
    select(slot) {
      selectedSlot = slot;
      draw();
    },
    destroy() {
      observer.disconnect();
    },
  };
}
