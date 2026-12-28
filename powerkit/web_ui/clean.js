import { add, table } from "./table.js";
import { client } from "./api.js";

function button(p, t, fn, cls = "") {
  const b = add(p, "button", t, cls);
  b.onclick = fn;
  return b;
}
function select(p, title, options, current, fn) {
  const s = add(add(p, "label", title), "select");
  for (const [k, t] of Object.entries(options)) s.add(new Option(t, k));
  s.value = current;
  s.onchange = () => fn(s.value);
  return s;
}
function download(name, data) {
  const a = document.createElement("a");
  a.download = name;
  a.href = URL.createObjectURL(
    data instanceof Blob
      ? data
      : new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
function scrollTable(p, cols, rows) {
  return table(add(p, "div", "", "clean-scroll"), cols, rows);
}
function trend(p, result, field) {
  const box = add(p, "div", "", "clean-trend");
  const canvas = add(box, "canvas");
  canvas.width = 1100;
  canvas.height = 180;
  function draw(k) {
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, 1100, 180);
    const sets = [1, 2].map((index) =>
      result.pairs.map((pair) => {
        const v = pair[index][index === 1 ? result.recipe.mapping[k] || k : k];
        return v == null || !String(v).trim() ? NaN : Number(v);
      }),
    );
    const all = sets.flat().filter(Number.isFinite);
    const min = Math.min(...all),
      max = Math.max(...all);
    sets.forEach((values, j) => {
      ctx.beginPath();
      ctx.lineWidth = j ? 2 : 5;
      ctx.strokeStyle = j ? "#60e3ca" : "#ffb866";
      let start = true;
      values.forEach((v, i) => {
        if (!Number.isFinite(v)) {
          start = true;
          return;
        }
        ctx[start ? "moveTo" : "lineTo"](
          8 + (i * 1084) / Math.max(values.length - 1, 1),
          165 - ((v - min) * 150) / (max - min || 1),
        );
        start = false;
      });
      ctx.stroke();
    });
  }
  select(
    box,
    "按输出行对照 · 橙色原值 / 青色清洗后（最多 200 行）",
    Object.fromEntries(result.headers.map((h) => [h, h])),
    field,
    draw,
  );
  draw(field);
}
export function showCleaner(root, initial, back, imported) {
  root.replaceChildren();
  root.hidden = false;
  const api = client();
  let source,
    info,
    recipe,
    meta,
    seq = 0;
  const top = add(root, "div", "", "bar");
  add(top, "h2", "快速数据清洗");
  button(top, "返回工作台", back);
  const load = add(root, "article", "", "clean-load");
  add(load, "h3", "01　载入表格");
  add(
    load,
    "p",
    "拖放 CSV、TSV 或 XLSX 至此，单文件不超过 8 MiB。预览不会覆盖原始数据。",
  );
  const bar = add(load, "div", "", "bar");
  const file = add(bar, "input");
  file.type = "file";
  file.accept = ".csv,.tsv,.xlsx";
  file.setAttribute("aria-label", "选择数据文件");
  button(
    bar,
    "体验 96 点修复",
    () => inspect({ sample: "broken96" }),
    "primary",
  );
  button(bar, "综合脏表样例", () => inspect({ sample: "dirty96" }));
  const header = add(add(bar, "label", "表头行（留空自动定位）"), "input");
  header.type = "number";
  header.min = 1;
  button(
    bar,
    "重新识别",
    () => source && inspect({ ...source, header: header.value }),
  );
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const profile = add(root, "div"),
    config = add(root, "div"),
    output = add(root, "div");
  function invalidate() {
    seq++;
    output.replaceChildren();
    status.textContent = "";
  }
  async function run(fn) {
    const token = ++seq;
    status.textContent = "处理中…";
    try {
      const apply = await fn();
      if (seq === token && !root.hidden && root.contains(status)) {
        status.textContent = "";
        apply();
      }
    } catch (e) {
      if (seq === token) {
        status.textContent = e.message;
        status.scrollIntoView({ block: "nearest" });
      }
    }
  }
  function upload(f) {
    if (!f) return;
    if (f.size > 8388608) {
      status.textContent = "文件超过 8 MiB";
      return;
    }
    const reader = new FileReader();
    reader.onload = () =>
      inspect({
        name: f.name,
        data: reader.result.split(",")[1],
        header: header.value,
      });
    reader.onerror = () => (status.textContent = "读取失败");
    reader.readAsDataURL(f);
  }
  file.onchange = () => upload(file.files[0]);
  load.ondragover = (e) => e.preventDefault();
  load.ondrop = (e) => {
    e.preventDefault();
    upload(e.dataTransfer.files[0]);
  };
  function inspect(src) {
    source = src;
    profile.replaceChildren();
    config.replaceChildren();
    invalidate();
    run(async () => {
      const [r, options] = await Promise.all([
        api.clean("inspect", { source }),
        api.clean("presets"),
      ]);
      return () => {
        info = r;
        meta = r.meta;
        recipe = {
          ...options.defaults,
          preset: r.preset,
          interval: r.interval,
          label: r.meta.label || "end",
          fill: src.sample || src.dataset_id ? "linear" : "keep",
        };
        const panel = add(profile, "article");
        add(
          panel,
          "h3",
          [
            src.name || src.sample || "当前批次",
            r.encoding || r.sheet,
            r.rows + " 行 × " + r.headers.length + " 列",
            "表头第 " + r.header + " 行",
          ]
            .filter(Boolean)
            .join("　·　"),
        );
        if (r.sheets)
          select(
            panel,
            "工作表",
            Object.fromEntries(r.sheets.map((k) => [k, k])),
            r.sheet,
            (sheet) => inspect({ ...src, sheet }),
          );
        add(
          panel,
          "p",
          "重复行 " +
            r.duplicates +
            "　格式问题 " +
            r.dirty +
            "　公式问题 " +
            r.formula_errors +
            "　负价 " +
            (r.flags?.["负电价提示"] || 0) +
            "　异常值 " +
            (r.flags?.["异常值"] || 0) +
            "　缺失时段 " +
            (r.gaps
              ?.slice(0, 20)
              .map((g) => g.join("/"))
              .join("、") ||
              r.warning ||
              "未检出"),
        );
        scrollTable(
          panel,
          r.headers.map(
            (k) =>
              k + " · 缺失 " + ((100 * r.missing[k]) / r.rows).toFixed(1) + "%",
          ),
          r.preview.map((row) => r.headers.map((k) => row[k])),
        );
        configure(options.items);
        if (src.sample || src.dataset_id) preview();
      };
    });
  }
  function configure(names) {
    config.replaceChildren();
    invalidate();
    const panel = add(config, "article");
    add(panel, "h3", "02　清洗方案");
    const grid = add(panel, "div", "", "lab-grid");
    select(grid, "输出模板", names, recipe.preset, (k) => {
      recipe.preset = k;
      recipe.mapping = {};
      meta = k === info.preset ? info.meta : {};
      configure(names);
    });
    select(
      grid,
      "时间粒度",
      { 15: "96 点 · 15 分钟", 60: "24 点 · 60 分钟" },
      recipe.interval,
      (v) => (recipe.interval = Number(v)),
    );
    select(
      grid,
      "输入时标",
      { index: "时段编号", start: "起点时间", end: "终点时间" },
      recipe.label,
      (v) => (recipe.label = v),
    );
    select(
      grid,
      "重复处理",
      {
        exact: "仅删除完全重复行",
        none: "保留全部",
        first: "按键保留首条",
        last: "按键保留末条",
        mean: "按键取均值",
        median: "按键取中位数",
      },
      recipe.dedup,
      (v) => (recipe.dedup = v),
    );
    select(
      grid,
      "缺失值",
      {
        keep: "保留空值",
        linear: "线性插值",
        ffill: "前向填充",
        bfill: "后向填充",
        mean: "均值",
        median: "中位数",
        constant: "填常数",
        drop: "删除缺失行",
      },
      recipe.fill,
      (v) => (recipe.fill = v),
    );
    select(
      grid,
      "异常识别",
      {
        iqr: "四分位距 IQR",
        zscore: "标准差 3σ",
        bounds: "指定上下限",
        none: "关闭",
      },
      recipe.outlier,
      (v) => (recipe.outlier = v),
    );
    select(
      grid,
      "异常处理",
      {
        mark: "仅标记（保留负价）",
        clip: "截断",
        linear: "置空并插值",
        drop: "删除行",
      },
      recipe.action,
      (v) => (recipe.action = v),
    );
    for (const [k, title] of Object.entries({
      constant: "填充常数",
      lower: "下限",
      upper: "上限",
    })) {
      const input = add(add(grid, "label", title), "input");
      input.value = recipe[k] ?? "";
      input.oninput = () => (recipe[k] = input.value || null);
    }
    const checks = add(panel, "div", "", "bar");
    for (const [k, t] of Object.entries({
      trim: "规范空白与全角",
      empty: "去空行列",
      totals: "去汇总行",
      numbers: "规范数值",
      reindex: "补齐时段",
      derive: "派生价差与负价标识",
    })) {
      const l = add(checks, "label", t, "clean-check"),
        input = add(l, "input");
      input.type = "checkbox";
      input.checked = recipe[k];
      input.onchange = () => (recipe[k] = input.checked);
    }
    const details = add(panel, "details");
    add(details, "summary", "字段映射、换算与分列规则");
    const mapping = add(details, "div", "", "lab-grid");
    if (info.mapping[recipe.preset]) {
      for (const [k, v] of Object.entries(info.mapping[recipe.preset])) {
        recipe.mapping[k] ??= v;
        select(
          mapping,
          k,
          {
            "": "请选择",
            ...Object.fromEntries(info.headers.map((h) => [h, h])),
          },
          recipe.mapping[k],
          (value) => (recipe.mapping[k] = value),
        );
        if (!recipe.mapping[k]) details.open = true;
      }
    }
    add(
      details,
      "p",
      '高级规则使用目标列名。例如 {"units":{"q_actual":"kWh"},"fills":{"p_rt":"linear"}}。通用表可指定 numeric 数值列和 keys 去重键。',
    );
    const extra = add(details, "textarea");
    const keys = ["units", "fills", "numeric", "keys"];
    extra.value = JSON.stringify(
      Object.fromEntries(keys.map((k) => [k, recipe[k]])),
      null,
      2,
    );
    const actions = add(panel, "div", "", "bar");
    button(actions, "预览清洗结果", preview, "primary");
    const input = add(add(actions, "label", "载入方案 JSON"), "input");
    input.type = "file";
    input.accept = ".json";
    input.onchange = () =>
      run(async () => {
        const value = JSON.parse(await input.files[0].text());
        const normalized = await api.clean("preview", {
          source,
          recipe: value,
        });
        return () => {
          recipe = normalized.recipe;
          configure(names);
        };
      });
    panel.oninput = invalidate;
    panel.onchange = (e) => {
      if (e.target !== input) invalidate();
    };
    function sync() {
      const obj = JSON.parse(extra.value);
      for (const k of keys)
        recipe[k] = obj[k] ?? (k === "keys" || k === "numeric" ? [] : {});
    }
    config.sync = sync;
  }
  function preview() {
    output.replaceChildren();
    run(async () => {
      config.sync();
      const body = { source, recipe, meta };
      const result = await api.clean("preview", body);
      return () => renderResult(result);
    });
  }
  function renderResult(r) {
    output.replaceChildren();
    const panel = add(output, "article");
    add(panel, "h3", "03　结果与审计");
    const cards = add(panel, "div", "", "clean-cards");
    for (const [k, v] of Object.entries({
      数据行: r.original + " → " + r.rows,
      修改单元格: r.changed_cells,
      删除重复: r.counts["去重"] || 0,
      补齐时段: r.counts["补齐"] || 0,
      异常值: r.counts["异常值"] || 0,
      剩余空值: r.remaining,
    })) {
      const card = add(cards, "div");
      add(card, "small", k);
      add(card, "b", v);
    }
    const actions = add(panel, "div", "", "bar");
    const body = { source, recipe: r.recipe, meta: r.meta };
    for (const fmt of ["csv", "xlsx"])
      button(actions, "下载 " + fmt.toUpperCase(), () =>
        run(async () => {
          const blob = await api.clean("export", { ...body, format: fmt });
          return () => download("clean." + fmt, blob);
        }),
      );
    button(actions, "保存方案", () => download("recipe.json", r.recipe));
    if (r.recipe.preset !== "general") {
      button(actions, "下载元数据", () => download("meta.json", r.meta));
      const ingest = button(
        actions,
        "导入工作台",
        () => {
          ingest.disabled = true;
          run(async () => {
            try {
              const data = await api.clean("import", body);
              return () => imported(data);
            } finally {
              ingest.disabled = !!r.issue;
            }
          });
        },
        "primary",
      );
      ingest.disabled = !!r.issue;
      const detail = add(panel, "details");
      add(detail, "summary", "核对交付日、市场和元数据");
      const editor = add(detail, "textarea");
      editor.value = JSON.stringify(r.meta, null, 2);
      editor.oninput = () => {
        actions.hidden = true;
      };
      button(detail, "更新元数据并重新校验", () => {
        try {
          meta = JSON.parse(editor.value);
          preview();
        } catch (e) {
          status.textContent = e.message;
        }
      });
    }
    add(
      panel,
      "p",
      r.issue || "已通过工作台校验，可导入为独立批次。",
      r.issue ? "clean-warning" : "ok",
    );
    const tabs = add(panel, "div", "", "bar"),
      content = add(panel, "div");
    function changes() {
      content.replaceChildren();
      add(
        content,
        "p",
        "共 " + r.changes + " 条审计记录，显示前 500 条。完整记录见 Excel。",
      );
      const rows = scrollTable(
        content,
        ["操作", "源行 / 时段", "字段", "原值", "新值"],
        r.audit,
      );
      Array.from(rows.rows).forEach(
        (row) =>
          (row.className = /异常|缺失|冲突|删除|去重/.test(
            row.cells[0].textContent,
          )
            ? "clean-warning"
            : "ok"),
      );
    }
    button(tabs, "变更与告警", changes);
    function diff(onlyChanged) {
      content.replaceChildren();
      add(
        content,
        "p",
        "前 200 行 · 青色为修改值，蓝色为补齐行。悬停查看原值。",
      );
      const prior = (pair, k) => pair[1][r.recipe.mapping[k] || k] ?? "";
      const pairs = r.pairs.filter(
        (pair) =>
          !onlyChanged ||
          typeof pair[0] === "string" ||
          r.headers.some((k) => prior(pair, k) !== pair[2][k]),
      );
      const tbody = scrollTable(
        content,
        ["源行", ...r.headers],
        pairs.map((x) => [x[0], ...r.headers.map((k) => x[2][k])]),
      );
      pairs.forEach((pair, i) => {
        const tr = tbody.rows[i];
        if (typeof pair[0] === "string") tr.className = "clean-added";
        r.headers.forEach((k, j) => {
          const cell = tr.cells[j + 1],
            old = prior(pair, k);
          if (old !== pair[2][k]) {
            cell.title = "原值 " + (old || "（空）");
            cell.className = "clean-changed";
          }
        });
      });
    }
    button(tabs, "清洗结果", () => diff(false));
    button(tabs, "只看变更行", () => diff(true));
    button(tabs, "曲线对照", () => {
      content.replaceChildren();
      trend(content, r, r.headers.includes("p_rt") ? "p_rt" : r.headers.at(-1));
    });
    changes();
    panel.scrollIntoView({ block: "nearest" });
  }
  if (initial) inspect(initial);
}
