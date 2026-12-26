"""冲突与张力识别：在运行前告诉用户"这组条件哪里会打架"。

五类提示，严重程度从高到低：

* ``conflict``      —— 逻辑上不可能同时满足（同一指标的区间没有交集；两个股票池互斥；上市时间打架）；
* ``applicability`` —— 口径不适用（用负债率、毛利率去筛银行券商保险）；
* ``tension``       —— 不矛盾但互相牵制，用真实数据算出"各自满足几只、同时满足几只"；
* ``negative``      —— 估值写了上限没写下限，亏损公司（市盈率为负）会一起进来；附一条可以直接加上的条件；
* ``coverage``      —— 某个条件在当前股票池里缺数据的比例过高，结果会偏少。

所有数字都来自当前快照的确定性计算，不让大模型估计。
"""
from __future__ import annotations

import math

import pandas as pd

from .compile import describe
from .dsl import Condition, Strategy
from .engine import evaluate, universe_partition
from .registry import (
    CONCEPTS_BY_ID,
    FINANCIAL_INDUSTRY_KEYWORDS,
    METRICS_BY_ID,
    NOT_FOR_FINANCIALS,
    TENSIONS,
)
from .store import Dataset

COVERAGE_WARN = 0.80
# 这几个估值指标为负时代表什么。负数总是“低于 15 倍”，但通常不是用户想找的便宜公司
NEGATIVE_MEANS = {"pe_ttm": "亏损公司的市盈率是负数", "pb_mrq": "净资产为负的公司，市净率也是负数",
                  "pcf_ttm": "经营现金流为负的公司，市现率也是负数"}


def _interval(c: Condition) -> tuple[float, float, bool, bool]:
    """绝对阈值条件 → (下界, 上界, 下界含等号, 上界含等号)。"""
    if c.op == "between":
        return float(c.value[0]), float(c.value[1]), True, True
    v = float(c.value)
    return {
        ">=": (v, math.inf, True, False), ">": (v, math.inf, False, False),
        "<=": (-math.inf, v, False, True), "<": (-math.inf, v, False, False),
    }[c.op]


def check(ds: Dataset, s: Strategy) -> list[dict]:
    out: list[dict] = []
    idx, _, unknown = universe_partition(ds, s)

    # 1. 同一指标的绝对区间无交集
    by_metric: dict[str, list[Condition]] = {}
    for c in s.conditions:
        if c.basis == "absolute":
            by_metric.setdefault(c.metric, []).append(c)
    for metric, cs in by_metric.items():
        lo, hi, lo_inc, hi_inc = -math.inf, math.inf, False, False
        cap = cs[0]                                          # 给出上限的那一条，提示里要引用它
        for c in cs:
            a, b, ai, bi = _interval(c)
            if a > lo or (a == lo and not ai):
                lo, lo_inc = a, ai
            if b < hi or (b == hi and not bi):
                hi, hi_inc, cap = b, bi, c
        if len(cs) > 1 and (lo > hi or (lo == hi and not (lo_inc and hi_inc))):
            out.append({
                "severity": "conflict", "condition_ids": [c.id for c in cs],
                "message": f"{METRICS_BY_ID[metric].name} 的要求互相矛盾（"
                           + "；".join(describe(c.metric, c.op, c.value) for c in cs)
                           + "），结果必然是 0 只。",
            })

        floor = s.universe.min_listed_days
        if metric == "listed_days" and (hi < floor or (hi == floor and not hi_inc)):
            out.append({
                "severity": "conflict", "condition_ids": [cap.id],
                "message": f"“{describe(metric, cap.op, cap.value)}”和股票池里的“上市满 {floor} 天”"
                           "不可能同时满足，请把上市时间限制改成 0 天。",
            })

    # 2. 金融行业口径不适用
    names = ds.frame.loc[idx, "industry_name"].dropna()
    fin_share = names.str.contains("|".join(FINANCIAL_INDUSTRY_KEYWORDS)).mean() if len(names) else 0.0
    bad = [c for c in s.conditions if c.metric in NOT_FOR_FINANCIALS]
    if bad and fin_share >= 0.5:
        out.append({
            "severity": "applicability", "condition_ids": [c.id for c in bad],
            "message": "银行、保险、券商的负债率天然很高，也没有毛利率，这些条件对它们不适用。可改用市净率、股息率、ROE。",
        })

    # 3. 概念之间的张力：用真实数据算重叠
    evals = {c.id: evaluate(ds, c, idx) for c in s.conditions}
    concepts = {}
    for c in s.conditions:
        if c.concept_id:
            concepts.setdefault(c.concept_id, []).append(c.id)
    for a, b, msg in TENSIONS:
        if a in concepts and b in concepts:
            pa = _all_pass(evals, concepts[a], idx)
            pb = _all_pass(evals, concepts[b], idx)
            out.append({
                "severity": "tension", "condition_ids": concepts[a] + concepts[b],
                "message": f"{msg}满足“{CONCEPTS_BY_ID[a].label}”{int(pa.sum())} 只，"
                           f"“{CONCEPTS_BY_ID[b].label}”{int(pb.sum())} 只，同时满足 {int((pa & pb).sum())} 只。",
                "detail": {"a": int(pa.sum()), "b": int(pb.sum()), "both": int((pa & pb).sum())},
            })

    # 4. 估值只写了上限：负数也算“低于”
    passed = _all_pass(evals, list(evals), idx) & ~idx.isin(unknown)      # 和结果页的“入选”同一口径
    for metric, means in NEGATIVE_MEANS.items():
        capped = [c for c in s.conditions if c.metric == metric and c.op in ("<", "<=")]
        if not capped or any(float(c.value) <= 0 for c in capped):       # “市盈率 < 0”要的就是亏损公司
            continue
        n = int((passed & (ds.frame.loc[idx, metric] < 0)).sum())
        if n:
            name = METRICS_BY_ID[metric].name
            out.append({
                "severity": "negative", "condition_ids": [c.id for c in capped],
                "message": f"{means}，也算“{describe(metric, capped[0].op, capped[0].value, capped[0].basis)}”。"
                           f"满足全部条件的 {int(passed.sum())} 只里有 {n} 只是这种情况；不想要它们，可以加一条“{name} > 0”。",
                "detail": {"negative": n, "passed": int(passed.sum())},
                "fix": {"metric": metric, "op": ">", "value": 0},
            })

    # 5. 覆盖率
    for c in s.conditions:
        e = evals[c.id]
        cov = float((e.status != "missing").mean()) if len(idx) else 0.0
        if len(idx) and cov < COVERAGE_WARN:
            out.append({
                "severity": "coverage", "condition_ids": [c.id],
                "message": (f"“{describe(c.metric, c.op, c.value, c.basis)}”有 {1 - cov:.0%} 的公司缺数据"
                            + ("或所在行业可比公司不足 5 家" if c.basis == "industry_median" else "")
                            + "，它们会单独列为“数据缺失”。"),
                "detail": {"coverage": round(cov, 4)},
            })
    return out


def _all_pass(evals: dict, ids: list[str], idx: pd.Index) -> pd.Series:
    m = pd.Series(True, index=idx)
    for i in ids:
        m &= evals[i].status == "pass"
    return m


def relax_suggestions(result: dict, s: Strategy, top: int = 2) -> list[dict]:
    """结果太少时：哪一条最卡人、放到多少能多出几只（来自敏感度扫描，不是猜的）。"""
    sugg = []
    for imp in sorted(result["impact"], key=lambda x: -x["removed_adds"]):
        if imp["removed_adds"] <= 0:
            continue
        c = next(c for c in s.conditions if c.id == imp["condition_id"])
        sw = imp.get("sweep") or {}
        best = None
        cur_n = result["counts"]["passed"]
        for p in sw.get("points", []):
            if p["count"] > cur_n and (best is None or abs(p["x"] - sw["current"]) < abs(best["x"] - sw["current"])):
                best = p
        sugg.append({
            "condition_id": c.id, "label": describe(c.metric, c.op, c.value, c.basis),
            "removed_adds": imp["removed_adds"],
            "nearest_relax": best, "sweep_kind": sw.get("kind"),
        })
        if len(sugg) >= top:
            break
    return sugg
