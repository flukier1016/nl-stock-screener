"""引擎边界和解释链路：用手工小样本和一份独立重写的对照算法核对，再检查每只股票都讲得清为什么入选或落选。"""
from __future__ import annotations

import math
import random
import re
import statistics

import numpy as np
import pandas as pd
import pytest

from mingshai import conflicts, engine, explain, monitors
from mingshai.compile import describe
from mingshai.dsl import Condition, Strategy, UniverseSpec
from mingshai.registry import METRICS, MIN_PEERS
from mingshai.store import Dataset, load_demo

DEMO = load_demo()
NAN = float("nan")


def tiny(*rows: dict) -> Dataset:
    """手工小样本：没写的指标都是缺失，其余字段给普通值。"""
    base = {"name": "样本", "exchange": "SH", "is_st": False, "industry_code": "I1", "industry_name": "银行", "in_hs300": True,
            "in_zz500": False, "in_zz1000": False, "listed_days": 3000.0, "price_date": "2026-10-14", **{m.id: NAN for m in METRICS if m.id != "listed_days"}}
    frame = pd.DataFrame([{**base, "ticker": f"{600000 + i}", "thscode": f"{600000 + i}.SH", **r} for i, r in enumerate(rows)]).set_index("thscode")
    names = dict(zip(frame["industry_name"].dropna(), frame["industry_code"].dropna(), strict=False))
    return Dataset(frame, {"snapshot_id": "tiny", "mode": "demo"}, names)


def plan(*conds: tuple, **universe) -> Strategy:
    return Strategy(universe=UniverseSpec(**universe), conditions=[
        Condition(id=f"c{i}", metric=m, op=op, value=v, basis=(rest or ["absolute"])[0]) for i, (m, op, v, *rest) in enumerate(conds, 1)])


def categories(ds: Dataset, s: Strategy) -> dict[str, str]:
    return {r["thscode"][:6]: r["category"] for r in engine.run(ds, s)["rows"]}


# ── 独立重写的对照算法：逐只股票、只用 Python 自带的比较，不复用引擎里的任何函数 ─────────────
def oracle(ds: Dataset, s: Strategy) -> dict[str, str]:
    stocks = {code: r.to_dict() for code, r in ds.frame.iterrows()}

    def known(x) -> bool:
        return x is not None and not (isinstance(x, float) and math.isnan(x))

    def middle(metric: str, industry: str | None) -> float | None:
        pool = [r[metric] for r in stocks.values() if known(r[metric]) and not r["is_st"]
                and (industry is None or r["industry_code"] == industry)
                and not (metric in ("pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm") and r[metric] <= 0)]
        return statistics.median(pool) if len(pool) >= MIN_PEERS else None

    cache: dict = {}
    out = {}
    for code, r in stocks.items():
        u = s.universe
        doubt = False
        if u.base != "all_a" and not r[f"in_{u.base}"]:
            continue
        if u.industries or u.excluded_industries:
            if not known(r["industry_code"]):
                doubt = True
            elif (u.industries and r["industry_code"] not in u.industries) or r["industry_code"] in u.excluded_industries:
                continue
        if u.exclude_st and r["is_st"]:
            continue
        if u.min_listed_days:
            if not known(r["listed_days"]):
                doubt = True
            elif r["listed_days"] < u.min_listed_days:
                continue
        if u.exclude_bj and r["exchange"] == "BJ":
            continue
        gaps, missing = [], 0
        for c in s.conditions:
            v, lo, hi = r[c.metric], -math.inf, math.inf
            if c.op == "between":
                lo, hi = c.value
            else:
                t = c.value
                if c.basis != "absolute":
                    scope = r["industry_code"] if c.basis == "industry_median" else None
                    if (c.metric, scope) not in cache:
                        cache[c.metric, scope] = middle(c.metric, scope)
                    med = cache[c.metric, scope]
                    t = None if med is None else med * c.value
                if t is None:
                    missing += 1
                    continue
                lo, hi = (t, hi) if c.op in (">", ">=") else (lo, t)
            if not known(v):
                missing += 1
            elif not (lo < v < hi or (v in (lo, hi) and c.op in ("<=", ">=", "between"))):
                bound = lo if v <= lo else hi
                scale = (hi - lo) if c.op == "between" else abs(bound)
                gaps.append(abs(v - bound) / scale if scale > 1e-9 else None)
        if doubt:
            out[code] = "missing"
        elif gaps:
            near = len(gaps) == 1 and not missing and (gaps[0] is None or gaps[0] <= s.near_miss_tolerance)
            out[code] = "near?" if near and gaps[0] is None else "near_miss" if near else "excluded"
        else:
            out[code] = "missing" if missing else "passed"
    return out


def random_plan(rng: random.Random) -> Strategy:
    ids = [m for m in METRICS if m.id != "listed_days"]
    conds = []
    for _ in range(rng.randint(1, 4)):
        m = rng.choice(ids)
        real = [x for x in DEMO.frame[m.id].dropna().tolist()]
        op = rng.choice(["<", "<=", ">", ">=", "between"])
        if m.relative_ok and op != "between" and rng.random() < 0.35:
            conds.append((m.id, op, rng.choice([0.5, 0.8, 1.0, 1.3]), rng.choice(["industry_median", "market_median"])))
        elif op == "between":
            lo, hi = sorted(rng.sample(real, 2))
            conds.append((m.id, op, [lo, hi]))
        else:                                                # 直接拿某只股票的真实值当门槛，专测“正好等于”
            conds.append((m.id, op, rng.choice(real)))
    codes = list(DEMO.industries.values())
    return plan(*conds, base=rng.choice(["all_a", "all_a", "hs300", "zz1000"]), exclude_st=rng.random() < 0.7, exclude_bj=rng.random() < 0.3,
                min_listed_days=rng.choice([0, 365, 730]), industries=rng.sample(codes, 6) if rng.random() < 0.3 else [],
                excluded_industries=[])


@pytest.mark.parametrize("seed", range(18))
def test_engine_agrees_with_an_independent_reimplementation(seed):
    s = random_plan(random.Random(seed))
    got = {r["thscode"]: r["category"] for r in engine.run(DEMO, s)["rows"]}
    want = oracle(DEMO, s)
    assert got.keys() == want.keys()
    wrong = {c: (got[c], want[c]) for c in got if got[c] != want[c] and not (want[c] == "near?" and got[c] in ("near_miss", "excluded"))}
    assert not wrong, (s.canonical(), dict(list(wrong.items())[:3]))


# ── 数值边界 ─────────────────────────────────────────────────────
@pytest.mark.parametrize(("op", "value", "expected"), [
    ("<", 15, ["passed", "near_miss", "near_miss"]), ("<=", 15, ["passed", "passed", "near_miss"]),
    (">", 15, ["near_miss", "near_miss", "passed"]), (">=", 15, ["near_miss", "passed", "passed"]),
    ("between", [15, 30], ["near_miss", "passed", "passed"]),
])
def test_threshold_itself_follows_the_written_operator(op, value, expected):
    ds = tiny({"pe_ttm": 14.996}, {"pe_ttm": 15.0}, {"pe_ttm": 15.004})
    assert list(categories(ds, plan(("pe_ttm", op, value))).values()) == expected


def test_float_noise_does_not_decide_the_boundary():
    """8.79 − 7.79 在浮点里是 0.9999999999999991；页面显示 1，就要按 1 比较。"""
    ds = tiny({"roe_delta": 8.79 - 7.79}, {"rev_yoy": (11 / 10 - 1) * 100})
    assert categories(ds, plan(("roe_delta", ">=", 1)))["600000"] == "passed"
    strict = plan(("rev_yoy", ">", 10))
    assert categories(ds, strict)["600001"] == "near_miss"
    card = explain.evidence(ds, engine.run(ds, strict), strict, "600001.SH")
    assert card["items"][0]["gap_text"] == "正好等于门槛，而条件要求大于"


def test_card_never_shows_a_number_that_contradicts_its_own_verdict():
    ds = tiny({"pe_ttm": 14.996}, {"pe_ttm": 15.0}, {"pe_ttm": 15.004}, {"pe_ttm": 40.0})
    s = plan(("pe_ttm", "<", 15))
    res = engine.run(ds, s)
    cards = [explain.evidence(ds, res, s, code)["items"][0] for code in ds.frame.index]
    assert [c["value_text"] for c in cards] == ["14.996倍", "15.00倍", "15.004倍", "40.00倍"]     # 不能显示“15.00，满足 < 15”
    assert cards[1]["gap_text"] == "正好等于门槛，而条件要求小于"
    assert cards[2]["gap_text"] == "差 0.004倍（不到阈值的 1%）"
    assert cards[3]["gap_text"] == "差 25.00倍（相当于阈值的 167%）"


def test_shown_number_and_threshold_always_agree_with_the_status():
    """卡片上写出来的数字，用户自己拿去和门槛比一遍，必须得到同一个结论。"""
    compare = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}
    for thr in (0.85, 15, 30.5, -3.25):
        values = [round(thr + sign * d, 8) for d in (0, 0.5, 0.05, 0.004, 0.0004, 0.00004) for sign in (1, -1)]
        for metric in ("pe_ttm", "np_yoy", "amt_20d"):
            ds = tiny(*({metric: v} for v in values))
            for op, holds in compare.items():
                s = plan((metric, op, thr), exclude_st=False)
                res = engine.run(ds, s)
                for code in ds.frame.index:
                    item = explain.evidence(ds, res, s, code)["items"][0]
                    shown = float(re.match(r"-?[\d,.]+", item["value_text"]).group().replace(",", ""))
                    assert holds(shown, thr) == (item["status"] == "pass"), (item["value_text"], op, thr, item["status"])


def test_range_failure_says_which_side_and_by_how_much():
    ds = tiny({"debt_ratio": 15.0}, {"debt_ratio": 66.5})
    s = plan(("debt_ratio", "between", [20, 60]))
    res = engine.run(ds, s)
    assert [explain.evidence(ds, res, s, c)["items"][0]["gap_text"] for c in ds.frame.index] == ["比下限低 5.00%", "比上限高 6.50%"]


# ── 缺失、停牌、ST、上市日期 ────────────────────────────────────────────
def test_missing_values_are_never_a_pass_or_a_plain_failure():
    ds = tiny({"pe_ttm": 10.0, "div_yield": NAN}, {"pe_ttm": 99.0, "div_yield": NAN}, {"pe_ttm": 10.0, "div_yield": 5.0}, {"is_st": np.nan, "pe_ttm": 10.0, "div_yield": 5.0})
    s = plan(("pe_ttm", "<", 15), ("div_yield", ">", 3))
    assert list(categories(ds, s).values()) == ["missing", "excluded", "passed", "missing"]
    res = engine.run(ds, s)
    assert "股息率（近 12 个月） 缺数据" in explain.evidence(ds, res, s, "600000.SH")["verdict"]
    assert "ST 状态缺失" in explain.evidence(ds, res, s, "600003.SH")["verdict"]


def test_listing_age_boundary_and_st_are_checked_before_conditions():
    ds = tiny(*({"listed_days": d, "pe_ttm": 5.0} for d in (364.0, 365.0, 366.0, NAN)), {"is_st": True, "name": "*ST样本", "pe_ttm": 5.0})
    s = plan(("pe_ttm", "<", 15))
    assert categories(ds, s) == {"600001": "passed", "600002": "passed", "600003": "missing"}
    why = {c: [t for state, t in engine.universe_checks(ds, s, c) if state == "fail"] for c in ds.frame.index}
    assert why["600000.SH"] == ["上市 364 天，不满 365 天"] and why["600004.SH"] == ["带 ST 标记，默认剔除"]


def test_halted_stock_is_labelled_with_the_day_its_numbers_stop():
    ds = tiny({"pe_ttm": 10.0, "price_date": "2026-09-14"}, {"pe_ttm": 10.0}, {"pe_ttm": 10.0, "price_date": None})
    s = plan(("pe_ttm", "<", 15))
    res = engine.run(ds, s)
    assert [r["halted"] for r in res["rows"]] == ["2026-09-14", None, ""]
    notes = ["；".join(explain.evidence(ds, res, s, c)["uncertain"]) for c in ds.frame.index]
    assert "2026-09-14" in notes[0] and "停牌" in notes[0] and "停牌" not in notes[1] and "没有这只股票的行情" in notes[2]


# ── 解释链路：任何策略下，每只股票都说得清楚 ──────────────────────────────────
@pytest.mark.parametrize("seed", range(100, 108))
def test_every_stock_has_a_reason_that_matches_its_category(seed):
    s = random_plan(random.Random(seed))
    res = engine.run(DEMO, s)
    rows = {r["thscode"]: r for r in res["rows"]}
    sample = random.Random(seed).sample(list(DEMO.frame.index), 120)
    for code in sample:
        checks = engine.universe_checks(DEMO, s, code)
        if code not in rows:
            assert any(state == "fail" for state, _ in checks), code
            continue
        assert not any(state == "fail" for state, _ in checks), (code, checks)
        card = explain.evidence(DEMO, res, s, code)
        state = [i["status"] for i in card["items"]]
        cat = card["category"]
        if cat == "passed":
            assert set(state) <= {"pass"}
        elif cat == "near_miss":
            assert state.count("fail") == 1 and "missing" not in state
        elif cat == "missing":
            assert "fail" not in state and ("missing" in state or rows[code]["universe_missing"])
        else:
            assert "fail" in state
        for i in card["items"]:
            assert i["status"] != "fail" or i["gap_text"], i
            assert i["status"] != "missing" or i["missing_reason"], i


def test_a_pool_without_numeric_conditions_still_explains_itself():
    ds = tiny({"pe_ttm": 10.0})
    s = plan(base="hs300", industries=["I1"])
    card = explain.evidence(ds, engine.run(ds, s), s, "600000.SH")
    assert card["category"] == "passed" and "0 个条件" not in card["verdict"]
    assert "是沪深 300" in card["verdict"] and "所属行业「银行」在所选行业内" in card["facts"][0]


# ── 提示：亏损公司混进低市盈率、上市时间打架 ────────────────────────────────
def test_low_pe_warns_about_loss_makers_and_offers_a_fix():
    ds = tiny(*({"pe_ttm": v} for v in (-20.0, -3.0, 8.0, 12.0, 40.0, 50.0)), {"pe_ttm": -1.0, "listed_days": NAN})
    hint = next(h for h in conflicts.check(ds, plan(("pe_ttm", "<", 15))) if h["severity"] == "negative")
    assert hint["detail"] == {"negative": 2, "passed": 4} and hint["fix"] == {"metric": "pe_ttm", "op": ">", "value": 0}
    fixed = plan(("pe_ttm", "<", 15), ("pe_ttm", ">", 0))
    assert not [h for h in conflicts.check(ds, fixed) if h["severity"] == "negative"]
    assert engine.run(ds, fixed)["counts"]["passed"] == 2
    assert not [h for h in conflicts.check(ds, plan(("pe_ttm", "between", [0, 15]))) if h["severity"] == "negative"]


def test_listing_age_cap_below_pool_floor_is_a_conflict():
    ds = tiny({"listed_days": 400.0})
    assert [h["severity"] for h in conflicts.check(ds, plan(("listed_days", "<", 730), min_listed_days=1095))] == ["conflict"]
    assert not conflicts.check(ds, plan(("listed_days", "<", 730), min_listed_days=365))


def test_listing_age_conflict_covers_the_exact_boundary_and_names_the_right_condition():
    ds = tiny({"listed_days": 400.0})
    for conds in ([("listed_days", "<", 365)], [("listed_days", ">", 100), ("listed_days", "<", 200)], [("listed_days", "<", 200), ("listed_days", ">", 100)]):
        s = plan(*conds, min_listed_days=365)
        hits = conflicts.check(ds, s)
        cap = next(c for c in s.conditions if c.op == "<")
        assert [h["severity"] for h in hits] == ["conflict"] and f"“{describe(cap.metric, cap.op, cap.value)}”" in hits[0]["message"]
        assert engine.run(ds, s)["counts"]["passed"] == 0
    assert not conflicts.check(ds, plan(("listed_days", "<=", 365), min_listed_days=365))      # 正好满 365 天的能入选


def test_no_loss_maker_hint_when_losses_are_what_was_asked_for():
    ds = tiny(*({"pe_ttm": v} for v in (-20.0, -3.0, 8.0)))
    for conds in ([("pe_ttm", "<", 0)], [("pe_ttm", "<", 15), ("pe_ttm", "<=", -1)]):
        assert not [h for h in conflicts.check(ds, plan(*conds)) if h["severity"] == "negative"], conds


def test_delisting_stock_is_not_described_as_st():
    ds = tiny({"name": "样本退", "is_st": True}, {"name": "*ST样本", "is_st": True})
    s = plan(("pe_ttm", "<", 15), exclude_st=False)
    said = [" ".join(explain.evidence(ds, engine.run(ds, s), s, c)["uncertain"]) for c in ds.frame.index]
    assert "退市整理期" in said[0] and "ST" not in said[0] and "名称带 ST" in said[1]
    why = [[t for state, t in engine.universe_checks(ds, plan(("pe_ttm", "<", 15)), c) if state == "fail"] for c in ds.frame.index]
    assert why == [["已进入退市整理期，默认剔除"], ["带 ST 标记，默认剔除"]]


# ── 监控：移出原因说具体 ─────────────────────────────────────────────
def test_monitor_says_exactly_why_each_stock_left(tmp_path, monkeypatch):
    monkeypatch.setattr(monitors, "DATA_DIR", tmp_path)
    monkeypatch.setattr(monitors, "DB_PATH", tmp_path / "app.sqlite")
    s = plan(("pe_ttm", "<", 15), ("div_yield", ">", 3))
    good = {"pe_ttm": 10.0, "div_yield": 5.0}
    before = tiny(*({**good, "name": f"样本{i}"} for i in range(6)))
    saved = monitors.save_strategy("c", s, engine.run(before, s), "demo")
    mid = monitors.create_monitor("c", saved["id"])["id"]
    after = tiny({**good, "name": "样本0"}, {"pe_ttm": 20.0, "div_yield": 5.0, "name": "样本1"}, {"pe_ttm": 10.0, "name": "样本2"},
                 {**good, "is_st": True, "name": "*ST样本3"}, {**good, "listed_days": NAN, "name": "样本4"})
    after.meta["snapshot_id"] = "next"
    out = {x["thscode"][:6]: (x["name"], x["why"]) for x in monitors.run_monitor(mid, after, engine.run)["exited"]}
    assert out == {
        "600001": ("样本1", "不再满足“市盈率 TTM < 15倍”"),
        "600002": ("样本2", "“股息率（近 12 个月） > 3%”缺数据，无法判定"),
        "600003": ("*ST样本3", "不再属于股票池：带 ST 标记，默认剔除"),
        "600004": ("样本4", "上市日期缺失，无法判断上市年限"),
        "600005": ("600005.SH", "已不在当前行情名单里，可能已经退市或换了代码"),
    }


def test_a_metric_with_a_value_shows_every_number_behind_it():
    ds = load_demo()
    for metric in (m.id for m in METRICS):
        for code in ds.frame.index[ds.frame[metric].notna()][:40]:
            assert "—" not in explain._raw_trace(ds, code, metric), (metric, code)


def test_demo_dividend_trace_matches_the_yield_it_prints():
    ds = load_demo()
    row = ds.frame.loc[ds.frame["div_yield"].notna()].iloc[0]
    shown = explain._raw_trace(ds, row.name, "div_yield")
    per_share = float(shown.split("合计 ")[1].split(" 元")[0])
    close = float(row["last_close"])
    assert abs(per_share / close * 100 - float(row["div_yield"])) < 0.01
