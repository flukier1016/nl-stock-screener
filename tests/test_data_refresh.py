"""数据构建里容易静默算错的几处，全部用手工小样本，不联网。"""
from __future__ import annotations

import asyncio
import random

import duckdb
import pandas as pd
import pytest

from mingshai.data import build
from mingshai.data.features import dividends_per_current_share, needs_risk_flag
from mingshai.data.fuyao import FuyaoError
from mingshai.data.quality import SOURCE_FIELDS, quality_report
from mingshai.store import load_demo

DAY = pd.Timestamp
NAN = float("nan")


def events(*rows) -> pd.DataFrame:
    return pd.DataFrame([{"thscode": c, "ex_date": DAY(d), "dividend_per_share": x, "per_share_bonus": b, "allotment_ratio": a, "allotment_price": 0.0}
                         for c, d, x, b, a in rows])


# ── 股息率：分红要折算到现在的股本 ──────────────────────────────────────
def test_dividends_are_restated_to_todays_share_count():
    got = dividends_per_current_share(events(
        ("A", "2026-01-10", 0.5, 0, 0), ("A", "2026-06-10", 0.5, 0.4, 0),       # 10 转 4 派 5：两笔分红都摊到 1.4 股上
        ("B", "2026-05-01", 1.0, None, None),                                  # 只分红，不送转
        ("C", "2026-02-01", None, 1.0, 0), ("C", "2026-07-01", 0.3, 0, 0),       # 先送转后分红：这笔分红本来就按新股本派
        ("D", "2026-05-01", 0.6, 0, 0), ("D", "2026-05-01", 0, 0.2, 0),          # 同一天的分红和送转写成两行
        ("E", "2025-09-01", 9.9, 0, 0), ("E", "2026-10-15", 9.9, 0, 0),          # 窗口之外
    ), DAY("2025-10-14"), DAY("2026-10-14"))
    assert got.round(6).to_dict() == {"A": round(1.0 / 1.4, 6), "B": 1.0, "C": 0.3, "D": 0.5}


def test_restated_dividends_equal_what_a_holder_actually_received():
    """对照算法：拿着 1 股一路持有，把收到的现金除以最后手里的股数。"""
    rng = random.Random(20261225)
    for _ in range(40):
        days = sorted(rng.sample(range(1, 360), rng.randint(1, 6)))
        rows = [("X", DAY("2025-10-14") + pd.Timedelta(days=d), round(rng.random(), 3), rng.choice([0, 0, 0.3, 1.0]), rng.choice([0, 0, 0.1])) for d in days]
        shares, cash = 1.0, 0.0
        for _, _, div, bonus, allot in rows:
            cash += shares * div
            shares *= 1 + bonus + allot
        got = dividends_per_current_share(events(*rows), DAY("2025-10-14"), DAY("2026-10-14"))["X"]
        assert got == pytest.approx(cash / shares)


def test_delisting_period_counts_as_risk_flag():
    names = pd.Series(["平安银行", "*ST样本", "ST样本", "退市样本", "样本退", None, "N样本"])
    assert needs_risk_flag(names).tolist() == [False, True, True, True, True, False, False]


# ── 日更补缺：晚披露的中报要补得上 ──────────────────────────────────────
class LateReporter:
    """第一次问说没有数据，之后问就有了。"""

    stats: dict = {}

    def __init__(self):
        self.ready, self.asked = False, []

    async def fin_indicators(self, code, report):
        self.asked.append((code, report))
        if not self.ready and code == "LATE" and report == "2026-2":
            raise FuyaoError("/api/a-share/financials/indicators", 5003, "未发布", "r1")
        return {"request_id": "r2", "data": {"abilities": [{"indicators": [{"index_id": "assets_debt_ratio", "value": "42"}]}]}}

    async def income_statements(self, code, limit):
        self.asked.append((code, "income"))
        periods = [("2025", "Q2", 100.0)] + ([("2026", "Q2", 130.0)] if self.ready or code != "LATE" else [])
        return {"request_id": "r3", "data": {"item": [
            {"fiscal_year": int(y), "fiscal_period": q, "report_date_ms": 1787875200000, "operating_income": v, "parent_holder_net_profit": v} for y, q, v in periods]}}


def age(work, table: str, days: int) -> None:
    old = (pd.Timestamp.now(tz="Asia/Shanghai") - pd.Timedelta(days=days)).isoformat(timespec="seconds")
    work.execute(f"UPDATE {table} SET fetched_at = ?", [old])


def test_reports_published_late_are_fetched_again_after_a_few_days(tmp_path):
    work, state, cli = duckdb.connect(), build.State(tmp_path / "state.json"), LateReporter()

    def refresh():
        cli.asked.clear()
        fin = asyncio.run(build._fin_indicators(cli, work, state, ["OK", "LATE"], True))
        inc = asyncio.run(build._income(cli, work, state, ["OK", "LATE"]))
        return fin["debt_ratio"].get("LATE"), inc["rev_h1_26"].get("LATE"), sorted(cli.asked)

    debt, revenue, asked = refresh()
    assert pd.isna(debt) and pd.isna(revenue) and len(asked) == 6
    cli.ready = True
    assert refresh()[2] == []                                    # 刚问过，先不重复请求
    age(work, "raw_fin_status", 4)
    age(work, "raw_income_status", 4)
    debt, revenue, asked = refresh()
    assert (debt, revenue) == (42.0, 130.0)
    assert asked == [("LATE", "2026-2"), ("LATE", "income")]      # 只补缺的，取到过的不重复请求
    age(work, "raw_fin_status", 30)
    age(work, "raw_income_status", 30)
    assert refresh()[2] == [] and build._missing_summary(work) == {"财务指标": {}, "利润表": {}}


def test_empty_but_successful_reply_is_asked_again(tmp_path):
    """接口答复成功、里面却没有数字，不算取到；以前会当成已完成，再也不问。"""
    class Empty(LateReporter):
        async def fin_indicators(self, code, report):
            self.asked.append((code, report))
            full = self.ready or code != "LATE"
            return {"request_id": "r2", "data": {"abilities": [{"indicators": [{"index_id": "assets_debt_ratio", "value": "42" if full else None}]}] if full or report != "2026-2" else []}}

    work, state, cli = duckdb.connect(), build.State(tmp_path / "state.json"), Empty()
    assert pd.isna(asyncio.run(build._fin_indicators(cli, work, state, ["OK", "LATE"], True))["debt_ratio"].get("LATE", NAN))
    cli.ready = True
    cli.asked.clear()
    asyncio.run(build._fin_indicators(cli, work, state, ["OK", "LATE"], True))
    assert cli.asked == []                                       # 刚问过，先不重复请求
    age(work, "raw_fin_status", 4)
    assert asyncio.run(build._fin_indicators(cli, work, state, ["OK", "LATE"], True))["debt_ratio"]["LATE"] == 42.0
    assert {c for c, _ in cli.asked} == {"LATE"}


def test_old_price_dumps_are_pruned_without_touching_anything_else(tmp_path, monkeypatch):
    monkeypatch.setattr(build, "DUMPS", tmp_path)
    for day in (11, 12, 13, 14, 15):
        (tmp_path / f"daily-k-202610{day}.parquet").touch()
        (tmp_path / f"daily-k-10d-202610{day}.parquet").touch()
    (tmp_path / "daily-k-manual.parquet").touch()
    assert build._drop_old_dumps("daily-k") == ["daily-k-20261011.parquet", "daily-k-20261012.parquet"]
    left = {p.name for p in tmp_path.iterdir()}
    assert "daily-k-manual.parquet" in left and sum(n.startswith("daily-k-10d-") for n in left) == 5 and len(left) == 9


def test_dates_follow_beijing_not_the_server_clock(monkeypatch):
    fixed = pd.Timestamp("2026-10-14T17:30:00Z")                 # 服务器还是 14 日，北京已经是 15 日
    monkeypatch.setattr(build.pd.Timestamp, "now", classmethod(lambda cls, tz=None: fixed.tz_convert(tz)), raising=False)
    assert build._today().strftime("%Y%m%d-%H%M") == "20261015-0130"


@pytest.mark.parametrize("field", sorted(SOURCE_FIELDS))
def test_half_fetched_source_is_not_published(field):
    """估值、行情、财务、利润表任何一步只取回一半，都不能顶掉上一版快照。"""
    frame = load_demo().frame.reset_index()
    for name in SOURCE_FIELDS:
        frame[name] = 1.0
    assert quality_report(frame)["ok"], quality_report(frame)["errors"]
    frame.loc[frame.index % 2 == 0, field] = None
    report = quality_report(frame)
    assert not report["ok"] and report["errors"] == [f"{SOURCE_FIELDS[field]}只覆盖50.0%的股票，低于发布下限85%"]


def test_missing_price_history_or_dividend_events_are_not_published():
    """历史行情只剩最近几天、或者除权除息一条都没取到时，最新价还在，以前会照样发布。"""
    def live() -> pd.DataFrame:
        frame = load_demo().frame.reset_index()
        for name in SOURCE_FIELDS:
            frame[name] = 1.0
        return frame

    assert quality_report(live())["ok"], quality_report(live())["errors"]
    short = live()
    short[["vol_60d", "mdd_120d", "ret_20d", "ret_60d", "ret_250d"]] = None
    assert any("历史行情" in e for e in quality_report(short)["errors"])
    silent = live()
    silent["amt_20d"] = None
    assert any("成交额" in e for e in quality_report(silent)["errors"])
    unpaid = live()
    unpaid["div_yield"] = 0.0
    assert any("分红" in e for e in quality_report(unpaid)["errors"])
    assert quality_report(unpaid, mode="demo")["ok"]


def test_events_after_the_last_trade_do_not_touch_a_halted_price():
    """停牌以后才除权的，收盘价还是除权前的，分红和送转都不能先算进去。"""
    from mingshai.data.features import adjusted_returns, price_features
    days = pd.bdate_range("2026-06-01", "2026-10-14")
    daily = pd.concat([pd.DataFrame({"thscode": "ON", "date": days, "close_price": 10.0, "turnover": 1e8}),
                       pd.DataFrame({"thscode": "HALT", "date": days[days < DAY("2026-09-01")], "close_price": 10.0, "turnover": 1e8})])
    ev = events(("HALT", "2026-07-01", 0.5, 0, 0), ("HALT", "2026-09-15", 0.3, 1.0, 0), ("ON", "2026-07-01", 0.5, 0, 0))
    got = price_features(adjusted_returns(daily, ev), ev, days[-1])["div_yield"]
    assert got["HALT"] == pytest.approx(5.0) and got["ON"] == pytest.approx(5.0)


def test_windows_count_the_stocks_own_trading_days():
    """停牌的日子没有行情，不占窗口：最后一天前面数满 20 个自己的交易日。"""
    from mingshai.data.features import adjusted_returns, price_features
    days = [d for d in pd.bdate_range("2026-06-01", "2026-10-14") if not DAY("2026-08-03") <= d <= DAY("2026-09-18")]
    price = [10 + i * 0.1 for i in range(len(days))]
    daily = pd.DataFrame({"thscode": "A", "date": days, "close_price": price, "turnover": 1e8})
    got = price_features(adjusted_returns(daily, None), None, days[-1]).loc["A"]
    assert got["ret_20d"] == pytest.approx((price[-1] / price[-21] - 1) * 100) and days[-21] < DAY("2026-09-18")
