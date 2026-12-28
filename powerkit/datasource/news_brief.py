"""以原文摘录和主题阅读提示制作可分享的资讯图卡。"""

from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re

from .profiles import PROVINCE_PROFILES

# 路径描述阅读顺序，不推断特定事件的价格方向。
TOPICS = (
    ("计量|结算|偏差", "交易结算", ("计量边界", "结算周期", "偏差费用"),
     "同一份合同，计量点或结算周期不同，核对电量和费用的口径也会变化。先确认规则适用哪类主体和交易品种。"),
    ("负荷|迎峰|保供", "供需平衡", ("负荷高峰", "可用出力", "备用空间"),
     "用电高峰时，还要看机组可用出力、储能和省外来电。峰值预测不代表实际缺口，也不能单独说明电价走势。"),
    ("绿电|绿证|直连", "绿色电力", ("电源归属", "消纳比例", "绿证核算"),
     "用电量与绿色权益要分开核对。关注谁持有绿证、如何计量自用电量，以及余电能否上网。"),
    ("现货|日前|实时电价|负电价", "现货交易", ("申报时段", "出清价格", "实际偏差"),
     "先区分日前与实时市场，再对照同一地区、同一时段的成交量。个别时段的价格不能代表全天结算成本。"),
    ("储能", "储能运行", ("额定功率", "持续时长", "调度方式"),
     "功率决定瞬时支撑能力，容量决定能持续多久。还需核对充放电时段、效率与补偿规则。"),
    ("征求意见|草案", "规则修订", ("修订条款", "反馈期限", "正式文本"),
     "草案可能继续调整。区分意见反馈截止日与正式生效日，留意最终文件是否保留相关条款。"),
    ("交易|竞价|申报", "市场交易", ("参与资格", "申报窗口", "成交结果"),
     "先确认交易品种与申报主体，再核对时间、价格单位和成交条件。计划规模与实际成交量要分开看。"),
    ("通知|办法|规则|政策|规定", "政策文件", ("发文机构", "适用范围", "执行日期"),
     "发布日期和执行日期可能不同。核对原文的适用对象、过渡安排和旧规则废止时间。"),
    (".", "行业动态", ("涉及主体", "事件进度", "后续披露"),
     "区分计划、试运行和正式投产。判断对市场的影响前，先核对实施地区、时间与实际规模。"),
)
NUMBER = re.compile(
    r"(?<![\d.])[-+−]?\d{1,12}(?:\.\d+)?\s*(?:元[/／每](?:兆瓦时|千瓦时|度|MWh|kWh)|"
    r"[万亿千百]?千瓦时|[万亿]?千瓦|[万亿]?兆瓦时?|[万亿]?度电|[万亿]?元|个百分点|[%％]|"
    r"[GMK]Wh?\b|分钟|小时|个工作日|年[01]?\d月[0-3]?\d日)", re.I
)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def analyze(row):
    title = _text(row["title"])
    body, summary = _text(row.get("content")), _text(row.get("summary"))
    scope = "正文摘录" if body else "摘要摘录" if summary else "仅有标题"
    sentences = [s.strip() for s in re.split(r"(?<=[。！？；])|\n+", body or summary)
                 if len(s.strip()) >= 10 and s.strip() != title]
    pattern, theme, steps, note = next(t for t in TOPICS if re.search(t[0], title or "行业"))
    def score(s):
        return (bool(re.search(pattern, s)) + bool(NUMBER.search(s)),
                bool(re.search("实施|执行|生效|施行|预计|应当|不得", s)))
    excerpts = sorted(sentences, key=score, reverse=True)
    quote = next((s for s in excerpts if len(s) <= 108), excerpts[0] if excerpts else "")
    facts = []
    for line in [title, quote, *sentences]:
        for match in NUMBER.finditer(line):
            value = match.group().strip()
            if any(v == value for v, _ in facts):
                continue
            left = re.split("[，。；：、]", line[:match.start()])[-1].strip()
            right = re.split("[，。；：、]", line[match.end():])[0].strip()
            if not left and not right:
                continue
            context = ("…" if len(left) > 12 else "") + left[-12:] + value + right[:9]
            facts.append((value, context + ("…" if len(right) > 9 else "")))
            if len(facts) == 2:
                break
        if len(facts) == 2:
            break
    return dict(theme=theme, steps=steps, note=note, scope=scope, quote=quote, facts=facts)


@lru_cache(maxsize=20)
def _font(size, bold):
    from PIL import ImageFont
    weight = "Bold" if bold else "Regular"
    for path, index in [
        (f"/usr/share/fonts/opentype/noto/NotoSansCJK-{weight}.ttc", 2),
        ("C:/Windows/Fonts/msyhbd.ttc" if bold else "C:/Windows/Fonts/msyh.ttc", 0),
        ("/System/Library/Fonts/PingFang.ttc", 0),
        ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ]:
        if Path(path).is_file():
            return ImageFont.truetype(path, size, index=index)
    raise OSError("请安装中文字体 Noto Sans CJK")


def render_card(row):
    from PIL import Image, ImageDraw
    brief = analyze(row)
    ink, teal, muted, paper = "#102F44", "#006E67", "#456171", "#F4F7F5"
    image = Image.new("RGB", (1000, 1800), paper)
    draw = ImageDraw.Draw(image)

    def label(x, y, text, size, color=ink, bold=False, width=888, lines=1):
        font = _font(size, bold)
        text = " ".join(str(text).split())
        while text and lines:
            lo, hi = 0, min(len(text), 120)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if font.getlength(text[:mid]) <= width:
                    lo = mid
                else:
                    hi = mid - 1
            if lines > 1 and lo < len(text):
                # 数字与单位尽量保持在同一行，避免标点单独起行。
                for match in NUMBER.finditer(text[:lo+32]):
                    if 0 < match.start() < lo < match.end():
                        lo = match.start()
                        break
                if lo > 1 and text[lo] in "，。！？、；：）》":
                    lo -= 1
            part, text = text[:lo], text[lo:]
            if lines == 1 and text:
                while part and font.getlength(part + "…") > width:
                    part = part[:-1]
                part += "…"
            draw.text((x, y), part, font=font, fill=color, anchor="lt")
            y += int(size * 1.48)
            lines -= 1
        return y

    draw.rectangle((0, 0, 999, 318), ink)
    # 双塔和输电线只作装饰，不表示数据趋势。
    for x, y in [(845, 52), (958, 111)]:
        draw.line([(x-50,318),(x,y),(x+50,318)], "#427585", 4)
        for i in range(3):
            h = y+40+i*40
            draw.line((x-39,h,x+39,h), "#427585", 4)
            draw.line([(x-39,h),(x,h-19),(x+39,h)], "#427585", 3)
            draw.arc((x-39,h-110,x+152,h+47), 12, 144, "#427585", 2)
    draw.ellipse((873,36,913,76), "#FFB865")
    label(56,39,"POWERDESK    /    电力市场解读",25,"#70E1C9",True)
    label(54,102,row["title"],42,"white",True,731,3)
    province = PROVINCE_PROFILES.get(row.get("province"))
    area = province.name if province else "全国 / 跨省"
    label(56,269,f"{row['publish_date']}     ·     {area}     ·     {brief['theme']}",24,"#D0E6ED")
    y = 364
    if brief["facts"]:
        for i, (value, context) in enumerate(brief["facts"]):
            x, w = 56 + i*454, 434 if len(brief["facts"]) == 2 else 888
            draw.rounded_rectangle((x,y,x+w,y+172),18,"#DBEFE9")
            size = 39
            while size > 17 and _font(size, True).getlength(value) > w-42:
                size -= 1
            label(x+20,y+24,value,size,teal,True,w-42)
            label(x+20,y+86,context,23,ink,False,w-42,2)
        y += 210
    label(56,y,brief["scope"],26,teal,True)
    y = label(56,y+50,brief["quote"] or "暂无可摘录的内容，请打开原文核对细节。",29,ink,False,888,4)+30
    draw.line((56,y,944,y),"#CCDAD9",2)
    label(56,y+37,"怎么看  /  "+brief["theme"],26,teal,True)
    y += 95
    for i, step in enumerate(brief["steps"]):
        x = 56+i*316
        draw.rounded_rectangle((x,y,x+256,y+82),15,ink)
        label(x+21,y+29,str(i+1).zfill(2),23,"#FFBD78",True)
        label(x+74,y+26,step,28,"white",True,175)
        if i < 2:
            draw.line([(x+270,y+41),(x+300,y+41)],teal,4)
            draw.polygon([(x+300,y+31),(x+312,y+41),(x+300,y+51)],teal)
    y = label(56,y+119,brief["note"],28,ink,False,888,4)+25
    draw.line((56,y,944,y),"#CCDAD9",2)
    from .adapters.news_crawler import NEWS_SOURCE_PRESETS
    preset = NEWS_SOURCE_PRESETS.get(row["source_id"])
    label(56,y+29,"来源  "+(preset.name if preset else row["source_id"]),22,muted,False,510)
    label(605,y+29,"自动摘录  ·  阅读提示供参考",22,muted)
    out = BytesIO()
    image.crop((0,0,1000,y+90)).save(out,format="PNG")
    return out.getvalue()
