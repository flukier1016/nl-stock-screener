"""网格造句，答案由造句规则直接给出：指标 × 比较词 × 数字写法，以及要求 × 连接词 × 要求。

放行就必须和答案一字不差；允许拦下来问的，只有测试里写明的几种。
"""
from __future__ import annotations

import itertools

import pytest

from mingshai.compile import compile_strategy
from mingshai.guard import check_segment, check_strategy
from mingshai.parse_rules import parse
from mingshai.store import load_demo

DS = load_demo()
NAMES = {code: name for name, code in DS.industries.items()}


def read(query: str) -> dict | None:
    """真正会执行的内容；被拦下时是 None。"""
    segs = [s for s, err in (check_segment(s, DS.industries) for s in parse(query, DS.industries)) if s and not err]
    strategy, _, _ = compile_strategy(query, segs)
    if any(i["severity"] == "error" for i in check_strategy(strategy, set(NAMES))):
        return None
    u = strategy.universe
    return meaning([(c.metric, c.op, c.value) for c in strategy.conditions if c.basis == "absolute"], u.base, [NAMES[c] for c in u.industries],
                   [NAMES[c] for c in u.excluded_industries], u.exclude_bj, u.min_listed_days)


def meaning(conditions=(), base="all_a", kept=(), gone=(), no_bj=False, days=365) -> dict:
    flat = set()
    for metric, op, value in conditions:
        flat |= {(metric, ">=", float(value[0])), (metric, "<=", float(value[1]))} if op == "between" else {(metric, op, float(value))}
    return {"conditions": flat, "base": base, "kept": set(kept), "gone": set(gone), "no_bj": no_bj, "days": days}


# ── 指标 × 比较词 × 数字写法 ───────────────────────────────────────────────
PERCENT, TIMES = "percent", "times"
CN = {2: "两", 3: "三", 5: "五", 10: "十", 15: "十五", 20: "二十", 25: "二十五", 30: "三十", 40: "四十", 60: "六十", 80: "八十", 100: "一百"}
METRICS = {  # 编号: (说法, 单位, 小值, 大值)
    "pe_ttm": (["市盈率", "PE", "PE(TTM)", "滚动市盈率"], TIMES, 15, 30), "pb_mrq": (["市净率", "PB"], TIMES, 2, 5), "ps_ttm": (["市销率"], TIMES, 3, 5),
    "div_yield": (["股息率"], PERCENT, 3, 5), "roe_ann": (["ROE", "净资产收益率"], PERCENT, 15, 20), "gross_margin": (["毛利率"], PERCENT, 30, 60),
    "net_margin": (["净利率"], PERCENT, 10, 20), "debt_ratio": (["负债率", "资产负债率"], PERCENT, 40, 60), "current_ratio": (["流动比率"], TIMES, 2, 3),
    "cash_content": (["净利润现金含量"], PERCENT, 80, 100), "rev_yoy": (["营收增速", "营业收入同比增速"], PERCENT, 10, 20), "np_yoy": (["净利润增速", "归母净利润增速"], PERCENT, 10, 30),
    "ret_20d": (["近20日涨幅", "近一个月涨幅"], PERCENT, 10, 20), "ret_60d": (["近60日涨幅", "近三个月涨幅"], PERCENT, 10, 20), "ret_250d": (["近一年涨幅"], PERCENT, 20, 60),
    "vol_60d": (["60日波动率", "近三个月波动率"], PERCENT, 25, 40), "mdd_120d": (["最大回撤", "近半年最大回撤"], PERCENT, 15, 30),
}
FORMS = {
    "<": ["低于{}", "小于{}", "少于{}", "不到{}", "不足{}", "未达到{}", "没到{}", "<{}", "要低于{}", "必须小于{}"],
    "<=": ["不超过{}", "不高于{}", "不大于{}", "没超过{}", "最多{}", "至多{}", "<={}", "≤{}", "别超过{}", "不能超过{}", "控制在{}以内", "在{}以内", "{}以下", "{}以内", "{}之内"],
    ">": ["高于{}", "大于{}", "超过{}", "多于{}", "突破{}", ">{}", "要高于{}", "得超过{}", "必须大于{}"],
    ">=": ["不低于{}", "不少于{}", "不小于{}", "至少{}", "达到{}", ">={}", "≥{}", "不能低于{}", "别低于{}", "{}以上", "{}起", "在{}以上", "至少要有{}", "{}及以上"],
}
BETWEEN = ["{}到{}", "{}至{}", "{}~{}", "{}-{}", "在{}到{}之间", "介于{}和{}之间", "在{}和{}之间"]
TWO_SIDED = [("大于{}小于{}", ">", "<"), ("不低于{}不超过{}", ">=", "<="), ("至少{}最多{}", ">=", "<="), ("超过{}，但不到{}", ">", "<"), ("{}以上{}以下", ">=", "<=")]
SHAPES = ["{}", "{}的股票", "帮我找{}的", "要求{}"]


def spellings(unit: str, v: int) -> list[str]:
    if unit == TIMES:
        return [f"{v}倍", f"{CN[v]}倍", f"{v}", f"{v} 倍"]
    return [f"{v}%", f"百分之{CN[v]}", f"{v}个点", f"{CN[v]}个点", f"{v}个百分点", f"{v}"]


@pytest.mark.parametrize("metric", METRICS)
def test_every_comparison_in_every_spelling_keeps_its_direction_and_unit(metric):
    names, unit, low, high = METRICS[metric]
    n = 0
    for op, forms in FORMS.items():
        v = high if op in ("<", "<=") else low
        for k, form in enumerate(forms):
            for number in spellings(unit, v)[k % 2::2]:      # 每个比较词轮一半写法，合起来每种写法都用到
                n += 1
                query = SHAPES[n % len(SHAPES)].format(names[n % len(names)] + form.format(number))
                assert read(query) == meaning([(metric, op, v)]), query
    for a, b in zip(spellings(unit, low), spellings(unit, high), strict=True):
        for form in BETWEEN:
            n += 1
            query = SHAPES[n % len(SHAPES)].format(names[n % len(names)] + form.format(a, b))
            assert read(query) == meaning([(metric, "between", (low, high))]), query
        for form, left, right in TWO_SIDED:
            n += 1
            query = SHAPES[n % len(SHAPES)].format(names[n % len(names)] + form.format(a, b))
            assert read(query) == meaning([(metric, left, low), (metric, right, high)]), query


FLIP = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}


@pytest.mark.parametrize(("name", "metric"), [("近20日跌幅", "ret_20d"), ("近三个月跌幅", "ret_60d"), ("近一年跌幅", "ret_250d"), ("营收下降", "rev_yoy"), ("净利润同比下滑", "np_yoy")])
def test_a_fall_is_always_a_negative_number(name, metric):
    for op, forms in FORMS.items():
        for form in forms:
            for number in ("20%", "百分之二十", "20个点", "两成"):
                assert read(name + form.format(number)) == meaning([(metric, FLIP[op], -20)]), name + form.format(number)


@pytest.mark.parametrize(("text", "value"), [("5000万", .5), ("1.5亿", 1.5), ("1亿5000万", 1.5), ("一亿五千万", 1.5), ("一亿五", 1.5), ("2亿零500万", 2.05), ("15000万元", 1.5), ("两亿元", 2)])
def test_amounts_are_converted_to_the_same_unit(text, value):
    for op, form in ((">", "大于{}"), (">=", "{}以上"), ("<=", "不超过{}"), ("<", "低于{}")):
        assert read(f"日均成交额{form.format(text)}") == meaning([("amt_20d", op, value)]), (form, text)


@pytest.mark.parametrize(("text", "days"), [("3年", 1095), ("三年", 1095), ("1095天", 1095), ("两年半", 912.5)])
def test_years_since_listing(text, days):
    assert read(f"上市超过{text}") == meaning([("listed_days", ">", days)])
    assert read(f"上市满{text}") == meaning([("listed_days", ">=", days)])
    assert read(f"上市不到{text}") == meaning([("listed_days", "<", days)], days=0)      # 要的就是新公司，默认的“上市满一年”得放开


# ── 要求 × 连接词 × 要求 ─────────────────────────────────────────────────
PIECES = {
    "市盈率低于15倍": meaning([("pe_ttm", "<", 15)]), "市净率不超过2倍": meaning([("pb_mrq", "<=", 2)]), "股息率3%以上": meaning([("div_yield", ">=", 3)]),
    "负债率在20%到60%之间": meaning([("debt_ratio", "between", (20, 60))]), "近一年涨幅不超过20%": meaning([("ret_250d", "<=", 20)]), "净利润增长": meaning([("np_yoy", ">", 0)]),
    "营收下滑": meaning([("rev_yoy", "<", 0)]), "没有亏损": meaning([("pe_ttm", ">", 0)]), "上市超过5年": meaning([("listed_days", ">", 1825)]), "银行股": meaning(kept=["银行"]),
    "白酒和钢铁": meaning(kept=["白酒", "钢铁"]), "沪深300": meaning(base="hs300"), "小盘股": meaning(base="zz1000"), "不要煤炭": meaning(gone=["煤炭开采加工"]),
    "半导体除外": meaning(gone=["半导体"]), "剔除ST": meaning(), "不要北交所": meaning(no_bj=True),
    "每天至少成交1亿": meaning([("amt_20d", ">=", 1)]), "净现比大于1": meaning([("cash_content", ">", 100)]), "ROE高的，20以上": meaning([("roe_ann", ">=", 20)]),
    "市销率2倍以下，放宽到3倍": meaning([("ps_ttm", "<=", 3)]), "有分红": meaning([("div_yield", ">", 0)]),
}
AND = ["，", "、", "；", " ", "\n", "。", "，并且", "且", "，而且", "，同时", "，还要", "，也要", "，另外", "，此外", "，然后", "，再", "，但", "，不过", "，要求", "，最好", "，必须", "的，", "的、", "的 ", "的", "的公司，", "的股票里", "，其中",
       "以及", "和", "与", "+", "，加上", "，外加", "&", "/", "，还有", "，尤其是", "，在此基础上", "，除此之外", "，只要", "，只看"]
OR = ["，或者", "或", "，要么", "或者说", " or "]
# 每个连接词至少要放行多大比例的搭配：没写的都是九成。拦下来虽然安全，拦多了就没法用
FLOOR = {"、": .8, " ": .75, "，也要": .75, "的、": .8, "的": .85, "的股票里": .75, "，加上": .8, "，外加": .8, "+": .75, "&": .75, "，还有": .7, "，除此之外": .8, "，只要": .85,
         "以及": .5, "和": .5, "与": .5, "/": .3, "，尤其是": 0} | dict.fromkeys(OR, 0)


def together(x: dict, y: dict) -> dict:
    return {"conditions": x["conditions"] | y["conditions"], "base": y["base"] if x["base"] == "all_a" else x["base"], "kept": x["kept"] | y["kept"], "gone": x["gone"] | y["gone"],
            "no_bj": x["no_bj"] or y["no_bj"], "days": x["days"]}


@pytest.mark.parametrize("join", [*AND, *OR])
def test_two_requirements_are_merged_or_asked_about(join):
    ran = tried = 0
    turn = [*AND, *OR].index(join)
    for k, ((a, x), (b, y)) in enumerate(itertools.permutations(PIECES.items(), 2)):
        if (k + turn) % 2:
            continue                                         # 每个连接词轮一半，相邻两个连接词合起来是全部搭配
        if x["kept"] and y["kept"] or "all_a" not in (x["base"], y["base"]):
            continue                                         # 两个行业、两个股票池，另有测试
        if join == "的" and a == "ROE高的，20以上":
            continue                                         # “20 以上的净利润增长”，数字说的是后一项
        listed = (a.startswith(("不要", "剔除")) and y["kept"]) or (b.endswith("除外") and x["kept"])      # “不要煤炭、银行股”本来就是一起剔除
        got = read(f"{a}{join}{b}")
        tried += 1
        if got is None:
            continue
        ran += 1
        assert got == together(x, y) or listed and got["gone"] == x["gone"] | y["gone"] | x["kept"] | y["kept"], f"{a}{join}{b}"
    assert not ran if join in OR else ran >= FLOOR.get(join, .9) * tried, (ran, tried)
