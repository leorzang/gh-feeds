#!/usr/bin/env python3
"""境外 RSS 抓取器（在 GitHub Actions 的海外 runner 上运行）。
读 feeds.yaml → 抓取 → 关键词过滤 → 写 out/feeds.json。
仅用标准库，无需 pip install。
用法: python3 fetch.py [--all] [--hours 96] [--per-feed 20]
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import urllib.request
import urllib.error
import urllib.parse
import time

HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

TOPICS = ["China", "Taiwan", "Iran", "tariff", "Ukraine", "Russia", "Middle East",
          "semiconductor", "chip", "trade", "sanction", "Hormuz", "quantum", "battery",
          "robot", "lithography", "rare earth", "AI", "Fed", "rate", "oil", "gold",
          "台湾", "中美", "关税", "芯片", "半导体", "伊朗", "乌克兰", "俄罗斯", "台海",
          "量子", "电池", "机器人", "光刻", "稀土", "新能源", "算力",
          # 汇率/外汇专项（2026-11-29 补：此前无 FX 关键词，人民币相关报道被静默丢弃）
          "yuan", "renminbi", "CNY", "CNH", "PBOC", "People's Bank", "forex",
          "currency", "dollar index", "exchange rate", "capital flow",
          "人民币", "汇率", "中间价", "结汇", "外汇", "美元指数", "资本流动",
          # 大宗商品/有色/贵金属（2026-12-01 补：白银人民币定价议题此前被静默丢弃）
          "silver", "copper", "commodity", "commodities", "precious metal", "base metal",
          "aluminium", "aluminum", "lithium", "nickel", "zinc",
          "白银", "铜价", "大宗", "有色金属", "贵金属", "锂", "镍", "锌",
          # 标准/规则/治理（2026-12-01 补：抢规则制定权议题此前无关键词）
          "standard", "standards", "standard-setting", "rule-making", "benchmark",
          "governance", "compliance", "certification",
          "标准", "规则", "治理", "认证", "合规", "基准",
          # 出口管制/战略资源（补全，rare earth 已有）
          "export control", "strategic resource", "critical mineral",
          "出口管制", "战略资源", "关键矿产",
          # 供应链/产业政策
          "supply chain", "industrial policy", "subsidy",
          "供应链", "产业政策", "补贴"]


def load_feeds(path):
    """极简 YAML 解析：只认 `- {name: ..., url: ..., side: X, tier: Y}` 行。"""
    feeds = []
    for ln in open(path, encoding="utf-8"):
        ln = ln.strip()
        if not ln.startswith("- {"):
            continue
        body = ln[3:].rstrip("}")
        item = {}
        for part in re.split(r",\s*(?=\w+\s*:)", body):
            if ":" not in part:
                continue
            k, v = part.split(":", 1)
            item[k.strip()] = v.strip().strip('"').strip("'")
        if item.get("name") and item.get("url"):
            feeds.append(item)
    return feeds


def fetch(url, timeout=20):
    # Google News 限流较紧：请求前微延时 + 429 退避重试
    if "news.google.com" in url:
        time.sleep(0.2)
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            break
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    else:
        raise last
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def strip_tags(s):
    s = re.sub(r"<!\[CDATA\[|\]\]>", "", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def parse(xml):
    out = []
    for block in re.findall(r"<item[\s>].*?</item>", xml, flags=re.S):
        g = lambda t: strip_tags((re.search(rf"<{t}[^>]*>(.*?)</{t}>", block, flags=re.S) or [None, ""])[1])
        out.append({"title": g("title"), "link": g("link") or g("guid"),
                    "desc": g("description")[:400], "pub": g("pubDate")})
    if not out:  # Atom
        for block in re.findall(r"<entry[\s>].*?</entry>", xml, flags=re.S):
            t = strip_tags((re.search(r"<title[^>]*>(.*?)</title>", block, re.S) or [None, ""])[1])
            lk = re.search(r'<link[^>]*href="([^"]+)"', block)
            sm = re.search(r"<(summary|content)[^>]*>(.*?)</\1>", block, re.S)
            up = re.search(r"<(updated|published)>(.*?)</\1>", block)
            out.append({"title": t, "link": lk.group(1) if lk else "",
                        "desc": strip_tags(sm.group(2))[:400] if sm else "",
                        "pub": up.group(2) if up else ""})
    return [i for i in out if i["title"] and i["link"]]


def parse_html(page, link_pat, base):
    """HTML 列表页解析：按 link_pat 子串筛选文章链接，从 URL 提取 YYYYMMDD 日期。"""
    out, seen = [], set()
    for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        h = m.group(1)
        if link_pat not in h:
            continue
        tx = re.sub(r"\s+", "", strip_tags(m.group(2)))
        if len(tx) < 8:
            continue
        full = urllib.parse.urljoin(base, h)
        if full in seen:
            continue
        seen.add(full)
        dm = re.search(r"t(20\d{2})(\d{2})(\d{2})", h)
        pub = f"{dm.group(1)}-{dm.group(2)}-{dm.group(3)}" if dm else ""
        out.append({"title": tx[:150], "link": full, "desc": "", "pub": pub})
    return out


def parse_time(s):
    if not s:
        return None
    try:
        return email.utils.parsedate_to_datetime(s).astimezone(dt.timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d", "%Y/%m/%d", "%Y年%m月%d日"):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=dt.timezone.utc)
        except Exception:
            continue
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--feeds", default=os.path.join(HERE, "feeds.yaml"))
    ap.add_argument("--out", default=os.path.join(HERE, "out", "feeds.json"))
    ap.add_argument("--all", action="store_true", help="不过滤关键词")
    ap.add_argument("--hours", type=int, default=96)
    ap.add_argument("--per-feed", type=int, default=20,
                    help="每源上限；feeds.yaml 里单源可用 max: N 覆盖（2026-12-11）")
    ap.add_argument("--retry-disabled", action="store_true", help="复检模式：也抓 enabled:false 的源，输出 out/retry_disabled.json")
    a = ap.parse_args()

    feeds = load_feeds(a.feeds)
    items, stats, seen, seen_titles = [], [], set(), set()

    for f in feeds:
        # enabled:false = 保留渠道记录但暂不抓取（辰星纪律：失效只标记不移除，换网络环境后可复通）
        is_disabled = str(f.get("enabled", "true")).strip().lower() in ("false", "0", "no", "off")
        if is_disabled and not a.retry_disabled:
            stats.append({"source": f.get("name", "?"), "ok": False, "skipped": True,
                          "got": 0, "kept": 0, "err": f.get("note", "disabled")})
            continue
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=int(f.get("hours", a.hours)))
        try:
            xml = fetch(f["url"])
            if f.get("type") == "html":
                parsed = parse_html(xml, f.get("link_pat", ""), f.get("base") or f["url"])
            else:
                parsed = parse(xml)
        except Exception as e:
            stats.append({"source": f["name"], "ok": False, "err": str(e)[:80], "got": 0, "kept": 0})
            continue
        kept = 0
        cap = int(f.get("max", a.per_feed))   # 2026-12-11 单源配额（防俄卫星等高产源霸榜）
        for it in parsed:
            if kept >= cap:
                break
            ts = parse_time(it["pub"])
            # nofilter: 低量/权威源(更新慢)不做时间过滤，避免旧文被误杀（FT中文等RSS日期旧）
            if ts and ts < cutoff and not f.get("nofilter"):
                continue
            # 过滤 Google News 站点占位标题（如 "Bureau of Labor Statistics (.gov)"）
            if re.search(r"\(\.[a-z]{2,6}\)\s*$", it["title"]):
                continue
            blob = (it["title"] + " " + it["desc"]).lower()
            # nofilter: 权威/低量源（政府机构、期刊、通讯社专栏）不做主题过滤，避免被 TOPICS 误杀
            if not a.all and not f.get("nofilter") and not any(t.lower() in blob for t in TOPICS):
                continue
            h = hashlib.sha1(it["link"].encode()).hexdigest()[:16]
            if h in seen:
                continue
            # 2026-12-04：标题归一化去重（防 gnews 兜底源与直连 RSS 同稿重复进池）
            tk = re.sub(r"\W+", "", it.get("title", ""))[:40]
            if tk and tk in seen_titles:
                continue
            if tk:
                seen_titles.add(tk)
            seen.add(h)
            items.append({"source": f["name"], "side": f.get("side", "C"), "tier": f.get("tier", "P3"),
                          "title": it["title"], "link": it["link"], "desc": it["desc"],
                          "published": ts.isoformat() if ts else ""})
            kept += 1
        stats.append({"source": f["name"], "ok": True, "err": "", "got": len(parsed), "kept": kept})

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    payload = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
               "feeds": len(feeds), "items": len(items), "stats": stats, "data": items}
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    ok = sum(1 for s in stats if s["ok"])
    print(f"feeds={len(feeds)} ok={ok} failed={len(feeds)-ok} items={len(items)} -> {a.out}")
    for s in stats:
        if not s["ok"]:
            print(f"  FAIL {s['source']}: {s['err']}")

    # ===== 源健康度巡检（2026-12-04）=====
    # 目的：源悄悄死了没人知道（今天 3 个源 404/403/HTML 靠肉眼才发现）
    # 规则：连续 3 轮 0 条 或 连续 3 轮抓取失败 → status=dead；1-2 轮异常 → warn
    hp = os.path.join(os.path.dirname(a.out), "source_health.json")
    hist = {}
    if os.path.exists(hp):
        try:
            hist = json.load(open(hp, encoding="utf-8"))
        except Exception:
            hist = {}
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    dead, warn = [], []
    for s in stats:
        nm = s["source"]
        # 禁用源：保留渠道记录，health 标 disabled，不参与 dead/warn 累计
        if s.get("skipped"):
            h = hist.get(nm, {"consecutive_zero": 0, "consecutive_fail": 0, "last_ok_at": "", "first_seen": now_iso})
            h.update({"status": "disabled", "last_got": 0, "last_kept": 0,
                      "last_err": s.get("err", "disabled"), "checked_at": now_iso})
            hist[nm] = h
            continue
        h = hist.get(nm, {"consecutive_zero": 0, "consecutive_fail": 0, "last_ok_at": "", "first_seen": now_iso})
        if not s["ok"]:
            h["consecutive_fail"] = int(h.get("consecutive_fail", 0)) + 1
            h["consecutive_zero"] = 0
        elif s["got"] == 0:
            h["consecutive_zero"] = int(h.get("consecutive_zero", 0)) + 1
            h["consecutive_fail"] = 0
        else:
            h["consecutive_zero"] = 0
            h["consecutive_fail"] = 0
            h["last_ok_at"] = now_iso
        h.update({"last_got": s["got"], "last_kept": s["kept"], "last_err": s["err"], "checked_at": now_iso})
        if int(h["consecutive_zero"]) >= 3 or int(h["consecutive_fail"]) >= 3:
            h["status"] = "dead"
            dead.append((nm, h["consecutive_zero"], h["consecutive_fail"], s["err"]))
        elif int(h["consecutive_zero"]) or int(h["consecutive_fail"]):
            h["status"] = "warn"
            warn.append(nm)
        else:
            h["status"] = "ok"
        hist[nm] = h
    json.dump(hist, open(hp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    n_dis = sum(1 for x in stats if x.get("skipped"))
    print(f"[health] ok={len(stats)-len(dead)-len(warn)-n_dis} warn={len(warn)} dead={len(dead)} disabled={n_dis} -> {hp}")
    # 复检模式：输出 disabled 源的本轮产出，供 auto_recover 判断是否恢复
    if a.retry_disabled:
        rp = os.path.join(os.path.dirname(a.out), "retry_disabled.json")
        rep = {s["source"]: {"got": s["got"], "kept": s["kept"], "err": s["err"]}
               for s in stats if s["source"] in {str(f.get("name")) for f in feeds
                                                if str(f.get("enabled", "true")).strip().lower() in ("false","0","no","off")}}
        json.dump(rep, open(rp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        hit = {k: v for k, v in rep.items() if v["got"] > 0}
        print(f"[retry-disabled] 复检 {len(rep)} 个，有产出 {len(hit)} 个: {list(hit)}")
    for nm, cz, cf, err in dead:
        print(f"  DEAD {nm}: zero={cz} fail={cf} err={(err or '')[:50]}")


if __name__ == "__main__":
    sys.exit(main())

