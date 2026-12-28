import { client } from "./api.js";
import { add, table } from "./table.js";

const categoryLabels = {
  spot: "现货动态",
  policy: "政策规则",
  notice: "交易公告",
  industry: "行业要闻",
};

function action(parent, label, fn, cls = "") {
  const b = add(parent, "button", label, cls);
  b.onclick = fn;
  return b;
}

function checkbox(parent, labelText, checked = false) {
  const label = add(parent, "label", labelText, "news-check");
  const input = add(label, "input");
  input.type = "checkbox";
  input.checked = checked;
  return input;
}

function safeExternalUrl(raw) {
  try {
    const parsed = new URL(String(raw || ""));
    if (["http:", "https:"].includes(parsed.protocol)) return parsed.href;
  } catch {
    return null;
  }
  return null;
}

function downloadJson(name, payload) {
  const a = document.createElement("a");
  a.download = name;
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" }),
  );
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

function buildStatusSummary(res) {
  const base = res.results
    ? "多源抓取完成：状态 " +
      res.status +
      " · 源数 " +
      res.total_sources +
      " · 入库 " +
      res.total_records +
      " 条"
    : "抓取完成：" +
      (res.source_id || "news") +
      " · 状态 " +
      res.status +
      " · 入库 " +
      res.record_count +
      " 条";
  const sync = res.synced_notices
    ? " · 已同步公告（新增 " +
      res.synced_notices.imported +
      " / 复用 " +
      res.synced_notices.reused +
      "）"
    : "";
  return base + sync;
}

export function showNews(root, back) {
  root.replaceChildren();
  root.hidden = false;

  const api = client();
  let items = [];
  let selectedIndex = -1;
  let lastStatus = "尚未执行";
  let loadSeq = 0;

  const top = add(root, "div", "", "bar");
  add(top, "h2", "电力市场资讯与政策公告");
  action(top, "返回工作台", back);

  const crawlPanel = add(root, "article", "", "news-crawl");
  add(crawlPanel, "h3", "01　采集公开资讯与政策公告");
  add(
    crawlPanel,
    "p",
    "仅抓取公开无需登录的静态页面；遇到访问受限或验证码挑战时自动跳过并在审计账本记录说明，不会绕过。",
  );

  const crawlBar = add(crawlPanel, "div", "", "bar");
  const presetLabel = add(crawlBar, "label", "公开源预设");
  const presetSelect = add(presetLabel, "select");
  presetSelect.add(new Option("全部内置公开源 (all)", "all"));

  const fetchDetailBox = checkbox(
    crawlBar,
    "抓取静态正文（前 5 条，遇反爬自动跳过）",
    true,
  );
  const syncNoticesBox = checkbox(
    crawlBar,
    "同步政策/公告至本地公告表",
    false,
  );
  const crawlBtn = action(
    crawlBar,
    "抓取公开资讯源",
    () => runCrawl({ preset: presetSelect.value }),
    "primary",
  );
  const sampleBtn = action(crawlBar, "载入离线资讯样例", () =>
    runCrawl({ sample: true }),
  );

  const status = add(root, "p");
  status.setAttribute("role", "status");

  const cards = add(root, "div", "", "news-cards");

  const listPanel = add(root, "article");
  add(listPanel, "h3", "02　检索与阅读");

  const filterBar = add(listPanel, "div", "", "bar");
  const provSelect = add(add(filterBar, "label", "省份 / 范围"), "select");
  provSelect.add(new Option("全部省份", "ALL"));
  provSelect.add(new Option("全国/跨省", "NATIONAL"));

  const includeNatBox = checkbox(filterBar, "含全国政策", true);

  const catSelect = add(add(filterBar, "label", "资讯类别"), "select");
  catSelect.add(new Option("全部类别", ""));
  for (const [k, label] of Object.entries(categoryLabels)) {
    catSelect.add(new Option(label, k));
  }

  const startInput = add(add(filterBar, "label", "起始日期"), "input");
  startInput.type = "date";
  const endInput = add(add(filterBar, "label", "结束日期"), "input");
  endInput.type = "date";
  const keywordInput = add(add(filterBar, "label", "关键词"), "input");
  keywordInput.placeholder = "标题 / 文号 / 正文";

  const queryBtn = action(filterBar, "查询", () => refreshNews(), "primary");
  action(filterBar, "导出 JSON", () =>
    downloadJson("powerdesk_market_news.json", items),
  );

  const split = add(listPanel, "div", "", "news-split");
  const listWrap = add(split, "div", "", "news-scroll");
  const detailPane = add(split, "aside", "", "news-detail");

  const ledgerDetails = add(listPanel, "details");
  add(ledgerDetails, "summary", "最近采集审计账本（task_ledger）");
  const ledgerWrap = add(ledgerDetails, "div", "", "news-scroll");

  function setBusy(busy) {
    crawlBtn.disabled = busy;
    sampleBtn.disabled = busy;
    queryBtn.disabled = busy;
  }

  function renderCards() {
    cards.replaceChildren();
    const spotCount = items.filter((x) => x.category === "spot").length;
    const policyCount = items.filter(
      (x) => x.category === "policy" || x.category === "notice",
    ).length;
    for (const [label, val] of [
      ["当前列表条数", String(items.length)],
      ["现货动态", String(spotCount)],
      ["政策与公告", String(policyCount)],
      ["最近采集状态", lastStatus],
    ]) {
      const c = add(cards, "div");
      add(c, "small", label);
      add(c, "b", val);
    }
  }

  function renderDetail(item) {
    detailPane.replaceChildren();
    detailPane.scrollTop = 0;
    if (!item) {
      add(detailPane, "p", "选择左侧条目查看摘要、发文字号、原文链接与正文。");
      return;
    }
    const badges = add(detailPane, "div", "", "news-badges");
    add(badges, "span", categoryLabels[item.category] || item.category, "news-badge");
    add(badges, "span", item.province, "news-badge");
    if (item.doc_number) add(badges, "span", item.doc_number, "news-badge");

    add(detailPane, "h3", item.title);
    add(
      detailPane,
      "small",
      "发布时间：" + (item.published_at || item.publish_date) + " · 来源：" + item.source_id,
    );

    const safeHref = safeExternalUrl(item.url);
    if (safeHref) {
      const linkWrap = add(detailPane, "p");
      const a = add(linkWrap, "a", "打开原文链接");
      a.href = safeHref;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
    }

    const card = add(detailPane, "div", "", "news-brief");
    const url = "/api/v1/news/" + encodeURIComponent(item.news_id) + "/card.png";
    const bar = add(card, "div", "", "bar");
    add(bar, "b", "图文解读");
    const save = add(bar, "a", "下载 PNG");
    save.href = url;
    save.download = "powerdesk-" + item.news_id + ".png";
    const full = add(card, "a");
    full.href = url;
    full.target = "_blank";
    full.rel = "noopener";
    const img = add(full, "img");
    img.alt = item.title + " · 图文解读，点击查看大图";
    img.onerror = () => {
      card.replaceChildren();
      add(card, "small", "图卡暂不可用，请检查服务端中文字体与 Pillow。");
    };
    img.src = url;

    if (item.summary) {
      add(detailPane, "small", "摘要");
      add(detailPane, "p", item.summary, "news-summary");
    }

    add(detailPane, "small", "正文");
    if (item.content) {
      const bodyWrap = add(detailPane, "div", "", "news-content");
      for (const para of String(item.content).split(/\n{2,}/)) {
        const clean = para.trim();
        if (clean) add(bodyWrap, "p", clean);
      }
    } else {
      add(
        detailPane,
        "p",
        "当前条目仅含列表元数据（该来源可能暂不支持静态正文抓取或抓取正文时触发限制）。",
      );
    }
  }

  function renderTable() {
    listWrap.replaceChildren();
    if (!items.length) {
      add(listWrap, "p", "暂无符合条件的资讯记录，可点击上方“抓取公开资讯源”或“载入离线资讯样例”。");
      renderDetail(null);
      return;
    }
    const body = table(
      listWrap,
      ["日期", "省份", "类别", "标题 / 文号", "来源"],
      items.map((x) => [
        x.publish_date,
        x.province,
        categoryLabels[x.category] || x.category,
        x.doc_number ? x.title + " · " + x.doc_number : x.title,
        x.source_id,
      ]),
      (idx) => {
        selectedIndex = idx;
        for (const tr of body.rows) tr.classList.toggle("selected", tr.rowIndex - 1 === idx);
        renderDetail(items[idx]);
      },
    );
    selectedIndex = Math.min(Math.max(selectedIndex, 0), items.length - 1);
    if (body.rows[selectedIndex]) body.rows[selectedIndex].classList.add("selected");
    renderDetail(items[selectedIndex]);
  }

  function renderLedger(tasks) {
    ledgerWrap.replaceChildren();
    if (!tasks.length) {
      add(ledgerWrap, "p", "暂无采集任务记录。");
      return;
    }
    table(
      ledgerWrap,
      ["时间", "状态", "写入", "日期范围", "审计说明"],
      tasks.map((t) => [
        t.created_at,
        t.status,
        String(t.record_count),
        t.target_date,
        t.audit_notes || "—",
      ]),
    );
  }

  async function refreshNews() {
    const seq = ++loadSeq;
    const qs = new URLSearchParams();
    if (provSelect.value) qs.set("province", provSelect.value);
    if (includeNatBox.checked) qs.set("include_national", "true");
    if (catSelect.value) qs.set("category", catSelect.value);
    if (startInput.value) qs.set("start", startInput.value);
    if (endInput.value) qs.set("end", endInput.value);
    if (keywordInput.value.trim()) qs.set("keyword", keywordInput.value.trim());
    qs.set("limit", "100");
    try {
      const [listRes, ledgerRes] = await Promise.all([
        api.newsList(qs.toString()),
        api.newsLedger(20),
      ]);
      if (seq !== loadSeq) return;
      items = listRes.items || [];
      selectedIndex = items.length ? 0 : -1;
      if (ledgerRes.items?.length) lastStatus = ledgerRes.items[0].status;
      renderCards();
      renderTable();
      renderLedger(ledgerRes.items || []);
    } catch (e) {
      if (seq !== loadSeq) return;
      status.textContent = "查询失败：" + e.message;
    }
  }

  async function runCrawl(extra) {
    setBusy(true);
    status.textContent = extra.sample ? "正在载入离线资讯样例…" : "正在采集公开资讯源…";
    try {
      const payload = {
        ...extra,
        province: provSelect.value || "ALL",
        include_national: includeNatBox.checked,
        fetch_detail: extra.sample ? false : fetchDetailBox.checked,
        max_detail: 5,
        sync_notices: syncNoticesBox.checked,
      };
      if (startInput.value) payload.start = startInput.value;
      if (endInput.value) payload.end = endInput.value;
      const res = await api.newsCrawl(payload);
      lastStatus = res.status || "DONE";
      status.textContent = buildStatusSummary(res);
      await refreshNews();
    } catch (e) {
      status.textContent = "采集失败：" + e.message;
    } finally {
      setBusy(false);
    }
  }

  (async () => {
    try {
      const meta = await api.newsPresets();
      for (const p of meta.items || []) {
        const tag = p.supports_detail ? " [支持正文]" : " [仅列表]";
        presetSelect.add(new Option(p.name + tag, p.preset_id));
      }
      if (meta.provinces?.length) {
        provSelect.replaceChildren();
        for (const pv of meta.provinces) {
          provSelect.add(new Option(pv.name + " (" + pv.code + ")", pv.code));
        }
        provSelect.value = "ALL";
      }
    } catch (e) {
      status.textContent = "加载预设失败：" + e.message;
    }
    await refreshNews();
  })();
}
