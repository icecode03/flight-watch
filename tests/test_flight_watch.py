# -*- coding: utf-8 -*-
"""flight-watch 的自动化测试（只用标准库）。

跑法：python -m unittest discover -s tests -v
不联网、不写仓库里的真实数据，全部在临时目录里跑。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

import watch  # noqa: E402
import web_fetch  # noqa: E402

DIRECT = ["2027-01-23", "2027-01-26", "2027-01-28", "2027-01-30"]  # 玉林直飞日（二/四/六）
TRANSIT = ["2027-01-24", "2027-01-25", "2027-01-27", "2027-01-29"]  # 非直飞日，携程只给中转组合价

# 测试固定用这三条航线，不跟随生产 config.json（加/减航线不会让测试挂）
TEST_ROUTES = [
    {"label": "杭州→玉林", "from": "HGH", "to": "YLX", "sources": ["tongcheng", "ctrip"],
     "single_flight": True, "surcharge": 190, "enabled": True},
    {"label": "杭州→南宁", "from": "HGH", "to": "NNG", "sources": ["tongcheng", "ctrip"],
     "surcharge": 190, "connect_cost": 100, "enabled": True},
    {"label": "杭州→湛江", "from": "HGH", "to": "ZHA", "sources": ["tongcheng", "ctrip"],
     "surcharge": 190, "enabled": True},
]


class PriceHelpers(unittest.TestCase):
    def test_parse_price_rejects_non_positive(self):
        for bad in (0, "0", -5, None, "", "abc"):
            self.assertIsNone(watch.parse_price(bad), bad)

    def test_parse_price_rounds(self):
        self.assertEqual(watch.parse_price("929.4"), 929)
        self.assertEqual(watch.parse_price(1100), 1100)

    def test_week_cn(self):
        self.assertEqual(watch.week_cn("2027-01-23"), "周六")
        self.assertEqual(watch.week_cn("2027-01-26"), "周二")

    def test_est_total_with_connect(self):
        route = {"from": "HGH", "to": "NNG", "surcharge": 190, "connect_cost": 100}
        self.assertEqual(watch.est_total(route, 800), 1090)

    def test_est_total_without_connect(self):
        route = {"from": "HGH", "to": "ZHA", "surcharge": 190}
        self.assertEqual(watch.est_total(route, 895), 1085)


class WebFetchFlow(unittest.TestCase):
    """用假的抓取器跑完整的 web_fetch 流程。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.docs = Path(tmp.name)
        self.addCleanup(setattr, web_fetch, "DOCS", web_fetch.DOCS)
        web_fetch.DOCS = self.docs

        # 固定用测试航线，避免生产 config.json 增删航线影响断言
        real_cfg = watch.load_config(web_fetch.BASE_DIR / "config.json")
        self.addCleanup(setattr, watch, "load_config", watch.load_config)
        watch.load_config = lambda *a, **k: {**real_cfg, "routes": TEST_ROUTES}

        os.environ.pop("PUSHPLUS_TOKEN", None)
        self.pushed = []
        self.addCleanup(setattr, watch, "push_pushplus", watch.push_pushplus)
        watch.push_pushplus = lambda token, title, text: self.pushed.append(text) or "mock"

        self.mode = {"tongcheng": True, "ctrip": True, "price": 1000, "ctrip_factor": 1.0,
                     "drop_dates": set(), "zero_dates": set()}
        # 每次运行用不同的时间戳，否则同一秒内的两次运行会被当成同一次快照
        self.clock = [datetime(2026, 12, 22, 10, 0, 0)]
        self.addCleanup(setattr, web_fetch, "now_cn", web_fetch.now_cn)
        web_fetch.now_cn = lambda: self.clock[0]
        self.addCleanup(setattr, watch, "fetch_tongcheng", watch.fetch_tongcheng)
        self.addCleanup(setattr, watch, "fetch_ctrip", watch.fetch_ctrip)
        watch.fetch_tongcheng = self._tongcheng
        watch.fetch_ctrip = self._ctrip

    # ---- 假抓取器 ----
    def _price(self, date):
        return 0 if date in self.mode["zero_dates"] else self.mode["price"]

    def _tongcheng(self, route, cfg):
        if not self.mode["tongcheng"]:
            raise RuntimeError("模拟同程失败")
        if route["to"] == "YLX":
            return [{"flydate": d, "price": self._price(d), "flightno": "BK3077",
                     "flytime": "2027-01-01 10:50", "arrtime": "2027-01-01 13:50", "discount": 6.3}
                    for d in DIRECT if d not in self.mode["drop_dates"]]
        return [{"flydate": f"2027-01-{d:02d}", "price": self._price(f"2027-01-{d:02d}")}
                for d in range(23, 32)]

    def _ctrip(self, route, cfg):
        if not self.mode["ctrip"]:
            raise RuntimeError("模拟携程失败")
        f = self.mode["ctrip_factor"]
        if route["to"] == "YLX":
            rows = [{"flydate": d, "price": int(self._price(d) * f)}
                    for d in DIRECT if d not in self.mode["drop_dates"]]
            rows += [{"flydate": d, "price": 1970} for d in TRANSIT]
            return rows
        return [{"flydate": f"2027-01-{d:02d}", "price": int(self._price(f"2027-01-{d:02d}") * f)}
                for d in range(23, 32)]

    # ---- 工具 ----
    def run_once(self):
        self.clock[0] += timedelta(minutes=10)
        web_fetch.main()
        data = json.loads((self.docs / "data.json").read_text(encoding="utf-8"))
        alerts = json.loads((self.docs / "alerts.json").read_text(encoding="utf-8"))
        return data, alerts

    def route(self, data, key):
        return next(r for r in data["routes"] if r["key"] == key)

    # ---- 用例 ----
    def test_first_run_is_baseline(self):
        data, alerts = self.run_once()
        self.assertTrue(data["health"]["ok"])
        self.assertEqual(alerts, [])
        self.assertEqual({r["key"] for r in data["routes"]}, {"HGH-YLX", "HGH-NNG", "HGH-ZHA"})
        self.assertFalse(any(r["stale"] for r in data["routes"]))

    def test_zero_price_is_dropped(self):
        self.mode["zero_dates"] = {"2027-01-26"}
        data, alerts = self.run_once()
        for r in data["routes"]:
            for day in r["days"]:
                for offer in day["offers"]:
                    self.assertGreater(offer["price"], 0)
        self.assertFalse([a for a in alerts if a["kind"] != "gone" and a["price"] <= 0])

    def test_transit_price_filtered_when_tongcheng_fails(self):
        self.run_once()
        self.mode["tongcheng"] = False
        data, alerts = self.run_once()
        ylx = self.route(data, "HGH-YLX")
        self.assertEqual([d["date"] for d in ylx["days"]], DIRECT)
        self.assertFalse([a for a in alerts if a["route"] == "HGH-YLX" and a["date"] in TRANSIT])

    def test_stale_carryover_when_everything_fails(self):
        first, _ = self.run_once()
        before = {(a["route"], a["source"], a["date"], a["kind"], a["price"]) for a in
                  json.loads((self.docs / "alerts.json").read_text(encoding="utf-8"))}
        self.mode["tongcheng"] = False
        self.mode["ctrip"] = False
        data, alerts = self.run_once()
        for r in data["routes"]:
            self.assertTrue(r["stale"])
            self.assertTrue(r["days"], "沿用上次数据时不能是空的")
        self.assertFalse(data["health"]["ok"])
        self.assertEqual(len(data["health"]["failed"]), 6)
        after = {(a["route"], a["source"], a["date"], a["kind"], a["price"]) for a in alerts}
        self.assertEqual(before, after, "全部抓取失败时不应该产生任何新提醒")

    def test_rise_alert(self):
        self.run_once()
        self.mode["price"] = 1200  # +20%，超过 rise_pct=15%
        _, alerts = self.run_once()
        rises = [a for a in alerts if a["kind"] == "rise"]
        self.assertTrue(rises)
        self.assertTrue(all(a["price"] == 1200 for a in rises))

    def test_target_alert_uses_route_threshold(self):
        self.run_once()
        self.mode["price"] = 950
        _, alerts = self.run_once()
        targets = [a for a in alerts if a["kind"] == "target"]
        self.assertTrue(targets)
        self.assertTrue(all(a["price"] == 950 for a in targets))

    def test_gone_alert_when_date_disappears(self):
        self.run_once()
        self.mode["drop_dates"] = {"2027-01-30"}
        _, alerts = self.run_once()
        gone = [a for a in alerts if a["kind"] == "gone" and a["date"] == "2027-01-30"]
        self.assertEqual(len(gone), 1, "同一航线同一天只报一次（按航线+日期聚合）")

    def test_trend_points(self):
        self.run_once()
        self.mode["price"] = 950
        data, _ = self.run_once()
        day = self.route(data, "HGH-YLX")["days"][0]
        self.assertEqual([p["p"] for p in day["trend"]], [1000, 950])
        self.assertEqual(len(day["trend"]), 2)

    def test_lookback_range(self):
        self.run_once()
        self.mode["price"] = 950
        data, _ = self.run_once()
        day = self.route(data, "HGH-YLX")["days"][0]
        self.assertEqual(day["low60"], 950)
        self.assertEqual(day["high60"], 1000)
        self.assertEqual(data["lookback_days"], 60)

    def test_no_push_without_token(self):
        self.run_once()
        self.mode["price"] = 900
        self.run_once()
        self.assertEqual(self.pushed, [], "没配 PUSHPLUS_TOKEN 时不应该推送")

    def test_suspect_flag_on_large_gap(self):
        self.mode["ctrip_factor"] = 0.5  # 携程比同程便宜一半
        data, _ = self.run_once()
        ylx = self.route(data, "HGH-YLX")
        self.assertTrue(all(d["suspect"] for d in ylx["days"]))

    def test_no_suspect_flag_when_prices_close(self):
        data, _ = self.run_once()
        ylx = self.route(data, "HGH-YLX")
        self.assertFalse(any(d["suspect"] for d in ylx["days"]))

    def test_daily_digest_pushes_once_per_day(self):
        os.environ["PUSHPLUS_TOKEN"] = "dummy"
        self.addCleanup(os.environ.pop, "PUSHPLUS_TOKEN", None)
        self.mode["price"] = 1200  # 高于阈值，避免触发"低于目标价"提醒
        original = watch.load_config

        def with_daily(path):
            cfg = original(path)
            cfg["push_daily"] = True
            return cfg

        self.addCleanup(setattr, watch, "load_config", original)
        watch.load_config = with_daily

        data, _ = self.run_once()
        self.assertEqual(len(self.pushed), 1, "第一次运行应该推一条摘要")
        self.assertIn("每日摘要", self.pushed[0])
        self.assertEqual(data["push_state"]["last_daily"], "2026-12-22")

        self.run_once()
        self.assertEqual(len(self.pushed), 1, "同一天不应该重复推摘要")

    def test_runs_record_kept(self):
        self.run_once()
        data, _ = self.run_once()
        self.assertEqual(len(data["runs"]), 2)
        self.assertTrue(data["runs"][-1]["ok"])
        self.assertEqual(data["runs"][-1]["failed"], 0)

    def test_runs_record_capped_at_24(self):
        for _ in range(26):
            data, _ = self.run_once()
        self.assertEqual(len(data["runs"]), 24)

    def _patch_cfg(self, **overrides):
        original = watch.load_config

        def patched(path):
            cfg = original(path)
            cfg.update(overrides)
            return cfg

        self.addCleanup(setattr, watch, "load_config", original)
        watch.load_config = patched

    def test_drop_min_suppresses_small_absolute_drop(self):
        # 把绝对额门槛抬高到 500：12% 的降幅（120 元）虽然过了百分比，但不足 500，不该提醒
        self._patch_cfg(rules={**watch.load_config(BASE_DIR / "config.json")["rules"], "drop_min": 500})
        self.run_once()
        self.mode["price"] = 880  # 1000 -> 880，降 12%
        _, alerts = self.run_once()
        self.assertFalse([a for a in alerts if a["kind"] == "drop"])

    def test_drop_alert_when_absolute_min_met(self):
        self.run_once()
        self.mode["price"] = 880  # 降 12% 且 120 >= 默认 drop_min 30
        _, alerts = self.run_once()
        self.assertTrue([a for a in alerts if a["kind"] == "drop"])

    def test_quiet_hours_suppress_digest(self):
        os.environ["PUSHPLUS_TOKEN"] = "dummy"
        self.addCleanup(os.environ.pop, "PUSHPLUS_TOKEN", None)
        self.mode["price"] = 1200
        # 测试时钟是 10 点，把免打扰设成 9–11 点，摘要应被抑制
        self._patch_cfg(push_daily=True, quiet_hours=[9, 11])
        self.run_once()
        self.assertEqual(self.pushed, [], "免打扰时段内不应推摘要")

    def test_digest_outside_quiet_hours(self):
        os.environ["PUSHPLUS_TOKEN"] = "dummy"
        self.addCleanup(os.environ.pop, "PUSHPLUS_TOKEN", None)
        self.mode["price"] = 1200
        self._patch_cfg(push_daily=True, quiet_hours=[23, 7])
        self.run_once()
        self.assertEqual(len(self.pushed), 1, "非免打扰时段应推摘要")


class DirectTransit(unittest.TestCase):
    """直飞/中转判定：同程看经停时长与航班号，携程按与同程直飞价的差距推断。"""

    RULES = {"transit_gap_pct": 0.10, "transit_deal_pct": 0.25, "max_direct_minutes": 360}

    def test_tongcheng_direct(self):
        route = {"from": "HGH", "to": "NNG"}
        row = {"flightno": "CZ5560", "flytime": "2027-01-23 21:05",
               "arrtime": "2027-01-24 00:10", "lowestflyspan": 0}
        self.assertTrue(web_fetch._tongcheng_direct(route, row, {"rules": self.RULES}))

    def test_tongcheng_transit_by_span(self):
        route = {"from": "HGH", "to": "NNG"}
        row = {"flightno": "CZ5560", "flytime": "2027-01-23 21:05",
               "arrtime": "2027-01-24 00:10", "lowestflyspan": 95}
        self.assertFalse(web_fetch._tongcheng_direct(route, row, {"rules": self.RULES}))

    def test_tongcheng_transit_by_multi_flightno(self):
        route = {"from": "HGH", "to": "NNG"}
        row = {"flightno": "CZ5560/CA1234", "flytime": "2027-01-23 21:05",
               "arrtime": "2027-01-24 00:10", "lowestflyspan": 0}
        self.assertFalse(web_fetch._tongcheng_direct(route, row, {"rules": self.RULES}))

    def test_tongcheng_transit_by_long_duration(self):
        route = {"from": "HGH", "to": "NNG"}
        row = {"flightno": "CZ5560", "flytime": "2027-01-23 06:00",
               "arrtime": "2027-01-23 20:00", "lowestflyspan": 0}  # 14 小时
        self.assertFalse(web_fetch._tongcheng_direct(route, row, {"rules": self.RULES}))

    def test_ctrip_cheaper_is_transit(self):
        ref = {"2027-01-24": {"price": 1136, "direct": True}}
        win = {"2027-01-24": {"price": 895, "direct": True}}
        web_fetch._classify_ctrip(win, ref, {"rules": self.RULES})
        self.assertFalse(win["2027-01-24"]["direct"], "便宜 21% 应判为中转")

    def test_ctrip_similar_stays_direct(self):
        ref = {"2027-01-24": {"price": 1136, "direct": True}}
        win = {"2027-01-24": {"price": 1150, "direct": True}}
        web_fetch._classify_ctrip(win, ref, {"rules": self.RULES})
        self.assertTrue(win["2027-01-24"]["direct"], "同价应按直飞处理")

    def test_ctrip_without_reference_stays_direct(self):
        win = {"2027-01-24": {"price": 895, "direct": True}}
        web_fetch._classify_ctrip(win, {}, {"rules": self.RULES})
        self.assertTrue(win["2027-01-24"]["direct"], "无基准时暂按直飞")

    def test_history_clean_uses_nearest_tongcheng(self):
        """携程条目所在快照没有同程时，用时间最近的同程价判定（否则会漏判成直飞）。"""
        hist = [
            {"route": "HGH-NNG", "date": "2027-01-23", "source": "tongcheng",
             "ts": "2026-12-01T10:00:00", "price": 860},
            {"route": "HGH-NNG", "date": "2027-01-23", "source": "ctrip",
             "ts": "2026-12-01T10:30:00", "price": 730},  # 无同 ts 同程，但比最近同程便宜 15%
        ]
        web_fetch._clean_direct_history(hist, {"rules": self.RULES})
        self.assertTrue(hist[0]["direct"])
        self.assertFalse(hist[1]["direct"], "比最近同程便宜一截应判中转")

    def test_history_clean_marks_tongcheng_direct(self):
        hist = [{"route": "HGH-NNG", "date": "2027-01-23", "source": "tongcheng",
                 "ts": "2026-12-01T10:00:00", "price": 860}]
        web_fetch._clean_direct_history(hist, {"rules": self.RULES})
        self.assertTrue(hist[0]["direct"])

    def test_cover_days_counts_distinct_days(self):
        es = [{"ts": "2026-12-01T10:00:00"}, {"ts": "2026-12-01T18:00:00"},
              {"ts": "2026-12-03T10:00:00"}]
        self.assertEqual(web_fetch._cover_days(es), 2)


if __name__ == "__main__":
    unittest.main()
