"""大模型的输出逐项和规则核对：只能补规则没认出来的说法，不能改、不能漏、不能凭空多。模型用打桩代替，不联网。"""
from __future__ import annotations

import json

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


# ── 放回原句再读一遍：生词解释对了，整句的结构仍由规则把关 ─────────────────

def _rules_items(query):
    """规则已经认出来的部分，模型原样照抄。"""
    out = []
    for s in parse(query, INDUSTRIES):
        if not s.unread:
            lo, hi = s.value if isinstance(s.value, list) else (s.value, None)
            out.append(_item(s.text, s.kind, basis=s.basis, reason=s.reason, concept_id=s.concept_id, option_id=s.option_id, metric=s.metric,
                             op=s.op, value=lo, value_hi=hi, universe_id=s.universe_id, industry=s.industry))
    return out


def _explain(monkeypatch, query, quote, kind, name):
    key = {"concept": "concept_id", "universe": "universe_id"}.get(kind, "industry")
    return _ask_model(monkeypatch, query, *_rules_items(query), _item(quote, kind, **{key: name}))


STRONG, CARS = ("concept", "roe_high"), ("industry", "汽车整车")


@pytest.mark.parametrize(("query", "quote", "meaning"), [
    ("如果护城河深，市盈率低于15倍就行", "护城河深", STRONG),                      # 条件句
    ("如果护城河深，市盈率低于15倍就行", "如果护城河深", STRONG),                  # 连“如果”一起引用也一样
    ("护城河深的话，市盈率低于15倍", "护城河深的话", STRONG),
    ("护城河要是深的话，市盈率低于15倍", "护城河要是深的话", STRONG),              # “要是”夹在中间
    ("护城河深的公司和市盈率低于15倍的公司", "护城河深的公司和", STRONG),          # 两拨公司
    ("护城河深的银行股，市盈率低于15倍的煤炭股", "护城河深", STRONG),              # 各有各的条件
    ("护城河深的也可以，市盈率低于15倍", "护城河深", STRONG),                      # 许可
    ("护城河深的银行股都不要，市盈率低于15倍", "护城河深", STRONG),                # 只剔除一部分
    ("不要护城河深的，市盈率低于15倍", "护城河深", STRONG),                        # 取反
    ("不要护城河深的，市盈率低于15倍", "不要护城河深", STRONG),
    ("市盈率低于15倍，护城河深的不要", "护城河深的不要", STRONG),
    ("没有护城河的公司，市盈率低于15倍", "没有护城河", STRONG),
    ("护城河不深的，市盈率低于15倍", "护城河不深", STRONG),
    ("以前护城河深，市盈率低于15倍", "以前护城河深", STRONG),                      # 说的是过去
    ("护城河深吗，市盈率低于15倍", "护城河深吗", STRONG),                          # 在提问
    ("护城河深、管理层靠谱的公司", "护城河深、管理层靠谱", STRONG),                # 两件事当成一件
    ("不要造车新势力，市盈率低于15倍", "造车新势力", CARS),                        # 剔除读成保留
    ("不要造车新势力，市盈率低于15倍", "不要造车新势力", CARS),
    ("像造车新势力那样的，市盈率低于15倍", "造车新势力", CARS),                    # 举例
    ("分红率超过70%的公司", "分红率超过70%", ("concept", "div_high")),              # 数字不能悄悄丢掉
    ("PEG小于1，市盈率低于15倍", "PEG小于1", ("concept", "val_low")),
    ("市值大于五百亿的银行股", "市值大于五百亿", ("universe", "hs300")),
    ("护城河比同行深的公司", "护城河比同行深", STRONG),                            # 比较
    ("护城河越来越深的公司", "护城河越来越深", STRONG),                            # 趋势
    ("造车新势力，市盈率低于15倍", "造车新势力", ("exclude_industry", "汽车整车")),  # 保留读成剔除
])
def test_a_word_the_model_explains_is_put_back_before_running(monkeypatch, query, quote, meaning):
    result, _, errors = _explain(monkeypatch, query, quote, *meaning)
    assert errors, result


@pytest.mark.parametrize(("query", "quote", "meaning"), [
    ("护城河深，市盈率低于15倍", "护城河深", STRONG),
    ("护城河深的公司，市盈率低于15倍", "护城河深的公司", STRONG),
    ("护城河深的银行股", "护城河深的", STRONG),
    ("有很深的护城河，市盈率低于15倍", "有很深的护城河", STRONG),
    ("最好护城河比较深一点，市盈率低于15倍", "护城河比较深一点", STRONG),
    ("公司要有很强的定价权", "要有很强的定价权", STRONG),
    ("银行股里护城河深的，市盈率低于15倍", "护城河深", STRONG),
    ("跌起来也抗揍的，股息率高于4%", "跌起来也抗揍", ("concept", "px_stable")),
    ("给我来几只业务蒸蒸日上的半导体公司", "业务蒸蒸日上", ("concept", "growth_high")),
    ("只看造车新势力的股票", "造车新势力", CARS),
    ("不锈钢公司，市盈率低于15倍", "不锈钢公司", ("industry", "钢铁")),             # “不锈钢、无人机”里的不是否定
    ("无人机公司，市盈率低于50倍", "无人机", ("industry", "军工装备")),
    ("帮我找点好公司", "好公司", STRONG),
    ("行业里的巨无霸，市盈率低于15倍", "行业里的巨无霸", ("universe", "hs300")),
    ("不要造车新势力，市盈率低于15倍", "造车新势力", ("exclude_industry", "汽车整车")),
    ("不要造车新势力，市盈率低于15倍", "不要造车新势力", ("exclude_industry", "汽车整车")),
    ("造车新势力除外，市盈率低于15倍", "造车新势力", ("exclude_industry", "汽车整车")),
    ("造车新势力除外，市盈率低于15倍", "造车新势力除外", ("exclude_industry", "汽车整车")),
    ("剔除造车新势力，市盈率低于15倍", "剔除造车新势力", ("exclude_industry", "汽车整车")),
])
def test_ordinary_sentences_run_once_the_word_is_explained(monkeypatch, query, quote, meaning):
    result, strategy, errors = _explain(monkeypatch, query, quote, *meaning)
    assert result.mode == "llm" and not errors, (result.fallback_reason, errors)
    kind, name = meaning
    if kind == "concept":
        assert name in {c.concept_id for c in strategy.conditions}
    elif kind == "universe":
        assert strategy.universe.base == name
    else:
        assert INDUSTRIES[name] in (strategy.universe.industries if kind == "industry" else strategy.universe.excluded_industries)


ODD = [None, "", "x", 0, -1, 1.5, True, [], {}, [None], ["x"], {"a": 1}, float("nan"), float("inf"), "10", "很多", [10, 15]]


def test_malformed_model_output_never_breaks_the_page(monkeypatch):
    """缺字段、类型不对、NaN、嵌套几千层：要么退回规则解析，要么拦下，不能报错，也不能执行别的意思。"""
    query = "护城河深，市盈率在10到15倍之间"
    good = [*_rules_items(query), _item("护城河深", "concept", concept_id="roe_high")]
    shapes = [*ODD, *({"segments": good, "clarify": [], "paraphrase": "", key: x} for key in ("segments", "clarify", "paraphrase") for x in ODD)]
    shapes += [{"segments": [*good[:i], {**good[i], key: x}, *good[i + 1:]]} for i in range(len(good)) for key in [*good[i], "value_hi"] for x in ODD]
    texts = [json.dumps(x, ensure_ascii=False) for x in shapes] + ["", "[", "[" * 5000, "NaN", '{"segments": [1e999]}', "你好", "```json\n{}\n```"]
    monkeypatch.setattr(llm, "available", lambda: True)
    released = 0
    for text in texts:
        monkeypatch.setattr(llm, "_call", lambda *a, text=text, **k: (text, {"model": "stub"}))
        result = parse_llm.parse(query, INDUSTRIES)
        json.dumps(result.model_dump(mode="json"), allow_nan=False)
        strategy, _, _ = compile_strategy(query, result.segments)
        if not [i for i in check_strategy(strategy) if i["severity"] == "error"]:
            released += 1
            assert {(c.metric, c.op, str(c.value)) for c in strategy.conditions} == {("pe_ttm", "between", "[10.0, 15.0]"), ("roe_ann", ">=", "15.0")}, text
    assert 0 < released < len(texts) / 2
