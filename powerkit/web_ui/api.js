export function client(signal) {
  async function request(path, body) {
    const res = await fetch("/api/v1/" + path, {
      signal,
      ...(body && {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }),
    });
    if (res.ok && path.endsWith("/export")) return res.blob();
    const payload = await res.json();
    if (!res.ok || payload.error) {
      const e = payload.error || {};
      throw new Error(
        [e.code, e.message || res.status, e.hint].filter(Boolean).join(" · "),
      );
    }
    return payload;
  }
  async function pages(path) {
    const items = [];
    while (true) {
      const page = await request(path + "?limit=500&offset=" + items.length);
      items.push(...page.items);
      if (!page.items.length || items.length >= page.total) return items;
    }
  }
  const id = encodeURIComponent;
  return {
    parseFile: (body) => request("analysis/parse", body),
    storageAnalysis: (body) => request("quant/storage/analyze", body),
    priceBacktest: (body) => request("quant/price/backtest", body),
    reconcile: (body) => request("settle/reconcile", body),
    portfolio: (body) => request("settle/portfolio", body),
    analysisExport: (kind, body, format, data_version) => {
      const routes = {
        storage: "quant/storage/analyze", backtest: "quant/price/backtest",
        reconcile: "settle/reconcile", portfolio: "settle/portfolio",
      };
      return request(routes[kind] + "/export", { ...body, format, data_version });
    },
    clean: (action, body) => request("clean/" + action, body),
    lab: (name, params) => request("lab/" + name, params),
    policies: query => request("policies?" + query),
    policySources: () => request("policies/sources"),
    policy: (key, other) => request("policies/" + id(key) + (other ? "?compare=" + id(other) : "")),
    collectPolicy: (page, source = "all") => request("policies/collect", { page, source }),
    importPolicy: (body) => request("policies/import", body),
    newsPresets: () => request("news/presets"),
    newsList: (query = "") => request("news" + (query ? "?" + query : "")),
    newsLedger: (limit = 20) => request("news/ledger?limit=" + Number(limit)),
    newsCrawl: (body) => request("news/crawl", body),
    health: () => request("health"),
    samples: () => request("samples"),
    sample: (name) => request("samples/" + id(name) + "/import", {}),
    upload: (meta, csv_text) => request("datasets", { meta, csv_text }),
    datasets: () => pages("datasets"),
    dataset: (d) => request("datasets/" + id(d)),
    rows: (d) => pages("datasets/" + id(d) + "/rows"),
    issues: (d) => pages("datasets/" + id(d) + "/issues"),
    run: (d, operation, params) =>
      request("datasets/" + id(d) + "/runs", { operation, params }),
    runs: (d) => request("runs?dataset_id=" + id(d)),
    snapshot: (r) => request("runs/" + id(r)),
    scenarios: () => request("sim/scenarios"),
    simSessions: () => request("sim/sessions"),
    simStart: (scenario_id, role, node_count = 2) =>
      request("sim/sessions", {
        scenario_id,
        role,
        node_count: Number(node_count),
      }),
    simSession: (s) => request("sim/sessions/" + id(s)),
    simAssets: (s) => request("sim/sessions/" + id(s) + "/assets"),
    simMarket: (s) => request("sim/sessions/" + id(s) + "/market"),
    simCentral: (s) => request("sim/sessions/" + id(s) + "/central"),
    simBid: (s, body) => request("sim/sessions/" + id(s) + "/central/bids", body),
    simCancelBid: (s, bid) =>
      request("sim/sessions/" + id(s) + "/central/bids/" + id(bid) + "/cancel", {}),
    simClearCentral: (s) =>
      request("sim/sessions/" + id(s) + "/central/clear", {}),
    simRolling: (s) => request("sim/sessions/" + id(s) + "/rolling"),
    simRollingOrder: (s, body) =>
      request("sim/sessions/" + id(s) + "/rolling/orders", body),
    simCancelOrder: (s, order) =>
      request(
        "sim/sessions/" + id(s) + "/rolling/orders/" + id(order) + "/cancel",
        {},
      ),
    simRollingTick: (s) =>
      request("sim/sessions/" + id(s) + "/rolling/tick", {}),
    simCloseRolling: (s) =>
      request("sim/sessions/" + id(s) + "/rolling/close", {}),
    simDayAhead: (s) => request("sim/sessions/" + id(s) + "/day-ahead"),
    simSubmitDayAhead: (s, body) =>
      request("sim/sessions/" + id(s) + "/day-ahead/submit", body),
    simClearDayAhead: (s) =>
      request("sim/sessions/" + id(s) + "/day-ahead/clear", {}),
    simSettlement: (s) => request("sim/sessions/" + id(s) + "/settlement"),
    simCalculateSettlement: (s) =>
      request("sim/sessions/" + id(s) + "/settlement/calculate", {}),
  };
}
