"""从一句话到一份名单，整条链路对一遍。

名单在这里另算一份：拿人工标注的条件，用最笨的办法逐只股票判断，不碰解析、编译和引擎的代码。
两边逐句比，任何一步错了（读错、漏条件、比较方向、缺失当通过、行业中位数算法）名单都会对不上。
"""
from __future__ import annotations

import json
import math
import statistics
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mingshai.app import app
from mingshai.registry import CONCEPTS_BY_ID
from mingshai.store import load_demo

ROOT = Path(__file__).resolve().parents[1]
FILES = [ROOT / "eval" / "intent_cases.json", ROOT / "eval" / "natural_cases.json", *sorted((ROOT / "eval" / "blind").glob("set*.json"))]
CASES = [c for f in FILES for c in json.loads(f.read_text(encoding="utf-8"))["cases"] if "run" in c and not c.get("known_gap")]
ROWS = load_demo().frame.reset_index(names="code").to_dict("records")
VALUATION = {"pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"}


def number(value) -> float | None:
    return None if value is None or isinstance(value, float) and math.isnan(value) else float(value)


def median(metric: str, industry: str | None) -> float | None:
    """非 ST 公司的中位数；估值只看正值，不足 5 家不算。"""
    pool = [number(r[metric]) for r in ROWS if not r["is_st"] and industry in (None, r["industry_code"])]
    pool = [v for v in pool if v is not None and (v > 0 or metric not in VALUATION)]
    return statistics.median(pool) if len(pool) >= 5 else None


def meets(row: dict, metric: str, op: str, value, basis: str = "absolute") -> bool:
    have = number(row[metric])
    if have is None:
        return False
    if op == "between":
        return value[0] <= round(have, 6) <= value[1]
    if basis != "absolute":
        middle = median(metric, row["industry_code"] if basis == "industry_median" else None)
        if middle is None:
            return False
        value = round(middle * value, 6)
    have = round(have, 6)
    return {"<": have < value, "<=": have <= value, ">": have > value, ">=": have >= value}[op]


def by_hand(run: dict) -> list[str]:
    conditions = [tuple(c) for c in run.get("conditions", [])]
    for ref in run.get("concepts", []):
        concept, _, option = ref.partition(":")
        chosen = CONCEPTS_BY_ID[concept].option(option) if option else CONCEPTS_BY_ID[concept].default_option
        conditions += [(t.metric, t.op, t.value, t.basis) for t in chosen.conds]
    pool, only, never = run.get("universe", "all_a"), run.get("industries"), run.get("excluded_industries", [])
    days = run.get("min_listed_days", 365)
    return sorted(
        r["code"] for r in ROWS
        if (pool == "all_a" or r[f"in_{pool}"]) and (not only or r["industry_name"] in only)
        and (not never or isinstance(r["industry_name"], str) and r["industry_name"] not in never)
        and not r["is_st"] and (not days or (number(r["listed_days"]) or 0) >= days) and not (run.get("exclude_bj") and r["exchange"] == "BJ")
        and all(meets(r, *c) for c in conditions))


@pytest.mark.parametrize("case", CASES[::11], ids=lambda c: c["id"])
def test_the_list_is_what_the_sentence_asked_for(case):
    api = TestClient(app, headers={"X-Data-Mode": "demo"})
    strategy = api.post("/api/parse", json={"query": case["q"]}).json()["strategy"]
    result = api.post("/api/screen", json={"strategy": strategy}).json()
    assert sorted(r["c"] for r in result["rows"] if r["k"] == "passed") == by_hand(case["run"]), case["q"]
