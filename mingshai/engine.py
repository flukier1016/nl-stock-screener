"""确定性筛选引擎：只做比较和计数，不调用大模型，不访问网络。

对每只股票、每个条件给出三态结果：

* ``pass``    —— 有数据，满足条件；
* ``fail``    —— 有数据，不满足；同时记录差多少（``gap``，按阈值归一化）；
* ``missing`` —— 数据缺失，或相对阈值的可比样本不足。**缺失不算通过**，单独成组。

在此之上产出：分组（入选 / 差一点 / 被排除 / 数据缺失）、逐条件漏斗、每个条件的
"去掉它会多出几只"、阈值扫描曲线。同一策略 + 同一快照 → 同一个 ``run_id``。
"""
from __future__ import annotations

import operator
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .compile import describe
from .dsl import Condition, Strategy
from .registry import METRICS_BY_ID, MIN_PEERS, UNIVERSES_BY_ID
from .store import Dataset

_CMP = {"<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt}
POSITIVE_ONLY = {"pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"}   # 估值类的中位数只统计正值
SWEEP_POINTS = 21
DIGITS = 6      # 页面最多显示 6 位小数，比较也按 6 位：8.79 − 7.79 在浮点里比 1 小一点点，不能因此判成“不到 1”


@dataclass
class CondEval:
    cond: Condition
    value: pd.Series         # 指标值
    threshold: pd.Series     # 每只股票面对的阈值（between 为下限，hi 另存）
    hi: pd.Series | None
    status: pd.Series        # "pass" / "fail" / "missing"
    gap: pd.Series           # fail 时的归一化差距；其他为 NaN
    basis_value: pd.Series   # 相对阈值时：中位数本身
    peers: pd.Series         # 相对阈值时：可比样本数
    missing_reason: pd.Series


def universe_index(ds: Dataset, s: Strategy) -> tuple[pd.Index, list[dict]]:
    idx, steps, _ = universe_partition(ds, s)
    return idx, steps


def universe_partition(ds: Dataset, s: Strategy) -> tuple[pd.Index, list[dict], dict[str, list[str]]]:
    f = ds.frame
    steps = [{"step": "全部 A 股", "count": int(len(f))}]
    mask = pd.Series(True, index=f.index)
    uncertain = pd.Series(False, index=f.index)
    reasons: dict[str, list[str]] = {}

    def unknown(field, message):
        nonlocal uncertain
        miss = mask & f[field].isna()
        uncertain |= miss
        for code in f.index[miss]:
            reasons.setdefault(code, []).append(message)
    u = UNIVERSES_BY_ID[s.universe.base]
    if u.index_thscode:
        col = {"hs300": "in_hs300", "zz500": "in_zz500", "zz1000": "in_zz1000"}[u.id]
        mask &= f[col].fillna(False).astype(bool)
        steps.append({"step": u.label + " 成分股", "count": int(mask.sum())})
    if s.universe.industries:
        unknown("industry_code", "所属行业缺失，无法判断是否进入指定行业")
        mask &= f["industry_code"].isin(s.universe.industries) | f["industry_code"].isna()
        names = "、".join(sorted(set(f.loc[f["industry_code"].isin(s.universe.industries), "industry_name"])))
        steps.append({"step": f"行业：{names or '（无匹配）'}", "count": int(mask.sum())})
    if s.universe.excluded_industries:
        unknown("industry_code", "所属行业缺失，无法判断是否属于剔除行业")
        mask &= ~f["industry_code"].isin(s.universe.excluded_industries)
        steps.append({"step": "剔除指定行业", "count": int(mask.sum())})
    if s.universe.exclude_st:
        unknown("is_st", "ST 状态缺失，无法判断是否需要剔除")
        mask &= ~f["is_st"].fillna(False).astype(bool)
        steps.append({"step": "剔除 ST、*ST 和退市整理期", "count": int(mask.sum())})
    if s.universe.min_listed_days > 0:
        unknown("listed_days", "上市日期缺失，无法判断上市年限")
        mask &= (f["listed_days"] >= s.universe.min_listed_days) | f["listed_days"].isna()
        steps.append({"step": f"检查上市满 {s.universe.min_listed_days} 天", "count": int(mask.sum()),
                      "unknown": int((mask & uncertain).sum())})
    if s.universe.exclude_bj:
        mask &= f["exchange"] != "BJ"
        steps.append({"step": "剔除北交所", "count": int(mask.sum())})
    return f.index[mask], steps, {c: why for c, why in reasons.items() if mask.at[c]}


def delisting(name) -> bool:
    """风险标记有两种：带 ST 的，和已经进入退市整理期的（“某某退”）。两种说法不能混。"""
    return "退" in str(name or "") and "ST" not in str(name).upper()


def universe_checks(ds: Dataset, s: Strategy, code: str) -> list[tuple[str, str]]:
    """逐项说明一只股票的股票池资格：[(pass / fail / missing, 说明)]。和 universe_partition 用同一组规则。"""
    r, u, spec = ds.frame.loc[code], UNIVERSES_BY_ID[s.universe.base], s.universe
    out: list[tuple[str, str]] = []
    if u.index_thscode:
        member = r.get(f"in_{u.id}")
        ok = not pd.isna(member) and bool(member)
        out.append(("pass", f"是{u.label}成分股") if ok else ("fail", f"不是{u.label}成分股"))
    ind, name = r.get("industry_code"), r.get("industry_name")
    if spec.industries or spec.excluded_industries:
        if pd.isna(ind):
            out.append(("missing", "所属行业缺失，无法判断是否符合行业要求"))
        else:
            if spec.industries:
                ok = ind in spec.industries
                out.append(("pass", f"所属行业「{name}」在所选行业内") if ok else ("fail", f"所属行业是「{name}」，不在所选行业内"))
            if spec.excluded_industries:
                ok = ind not in spec.excluded_industries
                out.append(("pass", f"所属行业「{name}」不在剔除之列") if ok else ("fail", f"所属行业「{name}」已被你剔除"))
    if spec.exclude_st:
        st = r.get("is_st")
        out.append(("missing", "ST 状态缺失，无法判断是否需要剔除") if pd.isna(st)
                   else ("fail", "已进入退市整理期，默认剔除" if delisting(r.get("name")) else "带 ST 标记，默认剔除") if bool(st)
                   else ("pass", "不带 ST 标记"))
    if spec.min_listed_days > 0:
        days = r.get("listed_days")
        out.append(("missing", "上市日期缺失，无法判断上市年限") if pd.isna(days)
                   else ("pass", f"上市 {int(days)} 天，满 {spec.min_listed_days} 天") if days >= spec.min_listed_days
                   else ("fail", f"上市 {int(days)} 天，不满 {spec.min_listed_days} 天"))
    if spec.exclude_bj:
        out.append(("fail", "北交所股票，已按设置剔除") if r.get("exchange") == "BJ" else ("pass", "不是北交所股票"))
    return out


def _peer_pool(ds: Dataset, metric: str) -> pd.Series:
    """相对阈值的参照池：全市场非 ST 公司的有效值（估值类只取正值）。不随股票池变化。"""
    f = ds.frame
    v = f[metric].where(~f["is_st"].fillna(False).astype(bool))
    if metric in POSITIVE_ONLY:
        v = v.where(v > 0)
    return v


def _relative_basis(ds: Dataset, c: Condition, idx: pd.Index) -> tuple[pd.Series, pd.Series]:
    pool = _peer_pool(ds, c.metric)
    if c.basis == "market_median":
        n = int(pool.notna().sum())
        med = float(pool.median()) if n >= MIN_PEERS else np.nan
        return pd.Series(med, index=idx), pd.Series(n, index=idx)
    ind = ds.frame["industry_code"]
    grp = pool.groupby(ind)
    med = grp.median()
    cnt = grp.count()
    m = ind.loc[idx].map(med)
    n = ind.loc[idx].map(cnt).fillna(0).astype(int)
    m = m.where(n >= MIN_PEERS)
    return m, n


def _meets(op: str, v: pd.Series, thr, hi=None) -> pd.Series:
    """判定和敏感度曲线共用这一处：两边的数都要先取整到 DIGITS 位，否则曲线和入选只数对不上。"""
    return (v >= thr) & (v <= hi) if op == "between" else _CMP[op](v, thr)


def evaluate(ds: Dataset, c: Condition, idx: pd.Index) -> CondEval:
    v = ds.frame.loc[idx, c.metric].astype(float).round(DIGITS)
    hi = None
    basis_value = pd.Series(np.nan, index=idx)
    peers = pd.Series(np.nan, index=idx)
    reason = pd.Series("", index=idx, dtype=object)
    if c.basis == "absolute":
        if c.op == "between":
            thr = pd.Series(round(float(c.value[0]), DIGITS), index=idx)
            hi = pd.Series(round(float(c.value[1]), DIGITS), index=idx)
        else:
            thr = pd.Series(round(float(c.value), DIGITS), index=idx)
    else:
        basis_value, peers = _relative_basis(ds, c, idx)
        thr = (basis_value * float(c.value)).round(DIGITS)
    missing = v.isna() | thr.isna()
    reason[v.isna()] = "该指标数据缺失"
    reason[v.notna() & thr.isna()] = f"可比公司不足 {MIN_PEERS} 家，无法计算中位数"
    ok = _meets(c.op, v, thr, hi)
    status = pd.Series(np.where(missing, "missing", np.where(ok, "pass", "fail")), index=idx)
    gap = _gap(c, v, thr, hi, ds)
    gap[status != "fail"] = np.nan
    return CondEval(c, v, thr, hi, status, gap, basis_value, peers, reason)


def _gap(c: Condition, v: pd.Series, thr: pd.Series, hi: pd.Series | None, ds: Dataset) -> pd.Series:
    """不满足时差多少：差额 ÷ 尺度。尺度=|阈值|；阈值为 0 时用该指标全市场四分位距的 1/4。"""
    col = ds.frame[c.metric]
    iqr = float(col.quantile(0.75) - col.quantile(0.25)) if col.notna().sum() > 8 else 1.0
    fallback = max(iqr / 4, 1e-9)
    if c.op in ("<=", "<"):
        short = v - thr
        scale = thr.abs().where(thr.abs() > 1e-9, fallback)
    elif c.op in (">=", ">"):
        short = thr - v
        scale = thr.abs().where(thr.abs() > 1e-9, fallback)
    else:
        below, above = thr - v, v - hi
        short = pd.concat([below, above], axis=1).max(axis=1)
        width = (hi - thr).abs()
        scale = width.where(width > 1e-9, fallback)
    return (short / scale).clip(lower=0)


def run(ds: Dataset, s: Strategy) -> dict:
    idx, uni_steps, universe_missing = universe_partition(ds, s)
    eligible = pd.Series(~idx.isin(universe_missing), index=idx)
    evals = [evaluate(ds, c, idx) for c in s.conditions]
    n = len(idx)
    if evals:
        st = pd.DataFrame({e.cond.id: e.status for e in evals}, index=idx)
        n_fail = (st == "fail").sum(axis=1)
        n_miss = (st == "missing").sum(axis=1)
        gaps = pd.DataFrame({e.cond.id: e.gap for e in evals}, index=idx)
        worst_gap = gaps.max(axis=1)
    else:
        st = pd.DataFrame(index=idx)
        n_fail = n_miss = pd.Series(0, index=idx)
        worst_gap = pd.Series(np.nan, index=idx)
    tol = s.near_miss_tolerance
    category = pd.Series("excluded", index=idx, dtype=object)
    category[(n_fail == 0) & (n_miss == 0)] = "passed"
    category[(n_fail == 0) & (n_miss > 0)] = "missing"
    category[(n_fail == 1) & (n_miss == 0) & (worst_gap <= tol)] = "near_miss"
    category[~eligible] = "missing"

    funnel, alive = [], eligible.copy()
    for e in evals:
        alive &= e.status == "pass"
        funnel.append({"condition_id": e.cond.id, "label": describe(e.cond.metric, e.cond.op, e.cond.value, e.cond.basis),
                       "count": int(alive.sum()),
                       "fail": int((e.status == "fail").sum()), "missing": int((e.status == "missing").sum()),
                       "pass": int((e.status == "pass").sum())})

    passed_idx = idx[category == "passed"]
    impact = []
    for e in evals:
        others = eligible.copy()
        for o in evals:
            if o is not e:
                others &= o.status == "pass"
        added = idx[others & (e.status != "pass")]
        impact.append({
            "condition_id": e.cond.id, "removed_adds": int(len(added)),
            "added_examples": _names(ds, added[:8]),
            "sweep": _sweep(ds, e, others),
            "coverage": round(float((e.status != "missing").mean()), 4) if n else 0.0,
        })

    # 按位置取 numpy 数组拼行，避免逐行 .loc（全市场 5,000+ 只时快一个数量级）
    names = ds.frame.loc[idx, "name"].to_numpy()
    inds = ds.frame.loc[idx, "industry_name"].to_numpy()
    cats = category.to_numpy()
    wg = worst_gap.to_numpy(dtype=float)
    cols = [(e.cond.id, e.value.to_numpy(dtype=float), e.threshold.to_numpy(dtype=float),
             None if e.hi is None else e.hi.to_numpy(dtype=float), e.status.to_numpy(),
             e.gap.to_numpy(dtype=float)) for e in evals]
    rows = []
    for k, code in enumerate(idx):
        conds = {cid: {"value": _f(v[k]), "threshold": _f(t[k]), "hi": None if h is None else _f(h[k]),
                       "status": st_[k], "gap": _f(g[k])} for cid, v, t, h, st_, g in cols}
        rows.append({
            "thscode": code, "name": names[k], "industry": inds[k] if isinstance(inds[k], str) else None,
            "category": cats[k], "conds": conds,
            "universe_missing": universe_missing.get(code, []),
            "fails": [cid for cid, *_, st_, _g in cols if st_[k] == "fail"],
            "missing": [cid for cid, *_, st_, _g in cols if st_[k] == "missing"],
            "worst_gap": _f(wg[k]), "halted": ds.halted_since(code),
        })
    counts = {k: int((category == k).sum()) for k in ("passed", "near_miss", "excluded", "missing")}
    fail_dist = {e.cond.id: int((e.status == "fail").sum()) for e in evals}
    return {
        "run_id": s.fingerprint(ds.snapshot_id), "snapshot_id": ds.snapshot_id, "data_mode": ds.mode,
        "universe_steps": uni_steps, "universe_count": n, "counts": counts,
        "funnel": funnel, "impact": impact, "fail_distribution": fail_dist,
        "rows": rows, "passed": [r["thscode"] for r in rows if r["category"] == "passed"],
        "evals": evals, "_index": idx, "passed_index": passed_idx,
        "universe_unknown_count": len(universe_missing),
    }


def _sweep(ds: Dataset, e: CondEval, others: pd.Series) -> dict | None:
    """把这个条件的阈值换成一串候选值，其他条件不变，各能筛出几只。"""
    c = e.cond
    v = e.value
    if c.basis != "absolute":
        grid = np.unique(np.r_[np.round(np.linspace(0.5, 1.5, 11), 2), float(c.value)])
        pts = [{"x": float(g), "count": int((others & _meets(c.op, v, (e.basis_value * g).round(DIGITS))).sum())} for g in grid]
        return {"kind": "multiplier", "current": float(c.value), "points": pts,
                "x_label": "相对中位数的倍数"}
    valid = v.dropna()
    if len(valid) < 5:
        return None
    lo_q, hi_q = valid.quantile(0.03), valid.quantile(0.97)
    cur = float(c.value[1] if c.op == "between" else c.value)
    grid = np.unique(np.r_[np.round(np.linspace(lo_q, hi_q, SWEEP_POINTS), 4), round(cur, DIGITS)])
    pts = []
    for g in grid:
        ok = _meets(c.op, v, e.threshold, g) if c.op == "between" else _meets(c.op, v, g)
        pts.append({"x": float(g), "count": int((others & ok).sum())})
    m = METRICS_BY_ID[c.metric]
    return {"kind": "absolute", "current": cur, "points": pts,
            "x_label": f"{m.name}{'上限' if c.op == 'between' else ''}（{m.unit}）"}


def _names(ds: Dataset, idx: pd.Index) -> list[dict]:
    return [{"thscode": c, "name": ds.frame.at[c, "name"]} for c in idx]


def _f(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(x) else round(x, DIGITS)  # 页面靠这几位小数区分“14.99996”和“15”
