import base64
import json
from pathlib import Path

from powerkit.models import PowerInputError


def register(sub):
    for name in ("clean-inspect", "clean"):
        p = sub.add_parser(name, help="表格体检与快速清洗")
        p.add_argument("file", nargs="?")
        for key in ("sample", "preset", "recipe", "meta", "sheet", "out", "report"):
            p.add_argument("--" + key)
        p.add_argument("--header", type=int)
        p.add_argument("--format", choices=["csv", "xlsx"])
        for key in ("dry-run", "json", "ingest"):
            p.add_argument("--" + key, action="store_true")
        p.set_defaults(handler=run)


def run(args):
    from powerkit.service import PowerService

    from .service import perform

    try:
        if bool(args.file) == bool(args.sample):
            raise ValueError("指定文件或 --sample，二选一")
        if args.file and Path(args.file).stat().st_size > 8 * 1024**2:
            raise ValueError("文件超过 8 MiB")
        source = (
            {"sample": args.sample}
            if args.sample
            else {
                "name": args.file,
                "data": base64.b64encode(Path(args.file).read_bytes()).decode(),
                "sheet": args.sheet,
                "header": args.header,
            }
        )
        service = PowerService()
        body = {"source": source}
        result = perform("inspect", body, service)
        if args.command == "clean":
            recipe = (
                json.loads(Path(args.recipe).read_text(encoding="utf8"))
                if args.recipe
                else {}
            )
            if not isinstance(recipe, dict):
                raise ValueError("方案必须为 JSON 对象")
            recipe.setdefault("preset", result["preset"])
            recipe.setdefault("interval", result["interval"])
            recipe.setdefault("label", result["meta"].get("label", "end"))
            if args.preset:
                recipe["preset"] = args.preset
            if args.sample in ("broken96", "dirty96"):
                recipe.setdefault("fill", "linear")
            body["recipe"] = recipe
            if args.meta:
                body["meta"] = json.loads(Path(args.meta).read_text(encoding="utf8"))
            result = perform("report", body, service)
            if not args.dry_run:
                for path in (args.out, args.report):
                    if path and Path(path).exists():
                        raise ValueError("输出文件已存在，请更换路径")
                if args.out:
                    body["format"] = args.format or (
                        "xlsx" if args.out.lower().endswith(".xlsx") else "csv"
                    )
                    data = perform("export", body, service)
                    with open(args.out, "xb") as f:
                        f.write(data)
                if args.report:
                    with open(args.report, "x", encoding="utf8") as f:
                        json.dump(result, f, ensure_ascii=False, indent=2)
                if args.ingest:
                    result["dataset"] = perform("import", body, service)
        print(
            json.dumps(
                result
                if args.json
                else {
                    k: v
                    for k, v in result.items()
                    if k not in ("pairs", "audit", "mapping", "preview")
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except (ValueError, OSError) as e:
        raise PowerInputError(str(e)) from e
