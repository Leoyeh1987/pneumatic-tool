#!/usr/bin/env python3
"""Notion 後端同步（只用標準函式庫）。

用法：
  NOTION_TOKEN=secret_xxx python3 tools/notion_sync.py check   # 確認連線、列出各資料庫筆數
  NOTION_TOKEN=secret_xxx python3 tools/notion_sync.py seed    # 把 data/ 的內建資料補進 Notion（只新增缺的，不覆蓋你改過的）
  NOTION_TOKEN=secret_xxx python3 tools/notion_sync.py pull    # Notion → data/*.json（網站讀這些檔）

資料庫 id 在 tools/notion_config.json。
"""
import datetime as _dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CFG = json.load(open(os.path.join(ROOT, "tools", "notion_config.json"), encoding="utf-8"))
API = "https://api.notion.com/v1"
VER = "2022-06-28"
TOKEN = os.environ.get("NOTION_TOKEN", "").strip()
SITE = CFG.get("site", "").rstrip("/")
TW = _dt.timezone(_dt.timedelta(hours=8))


# ---------------------------------------------------------------- Notion API
def call(method, path, body=None, tries=5):
    data = json.dumps(body).encode() if body is not None else None
    for i in range(tries):
        req = urllib.request.Request(API + path, data=data, method=method, headers={
            "Authorization": "Bearer " + TOKEN, "Notion-Version": VER, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                time.sleep(0.34)  # Notion 限制約每秒 3 次
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            msg = e.read().decode(errors="replace")
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(float(e.headers.get("Retry-After") or 2 ** i))
                continue
            raise SystemExit("Notion API %s %s → %s %s" % (method, path, e.code, msg[:500]))
        except urllib.error.URLError as e:
            if i < tries - 1:
                time.sleep(2 ** i)
                continue
            raise SystemExit("連不到 Notion：%s" % e)


def query_all(db):
    out, cur = [], None
    while True:
        body = {"page_size": 100}
        if cur:
            body["start_cursor"] = cur
        r = call("POST", "/databases/%s/query" % db, body)
        out += r["results"]
        if not r.get("has_more"):
            return out
        cur = r["next_cursor"]


def plain(p):
    """把一個 property 轉成 Python 值。"""
    if p is None:
        return None
    t = p["type"]
    v = p.get(t)
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in v).strip()
    if t == "select":
        return v["name"] if v else ""
    if t == "multi_select":
        return [x["name"] for x in v]
    if t == "number":
        return v
    if t == "url":
        return v or ""
    if t == "files":
        return [(f["name"], (f.get("file") or f.get("external") or {}).get("url", "")) for f in v]
    if t == "date":
        return v["start"] if v else ""
    return v


def props_of(page):
    return {k: plain(v) for k, v in page["properties"].items()}


def rt(s):
    s = "" if s is None else str(s)
    return {"rich_text": [{"type": "text", "text": {"content": s[i:i + 1900]}} for i in range(0, len(s), 1900)][:90]}


def title(s):
    return {"title": [{"type": "text", "text": {"content": str(s)}}]}


def sel(s):
    return {"select": {"name": s} if s else None}


def ext_file(name, url):
    return {"files": [{"name": name, "type": "external", "external": {"url": url}}]}


def download(url, limit=5_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": "notion-sync"})
    with urllib.request.urlopen(req, timeout=60) as r:
        b = r.read(limit + 1)
    if len(b) > limit:
        raise ValueError("檔案太大")
    return b.decode("utf-8-sig")


# ---------------------------------------------------------------- 本地資料
def load(name, default):
    p = os.path.join(DATA, name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default


def save(name, obj, pretty=False):
    os.makedirs(DATA, exist_ok=True)
    p = os.path.join(DATA, name)
    s = json.dumps(obj, ensure_ascii=False, indent=1 if pretty else None, separators=None if pretty else (",", ":"))
    old = open(p, encoding="utf-8").read() if os.path.exists(p) else None
    if old != s:
        open(p, "w", encoding="utf-8").write(s)
        return True
    return False


def parts_text(parts):
    return "、".join("%s×%s" % (k, v) for k, v in (parts or {}).items())


def parse_parts(t):
    out = {}
    for seg in re.split(r"[、,，;；\n]", t or ""):
        seg = seg.strip()
        if not seg:
            continue
        m = re.match(r"^(.*?)\s*[×xX*]\s*(\d+)$", seg)
        if m:
            out[m.group(1).strip()] = out.get(m.group(1).strip(), 0) + int(m.group(2))
        else:
            out[seg] = out.get(seg, 0) + 1
    return out


def split_keys(t):
    return [k.strip() for k in re.split(r"[、,，;；\s]+", t or "") if k.strip()]


BAD = re.compile(r"[<>`]")


def deep_ok(v):
    if isinstance(v, str):
        return not BAD.search(v)
    if isinstance(v, list):
        return all(deep_ok(x) for x in v)
    if isinstance(v, dict):
        return all(not BAD.search(k) and deep_ok(x) for k, x in v.items())
    return True


def drawing_to_compact(doc):
    """工具「檔案→存檔」的 .json → 模組庫的精簡格式 c / w。"""
    if isinstance(doc, dict) and "state" in doc and "comps" not in doc:
        doc = doc["state"]
    comps, wires = doc.get("comps") or [], doc.get("wires") or []
    if not comps:
        raise ValueError("檔案裡沒有元件")
    c = []
    for x in comps:
        p = dict(x.get("props") or {})
        tag = p.pop("tag", "") or ""
        extra = {k: v for k, v in p.items()
                 if not (k in ("brand", "model", "station") and v == "") and not (k == "accessories" and not v)
                 and not k.startswith("_")
                 and not (k == "calc" and isinstance(v, dict) and v.get("_d"))}  # _d＝工具自動帶的預設值
        row = [x["id"], x["type"], x.get("x", 0), x.get("y", 0), x.get("rot", 0) or 0, 1 if x.get("mir") else 0, tag]
        if extra:
            row.append(extra)
        c.append(row)
    w = []
    for x in wires:
        route = []
        for q in x.get("route") or []:
            route += [q["x"], q["y"]]
        row = [x["from"], x["to"], x.get("dia", "")]
        if route or x.get("color"):
            row.append(route)
        if x.get("color"):
            row.append(x["color"])
        w.append(row)
    return c, w


def sanitize_svg(t):
    t = re.sub(r"<\?xml[^>]*>|<!DOCTYPE[^>]*>", "", t, flags=re.I)
    t = re.sub(r"<(script|foreignObject|iframe|style)\b.*?</\1\s*>", "", t, flags=re.I | re.S)
    t = re.sub(r"<(script|foreignObject|iframe|style)\b[^>]*/>", "", t, flags=re.I)
    t = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", t, flags=re.I)
    t = re.sub(r"\s(xlink:)?href\s*=\s*(\"(?!#)[^\"]*\"|'(?!#)[^']*')", "", t, flags=re.I)
    if not re.search(r"<svg\b", t, flags=re.I):
        raise ValueError("不是 SVG")
    return t.strip()


# ---------------------------------------------------------------- 各資料庫
def db(name):
    return CFG["databases"].get(name, "")


def cat_label(cats, k):
    return "%s %s" % (k, cats.get(k, "")) if k else ""


def mod_props(m, cats):
    pr = {
        "編號": title(m["id"]), "名稱": rt(m.get("name")), "類別": sel(cat_label(cats, m.get("cat"))),
        "用途": rt(m.get("use")), "選用時機": rt(m.get("sel")), "注意": rt(m.get("warn")),
        "斷電": rt((m.get("fail") or ["", "", ""])[0]), "斷氣": rt((m.get("fail") or ["", "", ""])[1]),
        "復氣": rt((m.get("fail") or ["", "", ""])[2]), "關鍵字": rt("、".join(m.get("keys") or [])),
        "元件清單": rt(parts_text(m.get("parts"))), "元件數": {"number": len(m.get("c") or [])},
        "排序": {"number": m.get("sort")}, "狀態": sel(m.get("status") or "啟用"),
    }
    if SITE:
        url = "%s/data/preview/mod/%s.svg" % (SITE, m["id"])
        pr["預覽"] = {"url": url}
        pr["縮圖"] = ext_file(m["id"] + ".svg", url)
    return pr


def sym_props(s):
    pr = {
        "代號": title(s["id"]), "名稱": rt(s.get("nm")), "分類": sel(s.get("cat")), "說明": rt(s.get("ds")),
        "寬": {"number": s.get("w")}, "高": {"number": s.get("h")}, "接點": rt(s.get("ports")),
        "排序": {"number": s.get("sort")}, "狀態": sel(s.get("status") or "啟用"), "來源": sel(s.get("src") or "內建"),
    }
    if SITE:
        pr["預覽"] = {"url": "%s/data/preview/sym/%s.svg" % (SITE, re.sub(r"[^\w.-]", "_", s["id"]))}
    return pr


def cyl_props(c):
    return {"系列前綴": title(c["prefix"]), "品牌": sel(c.get("brand")), "型式": sel(c.get("type")),
            "型號範例": rt(c.get("example")), "說明": rt(c.get("note")), "狀態": sel(c.get("status") or "啟用")}


def existing(dbid, key):
    return {props_of(p).get(key, ""): p for p in query_all(dbid)}


def schema_options(dbid, prop):
    d = call("GET", "/databases/%s" % dbid)
    p = d["properties"].get(prop) or {}
    return [o["name"] for o in (p.get("select") or {}).get("options", [])]


def devlog_entries():
    p = os.path.join(ROOT, "改版說明.md")
    if not os.path.exists(p):
        return []
    txt = open(p, encoding="utf-8").read()
    out = []
    for m in re.finditer(r"^## (v[\d.]+)\s*\n(.*?)(?=^## v[\d.]+\s*$|\Z)", txt, flags=re.M | re.S):
        body = m.group(2).strip()
        heads = re.findall(r"\*\*(.+?)[:：]?\*\*", body)[:6]
        out.append({"ver": m.group(1), "sum": "、".join(h.rstrip("：:") for h in heads)[:1900], "body": body})
    return out


def md_blocks(md):
    blocks = []
    for line in md.splitlines():
        s = line.rstrip()
        if not s.strip():
            continue
        s2 = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
        m = re.match(r"^(\s*)[-*] (.*)$", s2)
        if m:
            blocks.append({"type": "bulleted_list_item", "bulleted_list_item": rt(m.group(2))})
        elif s2.startswith("### "):
            blocks.append({"type": "heading_3", "heading_3": rt(s2[4:])})
        else:
            blocks.append({"type": "paragraph", "paragraph": rt(s2)})
    return blocks[:95]


# ---------------------------------------------------------------- 指令
def cmd_check():
    for name, dbid in CFG["databases"].items():
        d = call("GET", "/databases/%s" % dbid)
        n = len(query_all(dbid))
        print("✓ %-6s %s（%d 筆）" % (name, "".join(x["plain_text"] for x in d.get("title", [])), n))
    print("連線正常。")


def cmd_seed():
    mods = load("modules.json", None)
    syms = load("symbols.json", None)
    cyls = load("cylinders.json", None)
    if not mods or not syms or not cyls:
        raise SystemExit("data/ 裡缺內建資料（modules.json、symbols.json、cylinders.json）")
    cats = mods["cats"]
    have = existing(db("modules"), "編號")
    n = 0
    for m in mods["mods"]:
        if m["id"] in have:
            continue
        call("POST", "/pages", {"parent": {"database_id": db("modules")}, "properties": mod_props(m, cats)})
        n += 1
    print("迴路模組：新增 %d，已存在 %d" % (n, len(have)))
    have = existing(db("symbols"), "代號")
    n = 0
    for s in syms["syms"]:
        if s["id"] in have:
            continue
        call("POST", "/pages", {"parent": {"database_id": db("symbols")}, "properties": sym_props(s)})
        n += 1
    print("元件符號：新增 %d，已存在 %d" % (n, len(have)))
    have = existing(db("cylinders"), "系列前綴")
    n = 0
    for c in cyls["series"]:
        if c["prefix"] in have:
            continue
        call("POST", "/pages", {"parent": {"database_id": db("cylinders")}, "properties": cyl_props(c)})
        n += 1
    print("氣缸系列：新增 %d，已存在 %d" % (n, len(have)))
    if db("devlog"):
        have = existing(db("devlog"), "版本")
        n = 0
        for e in devlog_entries():
            if e["ver"] in have:
                continue
            call("POST", "/pages", {"parent": {"database_id": db("devlog")},
                                    "properties": {"版本": title(e["ver"]), "摘要": rt(e["sum"]), "狀態": sel("已發布")},
                                    "children": md_blocks(e["body"])})
            n += 1
        print("開發紀錄：新增 %d，已存在 %d" % (n, len(have)))
    if db("guide"):
        have = existing(db("guide"), "需求")
        n = 0
        for i, (need, ids) in enumerate(mods.get("guide") or []):
            if need in have:
                continue
            call("POST", "/pages", {"parent": {"database_id": db("guide")},
                                    "properties": {"需求": title(need), "建議模組": rt("、".join(ids)),
                                                   "排序": {"number": (i + 1) * 10}, "狀態": sel("啟用")}})
            n += 1
        print("怎麼選模組：新增 %d，已存在 %d" % (n, len(have)))


def cmd_pull():
    base = load("modules.json", {"cats": {}, "mods": []})
    base_by = {m["id"]: m for m in base["mods"]}
    rows = query_all(db("modules"))
    if len(rows) < max(1, len(base_by) // 2):
        raise SystemExit("Notion 迴路模組只有 %d 筆，網站有 %d 筆，看起來還沒 seed 完，停止同步以免模組被刪。請先跑 seed。"
                         % (len(rows), len(base_by)))
    cats = dict(base.get("cats") or {})
    for o in schema_options(db("modules"), "類別"):
        k, _, v = o.partition(" ")
        if re.match(r"^[A-Z]{1,2}$", k) and v:
            cats[k] = v
    out, warn, changed_geo = [], [], []
    seen = set()
    for page in rows:
        p = props_of(page)
        mid = (p.get("編號") or "").strip()
        if not re.match(r"^[A-Za-z]{1,3}\d{1,3}[A-Za-z0-9_-]{0,8}$", mid) or mid in seen:
            if mid:
                warn.append("%s：編號格式不對或重複，略過" % mid)
            continue
        seen.add(mid)
        old = base_by.get(mid, {})
        m = {k: v for k, v in old.items() if k in ("kind", "states", "sim", "drc", "file", "c", "w", "modules", "supply")}
        files = [f for f in (p.get("迴路檔") or []) if f[0].lower().endswith(".json")]
        if files:
            try:
                c, w = drawing_to_compact(json.loads(download(files[0][1])))
                if not deep_ok(c) or not deep_ok(w):
                    raise ValueError("圖面含 < > ` 字元")
                if c != old.get("c") or w != old.get("w"):
                    m.update({"c": c, "w": w, "states": [], "sim": "none", "drc": [], "file": files[0][0]})
                    changed_geo.append(mid)
            except Exception as e:  # noqa: BLE001
                warn.append("%s：迴路檔讀不出來（%s），沿用舊圖面" % (mid, e))
        if not m.get("c"):
            warn.append("%s：沒有圖面（請在「迴路檔」附上工具存的 .json），略過" % mid)
            continue
        cat = (p.get("類別") or "").split(" ")[0]
        if cat not in cats:
            warn.append("%s：類別「%s」不認得，略過" % (mid, p.get("類別")))
            continue
        m.update({
            "id": mid, "name": p.get("名稱") or mid, "cat": cat, "use": p.get("用途") or "",
            "sel": p.get("選用時機") or "", "warn": p.get("注意") or "",
            "fail": [p.get("斷電") or "", p.get("斷氣") or "", p.get("復氣") or ""] if (p.get("斷電") or p.get("斷氣") or p.get("復氣")) else [],
            "keys": split_keys(p.get("關鍵字")), "parts": parse_parts(p.get("元件清單")) or old.get("parts") or {},
            "status": p.get("狀態") or "啟用", "sort": p.get("排序") if p.get("排序") is not None else 99999,
        })
        out.append(m)
    out.sort(key=lambda m: (m["sort"], m["id"]))
    for mid in changed_geo:  # 圖面換了：刪掉舊預覽，讓預覽程式重畫
        fp = os.path.join(DATA, "preview", "mod", mid + ".svg")
        if os.path.exists(fp):
            os.remove(fp)
    guide = base.get("guide") or []
    if db("guide"):
        ids = {m["id"] for m in out}
        g = []
        for page in query_all(db("guide")):
            p = props_of(page)
            need = (p.get("需求") or "").strip()
            if not need or (p.get("狀態") or "啟用") != "啟用" or BAD.search(need):
                continue
            picks = [x for x in split_keys(p.get("建議模組")) if x in ids]
            bad = [x for x in split_keys(p.get("建議模組")) if x not in ids]
            if bad:
                warn.append("怎麼選模組「%s」：找不到模組 %s" % (need, "、".join(bad)))
            if picks:
                g.append((p.get("排序") if p.get("排序") is not None else 99999, need, picks))
        if g:
            guide = [[need, picks] for _, need, picks in sorted(g, key=lambda r: r[0])]
    ch = save("modules.json", {"cats": cats, "guide": guide, "mods": out})

    srows = query_all(db("symbols"))
    syms = []
    for page in srows:
        p = props_of(page)
        sid = (p.get("代號") or "").strip()
        if not re.match(r"^[\w-]{1,40}$", sid):
            continue
        s = {"id": sid, "nm": p.get("名稱") or "", "cat": p.get("分類") or "", "ds": p.get("說明") or "",
             "w": p.get("寬"), "h": p.get("高"), "ports": p.get("接點") or "", "sort": p.get("排序") or 99999,
             "status": p.get("狀態") or "啟用", "src": p.get("來源") or "內建"}
        svgs = [f for f in (p.get("符號SVG") or []) if f[0].lower().endswith(".svg")]
        if svgs:
            try:
                s["svg"] = sanitize_svg(download(svgs[0][1], 500_000))
            except Exception as e:  # noqa: BLE001
                warn.append("符號 %s：SVG 讀不出來（%s）" % (sid, e))
        syms.append(s)
    syms.sort(key=lambda s: (s["sort"], s["id"]))
    ch |= save("symbols.json", {"syms": syms}, pretty=True)

    crows = query_all(db("cylinders"))
    series = []
    for page in crows:
        p = props_of(page)
        pre = (p.get("系列前綴") or "").strip().upper()
        if re.match(r"^[A-Z0-9-]{1,12}$", pre):
            series.append({"prefix": pre, "brand": p.get("品牌") or "", "type": p.get("型式") or "標準",
                           "example": p.get("型號範例") or "", "note": p.get("說明") or "", "status": p.get("狀態") or "啟用"})
    series.sort(key=lambda c: (c["brand"], c["prefix"]))
    ch |= save("cylinders.json", {"series": series}, pretty=True)

    if ch or not os.path.exists(os.path.join(DATA, "manifest.json")):
        now = _dt.datetime.now(TW)
        save("manifest.json", {"source": "notion", "date": now.strftime("%Y-%m-%d"), "updated": now.isoformat(timespec="seconds"),
                               "counts": {"modules": len(out), "symbols": len(syms), "cylinders": len(series)}}, pretty=True)
    print("迴路模組 %d、元件符號 %d、氣缸系列 %d；%s" % (len(out), len(syms), len(series), "有變更" if ch else "沒有變更"))
    for w in warn:
        print("⚠ " + w)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("### Notion 同步\n\n迴路模組 %d、元件符號 %d、氣缸系列 %d；%s\n\n" % (len(out), len(syms), len(series), "有變更" if ch else "沒有變更"))
            f.write("".join("- ⚠ %s\n" % w for w in warn))


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "pull").lower()
    if not TOKEN:
        raise SystemExit("沒有 NOTION_TOKEN。請到 GitHub 倉庫 Settings → Secrets and variables → Actions 新增。")
    {"check": cmd_check, "seed": cmd_seed, "pull": cmd_pull}.get(mode, lambda: sys.exit("不認得的模式：" + mode))()


if __name__ == "__main__":
    main()
