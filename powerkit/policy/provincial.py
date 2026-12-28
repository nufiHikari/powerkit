"""省级市场规则与全国 35 家电力交易中心目录。

来源按实际发布网站标注，不把监管机构当成交易中心。
交易平台公开入口多为需登录 SPA、HTTP 412 前置校验或专网受限，绝不绕过限制。
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import urlsplit

from powerkit.datasource.profiles import PROVINCE_PROFILES, normalize_news_scope, normalize_province

# 派出机构门户由国家能源局首页的「派出机构」目录核对（6 个区域监管局 + 12 个省级监管办）。
OFFICES: dict[str, str] = {
    "hbj": "华北",
    "dbj": "东北",
    "hdj": "华东",
    "hzj": "华中",
    "nfj": "南方",
    "xbj": "西北",
    "sxb": "山西",
    "sdb": "山东",
    "gsb": "甘肃",
    "xjb": "新疆",
    "zjb": "浙江",
    "jsb": "江苏",
    "fjb": "福建",
    "henb": "河南",
    "hunb": "湖南",
    "scb": "四川",
    "ynb": "云南",
    "gzb": "贵州",
}
REGULATORS: dict[str, str] = {
    k + ".nea.gov.cn": v + "能源监管" + ("局" if k.endswith("j") else "办")
    for k, v in OFFICES.items()
}
COLUMNS: dict[str, list[str]] = {
    "jsb": ["dtyw/tz"],  # jsb 的 xxgk/zcfg 已在 collect.SOURCES["jsb"] 中
    "nfj": ["xwzx/tzgg", "xxgk/zcfg", "xxgk/fdzdgknr/scjg"],
    "xbj": ["dtyw/tzgg", "xxgk/zcfg/gfxwj"],  # 原 xxgk/zcfg 为 49B JS 跳转页
    "hunb": ["dtyw/tzgg/tz", "xxgk/zcfg"],  # 原 dtyw/tzgg 为 47B JS 跳转页
    "ynb": ["dtyw/zcgz", "xxgk/zcfg"],
    "scb": ["dtyw/tzgg", "xxgk/flfg"],
    "sxb": ["dtyw/tzgg", "xxgk/zcfb"],
}
LISTS: dict[str, str] = {
    key + "_" + path.split("/")[-1]: f"https://{key}.nea.gov.cn/{path}/"
    for key in OFFICES
    for path in COLUMNS.get(key, ["dtyw/tzgg", "xxgk/zcfg"])
}

MARKET = re.compile(
    r"电力(?:中长期|现货|交易|市场|辅助服务|零售|批发|互济|调峰|调频|备用|并网|需求响应|用户|调度|价格|直接交易|保底)|"
    r"电能量|电价|容量电价|分时电价|上网电价|输配电价|售电|绿电|绿色电力|绿证|虚拟电厂|"
    r"新型储能|储能|抽水蓄能|新能源入市|新能源参与|分布式光伏|分布式电源|源网荷储|微电网|"
    r"辅助服务|并网运行|电网调度|现货市场|中长期交易|中长期市场|省间交易|跨省跨区|市场化交易|"
    r"计量结算|信用评价|信息披露|直接交易|保底"
)
RULE = re.compile(
    r"办法|规则|规定|细则|指引|指南|规范|方案|通知|意见|机制|条例|制度|清单|修订|交易公告|实施|征求|工作要求|指令"
)
EXCLUDE = re.compile(
    r"行政处罚|罚决字|罚字|行政许可|许可证|承装（修、试）|承装\(修、试\)|承装（修试）|许可条件|告知承诺|"
    r"资格审查|新闻发布|培训班|会议通知|联席会|座谈会|招标|中标|遴选|采购|候选人|招聘|"
    r"自律倡议|政策解读|解读|答记者问|典型案例|执法案例|违规案件|情况通报|决算|预算|隐患|大坝"
)

_TRUNC_PREFIX_RE = re.compile(
    r"(?:监管局|监管办(?:公室)?|发展和改革委员会|发改委|能源局).*(?:关于(?:印发|修订|公开征求|征求|发布)|印发《)"
)

_REGIONAL_SCOPES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("京津唐", ("BJ", "TJ", "HE")),
    ("京津冀", ("BJ", "TJ", "HE")),
    ("长三角", ("SH", "JS", "ZJ", "AH")),
    ("川渝", ("SC", "CQ")),
    ("南方区域", ("GD", "GX", "YN", "GZ", "HI")),
    ("东北电力", ("LN", "JL", "HL", "MG")),
    ("东北区域", ("LN", "JL", "HL", "MG")),
    ("华东电力", ("SH", "JS", "ZJ", "AH", "FJ")),
    ("华东区域", ("SH", "JS", "ZJ", "AH", "FJ")),
    ("华中电力", ("HB", "HN", "HEN", "JX", "SC", "CQ")),
    ("华中区域", ("HB", "HN", "HEN", "JX", "SC", "CQ")),
    ("西北电力", ("SN", "GS", "QH", "NX", "XJ")),
    ("西北区域", ("SN", "GS", "QH", "NX", "XJ")),
    ("西北电网", ("SN", "GS", "QH", "NX", "XJ")),
    ("华北电力", ("BJ", "TJ", "HE", "SD", "SX", "MG")),
    ("华北区域", ("BJ", "TJ", "HE", "SD", "SX", "MG")),
    ("华北电网", ("BJ", "TJ", "HE", "SD", "SX", "MG")),
)

_ACCESS_NOTES: dict[str, str] = {
    "login_spa": "前端动态渲染且需市场主体登录，支持导出文件本地导入",
    "waf_restricted": "站点前置校验（HTTP 412），不绕过限制，支持导出文件本地导入",
    "network_restricted": "专网或连接受限，支持导出文件本地导入",
}


def _exchange(
    ex_id: str,
    name: str,
    province: str,
    grid_zone: str,
    portal_url: str,
    access_mode: str,
    regulators: list[str],
) -> dict[str, Any]:
    return {
        "id": ex_id,
        "name": name,
        "province": province,
        "grid_zone": grid_zone,
        "portal_url": portal_url,
        "access_mode": access_mode,
        "access_note": _ACCESS_NOTES[access_mode],
        "regulators": regulators,
    }


EXCHANGES: dict[str, dict[str, Any]] = {
    "bj_px": _exchange("bj_px", "北京电力交易中心", "NATIONAL", "SGCC", "https://pmos.bj.sgcc.com.cn/", "login_spa", ["hbj"]),
    "gz_px": _exchange("gz_px", "广州电力交易中心", "NATIONAL", "CSG", "https://www.gzpx.csg.cn/", "network_restricted", ["nfj"]),
    "gd_px": _exchange("gd_px", "广东电力交易中心", "GD", "CSG", "https://pm.gd.csg.cn/", "login_spa", ["nfj"]),
    "gx_px": _exchange("gx_px", "广西电力交易中心", "GX", "CSG", "https://pm.gx.csg.cn/", "waf_restricted", ["nfj"]),
    "yn_px": _exchange("yn_px", "昆明电力交易中心", "YN", "CSG", "https://www.kmpex.com/", "login_spa", ["ynb", "nfj"]),
    "gz_prov_px": _exchange("gz_prov_px", "贵州电力交易中心", "GZ", "CSG", "https://www.gzpec.cn/", "network_restricted", ["gzb", "nfj"]),
    "hi_px": _exchange("hi_px", "海南电力交易中心", "HI", "CSG", "https://pm.hn.csg.cn/", "network_restricted", ["nfj"]),
    "sd_px": _exchange("sd_px", "山东电力交易中心", "SD", "SGCC", "https://pmos.sd.sgcc.com.cn/", "network_restricted", ["sdb", "hbj"]),
    "sx_px": _exchange("sx_px", "山西电力交易中心", "SX", "SGCC", "https://pmos.sx.sgcc.com.cn/", "login_spa", ["sxb", "hbj"]),
    "js_px": _exchange("js_px", "江苏电力交易中心", "JS", "SGCC", "https://www.jspec.com.cn/", "login_spa", ["jsb", "hdj"]),
    "zj_px": _exchange("zj_px", "浙江电力交易中心", "ZJ", "SGCC", "https://pmos.zj.sgcc.com.cn/", "network_restricted", ["zjb", "hdj"]),
    "sh_px": _exchange("sh_px", "上海电力交易中心", "SH", "SGCC", "https://pmos.sh.sgcc.com.cn/", "login_spa", ["hdj"]),
    "ah_px": _exchange("ah_px", "安徽电力交易中心", "AH", "SGCC", "https://pmos.ah.sgcc.com.cn/", "waf_restricted", ["hdj"]),
    "fj_px": _exchange("fj_px", "福建电力交易中心", "FJ", "SGCC", "https://pmos.fj.sgcc.com.cn/", "network_restricted", ["fjb", "hdj"]),
    "bj_prov_px": _exchange("bj_prov_px", "首都电力交易中心", "BJ", "SGCC", "https://pmos.bj.sgcc.com.cn/", "login_spa", ["hbj"]),
    "tj_px": _exchange("tj_px", "天津电力交易中心", "TJ", "SGCC", "https://pmos.tj.sgcc.com.cn/", "login_spa", ["hbj"]),
    "he_px": _exchange("he_px", "河北电力交易中心", "HE", "SGCC", "https://pmos.he.sgcc.com.cn/", "login_spa", ["hbj"]),
    "jb_px": _exchange("jb_px", "冀北电力交易中心", "HE", "SGCC", "https://pmos.jibei.sgcc.com.cn/", "login_spa", ["hbj"]),
    "mg_px": _exchange("mg_px", "内蒙古电力交易中心", "MG", "IMPC", "https://www.impex.org.cn/", "network_restricted", ["hbj"]),
    "md_px": _exchange("md_px", "蒙东电力交易中心", "MG", "SGCC", "https://pmos.md.sgcc.com.cn/", "network_restricted", ["dbj"]),
    "ln_px": _exchange("ln_px", "辽宁电力交易中心", "LN", "SGCC", "https://pmos.ln.sgcc.com.cn/", "login_spa", ["dbj"]),
    "jl_px": _exchange("jl_px", "吉林电力交易中心", "JL", "SGCC", "https://pmos.jl.sgcc.com.cn/", "login_spa", ["dbj"]),
    "hl_px": _exchange("hl_px", "黑龙江电力交易中心", "HL", "SGCC", "https://pmos.hl.sgcc.com.cn/", "login_spa", ["dbj"]),
    "hb_px": _exchange("hb_px", "湖北电力交易中心", "HB", "SGCC", "https://pmos.hb.sgcc.com.cn/", "network_restricted", ["hzj"]),
    "hn_px": _exchange("hn_px", "湖南电力交易中心", "HN", "SGCC", "https://pmos.hn.sgcc.com.cn/", "login_spa", ["hunb", "hzj"]),
    "hen_px": _exchange("hen_px", "河南电力交易中心", "HEN", "SGCC", "https://pmos.ha.sgcc.com.cn/", "waf_restricted", ["henb", "hzj"]),
    "jx_px": _exchange("jx_px", "江西电力交易中心", "JX", "SGCC", "https://pmos.jx.sgcc.com.cn/", "network_restricted", ["hzj"]),
    "sc_px": _exchange("sc_px", "四川电力交易中心", "SC", "SGCC", "https://pmos.sc.sgcc.com.cn/", "network_restricted", ["scb", "hzj"]),
    "cq_px": _exchange("cq_px", "重庆电力交易中心", "CQ", "SGCC", "https://pmos.cq.sgcc.com.cn/", "network_restricted", ["hzj"]),
    "xz_px": _exchange("xz_px", "西藏电力交易中心", "XZ", "SGCC", "https://pmos.xz.sgcc.com.cn/", "login_spa", ["hzj"]),
    "sn_px": _exchange("sn_px", "陕西电力交易中心", "SN", "SGCC", "https://pmos.sn.sgcc.com.cn/", "waf_restricted", ["xbj"]),
    "gs_px": _exchange("gs_px", "甘肃电力交易中心", "GS", "SGCC", "https://pmos.gs.sgcc.com.cn/", "login_spa", ["gsb", "xbj"]),
    "qh_px": _exchange("qh_px", "青海电力交易中心", "QH", "SGCC", "https://pmos.qh.sgcc.com.cn/", "network_restricted", ["xbj"]),
    "nx_px": _exchange("nx_px", "宁夏电力交易中心", "NX", "SGCC", "https://pmos.nx.sgcc.com.cn/", "network_restricted", ["xbj"]),
    "xj_px": _exchange("xj_px", "新疆电力交易中心", "XJ", "SGCC", "https://pmos.xj.sgcc.com.cn/", "network_restricted", ["xjb", "xbj"]),
}

_EXCHANGE_MATCHERS: list[tuple[str, str]] = sorted(
    ((item["name"], ex_id) for ex_id, item in EXCHANGES.items()),
    key=lambda pair: len(pair[0]),
    reverse=True,
)


def market_policy(title: str) -> bool:
    return bool(MARKET.search(title) and RULE.search(title) and not EXCLUDE.search(title))


def listing_candidate(title: str) -> bool:
    """判定列表页标题是否为市场政策候选；截断标题放行后由详情页完整标题复核。"""
    if EXCLUDE.search(title):
        return False
    if market_policy(title):
        return True
    if ".." in title or "…" in title:
        if "《" in title and "》" in title and not MARKET.search(title):
            return False
        if MARKET.search(title):
            return True
        if _TRUNC_PREFIX_RE.search(title):
            return True
    return False


def regions(title: str) -> list[str]:
    """按标题明示地区及跨省区域市场范围返回去重保序的省份编码列表。"""
    text = title.replace("北京电力交易中心", "").replace("广州电力交易中心", "")
    codes: list[str] = []

    def _add(code: str) -> None:
        if code not in codes:
            codes.append(code)

    for code, profile in PROVINCE_PROFILES.items():
        if profile.name in text:
            _add(code)
    for alias, code in (
        ("首都电力交易中心", "BJ"),
        ("蒙东", "MG"),
        ("蒙西", "MG"),
        ("内蒙古", "MG"),
        ("冀北", "HE"),
        ("昆明电力交易中心", "YN"),
    ):
        if alias in text:
            _add(code)
    for keyword, scope_codes in _REGIONAL_SCOPES:
        if keyword in text:
            for code in scope_codes:
                _add(code)
    return codes


def detect_exchange(text: str) -> str | None:
    """按交易中心全名长度降序匹配文本中明确提及的电力交易中心编码。"""
    if not text:
        return None
    for name, ex_id in _EXCHANGE_MATCHERS:
        if name in text:
            return ex_id
    return None


def _office_keys(office: str, catalogs: dict[str, str]) -> list[str]:
    keys: list[str] = []
    for key in catalogs:
        if key == office or key.startswith(office + "_"):
            keys.append(key)
    return keys


def resolve_sources(source: str, catalogs: dict[str, str]) -> list[str]:
    """将 all / regional / 栏目名 / 机构编码 / 省名或编码解析为去重保序的栏目键列表。"""
    raw = (source or "").strip()
    if raw == "all":
        return list(catalogs)
    if raw == "regional":
        return [key for key in catalogs if key != "ndrc"]
    if raw in catalogs:
        return [raw]
    if raw in OFFICES:
        keys = _office_keys(raw, catalogs)
        if keys:
            return keys
    try:
        code = normalize_province(raw)
    except ValueError:
        raise ValueError(f"未知采集来源：{source}") from None
    result: list[str] = []
    for ex in EXCHANGES.values():
        if ex["province"] != code:
            continue
        for office in ex["regulators"]:
            for key in _office_keys(office, catalogs):
                if key not in result:
                    result.append(key)
    if not result:
        raise ValueError(f"未知采集来源：{source}")
    return result


def catalog_summary(home: Path | None = None) -> dict[str, Any]:
    """返回全国 35 家交易中心目录、官方采集源列表及已有库统计（绝不建库）。"""
    imported_counts: dict[str, int] = {}
    province_counts: dict[str, int] = {}
    if home is not None:
        policy_db = Path(home) / "policy.sqlite3"
        if policy_db.is_file():
            with closing(sqlite3.connect(policy_db.as_uri() + "?mode=ro", uri=True)) as db:
                tables = {
                    row[0]
                    for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "exchange_documents" in tables:
                    for ex_id, count in db.execute(
                        "SELECT exchange_id, COUNT(*) FROM exchange_documents GROUP BY exchange_id"
                    ):
                        imported_counts[ex_id] = int(count)
                    for prov, count in db.execute(
                        "SELECT province, COUNT(*) FROM exchange_documents GROUP BY province"
                    ):
                        province_counts[prov] = province_counts.get(prov, 0) + int(count)
                if "documents" in tables:
                    for prov, count in db.execute(
                        "SELECT province, COUNT(*) FROM documents GROUP BY province"
                    ):
                        province_counts[prov] = province_counts.get(prov, 0) + int(count)

    exchanges_out: list[dict[str, Any]] = []
    covered: set[str] = set()
    for ex_id, ex in EXCHANGES.items():
        prov = ex["province"]
        if prov in PROVINCE_PROFILES:
            covered.add(prov)
            prov_name = PROVINCE_PROFILES[prov].name
        else:
            prov_name = "全国/区域"
        exchanges_out.append({
            **ex,
            "province_name": prov_name,
            "regulator_names": [REGULATORS[k + ".nea.gov.cn"] for k in ex["regulators"]],
            "imported_count": imported_counts.get(ex_id, 0),
            "province_doc_count": province_counts.get(prov, 0),
        })

    collect_sources: list[dict[str, str]] = [
        {"id": "all", "name": "全部官方栏目（发改委 + 18 个监管机构）"},
        {"id": "regional", "name": "全国 18 个区域及省级能源监管机构"},
        {"id": "ndrc", "name": "国家发展改革委"},
        *[
            {"id": code, "name": REGULATORS[code + ".nea.gov.cn"]}
            for code in OFFICES
        ],
    ]
    return {
        "exchanges": exchanges_out,
        "total": len(exchanges_out),
        "covered_provinces": len(covered),
        "collect_sources": collect_sources,
    }


def is_regional(item: dict[str, Any]) -> bool:
    return (
        item["kind"] == "gov"
        and urlsplit(item["url"]).hostname in REGULATORS
        and market_policy(item["title"])
    )


__all__ = [
    "OFFICES",
    "REGULATORS",
    "COLUMNS",
    "LISTS",
    "MARKET",
    "RULE",
    "EXCLUDE",
    "EXCHANGES",
    "market_policy",
    "listing_candidate",
    "regions",
    "detect_exchange",
    "resolve_sources",
    "catalog_summary",
    "is_regional",
    "normalize_news_scope",
]
