"""大模型的输出逐项和规则核对：只能补规则没认出来的说法，不能改、不能漏、不能凭空多。模型用打桩代替，不联网。"""
from __future__ import annotations

import pytest

from mingshai import llm, parse_llm
from mingshai.compile import compile_strategy
from mingshai.guard import check_strategy
from mingshai.parse_rules import parse
from mingshai.store import load_demo

INDUSTRIES = load_demo().industries


def _item(text, kind, **kw):
    return {"text": text, "kind": kind, "basis": "absolute", "reason": "", **kw}


def _ask_model(monkeypatch, query, *items):
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "complete_json", lambda *a, **k: ({"segments": list(items)}, {"model": "stub"}))
    result = parse_llm.parse(query, INDUSTRIES)
    strategy, _, _ = compile_strategy(query, result.segments)
    return result, strategy, [i for i in check_strategy(strategy) if i["severity"] == "error"]


PE15 = _item("市盈率低于15倍", "explicit", metric="pe_ttm", op="<", value=15)


@pytest.mark.parametrize(("query", "items", "why"), [
    ("不要高股息的，市盈率低于15倍", [_item("高股息", "concept", concept_id="div_high"), PE15], "暂不支持"),          # 否定被丢掉
    ("银行股，市盈率低于15倍", [PE15], "行业"),                                                                  # 漏了行业
    ("不要银行，市盈率低于15倍", [_item("银行", "industry", industry="银行"), PE15], "行业"),                       # 剔除变成保留
    ("大盘股，市盈率低于15倍", [PE15], "股票池"),
    ("剔除北交所，市盈率低于15倍", [PE15], "剔除项"),
    ("市盈率低于15倍", [PE15, _item("市盈率低于15倍", "exclude", metric="bj")], "剔除项"),                          # 凭空多了剔除
    ("市盈率低于15倍", [PE15, _item("市盈率", "industry", industry="银行")], "行业"),
    ("市盈率低于15倍", [PE15, _item("市盈率低于15倍", "concept", concept_id="val_low")], "说法"),
    ("便宜的，市盈率低于15倍", [PE15], "说法"),
])
def test_model_may_not_change_what_rules_can_verify(monkeypatch, query, items, why):
    result, strategy, _ = _ask_model(monkeypatch, query, *items)
    assert result.mode == "rules_fallback" and why in result.fallback_reason, result.fallback_reason
    assert strategy == compile_strategy(query, parse(query, INDUSTRIES))[0]


def test_model_may_fill_in_only_what_rules_cannot_read(monkeypatch):
    query = "护城河深，市盈率低于15倍"
    filled, strategy, errors = _ask_model(monkeypatch, query, _item("护城河深", "concept", concept_id="roe_high"), PE15)
    assert filled.mode == "llm" and not errors
    assert {c.concept_id for c in strategy.conditions} == {"roe_high", None}
    # 大模型一声不吭地略过这几个字：不能当作没说过
    skipped, _, errors = _ask_model(monkeypatch, query, PE15)
    assert skipped.mode == "llm" and [s.text for s in skipped.segments if s.unread] == ["护城河深"]
    assert errors
