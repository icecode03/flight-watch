#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
免费手机版数据生成器（给 GitHub Actions 定时跑）
- 复用 watch.py 的抓取器（同程 + 携程）
- 生成 docs/data.json 给手机页面读取
- 追加 docs/history.jsonl（历史价格）与 docs/alerts.json（提醒去重记录）
- 若配置了 PUSHPLUS_TOKEN 且有触发规则，直接推送微信

本地也可以直接跑：python web_fetch.py
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import watch  # noqa: E402  复用抓取器与格式工具

DOCS = BASE_DIR / "docs"
LOOKBACK_DAYS = 60
TREND_POINTS = 20
CN_TZ = timezone(timedelta(hours=8))


def now_cn():
    """GitHub Actions 在 UTC，统一换成本地时间（无时区后缀，便于字符串比较）。"""
    return datetime.now(CN_TZ).replace(tzinfo=None)


def load_jsonl(path):
    rows = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def save_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _minutes(dep, arr):
    """起飞/到达（"YYYY-MM-DD HH:MM"）算时长分钟数；解析不了返回 None。"""
    try:
        d1 = datetime.strptime(dep, "%Y-%m-%d %H:%M")
        d2 = datetime.strptime(arr, "%Y-%m-%d %H:%M")
        return int((d2 - d1).total_seconds() // 60)
    except (ValueError, TypeError):
        return None


def _tongcheng_direct(route, r, cfg):
    """同程条目是否直飞：经停/中转时长为 0、单一航班号、时长不超阈值。"""
    if r.get("lowestflyspan") not in (0, None, "0", ""):
        return False
    fno = str(r.get("flightno") or "").strip()
    if not fno or any(sep in fno for sep in ("/", "+", " ", ",")):
        return False
    max_min = route.get("max_direct_minutes", cfg["rules"].get("max_direct_minutes", 360))
    mins = _minutes(r.get("flytime"), r.get("arrtime"))
    return not (mins is not None and mins > max_min)


def _classify_ctrip(window, ref_window, cfg):
    """携程不返回航班信息：比同程同日直飞价低出一截，就按中转处理（宁可保守）。"""
    gap = cfg["rules"].get("transit_gap_pct", 0.10)
    for d, it in window.items():
        ref = ref_window.get(d)
        if ref and ref.get("direct"):
            it["direct"] = not (it["price"] < ref["price"] * (1 - gap))
        else:
            it["direct"] = True  # 没有可核对的直飞基准，暂按直飞处理


def main():
    cfg = watch.load_config(BASE_DIR / "config.json")
    DOCS.mkdir(exist_ok=True)
    ts = now_cn().isoformat(timespec="seconds")
    history = [h for h in load_jsonl(DOCS / "history.jsonl") if h.get("price", 0) > 0]
    history_cut = (now_cn() - timedelta(days=180)).isoformat(timespec="seconds")
    alerts_log = json.loads((DOCS / "alerts.json").read_text(encoding="utf-8")) if (DOCS / "alerts.json").exists() else []
    # 0 价是接口空值，历史上误触发过假提醒，加载时清掉
    alerts_log = [a for a in alerts_log if a.get("kind") == "gone" or a.get("price", 0) > 0]
    # 单航班航线：携程在非直飞日只给中转组合价，历史和提醒里的这类记录一并清掉
    single = {watch.route_key(r) for r in cfg["routes"] if r.get("single_flight")}
    direct_pairs = {(h["route"], h["date"]) for h in history if h["source"] == "tongcheng"}
    history = [h for h in history
               if not (h["route"] in single and h["source"] == "ctrip"
                       and (h["route"], h["date"]) not in direct_pairs)]
    alerts_log = [a for a in alerts_log
                  if not (a["route"] in single and a["source"] == "ctrip"
                          and (a["route"], a["date"]) not in direct_pairs)]
    alert_keys = {(a["route"], a["source"], a["date"], a["kind"], a["price"]) for a in alerts_log}

    prev_routes = {}
    prev_push = {}
    prev_runs = []
    data_path = DOCS / "data.json"
    if data_path.exists():
        try:
            prev_data = json.loads(data_path.read_text(encoding="utf-8"))
            prev_routes = {r["key"]: r for r in prev_data.get("routes", [])}
            prev_push = prev_data.get("push_state", {}) or {}
            prev_runs = prev_data.get("runs", []) or []
        except (json.JSONDecodeError, OSError):
            prev_routes = {}

    out = {
        "generated_at": ts,
        "window": cfg["monitor_window"],
        "below_price": cfg["rules"]["below_price"],
        "lookback_days": cfg["rules"].get("lookback_days", 60),
        "routes": [],
        "alerts": [],
        "health": {"ok": True, "failed": []},
        "push_state": dict(prev_push),
        "runs": [],
    }
    new_history = []
    new_alerts = []
    failures = []
    rise_pct = cfg["rules"].get("rise_pct")

    for route in cfg["routes"]:
        if not route.get("enabled", True):
            continue
        key = watch.route_key(route)
        srcs = route.get("sources", ["tongcheng"])
        below = route.get("below_price", cfg["rules"]["below_price"])
        latest = {}
        tongcheng_dates = set()
        seen = {}

        for source in srcs:
            try:
                if source == "tongcheng":
                    raw = watch.fetch_tongcheng(route, cfg)
                    tongcheng_dates = {r.get("flydate") for r in raw if r.get("flydate")}
                elif source == "ctrip":
                    raw = watch.fetch_ctrip(route, cfg)
                    win = cfg["monitor_window"]
                    direct = tongcheng_dates or {h["date"] for h in history
                                                 if h["route"] == key and h["source"] == "tongcheng"
                                                 and win["begin"] <= h["date"] <= win["end"]}
                    if route.get("single_flight") and not direct:
                        msg = "无法确认直飞日，跳过（避免把中转价当直飞）"
                        print(f"[携程] {route['label']}：{msg}")
                        failures.append({"route": key, "source": source, "error": msg})
                        continue
                    raw = [r for r in raw if win["begin"] <= r["flydate"] <= win["end"]
                           and (not direct or r["flydate"] in direct)]
                else:
                    continue
            except Exception as e:  # noqa: BLE001
                print(f"[{watch.source_name(source)}] {e}")
                failures.append({"route": key, "source": source, "error": str(e)})
                continue

            window = {}
            seen[source] = {r.get("flydate") for r in raw if r.get("flydate")}
            for r in raw:
                d = r.get("flydate")
                p = watch.parse_price(r.get("price"))
                if not d or p is None:
                    continue
                window[d] = {
                    "date": d,
                    "week": r.get("week") or watch.week_cn(d),
                    "flightno": r.get("flightno", ""),
                    "dep": watch.clock(r.get("flytime")),
                    "arr": watch.clock(r.get("arrtime")),
                    "price": p,
                    "discount": watch.discount_text(r.get("discount")),
                    "direct": _tongcheng_direct(route, r, cfg) if source == "tongcheng" else True,
                }
            if source == "ctrip":
                _classify_ctrip(window, latest.get("tongcheng", {}), cfg)
            if window:
                latest[source] = window

        # ---- 历史与提醒比较（只看监控窗口内的日期）----
        win = cfg["monitor_window"]
        for source, window in latest.items():
            prev_entries = [h for h in history if h["route"] == key and h["source"] == source]
            prev_ts = max((h["ts"] for h in prev_entries), default=None)
            prev = {h["date"]: h["price"] for h in prev_entries if h["ts"] == prev_ts}
            baseline = prev is None or not prev_entries
            if baseline:
                prev = {}

            for d, it in window.items():
                if not (win["begin"] <= d <= win["end"]):
                    continue
                if not it.get("direct", True):
                    continue  # 中转价不参与提醒
                p = it["price"]
                if not baseline:
                    if p <= below:
                        k = (key, source, d, "target", p)
                        if k not in alert_keys:
                            alert_keys.add(k)
                            new_alerts.append({"ts": ts, "route": key, "source": source, "date": d,
                                               "kind": "target", "price": p,
                                               "desc": f"低于目标价 ¥{below}"})
                    drop_min = cfg["rules"].get("drop_min", 0)
                    if d in prev and prev[d] > p and p <= prev[d] * (1 - cfg["rules"]["drop_pct"]) \
                            and (prev[d] - p) >= drop_min:
                        k = (key, source, d, "drop", p)
                        if k not in alert_keys:
                            alert_keys.add(k)
                            new_alerts.append({"ts": ts, "route": key, "source": source, "date": d,
                                               "kind": "drop", "price": p,
                                               "desc": f"较上次下降 ¥{prev[d] - p}（原 ¥{prev[d]}）"})
                    rise_min = cfg["rules"].get("rise_min", 0)
                    if rise_pct and d in prev and p >= prev[d] * (1 + rise_pct) \
                            and (p - prev[d]) >= rise_min:
                        k = (key, source, d, "rise", p)
                        if k not in alert_keys:
                            alert_keys.add(k)
                            new_alerts.append({"ts": ts, "route": key, "source": source, "date": d,
                                               "kind": "rise", "price": p,
                                               "desc": f"较上次上涨 ¥{p - prev[d]}（原 ¥{prev[d]}）"})
                    low_rows = [h["price"] for h in prev_entries
                                if h["date"] == d and h["ts"] >= history_cut]
                    if len(set(h["ts"] for h in prev_entries if h["date"] == d)) >= 3 \
                            and low_rows and p < min(low_rows):
                        k = (key, source, d, "low", p)
                        if k not in alert_keys:
                            alert_keys.add(k)
                            new_alerts.append({"ts": ts, "route": key, "source": source, "date": d,
                                               "kind": "low", "price": p, "desc": "近段历史新低"})

            if not baseline and window:  # 本次该来源没拿到任何数据，不能当成"航班消失"
                today = now_cn().date().isoformat()
                for d in prev:
                    if d < today or d in window or d in seen.get(source, ()):
                        continue
                    if not (win["begin"] <= d <= win["end"]):
                        continue
                    k = (key, source, d, "gone", 0)
                    if k not in alert_keys:
                        alert_keys.add(k)
                        new_alerts.append({"ts": ts, "route": key, "source": source, "date": d,
                                           "kind": "gone", "price": 0,
                                           "desc": "该日期已查不到航班（可能售罄或调整）"})

        # ---- 组装页面数据（只保留监控窗口内的日期）----
        merged = {d: m for d, m in watch.merge_sources(latest).items()
                  if cfg["monitor_window"]["begin"] <= d <= cfg["monitor_window"]["end"]}
        days = []
        for d, m in merged.items():
            offers = []
            for s in srcs:
                if s not in m["prices"]:
                    continue
                det = latest.get(s, {}).get(d) or {}
                fno = det.get("flightno") or ""
                dep = det.get("dep") or ""
                arr = det.get("arr") or ""
                disc = det.get("discount") or ""
                star = ""
                if not fno and route.get("single_flight") and d in latest.get("tongcheng", {}):
                    fb = latest["tongcheng"][d]
                    fno, dep, arr, disc = fb["flightno"], fb["dep"], fb["arr"], fb.get("discount", "")
                    star = "*"
                offers.append({
                    "source": s, "name": watch.source_name(s),
                    "price": m["prices"][s],
                    "total": watch.est_total(route, m["prices"][s]),
                    "flightno": fno, "dep": dep, "arr": arr,
                    "discount": disc, "star": star,
                    "transit": not det.get("direct", True),
                })
            if not offers:
                continue
            direct_offers = [o for o in offers if not o["transit"]]
            transit_offers = [o for o in offers if o["transit"]]
            pool = direct_offers or offers  # 全是中转时退回全部，避免当天没价格
            minp = min(o["price"] for o in pool)
            maxp = max(o["price"] for o in pool)
            for o in offers:
                o["diff"] = o["price"] - minp
                o["best"] = (o in pool) and o["price"] == minp
            winners = [o["name"] for o in pool if o["price"] == minp]
            transit_min = min((o["price"] for o in transit_offers), default=None)
            deal_pct = cfg["rules"].get("transit_deal_pct", 0.25)
            transit_deal = bool(transit_min is not None and direct_offers
                                 and transit_min <= minp * (1 - deal_pct))
            # 两个平台价差超过 35%：可能是不同航班或中转组合，页面提示核对
            all_min = min(o["price"] for o in offers)
            all_max = max(o["price"] for o in offers)
            suspect = len(offers) > 1 and all_min <= all_max * 0.65
            days.append({
                "date": d, "week": m["week"], "offers": offers,
                "min": minp, "total_min": watch.est_total(route, minp),
                "min_sources": winners,
                "suspect": suspect,
                "has_transit": bool(transit_offers),
                "transit_min": transit_min,
                "transit_deal": transit_deal,
                "summary": f"窗口最低 ¥{minp}（{d[5:]} {m['week']} · {'/'.join(winners)}），"
                           f"总价约 ¥{watch.est_total(route, minp)}",
            })

        for source, window in latest.items():
            for d, it in window.items():
                if not it.get("direct", True):
                    continue  # 中转价不进历史，避免污染走势与近 60 天区间
                new_history.append({"ts": ts, "route": key, "source": source,
                                    "date": d, "price": it["price"]})

        if days:
            out["routes"].append({
                "key": key,
                "label": route["label"],
                "tag": route.get("tag", ""),
                "note": route.get("connect_note", ""),
                "connect_cost": route.get("connect_cost", 0),
                "surcharge": route.get("surcharge", 200),
                "single_flight": bool(route.get("single_flight")),
                "below_price": below,
                "stale": False,
                "days": days,
            })
        elif key in prev_routes:
            stale = dict(prev_routes[key])
            stale["stale"] = True
            out["routes"].append(stale)
            print(f"[{route['label']}] 本次没有数据，沿用上次结果并标记为过期")

    # ---- 价格走势与近 N 天区间：每个日期按快照取当日最低裸票价（跨平台取低） ----
    series = {}
    for h in history + new_history:
        series.setdefault((h["route"], h["date"]), {}).setdefault(h["ts"], []).append(h["price"])
    range_cut = (now_cn() - timedelta(days=cfg["rules"].get("lookback_days", 60))).isoformat(timespec="seconds")
    yesterday = (now_cn() - timedelta(days=1)).date().isoformat()
    for r in out["routes"]:
        if r.get("stale"):
            continue
        for d in r["days"]:
            snaps = series.get((r["key"], d["date"]), {})
            d["trend"] = [{"t": t[5:16].replace("T", " "), "p": min(ps)}
                          for t, ps in sorted(snaps.items())[-TREND_POINTS:]]
            recent = [min(ps) for t, ps in snaps.items() if t >= range_cut]
            if recent:
                d["low60"] = min(recent)
                d["high60"] = max(recent)
            # 昨日价：取昨天最后一次快照的当日最低裸票价，用来算"较昨日"涨跌
            yday_snaps = [(t, min(ps)) for t, ps in snaps.items() if t[:10] == yesterday]
            d["yday"] = max(yday_snaps)[1] if yday_snaps else None

    out["health"] = {"ok": not failures, "failed": failures}
    out["runs"] = (prev_runs + [{"ts": ts, "ok": not failures, "failed": len(failures)}])[-24:]

    # ---- 落盘 ----
    out["alerts"] = (new_alerts[::-1] + alerts_log)[:30]
    save_json(DOCS / "data.json", out)

    kept_history = [h for h in history if h["ts"] >= history_cut] + new_history
    with open(DOCS / "history.jsonl", "w", encoding="utf-8") as f:
        for h in kept_history:
            f.write(json.dumps(h, ensure_ascii=False) + "\n")
    save_json(DOCS / "alerts.json", (new_alerts[::-1] + alerts_log)[:200])

    print(f"数据已生成：{DOCS / 'data.json'}")
    print(f"本次新增历史 {len(new_history)} 条，新增提醒 {len(new_alerts)} 条")

    # ---- 推送 ----
    token = os.environ.get("PUSHPLUS_TOKEN", "").strip()
    if token:
        now = now_cn()
        today = now.date().isoformat()
        short = {"HGH-YLX": "玉林", "HGH-NNG": "南宁", "HGH-ZHA": "湛江"}
        route_names = {r["key"]: short.get(r["key"], r["label"]) for r in out["routes"]}
        quiet = cfg.get("quiet_hours") or []
        in_quiet = len(quiet) == 2 and (now.hour >= quiet[0] or now.hour < quiet[1])
        title = text = None
        if new_alerts or failures:
            lines = [f"机票提醒 {now.strftime('%m-%d %H:%M')}"]
            for a in new_alerts[:6]:
                price_txt = f"¥{a['price']}，" if a["kind"] != "gone" else ""
                lines.append(f"[{watch.source_name(a['source'])}] "
                             f"{route_names.get(a['route'], a['route'])} {a['date'][5:]} {price_txt}{a['desc']}")
            for f in failures[:3]:
                lines.append(f"抓取失败：{route_names.get(f['route'], f['route'])} / "
                             f"{watch.source_name(f['source'])}")
            title, text = "机票提醒", "\n".join(lines)
        elif cfg.get("push_daily") and prev_push.get("last_daily") != today and not in_quiet:
            win = cfg["monitor_window"]
            lines = [f"飞比每日摘要 {now.strftime('%m-%d %H:%M')}",
                     f"窗口 {win['begin'][5:]}–{win['end'][5:]}，阈值 ¥{cfg['rules']['below_price']}"]
            for r in out["routes"]:
                if r.get("stale") or not r.get("days"):
                    continue
                best = min(r["days"], key=lambda x: x["total_min"])
                lines.append(f"{route_names.get(r['key'], r['label'])} 最低 ¥{best['total_min']}"
                             f"（{best['date'][5:]} {best['week']}，裸票 ¥{best['min']}）")
            lines.append("详情 https://icecode03.github.io/flight-watch/")
            title, text = "飞比每日摘要", "\n".join(lines)
        if text:
            try:
                print("PushPlus:", watch.push_pushplus(token, title, text))
                out["push_state"]["last_daily"] = today
                save_json(DOCS / "data.json", out)
            except Exception as e:  # noqa: BLE001
                print("PushPlus 推送失败:", e)


if __name__ == "__main__":
    main()