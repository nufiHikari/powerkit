import { add, table } from "./table.js";
import { client } from "./api.js";

const KIND_LABELS = {
  gov: "官方网页",
  exchange: "交易中心导入",
  news: "资讯",
};

export function showPolicy(root, back) {
  root.hidden = false;
  root.replaceChildren();
  const api = client();
  let offset = 0, base = null, generation = 0, reading = 0;

  const button = (parent, title, fn, cls = "") => {
    const b = add(parent, "button", title, cls);
    b.type = "button";
    b.onclick = fn;
    return b;
  };
  const link = (parent, text, href) => {
    try {
      const url = new URL(href);
      if (!["https:", "http:"].includes(url.protocol)) return;
      const a = add(parent, "a", text);
      a.href = url.href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    } catch { return; }
  };

  const top = add(root, "div", "", "bar");
  add(top, "h2", "电力政策知识库");
  button(top, "返回工作台", back);

  const panel = add(root, "article");
  const form = add(panel, "form", "", "bar");
  function field(parent, name, type = "text") {
    const node = add(add(parent, "label", name), type === "select" ? "select" : "input");
    if (type !== "select") node.type = type;
    return node;
  }

  const q = field(form, "关键词、文号或问题");
  q.placeholder = "如 2025年以来虚拟电厂相关政策";
  const area = field(form, "地区", "select");
  area.add(new Option("全部地区", "ALL"));
  const kind = field(form, "来源", "select");
  for (const [v, t] of [
    ["", "所有来源"],
    ["gov", "官方监管与部委"],
    ["exchange", "电力交易中心（导入）"],
    ["news", "资讯与公告"],
  ]) {
    kind.add(new Option(t, v));
  }
  const exchange = field(form, "交易中心", "select");
  exchange.add(new Option("全部交易中心", ""));
  const start = field(form, "发布起日", "date");
  const end = field(form, "发布止日", "date");
  const history = field(form, "含旧快照", "checkbox");
  add(form, "button", "查询", "primary").type = "submit";
  form.onsubmit = (e) => { e.preventDefault(); search(0); };

  // 折叠面板 1：补采全国及各省官方监管栏目
  const sync = add(panel, "details");
  add(sync, "summary", "补采全国及各省官方监管栏目");
  const controls = add(sync, "div", "", "bar");
  const sourceSelect = field(controls, "采集来源", "select");
  sourceSelect.add(new Option("全部官方栏目（发改委 + 18 个监管机构）", "all"));
  const page = field(controls, "栏目页码", "number");
  Object.assign(page, { min: 1, max: 20, value: 1 });
  const syncStatus = add(controls, "small");
  const fetchBtn = button(controls, "采集此页", async () => {
    fetchBtn.disabled = true;
    syncStatus.textContent = "正在下载官方文件与 PDF…";
    try {
      const r = await api.collectPolicy(Number(page.value), sourceSelect.value);
      syncStatus.textContent =
        "检查 " + r.checked + " 条，新增 " + r.added + " 份，跳过 " + (r.skipped || 0) + " 条，失败 " + r.errors.length + " 条";
      await Promise.all([loadSources(), search(0)]);
    } catch (e) {
      syncStatus.textContent = e.message;
    } finally {
      fetchBtn.disabled = false;
    }
  });

  // 折叠面板 2：导入各省电力交易中心文件
  const importer = add(panel, "details");
  add(importer, "summary", "导入各省电力交易中心文件");
  const impBar = add(importer, "div", "", "bar");
  const impExchange = field(impBar, "交易中心", "select");
  const impFile = field(impBar, "导出文件", "file");
  impFile.accept = ".pdf,.docx,.html,.htm,.txt,.md,.json";
  const impTitle = field(impBar, "标题（可选）");
  const impDate = field(impBar, "发布日期（可选）", "date");
  const impNumber = field(impBar, "文号（可选）");
  const impUrl = field(impBar, "原文链接（可选）");
  const impStatus = add(impBar, "small");
  const impBtn = button(impBar, "导入政策库", async () => {
    const f = impFile.files && impFile.files[0];
    if (!f) { impStatus.textContent = "请先选择要导入的交易中心文件。"; return; }
    if (f.size > 8388608) { impStatus.textContent = "文件超过 8 MiB 上限。"; return; }
    impBtn.disabled = true;
    impStatus.textContent = "正在解析并导入…";
    try {
      const encoded = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || "").split(",")[1] || "");
        reader.onerror = () => reject(new Error("读取本地文件失败"));
        reader.readAsDataURL(f);
      });
      const r = await api.importPolicy({
        exchange_id: impExchange.value,
        filename: f.name,
        data: encoded,
        title: impTitle.value.trim(),
        published: impDate.value,
        number: impNumber.value.trim(),
        url: impUrl.value.trim(),
      });
      impStatus.textContent = "已导入 " + r.imported + " 份，重复跳过 " + r.reused + " 份。";
      impFile.value = "";
      impTitle.value = "";
      impNumber.value = "";
      impUrl.value = "";
      await Promise.all([loadSources(), search(0)]);
      if (r.ids && r.ids.length) open(r.ids[0]);
    } catch (e) {
      impStatus.textContent = e.message;
    } finally {
      impBtn.disabled = false;
    }
  }, "primary");

  // 折叠面板 3：全国 31 省电力交易中心与公开监管源目录
  const directory = add(panel, "details");
  const dirSummary = add(directory, "summary", "全国 31 省电力交易中心与公开监管源目录");
  const dirWrap = add(directory, "div", "", "clean-scroll");

  const status = add(panel, "p");
  status.setAttribute("role", "status");
  const years = add(panel, "div", "", "bar");
  const split = add(panel, "div", "", "policy-grid");
  const list = add(split, "div", "", "policy-list");
  const reader = add(split, "aside");
  const selected = add(reader, "div", "", "bar");
  const detail = add(reader, "div");

  function select(doc) {
    base = doc;
    selected.replaceChildren();
    if (base) {
      add(selected, "small", "对比基准 · " + doc.title);
      button(selected, "取消基准", () => select(null));
    }
  }

  async function open(id) {
    const seq = ++reading;
    detail.replaceChildren();
    try {
      const doc = await api.policy(id);
      if (seq !== reading) return;
      reader.scrollTop = 0;
      add(detail, "small", doc.source + " · " + doc.published + " · " + doc.province);
      add(detail, "h3", doc.title);
      if (doc.number) add(detail, "p", doc.number);
      const links = add(detail, "div", "", "bar");
      if (doc.url) link(links, "查看原文", doc.url);
      else if (doc.portal_url) link(links, "交易中心门户", doc.portal_url);
      for (const a of doc.attachments) {
        if (a.url) link(links, a.label + "（" + a.state + "）", a.url);
        else add(links, "small", a.label + "（" + a.state + "）");
      }
      add(
        detail,
        "p",
        "采集时间 " + doc.fetched + " · " + (doc.historical ? "历史快照" : "最近收录") + " · 效力需核对官方原文",
      );
      if (doc.clues.length) {
        const clues = add(detail, "details");
        add(clues, "summary", "施行、修订与废止线索 · " + doc.clues.length);
        for (const c of doc.clues) add(clues, "p", c);
      }
      if (doc.related.length) {
        const rel = add(detail, "details");
        add(rel, "summary", "历史快照与关联文件 · " + doc.related.length);
        for (const d of doc.related) {
          button(rel, (d.same_url ? "快照 " + d.fetched : d.published) + " · " + d.title, () => open(d.id));
        }
      }
      const diff = add(detail, "div");
      if (doc.body) {
        button(links, "设为对比基准", () => select(doc));
        button(links, "与基准对比", async () => {
          if (!base) { diff.textContent = "请先指定基准文件，再选择另一份文件。"; return; }
          try {
            const r = await api.policy(base.id, doc.id);
            diff.replaceChildren();
            add(diff, "h4", r.lines.length ? "文本差异 · 减号为基准，加号为当前" : "已比较部分无差异");
            if (r.truncated) add(diff, "p", "仅展示部分差异，请核对完整原文。");
            for (const line of r.lines) {
              add(diff, "div", line, line.startsWith("+") ? "insert" : line.startsWith("-") ? "remove" : "");
            }
          } catch (e) { diff.textContent = e.message; }
        });
      }
      add(detail, "h4", doc.body ? "收录正文" : doc.summary ? "仅有摘要" : "仅有标题，请查看原文");
      add(detail, "div", doc.body || doc.summary || "", "policy-body");
    } catch (e) {
      if (seq === reading) detail.textContent = e.message;
    }
  }

  async function search(next) {
    const seq = ++generation;
    status.textContent = "正在检索…";
    const params = new URLSearchParams({
      q: q.value,
      province: area.value,
      kind: kind.value,
      exchange: exchange.value,
      start: start.value,
      end: end.value,
      history: history.checked ? "1" : "0",
      offset: next,
      limit: 20,
    });
    try {
      const data = await api.policies(params);
      if (seq !== generation) return;
      offset = next;
      status.textContent =
        "共 " + data.total + " 条 · " + data.province + " · " +
        (data.start || "不限") + " 至 " + (data.end || "不限") + " · 年份按发布日期统计";
      years.replaceChildren();
      for (const [year, count] of Object.entries(data.years).reverse()) {
        button(years, year + " · " + count, () => {
          start.value = year + "-01-01";
          end.value = year + "-12-31";
          search(0);
        });
      }
      list.replaceChildren();
      list.scrollTop = 0;
      const pager = add(list, "div", "", "bar");
      button(pager, "上一页", () => search(offset - 20)).disabled = offset === 0;
      add(pager, "small", "第 " + (offset / 20 + 1) + " 页");
      button(pager, "下一页", () => search(offset + 20)).disabled = offset + 20 >= data.total;
      for (const row of data.items) {
        const b = button(list, "", () => open(row.id), "policy-result");
        const label = KIND_LABELS[row.kind] || row.kind;
        add(b, "small", row.published + " · " + label + " · " + row.source + (row.historical ? " · 旧快照" : ""));
        add(b, "b", row.title);
        if (row.snippet) add(b, "small", row.snippet.slice(0, 100));
      }
      reading++;
      detail.replaceChildren();
      if (data.items.length) open(data.items[0].id);
      else add(detail, "p", "未找到匹配文件。可缩短关键词或放宽地区和日期条件。");
    } catch (e) {
      if (seq === generation) status.textContent = e.message;
    }
  }

  async function loadSources() {
    try {
      const meta = await api.policySources();
      dirSummary.textContent =
        "全国 " + meta.covered_provinces + " 省 " + meta.total + " 家电力交易中心与公开监管源目录";

      const prevSrc = sourceSelect.value || "all";
      sourceSelect.replaceChildren();
      for (const s of meta.collect_sources) {
        sourceSelect.add(new Option(s.name, s.id));
      }
      sourceSelect.value = prevSrc;

      const prevEx = exchange.value;
      exchange.replaceChildren();
      exchange.add(new Option("全部交易中心", ""));
      const prevImp = impExchange.value;
      impExchange.replaceChildren();
      for (const ex of meta.exchanges) {
        exchange.add(new Option(ex.name, ex.id));
        impExchange.add(new Option(ex.name + "（" + ex.province_name + "）", ex.id));
      }
      exchange.value = prevEx;
      if (prevImp) impExchange.value = prevImp;

      dirWrap.replaceChildren();
      const tbody = table(
        dirWrap,
        ["交易中心", "地区", "电网", "门户公开状态", "对应直连监管源", "导入/省内政策", "检索"],
        meta.exchanges.map((ex) => [
          ex.name,
          ex.province_name,
          ex.grid_zone,
          ex.access_note,
          ex.regulator_names.join("、"),
          ex.imported_count + " / " + ex.province_doc_count,
          "",
        ]),
      );
      meta.exchanges.forEach((ex, i) => {
        const cell = tbody.rows[i].cells[6];
        button(cell, "查该省", () => {
          area.value = ex.province;
          exchange.value = "";
          search(0);
        });
      });
    } catch (e) {
      status.textContent = e.message;
    }
  }

  api.newsPresets().then((meta) => {
    for (const p of meta.provinces) {
      if (p.code !== "ALL") area.add(new Option(p.name, p.code));
    }
  }).catch((e) => { status.textContent = e.message; });
  loadSources();
  search(0);
}
