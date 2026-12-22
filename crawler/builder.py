"""靜態頁面產生器：讀取最新兩份 CSV 快照，產出可直接被爬蟲索引的 HTML。
Static site generator: reads the two latest CSV snapshots and emits crawlable HTML.

產出結構 Output layout (_site/)：
    index.html          總覽首頁 Overview homepage
    c/<slug>.html       各分類價格頁 Per-category price pages
    sitemap.xml         網站地圖 Sitemap
    compare.html 等     由 docs/ 複製的既有前端資源 Existing assets copied from docs/
"""
import csv
import json
import math
import re
import shutil
import statistics
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from jinja2 import Environment, FileSystemLoader, select_autoescape

from crawler.models import (CATEGORY_BLURBS, CATEGORY_SHORT, CATEGORY_SLUGS,
                            PRIMARY_SLUGS)

BASE_URL = "https://troywhitetw.github.io/coolpc-crawler/"
SITE_DIR = Path("_site")
DOCS_DIR = Path("docs")
OUTPUT_DIR = Path("output")
TEMPLATE_DIR = Path("templates")

# 首頁漲跌榜顯示筆數 Number of rows in the homepage movers tables
TOP_N = 5
# 首頁漲跌榜每個分類最多幾筆：同一次批次調價（如整批 Seagate 硬碟）常讓單一分類佔滿整張榜
# Per-category cap on the homepage movers: one batch repricing (say, every Seagate drive)
# would otherwise fill the whole table
MOVERS_PER_CATEGORY = 3
# 分類頁異動摘要顯示筆數 Number of rows in the per-category movers table
CAT_MOVERS_N = 15
# JSON-LD ItemList 收錄上限，避免 structured data 過肥
# Cap on ItemList entries to keep the structured data payload reasonable
ITEMLIST_MAX = 100
# 商品數低於此值的分類不另開頁面，避免 thin content
# Categories below this item count get no page, to avoid thin content
MIN_ITEMS_PER_PAGE = 5
NOTICE_PRICE = 1

TW_TZ = timezone(timedelta(hours=8))

# 首頁漲跌的比較基準至少要比最新快照早這麼久：同日相鄰兩份 ALL 幾乎沒有價差，比前一日才有內容
# Minimum age of the movers baseline: two same-day ALL snapshots rarely differ, so
# compare against the previous day instead
BASELINE_MIN_AGE = timedelta(hours=20)
TAG_RE = re.compile(
    r"\s*(?:【([^】{}｛｝]{1,24})】|〈([^〉{}｛｝]{1,24})〉|\[([^\]{}｛｝]{1,24})\]"
    r"|\(([^){}｛｝]{1,24})\)|(限搭機|裝機價|任搭價|客訂))\s*")
BODY_RE = re.compile(r"(.*?)[{｛](.*?)[}｝](.*)", re.S)
HEAD_RE = re.compile(r"(?!\d{1,2}/)((?:\([^)]*\)|【[^】]*】|[^/(【])+)/(.+)", re.S)
SLASH_RE = re.compile(r"(?<![\dA-Za-z])(\d{1,2}/\d{1,2})(?![\d.A-Za-z])|\s*/\s*")
DENSE_BARS = 120
# 子分類名稱結尾的括號註記，如螢幕的〈亮暗點保固視廠商保固條款而定〉
# Trailing bracketed note on a subcategory name, e.g. the monitors' warranty disclaimer
SUB_NOTE_RE = re.compile(r"\s*([〈《（(【『\[][^〈〉《》（）()【】『』\[\]]*[〉》）)】』\]])\s*$")

FAQ = [
    {
        "q": "這個網站的價格資料多久更新一次？",
        "a": "每天自動擷取約 5 次，時間不固定。"
             "其中約 3 次涵蓋原價屋全部 30 個商品分類，其餘只擷取 10 個主要 PC 零組件分類。"
             "首頁與各分類頁都會標示資料的實際更新時間。",
    },
    {
        "q": "價格資料的來源是什麼？準確嗎？",
        "a": "資料直接擷取自原價屋（CoolPC）官方線上估價單網頁，未經人工修改。"
             "但價格僅為擷取當下的快照，原價屋可能隨時調整售價，"
             "且部分商品標示「搭機價」或「客訂」，實際成交價需以原價屋官方網站與門市報價為準。",
    },
    {
        "q": "可以查詢某個商品過去的價格嗎？",
        "a": "可以。本站保留自 2026 年 4 月起的歷史快照（較早的日期只保留部分時段），"
             "使用「歷史比價工具」選擇任意兩個時間點，即可比對該期間內所有商品的漲跌幅度、新上架與下架情況。",
    },
    {
        "q": "「搭機價」「客訂」「限組裝」是什麼意思？",
        "a": "這些是原價屋在商品名稱後標註的購買條件。「搭機價」指需搭配整機組裝才適用的優惠價；"
             "「客訂」指需另行訂貨、非現貨供應；「限組裝」指該商品僅在組裝整機時販售，不單獨零售。",
    },
    {
        "q": "這是原價屋的官方網站嗎？",
        "a": "不是。本站是一個開源的第三方價格記錄工具，與原價屋沒有任何隸屬或合作關係，"
             "也不販售任何商品。原始碼公開於 GitHub。",
    },
]


def _parse_timestamp(filename: str) -> Optional[datetime]:
    """從 coolpc_YYYYMMDD_HHMMSS.csv 檔名解析時間 Parse timestamp from filename."""
    m = re.search(r"coolpc_(\d{8})_(\d{6})", filename)
    if not m:
        return None
    return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=TW_TZ)


def _load_history() -> List[Dict[str, str]]:
    """讀取爬取歷史清單 Load the crawl history list."""
    path = DOCS_DIR / "crawl_history.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _pick_snapshots(history: List[Dict[str, str]]) -> Tuple[Path, Optional[Path]]:
    """挑選最新快照與比較基準：ALL 快照達兩份時只用 ALL（避免 MAIN/ALL 分類數不同被誤判為
    新增或下架），基準取最新一份「至少 BASELINE_MIN_AGE 以前」的 ALL，沒有就退回前一份；
    ALL 不足兩份則退回全部快照取最新兩份。
    Pick the newest snapshot and its baseline: with at least two ALL snapshots use only ALL
    (so MAIN/ALL category differences aren't read as adds/removals), taking the newest one at
    least BASELINE_MIN_AGE older as the baseline, else the previous one; with fewer than two
    ALL snapshots fall back to the two newest of any mode.
    """
    existing = [e for e in history if (OUTPUT_DIR / e["file"]).exists()]
    if not existing:
        raise FileNotFoundError("No CSV snapshots found in output/")

    # history 已按檔名降序（最新在前）History is sorted newest-first by filename
    all_mode = [e for e in existing if e["mode"] == "ALL"]
    if len(all_mode) >= 2:
        latest_ts = _parse_timestamp(all_mode[0]["file"])
        baseline = next(
            (e for e in all_mode[1:]
             if latest_ts and _parse_timestamp(e["file"])
             and latest_ts - _parse_timestamp(e["file"]) >= BASELINE_MIN_AGE),
            all_mode[1],
        )
        return OUTPUT_DIR / all_mode[0]["file"], OUTPUT_DIR / baseline["file"]

    latest = OUTPUT_DIR / existing[0]["file"]
    previous = OUTPUT_DIR / existing[1]["file"] if len(existing) >= 2 else None
    return latest, previous


def _read_snapshot(path: Path) -> List[Dict[str, str]]:
    """讀取單份 CSV 快照 Read one CSV snapshot."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [row for row in csv.DictReader(f)
                if _to_int(row.get("price", "")) != NOTICE_PRICE]


def _to_int(value: str) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _row_key(row: Dict[str, str]) -> Tuple[str, str, str]:
    """商品識別鍵，須與 docs/app.js 的 rowKey() 一致。同名商品會列在不同子分類
    （同型號螢幕分列 27 吋與 32 吋區塊，價差 7 倍），只用 name 會互相覆蓋產生假漲跌。
    Product identity key; must match rowKey() in docs/app.js. The same name appears under
    different subcategories (one monitor in both the 27" and 32" blocks, 7x apart in
    price), so name alone would collide and fabricate price swings."""
    return (row.get("category", ""), row.get("subcategory", ""), row.get("name", ""))


def _occurrence_keys(rows: List[Dict[str, str]]):
    """為每列產生 (row, (識別鍵, 第幾次出現))，須與 docs/app.js 的 buildKeyedMap() 一致。
    同一子分類內也會重複列出同名商品且價格不同，因此以出現序配對：第 n 筆對第 n 筆。
    Yield (row, (identity key, nth occurrence)); must match buildKeyedMap() in docs/app.js.
    The same name also repeats within one subcategory at different prices, so rows are
    paired by occurrence order: nth with nth.
    """
    seen = {}
    for row in rows:
        key = _row_key(row)
        n = seen.get(key, 0)
        seen[key] = n + 1
        yield row, (key, n)


def _build_rows(latest: List[Dict[str, str]],
                previous: Optional[List[Dict[str, str]]]) -> List[Dict]:
    """比對兩份快照，組出帶漲跌狀態的商品列表。
    Diff the two snapshots into a product list carrying price-change status."""
    prev_prices = {}
    if previous:
        for row, okey in _occurrence_keys(previous):
            price = _to_int(row.get("price", ""))
            if row.get("name") and price is not None:
                prev_prices[okey] = price

    rows = []
    for row, okey in _occurrence_keys(latest):
        name = row.get("name")
        price = _to_int(row.get("price", ""))
        if not name or price is None:
            continue

        category = row.get("category", "")
        slug = CATEGORY_SLUGS.get(category)
        if not slug:
            continue

        prev_price = prev_prices.get(okey)
        if prev_price is None:
            # 沒有前一份快照時一律視為持平，而非全部標成新增
            # Without a previous snapshot treat everything as unchanged rather than new
            status = "new" if previous else "same"
            diff = pct = None
        else:
            diff = price - prev_price
            status = "up" if diff > 0 else "down" if diff < 0 else "same"
            # 前次價格為 0 時漲跌幅無定義，避免除以零
            # Percentage is undefined when the previous price is 0; avoid dividing by zero
            pct = diff / prev_price * 100 if prev_price else None

        rows.append({
            "name": name,
            "category": category,
            "slug": slug,
            "subcategory": row.get("subcategory") or "其他",
            "price": price,
            "prev_price": prev_price,
            "remark": row.get("remark") or "",
            "status": status,
            "diff": diff,
            "pct": pct,
        })
    return rows


def _count_removed(latest: List[Dict[str, str]],
                   previous: Optional[List[Dict[str, str]]]) -> int:
    """計算下架商品數 Count products present in previous but gone from latest."""
    if not previous:
        return 0
    latest_keys = {k for r, k in _occurrence_keys(latest) if r.get("name")}
    return sum(1 for r, k in _occurrence_keys(previous)
               if r.get("name") and k not in latest_keys)


def _jsonld(data) -> str:
    """序列化為 JSON-LD，並把 < > & 轉為 \\uXXXX，避免商品名稱提前關閉 <script>。
    Serialize as JSON-LD, escaping < > & as \\uXXXX so a product name can't close the
    <script> block early."""
    text = json.dumps(data, ensure_ascii=False, indent=2)
    return (text.replace("<", "\\u003c")
                .replace(">", "\\u003e")
                .replace("&", "\\u0026"))


def _split_name(name: str) -> Dict:
    tags, rest = [], (name or "").strip()
    while True:
        m = TAG_RE.match(rest)
        if not m or m.end() == len(rest):
            break
        tags.append(next(g for g in m.groups() if g))
        rest = rest[m.end():]

    body = BODY_RE.fullmatch(rest)
    if body:
        pre, mid, spec = (part.strip() for part in body.groups())
        head = HEAD_RE.fullmatch(pre)
        if head:
            model, spec = head.group(1), "/".join(x for x in (head.group(2), mid, spec) if x)
        else:
            model = " ".join(x for x in (pre, mid) if x)
    else:
        rest = rest.lstrip("{｛")
        head = HEAD_RE.fullmatch(rest)
        model, spec = head.groups() if head else (rest, "")

    if not model.strip():
        return {"tags": tags, "model": name, "spec": ""}
    return {"tags": tags, "model": model.strip(), "spec": SLASH_RE.sub(lambda m: m.group(1) or " / ", spec.strip(" /"))}


def _signed_money(diff: int) -> str:
    return "%s$%s" % ("+" if diff > 0 else "−", format(abs(diff), ","))


def _signed_pct(pct: float) -> str:
    return "%s%.1f%%" % ("+" if pct > 0 else "−", abs(pct))


def _join_label(label: str, text: str) -> str:
    return label + (" " if label[-1].isascii() else "") + text


def _leading_category(rows: List[Dict]) -> Optional[Tuple[str, int]]:
    if not rows:
        return None
    slug, n = Counter(r["slug"] for r in rows).most_common(1)[0]
    return CATEGORY_SHORT.get(slug, slug), n


def _headline(up: List[Dict], down: List[Dict]) -> Tuple[List[str], str]:
    if not up and not down:
        return ["價格沒有變動"], ""

    def dominant(rows):
        lead = _leading_category(rows)
        return lead[0] if lead and lead[1] >= 3 and lead[1] * 2 >= len(rows) else None

    a, b = dominant(down), dominant(up)
    if a and b and a != b:
        return [_join_label(a, "降了"), _join_label(b, "漲了")], "，"
    if a and not up:
        return [_join_label(a, "降了")], ""
    if b and not down:
        return [_join_label(b, "漲了")], ""
    word = "調價了" if up and down else "降價了" if down else "漲價了"
    return ["%d 項商品" % (len(up) + len(down)), word], ""


def _lead_note(rows: List[Dict]) -> str:
    lead = _leading_category(rows)
    if not lead or lead[1] < 2:
        return ""
    short, n = lead
    if n == len(rows):
        return "全部是%s%s" % (" " if short[0].isascii() else "", short)
    return "其中 %d 項是%s%s" % (n, " " if short[0].isascii() else "", short)


def _chart(up: List[Dict], down: List[Dict]) -> Optional[Dict]:
    ranked = sorted((r for r in up + down if r["pct"] is not None), key=lambda r: r["pct"])
    if not ranked:
        return None
    n = len(ranked)
    n_down = sum(1 for r in ranked if r["pct"] < 0)
    share = min(n_down, n - n_down) / n
    bars = [{
        "status": "up" if r["pct"] > 0 else "down",
        "size": round(abs(r["pct"]), 2),
        "model": _split_name(r["name"])["model"],
        "pct": _signed_pct(r["pct"]),
    } for r in ranked]
    max_down = max((b["size"] for b in bars if b["status"] == "down"), default=0)
    max_up = max((b["size"] for b in bars if b["status"] == "up"), default=0)
    flags = [name for name, on in (
        ("dense", n > DENSE_BARS),
        ("split-wide", n >= 24 and share >= 0.2),
        ("split-narrow", n >= 24 and share >= 0.42),
    ) if on]
    return {
        "bars": bars, "n": n, "flags": " ".join(flags),
        "max_up": max_up, "max_down": max_down, "peak": max(max_up, max_down, 0.1),
        "low": bars[0] if max_down else None, "high": bars[-1] if max_up else None,
    }


def _timeline(start: datetime, end: datetime) -> Dict:
    days = max((end.date() - start.date()).days, 1)
    first = start.date()

    def ticks(limit):
        step = math.ceil(days / limit)
        return "".join("M%d 0V1" % d for d in range(0, days + 1, step))

    months, cursor = [], first
    while cursor <= end.date():
        months.append(cursor)
        cursor = (cursor.replace(day=1) + timedelta(days=32)).replace(day=1)
    step = math.ceil(len(months) / 9)
    labels = [{"pos": round((m - first).days / days * 100, 2), "text": "%d 月" % m.month}
              for m in months[::step]]
    picked = first + timedelta(days=round(days * 0.35))
    return {
        "days": days, "fine": ticks(260), "coarse": ticks(40), "labels": labels,
        "from_pos": round((picked - first).days / days * 100, 2),
        "from_text": "%d 月 %d 日" % (picked.month, picked.day),
        "to_text": "%d 月 %d 日" % (end.month, end.day),
    }


def _pick_movers(rows: List[Dict], status: str) -> Tuple[List[Dict], List[Dict]]:
    """挑出首頁漲跌榜：依幅度排序，每個分類最多 MOVERS_PER_CATEGORY 筆、共 TOP_N 筆；
    另回傳沒列出的商品依分類統計，讓樣板連到各分類頁。
    Pick the homepage movers: ranked by magnitude, at most MOVERS_PER_CATEGORY per category
    and TOP_N in total; also return the unlisted rows counted per category so the template
    can link to each category page.
    """
    ranked = sorted((r for r in rows if r["status"] == status and r["pct"] is not None),
                    key=lambda r: abs(r["pct"]), reverse=True)
    picked, per_cat = [], Counter()
    for r in ranked:
        if len(picked) == TOP_N:
            break
        if per_cat[r["slug"]] < MOVERS_PER_CATEGORY:
            per_cat[r["slug"]] += 1
            picked.append(r)

    shown = {id(r) for r in picked}
    rest = Counter((r["category"], r["slug"]) for r in ranked if id(r) not in shown)
    return picked, [{"name": name, "slug": slug, "count": n}
                    for (name, slug), n in rest.most_common()]


def _common_sub_note(names: List[str]) -> Optional[str]:
    """找出過半子分類共用的結尾註記（至少 3 個），樣板只顯示一次。螢幕分類 39 個子分類有
    28 個以〈亮暗點保固…〉結尾，在索引與標題重複 28 次只是雜訊；(DDR5)、(GDDR7) 這類只出現
    在少數子分類、具辨識作用的標記不會達到門檻。
    Find a trailing note shared by at least half the subcategories (and at least 3) so the
    template shows it once. 28 of the 39 monitor subcategories end in the same warranty note,
    which is pure noise when repeated in the index and headings; distinguishing tags such as
    (DDR5) or (GDDR7) only appear on a few subcategories and stay below the threshold.
    """
    notes = Counter(m.group(1) for m in map(SUB_NOTE_RE.search, names) if m)
    if not notes:
        return None
    note, n = notes.most_common(1)[0]
    return note if n >= 3 and n * 2 >= len(names) else None


def _strip_sub_note(name: str, note: Optional[str]) -> str:
    """去掉子分類名稱結尾的共同註記；整個名稱就是註記時保留原文。
    Drop the shared trailing note from a subcategory name; keep the name if nothing else is left."""
    m = SUB_NOTE_RE.search(name) if note else None
    if m and m.group(1) == note and name[:m.start()].strip():
        return name[:m.start()].rstrip()
    return name


def _render_index(env, rows, meta, categories) -> str:
    """渲染首頁：異動統計、漲跌榜、分類索引、FAQ 與 JSON-LD。
    Render the homepage: change stats, movers, category index, FAQ and JSON-LD."""
    up = [r for r in rows if r["status"] == "up"]
    down = [r for r in rows if r["status"] == "down"]
    stats = {
        "total": len(rows),
        "up": len(up),
        "down": len(down),
        "new": sum(1 for r in rows if r["status"] == "new"),
        "removed": meta["removed"],
    }

    dataset_desc = (
        "自 %s 起，每日約 5 次擷取原價屋線上估價單的商品名稱、分類與價格，"
        "以 CSV 格式保存的歷史價格快照資料集。" % meta["history_start"]
    )

    graph = [
        {
            "@type": "WebSite",
            "@id": BASE_URL + "#website",
            "name": "原價屋價格追蹤",
            "alternateName": "CoolPC Price Tracker",
            "url": BASE_URL,
            "inLanguage": "zh-TW",
            "description": "記錄原價屋（CoolPC）線上估價單電腦零組件的每日價格與歷史漲跌。",
        },
        {
            "@type": "Dataset",
            "@id": BASE_URL + "#dataset",
            "name": "原價屋電腦零組件歷史價格資料集",
            "description": dataset_desc,
            "url": BASE_URL,
            "inLanguage": "zh-TW",
            "isAccessibleForFree": True,
            "license": "https://github.com/TroyWhiteTW/coolpc-crawler/blob/main/LICENSE",
            "creator": {
                "@type": "Person",
                "name": "TroyWhiteTW",
                "url": "https://github.com/TroyWhiteTW",
            },
            "temporalCoverage": "%s/%s" % (meta["history_start"], meta["updated_date"]),
            "dateModified": meta["updated_iso"],
            "measurementTechnique": "HTML scraping of the CoolPC online quotation page",
            "variableMeasured": [
                {"@type": "PropertyValue", "name": "price", "unitCode": "TWD",
                 "description": "商品標示售價（新台幣）"},
                {"@type": "PropertyValue", "name": "category",
                 "description": "商品分類"},
                {"@type": "PropertyValue", "name": "scraped_at",
                 "description": "擷取時間"},
            ],
            "keywords": ["原價屋", "CoolPC", "電腦零組件", "價格追蹤", "歷史價格",
                         "CPU", "顯示卡", "SSD", "記憶體", "台灣"],
            "distribution": [{
                "@type": "DataDownload",
                "encodingFormat": "text/csv",
                "contentUrl": BASE_URL + "output/" + meta["latest_file"],
            }],
        },
        {
            "@type": "FAQPage",
            "@id": BASE_URL + "#faq",
            "mainEntity": [
                {"@type": "Question", "name": item["q"],
                 "acceptedAnswer": {"@type": "Answer", "text": item["a"]}}
                for item in FAQ
            ],
        },
    ]

    headline, headline_sep = _headline(up, down)
    description = (
        "每日追蹤原價屋（CoolPC）%d 項電腦零組件報價，涵蓋 CPU、顯示卡、SSD、記憶體等 %d 個分類，"
        "提供歷史價格快照比對與漲跌查詢。開源、免費、每日自動更新。"
        % (stats["total"], len(categories))
    )

    top_down, down_rest = _pick_movers(rows, "down")
    top_up, up_rest = _pick_movers(rows, "up")

    return env.get_template("index.html").render(
        page_title="原價屋價格追蹤 — 電腦零組件每日價格與歷史漲跌 | CoolPC Price Tracker",
        description=description,
        canonical=BASE_URL,
        base_url=BASE_URL,
        root="",
        nav_active="home",
        nav_categories=categories,
        categories=categories,
        stats=stats,
        shorts=CATEGORY_SHORT,
        headline=headline,
        headline_sep=headline_sep,
        chart=_chart(up, down),
        down_note=_lead_note(down),
        up_note=_lead_note(up),
        top_down=top_down,
        down_rest=down_rest,
        top_up=top_up,
        up_rest=up_rest,
        faq=FAQ,
        jsonld=_jsonld({"@context": "https://schema.org", "@graph": graph}),
        **meta
    )


def _render_category(env, cat, rows, meta, categories) -> str:
    """渲染單一分類頁：價格區間、近期異動、依子分類分組的完整價格表與 JSON-LD。
    Render one category page: price range, recent movers, the full table grouped by
    subcategory, and JSON-LD."""
    items = [r for r in rows if r["slug"] == cat["slug"]]
    prices = [r["price"] for r in items]

    movers = sorted(
        [r for r in items if r["status"] in ("up", "down") and r["pct"] is not None],
        key=lambda r: abs(r["pct"]), reverse=True
    )[:CAT_MOVERS_N]

    # 依子分類分組，保留 CSV 原始順序 Group by subcategory, preserving CSV order
    grouped = {}
    for r in items:
        grouped.setdefault(r["subcategory"], []).append(r)
    sub_note = _common_sub_note(list(grouped))
    subcategories = [{
        "label": _strip_sub_note(k, sub_note),
        "products": v,
    } for k, v in grouped.items()]

    url = BASE_URL + "c/" + cat["slug"] + ".html"
    list_desc = "原價屋 %s 的最新報價列表，共 %d 項商品。" % (cat["name"], len(items))
    graph = [
        {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1,
                 "name": "原價屋價格追蹤", "item": BASE_URL},
                {"@type": "ListItem", "position": 2,
                 "name": cat["name"], "item": url},
            ],
        },
        {
            "@type": "ItemList",
            "name": cat["name"] + " 價格列表",
            "description": list_desc,
            "url": url,
            "numberOfItems": len(items),
            "itemListOrder": "https://schema.org/ItemListUnordered",
            "itemListElement": [
                {"@type": "ListItem", "position": i + 1, "name": r["name"]}
                for i, r in enumerate(items[:ITEMLIST_MAX])
            ],
        },
    ]

    page_title = ("%s 價格列表 — 原價屋 %d 項商品即時報價 | CoolPC Price Tracker"
                  % (cat["name"], len(items)))
    description = (
        "原價屋（CoolPC）%s報價一覽，共 %d 項商品，價格 $%s 起。%s 更新，含近期漲跌異動。"
        % (cat["blurb"], len(items), format(min(prices), ","), meta["updated_display"])
    )

    return env.get_template("category.html").render(
        page_title=page_title,
        description=description,
        canonical=url,
        base_url=BASE_URL,
        root="../",
        nav_active=cat["slug"],
        nav_categories=categories,
        category=cat,
        items=items,
        movers=movers,
        subcategories=subcategories,
        sub_note=sub_note,
        price_min=min(prices),
        price_max=max(prices),
        price_median=int(statistics.median(prices)),
        cat_stats={
            "up": sum(1 for r in items if r["status"] == "up"),
            "down": sum(1 for r in items if r["status"] == "down"),
            "new": sum(1 for r in items if r["status"] == "new"),
        },
        jsonld=_jsonld({"@context": "https://schema.org", "@graph": graph}),
        **meta
    )


def _render_compare(env, meta, categories) -> str:
    order = PRIMARY_SLUGS + [s for s in CATEGORY_SLUGS.values() if s not in PRIMARY_SLUGS]
    published = {c["slug"] for c in categories}
    names = {slug: name for name, slug in CATEGORY_SLUGS.items()}
    return env.get_template("compare.html").render(
        page_title="歷史比價工具 — 任選兩個時間點比對原價屋價格 | CoolPC Price Tracker",
        description="選擇任意兩個時間點的快照，比對原價屋（CoolPC）電腦零組件在該期間的漲跌幅度、"
                    "新上架與下架情況。涵蓋 CPU、顯示卡、SSD、記憶體等全分類，開源免費。",
        canonical=BASE_URL + "compare.html",
        base_url=BASE_URL,
        root="",
        nav_active="compare",
        nav_categories=categories,
        category_data=[{
            "name": names[slug],
            "short": CATEGORY_SHORT.get(slug, names[slug]),
            "slug": slug if slug in published else None,
            "primary": slug in PRIMARY_SLUGS,
        } for slug in order],
        **meta
    )


def _write_sitemap(categories, updated_date: str) -> None:
    """產生 sitemap.xml：首頁、比價工具與所有分類頁。
    Emit sitemap.xml covering the homepage, the comparison tool and every category page."""
    urls = [(BASE_URL, "daily", "1.0"), (BASE_URL + "compare.html", "daily", "0.8")]
    urls += [(BASE_URL + "c/" + c["slug"] + ".html", "daily", "0.9") for c in categories]

    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, freq, priority in urls:
        lines += ["  <url>",
                  "    <loc>%s</loc>" % loc,
                  "    <lastmod>%s</lastmod>" % updated_date,
                  "    <changefreq>%s</changefreq>" % freq,
                  "    <priority>%s</priority>" % priority,
                  "  </url>"]
    lines.append("</urlset>")
    (SITE_DIR / "sitemap.xml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_robots() -> None:
    """產生 robots.txt。GitHub Pages project site 下不生效，綁定自訂網域後才會被讀取。
    Emit robots.txt. Ignored under a GitHub Pages project path; effective once a custom
    domain is attached."""
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "\n"
        "# AI／回答引擎爬蟲：明確允許，讓價格資料可被摘要引用\n"
        "# AI and answer-engine crawlers: explicitly allowed so prices can be cited\n"
        "User-agent: GPTBot\n"
        "Allow: /\n"
        "\n"
        "User-agent: ClaudeBot\n"
        "Allow: /\n"
        "\n"
        "User-agent: PerplexityBot\n"
        "Allow: /\n"
        "\n"
        "User-agent: Google-Extended\n"
        "Allow: /\n"
        "\n"
        "Sitemap: %ssitemap.xml\n" % BASE_URL
    )
    (SITE_DIR / "robots.txt").write_text(content, encoding="utf-8")


def _write_legacy_redirect() -> None:
    """舊網址 /docs/index.html 已被搜尋引擎索引，留一頁轉址到 /compare.html。
    GitHub Pages 無法送 301，改用 canonical + meta refresh 讓排名合併到新位置。
    The old /docs/index.html URL is already indexed, so keep a page redirecting to
    /compare.html. GitHub Pages can't send a 301; canonical + meta refresh consolidates
    ranking onto the new location.
    """
    legacy_dir = SITE_DIR / "docs"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    html = """<!DOCTYPE html>
<html lang="zh-TW">
<head>
  <meta charset="UTF-8">
  <title>歷史比價工具 — 原價屋價格追蹤</title>
  <link rel="canonical" href="%(base)scompare.html">
  <meta http-equiv="refresh" content="0; url=../compare.html">
  <script>window.location.replace("../compare.html");</script>
</head>
<body>
  <p>此頁已移至 <a href="../compare.html">歷史比價工具</a>。</p>
</body>
</html>
""" % {"base": BASE_URL}
    (legacy_dir / "index.html").write_text(html, encoding="utf-8")


def build(args) -> None:
    """產生靜態站台到 _site/ Build the static site into _site/."""
    history = _load_history()
    latest_path, prev_path = _pick_snapshots(history)
    print("Latest snapshot: %s" % latest_path.name)
    print("Compare against: %s" % (prev_path.name if prev_path else "(none)"))

    latest_raw = _read_snapshot(latest_path)
    prev_raw = _read_snapshot(prev_path) if prev_path else None
    rows = _build_rows(latest_raw, prev_raw)
    if not rows:
        raise ValueError("No usable rows parsed from %s" % latest_path)

    updated = _parse_timestamp(latest_path.name)
    prev_ts = _parse_timestamp(prev_path.name) if prev_path else None
    oldest = min((t for t in (_parse_timestamp(e["file"]) for e in history) if t),
                 default=updated)

    # 只保留商品數達門檻的分類 Keep only categories meeting the item-count threshold
    counts = {}
    for r in rows:
        counts[r["slug"]] = counts.get(r["slug"], 0) + 1

    categories = []
    for name, slug in CATEGORY_SLUGS.items():
        if counts.get(slug, 0) < MIN_ITEMS_PER_PAGE:
            continue
        cat_rows = [r for r in rows if r["slug"] == slug]
        categories.append({
            "name": name,
            "slug": slug,
            "short": CATEGORY_SHORT.get(slug, name),
            "blurb": CATEGORY_BLURBS.get(slug, name),
            "primary": slug in PRIMARY_SLUGS,
            "count": counts[slug],
            "up": sum(1 for r in cat_rows if r["status"] == "up"),
            "down": sum(1 for r in cat_rows if r["status"] == "down"),
        })

    # 主要 PC 零組件依固定順序排前面，周邊分類接在後面依商品數遞減
    # Main PC components first in a fixed order, peripherals after by item count
    categories.sort(key=lambda c: (
        PRIMARY_SLUGS.index(c["slug"]) if c["slug"] in PRIMARY_SLUGS else len(PRIMARY_SLUGS),
        -c["count"],
    ))

    meta = {
        "updated_iso": updated.isoformat(),
        "updated_display": updated.strftime("%Y/%m/%d %H:%M"),
        "updated_date": updated.strftime("%Y-%m-%d"),
        "compare_from_display": prev_ts.strftime("%Y/%m/%d %H:%M") if prev_ts else "—",
        "history_start": oldest.strftime("%Y-%m-%d"),
        "history_start_text": "%d 年 %d 月 %d 日" % (oldest.year, oldest.month, oldest.day),
        "snapshot_count": len(history),
        "timeline": _timeline(oldest, updated),
        "latest_file": latest_path.name,
        "removed": _count_removed(latest_raw, prev_raw),
    }

    # 準備輸出目錄 Prepare output directory
    if SITE_DIR.exists():
        shutil.rmtree(SITE_DIR)
    (SITE_DIR / "c").mkdir(parents=True)

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(split_name=_split_name, signed_money=_signed_money,
                       signed_pct=_signed_pct)

    (SITE_DIR / "index.html").write_text(
        _render_index(env, rows, meta, categories), encoding="utf-8")
    (SITE_DIR / "compare.html").write_text(
        _render_compare(env, meta, categories), encoding="utf-8")
    for cat in categories:
        (SITE_DIR / "c" / (cat["slug"] + ".html")).write_text(
            _render_category(env, cat, rows, meta, categories), encoding="utf-8")

    _write_sitemap(categories, meta["updated_date"])
    _write_robots()
    _write_legacy_redirect()

    # 複製既有前端資源 Copy existing frontend assets
    for asset in ("app.js", "theme.js", "style.css", "pages.js",
                  "crawl_history.json", "og-image.png", "favicon.svg",
                  # Google Search Console 擁有權驗證檔，須永久保留 / GSC ownership file; must stay
                  "google3ab1c026866ab483.html"):
        src = DOCS_DIR / asset
        if src.exists():
            shutil.copy2(src, SITE_DIR / asset)

    if getattr(args, "with_data", False):
        _copy_snapshots(history, updated, getattr(args, "data_months", 0))

    print("Built %d category pages + index into %s/" % (len(categories), SITE_DIR))


def _copy_snapshots(history: List[Dict[str, str]], newest: datetime,
                    data_months: int) -> None:
    """複製 CSV 快照到 _site/output/ 供比價工具讀取。data_months > 0 時只發布最近 N 個月
    （以 30 天計）並同步裁切 _site/crawl_history.json，避免下拉選單指向未發布的檔案；
    repo 的 output/ 不動。
    Copy CSV snapshots into _site/output/ for the comparison tool. With data_months > 0
    publish only the last N months (30 days each) and trim _site/crawl_history.json to
    match so the dropdown never points at an undeployed file; the repo's output/ is untouched.
    """
    dest = SITE_DIR / "output"
    dest.mkdir(parents=True, exist_ok=True)

    cutoff = None
    if data_months > 0:
        cutoff = newest - timedelta(days=30 * data_months)

    published, total_bytes = [], 0
    for entry in history:
        src = OUTPUT_DIR / entry["file"]
        if not src.exists():
            continue
        if cutoff is not None:
            ts = _parse_timestamp(entry["file"])
            if ts is None or ts < cutoff:
                continue
        shutil.copy2(src, dest / entry["file"])
        total_bytes += src.stat().st_size
        published.append(entry)

    # 讓比價工具只看得到實際發布的快照 Keep the tool in sync with what shipped
    (SITE_DIR / "crawl_history.json").write_text(
        json.dumps(published, indent=2), encoding="utf-8")

    skipped = len(history) - len(published)
    print("Published %d CSV snapshots (%.0f MB)%s"
          % (len(published), total_bytes / 1024 / 1024,
             ", skipped %d older than %d month(s)" % (skipped, data_months)
             if skipped else ""))
