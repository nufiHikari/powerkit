"""每日采集各公开源首页，逐源写入审计账本。"""

import json

from powerkit.datasource.adapters.news_crawler import NEWS_SOURCE_PRESETS, PowerNewsCrawlerAdapter
from powerkit.datasource.news_push import Muse, deliver
from powerkit.datasource.store import MarketDataStore


def main() -> int:
    store = MarketDataStore()
    failed = False
    bot = None
    try:
        configured = Muse.load(store.db_path.parent)
        if configured:
            deliver(store, configured, initialize=True)
            bot = configured
    except Exception as exc:
        # 配置错误不能阻断采集，日志不得包含密钥或请求正文。
        print("Muse 初始化失败", type(exc).__name__, flush=True)
        failed = True
    for preset in NEWS_SOURCE_PRESETS.values():
        adapter = PowerNewsCrawlerAdapter(
            store=store,
            preset=preset.preset_id,
            fetch_detail=preset.supports_detail,
            max_detail_items=5,
            request_interval_sec=1.0,
        )
        result = adapter.run_pipeline("ALL", "2000-01-01", "2099-12-31")
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if result["status"] != "SUCCESS" or not result["record_count"]:
            failed = True
    if bot:
        try:
            count = deliver(store, bot)
            print(f"Muse 本次摘要覆盖 {count} 条新增资讯", flush=True)
        except Exception as exc:
            print("Muse 推送失败", type(exc).__name__, flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    from powerkit.policy.collect import collect
    from powerkit.settings import Settings

    status = main()
    report = collect(Settings.from_env().home, pages=1, refresh=False)
    print(json.dumps({"policies": report}, ensure_ascii=False), flush=True)
    raise SystemExit(status or int(bool(report["errors"])))
