"""大模型的输出逐项和规则核对：只能补规则没认出来的说法，不能改、不能漏、不能凭空多。模型用打桩代替，不联网。"""
from __future__ import annotations

import pytest

from mingshai import llm, parse_llm
from mingshai.compile import compile_strategy
from mingshai.dsl import Segment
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


NP50 = _item("净利润增速高于50%", "explicit", metric="np_yoy", op=">", value=50)
BANK, SMALL = _item("银行股", "industry", industry="银行"), _item("小盘股", "universe", universe_id="zz1000")


@pytest.mark.parametrize(("query", "items"), [
    ("市盈率低于15倍的话，净利润增速高于50%", [PE15, NP50]),                      # 条件句
    ("市盈率低于15倍，小盘股也可以", [PE15, SMALL]),                             # 许可
    ("市盈率低于15倍的公司和银行股", [PE15, BANK]),                              # 两拨股票
    ("市盈率低于15倍的银行股不要，净利润增速高于50%", [PE15, BANK, NP50]),       # 只剔除一部分
    ("银行股净利润增速高于50%，其他行业市盈率低于15倍", [BANK, NP50, PE15]),     # 各有各的条件
    ("这些股票里市盈率低于15倍的", [PE15]),                                      # 看不见的名单
])
def test_model_may_not_run_what_the_words_in_between_ruled_out(monkeypatch, query, items):
    """夹在要求中间的字改变了意思，规则已经拦下；模型把每条要求都读对了也不能照字面放行。"""
    result, _, errors = _ask_model(monkeypatch, query, *items)
    assert errors and result.mode == "rules_fallback" and "暂不支持" in result.fallback_reason, (result.mode, result.fallback_reason)


def test_model_may_fill_in_only_what_rules_cannot_read(monkeypatch):
    query = "护城河深，市盈率低于15倍"
    filled, strategy, errors = _ask_model(monkeypatch, query, _item("护城河深", "concept", concept_id="roe_high"), PE15)
    assert filled.mode == "llm" and not errors
    assert {c.concept_id for c in strategy.conditions} == {"roe_high", None}
    # 大模型一声不吭地略过这几个字：不能当作没说过
    skipped, _, errors = _ask_model(monkeypatch, query, PE15)
    assert skipped.mode == "llm" and [s.text for s in skipped.segments if s.unread] == ["护城河深"]
    assert errors


MOAT = "护城河深，市盈率低于15倍"
BIG = _item(MOAT, "explicit", metric="pe_ttm", op="<", value=15)            # 引文填成整句话


@pytest.mark.parametrize("extra", [
    _item(MOAT, "industry", industry="银行"),
    _item("护城河深，市盈率", "industry", industry="银行"),
    _item(MOAT, "concept", concept_id="div_high"),
    _item(MOAT, "universe", universe_id="hs300"),
    _item("护城河深", "exclude", metric="st"),                              # 默认就剔除 ST，等于什么都没解释
    _item("护城河深", "exclude", metric="bj"),
    _item("护城河深", "explicit", metric="roe_ann", op=">", value=15),        # 数字不是用户写的
])
def test_long_quotes_and_no_op_items_cannot_explain_away_unread_words(monkeypatch, extra):
    result, strategy, errors = _ask_model(monkeypatch, MOAT, PE15, extra)
    assert result.mode == "rules_fallback" and errors, result
    assert strategy == compile_strategy(MOAT, parse(MOAT, INDUSTRIES))[0]


def test_quoting_the_whole_sentence_does_not_count_as_reading_it(monkeypatch):
    result, _, errors = _ask_model(monkeypatch, MOAT, BIG)
    assert [s.text for s in result.segments if s.unread] == ["护城河深"] and errors


def test_model_cannot_swap_the_reading_the_wording_asked_for(monkeypatch):
    query = "比同行便宜"
    result, strategy, _ = _ask_model(monkeypatch, query, _item(query, "concept", concept_id="val_low", option_id="pe15"))
    assert result.mode == "rules_fallback" and "口径" in result.fallback_reason
    assert {c.basis for c in strategy.conditions} == {"absolute", "industry_median"}
    # 用户没有指明用哪种口径时，模型可以换一个方案，页面会写明理由
    result, _, errors = _ask_model(monkeypatch, "估值合理", _item("估值合理", "concept", concept_id="val_fair", option_id="abs_pe"))
    assert result.mode == "llm" and not errors


def test_one_rejected_item_blocks_the_sentence_and_literals_are_still_checked(monkeypatch):
    broken = _item("护城河深", "concept", concept_id="moat")
    result, strategy, errors = _ask_model(monkeypatch, MOAT, PE15, broken)
    assert result.mode == "llm" and result.blocked and errors and strategy.intent_issues
    for changed in (_item("市盈率低于15倍", "explicit", metric="pe_ttm", op="<", value=50), _item("市盈率低于15倍", "explicit", metric="pb_mrq", op="<", value=15)):
        assert _ask_model(monkeypatch, MOAT, changed, broken)[0].mode == "rules_fallback"
    result, _, _ = _ask_model(monkeypatch, "不要银行，护城河深", broken)
    assert result.mode == "rules_fallback" and "行业排除" in result.fallback_reason


def test_rule_segments_rejected_by_the_guard_stay_visible(monkeypatch):
    bad = Segment(text="市盈率低于15倍", kind="explicit", metric="没有这个指标", op="<", value=15)
    monkeypatch.setattr(parse_llm, "rule_read", lambda q, i: parse_llm.Reading(text=q, segments=[bad], known=[True] * len(q)))
    monkeypatch.setattr(llm, "available", lambda: False)
    result = parse_llm.parse("市盈率低于15倍", INDUSTRIES)
    assert [s.kind for s in result.segments] == ["unsupported"] and result.segments[0].reason


@pytest.mark.parametrize(("query", "text", "name"), [("相对保险的股票，市盈率低于15倍", "相对保险", "保险"), ("相对保险的股票，市盈率低于15倍", "保险的股票", "保险")])
def test_model_may_not_turn_an_ordinary_word_into_an_industry(monkeypatch, query, text, name):
    """“相对保险”说的是稳妥。规则看见了“保险”却没当行业，大模型也不能把它当行业。"""
    result, strategy, errors = _ask_model(monkeypatch, query, _item(text, "industry", industry=name), PE15)
    assert result.mode == "rules_fallback" and errors and not strategy.universe.industries
