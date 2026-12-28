"""python -m powerkit.policy search 江苏现货"""

from __future__ import annotations

import argparse
import json

from powerkit.datasource.profiles import normalize_news_scope
from powerkit.settings import Settings

from . import library
from .collect import collect, import_exchange_file
from .provincial import EXCHANGES, catalog_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="电力政策知识库")
    cmds = parser.add_subparsers(dest="action", required=True)

    src = cmds.add_parser("sources", help="列出全国 35 家电力交易中心与官方采集来源")
    src.add_argument("--province", default="", help="按省份编码或名称过滤")

    c = cmds.add_parser("collect", help="采集国家及各省能源监管机构公开政策")
    c.add_argument(
        "--source",
        default="all",
        help="all / regional / ndrc / 18 个监管机构编码 / 具体栏目名 / 省份编码或名称",
    )
    c.add_argument("--pages", type=int, default=1)
    c.add_argument("--start-page", type=int, default=1)
    c.add_argument("--refresh", action="store_true")

    imp = cmds.add_parser("import", help="导入从各省电力交易中心导出的原始政策文件")
    imp.add_argument("--exchange", required=True, choices=sorted(EXCHANGES))
    imp.add_argument("--file", required=True, dest="file_path")
    imp.add_argument("--title", default="")
    imp.add_argument("--published", default="")
    imp.add_argument("--province", default="")
    imp.add_argument("--number", default="")
    imp.add_argument("--url", default="")

    s = cmds.add_parser("search", help="联合检索官方文件、交易中心导入文件及资讯")
    s.add_argument("q", nargs="?", default="")
    for opt in ("province", "start", "end", "kind", "exchange"):
        s.add_argument("--" + opt, default="ALL" if opt == "province" else "")
    s.add_argument("--history", action="store_true")
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--limit", type=int, default=20)

    cmds.add_parser("detail").add_argument("key")
    diff = cmds.add_parser("compare")
    diff.add_argument("left")
    diff.add_argument("right")

    args = vars(parser.parse_args())
    action = args.pop("action")
    home = Settings.from_env().home.resolve()
    try:
        if action == "sources":
            result = catalog_summary(home)
            if args["province"]:
                scope = normalize_news_scope(args["province"])
                if scope != "ALL":
                    filtered = [e for e in result["exchanges"] if e["province"] == scope]
                    result = {**result, "exchanges": filtered, "total": len(filtered)}
        elif action == "collect":
            result = collect(home, **args)
        elif action == "import":
            exchange_id = args.pop("exchange")
            result = import_exchange_file(home, exchange_id=exchange_id, **args)
        else:
            result = getattr(library, action)(home, **args)
    except (ValueError, LookupError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(result.get("errors")))


if __name__ == "__main__":
    raise SystemExit(main())
