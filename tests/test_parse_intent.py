"""规则解析的性质测试：不靠一条条例句，而是检查“换个说法结果不变”“加个否定绝不反着执行”“没有字被悄悄丢掉”。"""
from __future__ import annotations

import random
import re

import pytest

from mingshai import industries
from mingshai import lexicon as lx
from mingshai.compile import compile_strategy
from mingshai.guard import check_segment, check_strategy
from mingshai.parse_rules import parse
from mingshai.registry import CONCEPTS
from mingshai.store import load_demo

DS = load_demo()
INDUSTRIES = DS.industries
NAMES = {code: name for name, code in INDUSTRIES.items()}


def understand(query: str) -> tuple[dict | None, list[str]]:
    """(执行时真正生效的内容, 拦截原因代码)；被拦下时第一项为 None。"""
    segs = [s for s, err in (check_segment(s, DS.industries) for s in parse(query, DS.industries)) if s and not err]
    strategy, _, _ = compile_strategy(query, segs)
    codes = [i.get("code") or "invalid" for i in check_strategy(strategy, set(NAMES)) if i["severity"] == "error"]
    if codes:
        return None, codes
    u = strategy.universe
    return {"conditions": sorted((c.metric, c.op, str(c.value), c.basis) for c in strategy.conditions),
            "universe": u.base, "industries": sorted(NAMES[c] for c in u.industries),
            "excluded": sorted(NAMES[c] for c in u.excluded_industries), "bj": u.exclude_bj, "days": u.min_listed_days}, []


# 每条都能单独执行，彼此不冲突，可以任意拼接
CLAUSES = ["市盈率低于15倍", "股息率不低于3%", "ROE大于12%", "营收增速超过10%", "负债率在20%到60%之间", "近60日涨幅不超过25%",
           "日均成交额大于5000万", "上市超过3年", "现金流好", "走势相对稳定", "不要ST", "剔除钢铁和煤炭", "沪深300成分股"]


def merged(parts: list[str]) -> dict:
    got = [understand(p)[0] for p in parts]
    assert all(got), parts
    return {"conditions": sorted({c for g in got for c in g["conditions"]}),
            "universe": next((g["universe"] for g in got if g["universe"] != "all_a"), "all_a"),
            "industries": sorted({i for g in got for i in g["industries"]}),
            "excluded": sorted({i for g in got for i in g["excluded"]}),
            "bj": any(g["bj"] for g in got), "days": max(g["days"] for g in got)}


@pytest.mark.parametrize("sep", ["，", "、", "；", " ", "，并且", "，同时", "，而且", "，还要", "\n", "。"])
def test_joining_clauses_keeps_every_condition(sep):
    rng = random.Random(7)
    for _ in range(40):
        parts = rng.sample(CLAUSES, 3)
        if sep == "、":                                       # “剔除钢铁、沪深300成分股”分不清后一项要不要，另有测试；这里把剔除项放在最后
            parts.sort(key=lambda p: p.startswith(("不要", "剔除")))
        got, codes = understand(sep.join(parts))
        assert got == merged(parts), (sep.join(parts), codes)


# ── 按类拦住误读 ──────────────────────────────────────────────────
# 每一类都换几种搭配，不只测当初发现问题的那一句
UNWANTED = ["市盈率高于50倍的", "负债率高于70%的公司", "市盈率为负的", "近一年跌幅超过50%的", "营收下降的", "小盘股", "强势股", "高股息"]


@pytest.mark.parametrize("item", UNWANTED)
@pytest.mark.parametrize("shape", ["剔除ST、{}，股息率大于3%", "不要银行、{}，股息率大于3%", "剔除ST、新股、{}，股息率大于3%", "剔除银行，以及{}，股息率大于3%",
                                   "{}和银行股都不要，股息率大于3%", "{}、ST股都剔除，股息率大于3%"])
def test_what_sits_in_an_exclusion_list_never_becomes_a_requirement(shape, item):
    got, _ = understand(shape.format(item))
    assert got is None, shape.format(item)


@pytest.mark.parametrize("item", ["市盈率低于15倍", "股息率不低于3%", "现金流好", "走势相对稳定"])
def test_a_plain_requirement_after_an_exclusion_list_still_runs(item):
    assert understand(f"不要ST、{item}")[0] == understand(item)[0]


@pytest.mark.parametrize("q", ["银行，证券，保险都不要", "银行、证券，保险全都不要", "剔除银行，证券，保险", "剔除银行、证券，还有保险", "剔除银行；证券；保险",
                               "除了银行，证券，还有保险也不要", "不要银行，以及证券、保险", "银行证券保险一律不要"])
def test_every_listed_industry_is_excluded(q):
    assert understand(q + "，市盈率低于15倍")[0] == merged(["不要银行", "不要证券", "不要保险", "市盈率低于15倍"]), q


ASKED_OF = ["市盈率{}低于15倍", "股息率{}高于5%", "近一年涨幅{}超过20%", "毛利率{}达到50%"]


@pytest.mark.parametrize("ask", ["有没有", "能不能", "可不可以", "应不应该", "能否"])
@pytest.mark.parametrize("cond", ASKED_OF)
def test_a_question_never_flips_the_comparison(ask, cond):
    assert understand(cond.format(ask))[0] == understand(cond.format(""))[0], cond.format(ask)


@pytest.mark.parametrize("ask", ["是不是", "是否"])
@pytest.mark.parametrize("cond", ASKED_OF)
def test_asking_whether_it_is_so_is_not_a_requirement(ask, cond):
    """“市盈率是不是低于 15 倍”问的是现状。不能读反，也不能当成要求执行，要停下来问。"""
    query = cond.format(ask)
    reasons = [s.reason or "" for s in parse(query, INDUSTRIES)]
    assert understand(query)[0] is None and any("提问" in r for r in reasons), (query, reasons)


@pytest.mark.parametrize("q", ["是不是银行股", "请问是不是银行股", "是不是金融股", "是不是北交所",
                               "是不是亏损股", "是不是ST", "是不是次新股", "是不是银行股，市盈率低于15倍"])
def test_asking_whether_it_belongs_is_not_an_exclusion(q):
    """“是不是银行股”里的“不是”不是剔除。问的是现状，要停下来问，不能读成不要银行。"""
    reasons = [s.reason or "" for s in parse(q, INDUSTRIES)]
    assert understand(q)[0] is None and any("提问" in r for r in reasons), (q, reasons)


def test_plain_negation_still_excludes_after_whether_questions():
    assert understand("不是银行股")[0] == understand("不要银行股")[0]


@pytest.mark.parametrize("q", ["不要银行股这类，煤炭股", "不要银行股这些，煤炭股"])
def test_a_closed_exclusion_list_does_not_swallow_the_next_industry(q):
    assert understand(q)[0] is None, q


@pytest.mark.parametrize("bare,cond", [("近一年上涨", ("ret_250d", ">", "0.0", "absolute")), ("近一年没涨", ("ret_250d", "<=", "0.0", "absolute")), ("近一个月下跌", ("ret_20d", "<", "0.0", "absolute")),
                                       ("营收增长", ("rev_yoy", ">", "0.0", "absolute")), ("净利润下降", ("np_yoy", "<", "0.0", "absolute")), ("营收下滑", ("rev_yoy", "<", "0.0", "absolute"))])
@pytest.mark.parametrize("sep", ["、", "，", "，并且", " "])
@pytest.mark.parametrize("nxt", ["股息率大于3%", "市盈率低于20倍", "毛利率大于30%"])
def test_a_bare_rise_or_fall_never_borrows_the_next_number(bare, cond, sep, nxt):
    got, codes = understand(f"{bare}{sep}{nxt}")
    assert got and set(got["conditions"]) == {cond, *understand(nxt)[0]["conditions"]}, (bare, sep, nxt, codes)


@pytest.mark.parametrize("n", ["两三", "七八", "三五", "十几", "二十多", "20多", "二十来", "三十余"])
@pytest.mark.parametrize("cond", ["市盈率低于{}倍", "股息率高于{}个点", "上市超过{}年", "近一年涨幅超过{}%", "日均成交额大于{}亿"])
def test_rough_numbers_are_never_read_as_exact(n, cond):
    assert understand(cond.format(n))[0] is None, cond.format(n)


@pytest.mark.parametrize("q", ["12月涨幅超过10%", "3月以来涨幅大于10%", "前三个月涨幅大于10%", "近三个月年化收益率大于20%", "近20日累计成交额大于20亿", "近20日成交额大于20亿",
                               "近60日平均涨幅大于10%", "市盈率从未超过20倍", "上市以来股息率大于3%", "分红一直很高", "将来业绩好转的公司", "会高增长的公司"])
def test_other_periods_and_ways_of_counting_are_not_replaced(q):
    assert understand(q)[0] is None, q


@pytest.mark.parametrize("a,b", [("银行", "白酒"), ("金融", "煤炭"), ("家电", "半导体")])
@pytest.mark.parametrize("shape", ["{}股市盈率低于8倍，{}股市盈率低于25倍", "市盈率低于15倍的{}股和股息率高于5%的{}股", "{}，市盈率低于8倍，{}，市净率低于1倍"])
def test_conditions_written_per_industry_are_not_merged(shape, a, b):
    assert understand(shape.format(a, b))[0] is None, shape.format(a, b)


@pytest.mark.parametrize("q", ["银行股，市盈率低于8倍，其余行业市盈率低于20倍", "股息率大于3%，其中银行股市盈率低于8倍", "不只看银行，市盈率低于15倍", "不光银行，市盈率低于15倍", "不只沪深300，市盈率低于15倍",
                               "行业市盈率低于20倍", "板块近一年涨幅大于20%", "组合股息率大于4%", "相对沪深300近一年涨幅超过10%", "大盘近一年涨幅大于20%", "市盈率低于15倍还是市净率低于1倍",
                               "高股息还是低估值", "高股息，低估值，都可以", "市盈率可以高于30倍", "PE/净利润增速小于1", "ROE/PB大于10", "股息率大于3%且稳定", "ROE高且稳定", "稳定成长股"])
def test_words_that_change_scope_or_logic_stop_the_run(q):
    assert understand(q)[0] is None, q


def test_respectively_follows_the_written_order():
    assert set(understand("净利润和营收增速分别超过20%和10%")[0]["conditions"]) == {("np_yoy", ">", "20.0", "absolute"), ("rev_yoy", ">", "10.0", "absolute")}


def test_a_spelled_out_concept_uses_the_written_number():
    for q in ("低估值（市盈率低于20倍）", "市盈率低于20倍（低估值）", "低估值，也就是市盈率低于20倍"):
        assert understand(q)[0] == understand("市盈率低于20倍")[0], q


def test_order_of_clauses_does_not_matter():
    rng = random.Random(11)
    for _ in range(60):
        parts = rng.sample(CLAUSES, 4)
        shuffled = rng.sample(parts, 4)
        assert understand("，".join(parts)) == understand("，".join(shuffled)), (parts, shuffled)


@pytest.mark.parametrize("wrap", ["帮我找{}的股票", "请问有哪些{}的公司？", "想要{}的，谢谢", "筛选一下{}的标的吧", "我想找一些{}的个股"])
def test_polite_wrapping_changes_nothing(wrap):
    for clause in CLAUSES:
        assert understand(wrap.format(clause)) == understand(clause), wrap.format(clause)


@pytest.mark.parametrize("a,b", [
    ("市盈率低于15倍", "PE<15"), ("市盈率低于15倍", "ＰＥ低于１５倍"), ("市盈率低于15倍", "市盈率低于十五倍"), ("市盈率低于15倍", "低于15倍的市盈率"),
    ("市盈率低于15倍", "市盈率小于15"), ("市盈率低于15倍", "市盈率要低于15倍"), ("股息率3%以上", "股息率不低于百分之三"), ("股息率3%以上", "股息率至少3个点"),
    ("股息率3%以上", "3%以上的股息率"), ("ROE在10%到20%之间", "ROE介于10%和20%之间"), ("ROE在10%到20%之间", "净资产收益率10%-20%"),
    ("日均成交额大于5000万", "日均成交额大于0.5亿"), ("日均成交额大于5000万", "近20日日均成交额超过五千万元"),
    ("近一年涨幅大于20%", "近250个交易日涨幅大于20%"), ("近3个月跌幅大于20%", "近60日涨幅小于-20%"), ("上市满3年", "上市1095天以上"),
    ("营收和净利润增速都超过20%", "营收增速超过20%，净利润增速超过20%"), ("PE和PB都低于行业中位数", "PE低于行业中位数，PB低于同行中位数"),
    ("不要银行", "剔除银行股"), ("不要银行", "银行除外"), ("不要银行", "非银行"), ("不要银行", "把银行去掉"), ("不要银行", "除了银行以外的"),
    ("净利润翻倍", "净利润同比增长100%以上"), ("负债率不到一半", "负债率低于50%"), ("毛利率三成以上", "毛利率不低于30%"),
])
def test_equivalent_wordings_mean_the_same(a, b):
    left, right = understand(a), understand(b)
    assert left[0] and left == right


# ── 否定：绝不能反着执行 ──────────────────────────────────────────────
CONCEPT_WORDS = [s for c in CONCEPTS for s in c.synonyms]


@pytest.mark.parametrize("neg", ["不要{}", "剔除{}的", "不是{}", "非{}", "没有{}", "别选{}的", "排除{}", "{}的不要", "{}的除外", "不{}", "不太{}", "不够{}"])
def test_negated_concept_never_runs_as_the_concept(neg):
    for word in CONCEPT_WORDS:
        assert understand(neg.format(word))[0] is None, neg.format(word)       # 模糊说法不替用户取反，一律拦下来问


@pytest.mark.parametrize("neg", ["不要{}", "剔除{}股", "不是{}", "非{}股", "别选{}", "不碰{}", "不含{}", "{}除外", "除{}外", "除了{}", "{}不要", "{}以外", "把{}剔除", "避开{}", "过滤掉{}"])
def test_negated_industry_is_always_excluded(neg):
    for name in DS.industries:
        got, codes = understand(neg.format(name) + "，股息率高于3%")
        assert got and got["excluded"] == [name] and not got["industries"], (neg.format(name), codes, got)


@pytest.mark.parametrize("neg", ["不要{}的", "剔除{}的", "不是{}的", "{}的不要", "排除{}的公司"])
def test_negated_numbers_are_blocked(neg):
    for clause in ("市盈率低于15倍", "股息率3%以上", "ROE在10%到20%之间", "近60日涨幅大于10%", "日均成交额大于1亿"):
        assert understand(neg.format(clause))[0] is None, neg.format(clause)


# ── 没有字被悄悄丢掉 ──────────────────────────────────────────────────
JUNK = ["有护城河", "9", "三", "创业板", "估值分位", "龙头", "靠谱", "更", "最", "市值100亿", "没", "不", "非", "别太", "高", "低", "大", "好"]


@pytest.mark.parametrize("junk", JUNK)
def test_unrecognised_words_always_stop_the_run(junk):
    for query in (f"{junk}，市盈率低于15倍", f"市盈率低于15倍，{junk}", f"市盈率低于15倍{junk}的银行股"):
        assert understand(query)[0] is None, query


def test_random_text_never_crashes_and_segments_quote_the_query():
    rng = random.Random(20261225)
    pieces = CLAUSES + CONCEPT_WORDS + JUNK + list(industries.ALIASES) + ["或", "不要", "除了", "以外", "都", "的", "，", "、", " ", "%", "倍", "到", "15", "3%", "低于", "和", "以上"]
    for _ in range(1500):
        query = "".join(rng.choices(pieces, k=rng.randint(1, 7)))
        text = lx.normalize(query)
        for s in parse(query, DS.industries):
            assert s.text and s.text in text, (query, s.text)
        understand(query)


def test_every_digit_and_negator_is_accounted_for():
    """放行的句子里，每个数字、每个否定词都必须落在某个片段里。"""
    rng = random.Random(3)
    pieces = CLAUSES + ["银行股", "高股息", "低估值", "不要银行", "不", "20", "3%", "除白酒外", "不要亏损", "没怎么涨", "以上", "不贵"]
    ran = 0
    for _ in range(1500):
        query = "".join(rng.choices(pieces, k=rng.randint(1, 4)) if rng.random() < .5 else "，".join(rng.choices(pieces, k=rng.randint(1, 4))))
        if understand(query)[0] is None:
            continue
        ran += 1
        rest = lx.normalize(query)
        for s in parse(query, DS.industries):
            rest = rest.replace(s.text, "|")
            for word in re.findall(r"“([^”]+)”按", s.reason):       # “没怎么涨”按后面写的数执行：并进了那一条，页面上有说明
                rest = rest.replace(word, "|")
        assert not re.search(r"[\d不没非除别无未]", rest), (query, rest)
    assert ran > 200


def test_a_sentence_without_any_condition_does_not_list_the_whole_market():
    strategy, _, _ = compile_strategy("帮我找几只股票", parse("帮我找几只股票", INDUSTRIES))
    assert [i["code"] for i in check_strategy(strategy)] == ["no_condition"]
    strategy.universe.industries = [INDUSTRIES["银行"]]              # 手动选了行业，就不再拦
    assert not check_strategy(strategy)
    assert not check_strategy(compile_strategy("不要ST", parse("不要ST", INDUSTRIES))[0])


def test_words_in_any_combination_never_crash():
    """两个词反复拼接、夹在两条正常条件中间：可以拦下，不能报错。"""
    words = ["不要", "除了", "银行、", "市盈率", "15倍", "和", "低于", "的", "没有", "近60日", "都", "到", "分别", "跌", "上市", "年", "1.",
             "左右", "大概", "中位数", "行业", "以上", "只看", "st", "营收", "净利润", "增速", "最", "一"]
    for a in words:
        for b in words:
            parse(f"市盈率{a}15倍{b}股息率{b}{a}3%", DS.industries)
    assert understand("市盈率大概15倍股息率3%")[0] is None


def test_group_minus_one_member_keeps_the_rest():
    got, codes = understand("金融股，不要银行，市盈率低于15倍")
    assert got and got["industries"] == ["保险", "证券"] and got["excluded"] == ["银行"], codes


def test_recommend_means_find_only_when_conditions_are_written():
    assert understand("帮我推荐股息率高于3%的")[0] == understand("股息率高于3%")[0]
    assert understand("请推荐市盈率低于15倍的银行股")[0] == understand("市盈率低于15倍的银行股")[0]
    for q in ("推荐几只股票", "推荐一下", "推荐明天能涨的银行股", "推荐我买哪只银行股"):
        assert understand(q)[0] is None and "refused" in understand(q)[1], q


def test_similar_industry_names_are_offered_not_chosen():
    table = {"能源金属": "1", "消费电子": "2", "半导体": "3"}
    for name in ("能源", "消费", "科技"):
        names, why = industries.resolve(name, table)
        assert not names and why, name
    assert industries.resolve("芯片", table)[0] == ["半导体"] and industries.resolve("能源金属", table)[0] == ["能源金属"]


def test_industry_segment_from_an_outdated_page_is_not_silently_dropped():
    from mingshai.dsl import Segment
    old = Segment.model_validate({"text": "银行股", "kind": "industry", "industry": "银行", "industry_code": "881155.TI"})
    strategy, _, _ = compile_strategy("银行股", [old])
    assert any("刷新页面" in i["message"] for i in check_strategy(strategy))


def rewrite(q: str, seg) -> str:
    """和页面同一个做法：按后端给的位置改字或去掉。位置按字符数，指的是用户原文。"""
    a, b = seg.spot
    return q[:a] + seg.suggest + q[b:]


def test_one_character_off_is_asked_about_not_corrected():
    table = {"电网设备": "1", "光伏设备": "2", "银行": "3"}
    for q, name, fixed in (("光付设备行业，市盈率低于20倍", "光伏设备", "光伏设备行业，市盈率低于20倍"),
                           ("🙂 ＲＯＥ高于１５％，  股系率高于3%的银行股", "股息率", "🙂 ＲＯＥ高于１５％，  股息率高于3%的银行股")):
        segs = parse(q, table)
        seg = next(s for s in segs if s.unread and s.suggest)
        assert f"是不是想写“{name}”" in seg.reason and seg.suggest == name and rewrite(q, seg) == fixed
        strategy, _, _ = compile_strategy(q, segs)
        assert check_strategy(strategy), "只差一个字也要先问，不能自己改了就跑"
    # 有两个都只差一个字时不挑
    assert not any(s.suggest for s in parse("化学制要行业，市盈率低于20倍", {"化学制药": "1", "化学制品": "2"}))


@pytest.mark.parametrize(("q", "left"), [
    ("市盈率低于15倍，15", "市盈率低于15倍，"), ("市盈率低于15倍，看缘分", "市盈率低于15倍，"),
    ("看缘分，市盈率低于15倍，看缘分", "，市盈率低于15倍，看缘分"),
    ("股息率超过5%的银行股，莎啦啦，列出来就行", "股息率超过5%的银行股，，列出来就行"),   # 只去掉没认出来的字，不能把条件一起删
])
def test_dropping_unread_words_leaves_the_conditions_alone(q, left):
    seg = next(s for s in parse(q, INDUSTRIES) if s.unread and s.spot)
    assert not seg.suggest and rewrite(q, seg) == left


@pytest.mark.parametrize("q", ["股价低于20元，市盈率低于15倍", "市值超过100亿，市盈率低于15倍", "市盈率低于15倍，但别是周期股", "市盈率低于15倍，不太想碰光刻的", "市盈率"])
def test_real_requirements_are_never_offered_for_removal(q):
    """认出来了但做不到的要求、带否定词的话，去掉就变了意思，只能请用户改写。"""
    segs = [s for s in parse(q, INDUSTRIES) if s.kind == "unsupported"]
    assert segs and not any(s.spot for s in segs), [(s.text, s.spot) for s in segs]


def test_last_word_wins_only_for_the_same_metric():
    segs = parse("市盈率30倍以内吧，算了还是25倍以内", INDUSTRIES)
    assert [(s.metric, s.op, s.value) for s in segs] == [("pe_ttm", "<=", 25.0)] and "最后说的" in segs[0].reason
    for q in ("市盈率低于30倍，算了，还是股息率3%以上", "市盈率低于30倍，算了，3%以上的股息率", "市盈率低于30倍，算了还是25%以内", "市盈率低于30倍，算了"):
        assert understand(q)[0] is None, q


def test_saying_no_ranking_needed_is_not_a_ranking_request():
    want = understand("股息率高于4%")[0]
    for q in ("股息率高于4%，顺序无所谓", "不用排名，股息率高于4%", "股息率高于4%，不需要给我排序", "榜单什么的不需要，股息率高于4%"):
        assert understand(q)[0] == want, q
    for q in ("股息率高于4%，不要排名靠后的", "顺序无所谓，股息率高于4%的取前十只", "股息率高于4%，排名靠前"):
        assert understand(q)[0] is None, q


# ── 盲测集 3 和第三次代码审查暴露的类 ────────────────────────────────────

@pytest.mark.parametrize("refusal", ["这块别给我选", "那边不要", "这些别给我", "我买不了", "没法买", "那些就别推荐了"])
@pytest.mark.parametrize(("item", "field", "value"), [("银行", "excluded", ["银行"]), ("白酒和钢铁", "excluded", ["白酒", "钢铁"]), ("北交所", "bj", True)])
def test_refusing_or_being_unable_to_buy_means_exclude(item, field, value, refusal):
    got = understand(f"{item}{refusal}，股息率大于3%")[0]
    assert got and got[field] == value and not got["industries"] and [c[0] for c in got["conditions"]] == ["div_yield"]


@pytest.mark.parametrize("verb", ["算进来", "放进来", "选进去", "列进去"])
@pytest.mark.parametrize("no", ["别把", "不要把", "别再把"])
def test_keep_something_out_of_the_list(no, verb):
    assert understand(f"{no}银行和证券{verb}，股息率大于3%")[0]["excluded"] == ["证券", "银行"]
    assert understand(f"{no}北交所{verb}，股息率大于3%")[0]["bj"]
    for blocked in ("市盈率高于50倍的", "高股息的", "大盘股"):
        assert understand(f"{no}{blocked}{verb}")[0] is None, blocked


@pytest.mark.parametrize("q", ["我不反对银行股，股息率大于3%", "不排斥银行股，股息率大于3%", "不介意负债率高，股息率大于3%", "别把银行剔除，股息率大于3%",
                               "不要把银行漏了，股息率大于3%", "除了银行，别的一概不要"])
def test_two_negations_are_asked_about(q):
    got, codes = understand(q)
    assert got is None and "complex_negation" in codes


@pytest.mark.parametrize("sep", ["，", "，另", "、", "。"])
def test_in_addition_is_not_read_as_except(sep):
    assert understand(f"股息率大于3%{sep}外加市盈率低于15倍")[0] == understand("股息率大于3%，市盈率低于15倍")[0]
    assert understand(f"银行股{sep}外加市盈率低于15倍")[0]["industries"] == ["银行"]


@pytest.mark.parametrize("digits", ["两位数", "个位数", "三位数", "2位数"])
@pytest.mark.parametrize("cond", ["营收增长超过{}", "市盈率在{}", "股息率低于{}", "近一年涨幅超过{}"])
def test_a_count_of_digits_is_not_a_number(cond, digits):
    assert understand(cond.format(digits))[0] is None


@pytest.mark.parametrize(("word", "sign"), [("涨了", 1), ("增长了", 1), ("增加", 1), ("正增长", 1), ("跌了", -1), ("下降", -1), ("负增长", -1), ("下滑了", -1)])
@pytest.mark.parametrize(("name", "metric"), [("营收", "rev_yoy"), ("净利润", "np_yoy")])
def test_growth_words_carry_their_direction(name, metric, word, sign):
    # “涨了不超过 20%”是真的涨了，跌的不算；“增速不超过 20%”没有这层意思
    done = {(metric, ">" if sign > 0 else "<", "0.0", "absolute")} if word.endswith("了") else set()
    for yoy in ("", "同比"):
        assert understand(f"{name}{yoy}{word}20%以上")[0]["conditions"] == [(metric, ">=" if sign > 0 else "<=", str(20.0 * sign), "absolute")]
        assert set(understand(f"{name}{yoy}{word}不超过20%")[0]["conditions"]) == {(metric, "<=" if sign > 0 else ">=", str(20.0 * sign), "absolute"), *done}
    assert understand(f"{name}同比是{word.rstrip('了')}的")[0]["conditions"] == [(metric, ">" if sign > 0 else "<", "0.0", "absolute")]
    assert understand(f"{name}同比{word}20%")[0] is None                      # 没说以上还是以下
    assert understand(f"毛利率{word}3个点以上")[0] is None                     # 说的是变化，不是数值


@pytest.mark.parametrize("q", ["营收下降为负", "近一年跌幅为正", "净利润降幅为负", "营收翻一倍以内", "净利润翻倍左右", "一年内翻倍的股票", "净利润翻两番"])
def test_wording_that_can_be_read_both_ways_stops(q):
    assert understand(q)[0] is None


@pytest.mark.parametrize(("ask", "want"), [
    ("近三个月波动率低于{}%", "vol_60d"), ("近一个季度波动率低于{}%", "vol_60d"), ("近半年最大回撤低于{}%", "mdd_120d"), ("近六个月回撤低于{}%", "mdd_120d"),
    ("近一个月日均成交额低于{}亿", "amt_20d"), ("近一个月波动率低于{}%", None), ("近半年波动率低于{}%", None), ("近一年最大回撤低于{}%", None),
    ("近三个月最大回撤低于{}%", None), ("近三个月日均成交额低于{}亿", None), ("近一个月成交额低于{}亿", None), ("近半年涨幅低于{}%", None),
])
def test_calendar_months_convert_only_to_the_window_we_have(ask, want):
    got = understand(ask.format(20))[0]
    assert (got and [c[0] for c in got["conditions"]]) == (want and [want])


def test_a_second_bound_reuses_the_period_only_right_after_it():
    for q in ("近一年是涨的，不过涨幅不超过30%", "近一年上涨，但涨幅不超过30%"):
        assert understand(q)[0]["conditions"] == [("ret_250d", "<=", "30.0", "absolute"), ("ret_250d", ">", "0.0", "absolute")], q
    for q in ("近一年上涨的银行股，涨幅不超过30%", "近一年上涨，股息率大于3%，涨幅不超过30%", "营收增长，但涨幅不超过30%", "近一年上涨，跌幅不超过30%"):
        assert understand(q)[0] is None, q


@pytest.mark.parametrize("q", ["市盈率低于15倍的银行股", "不要白酒，股息率高于3%", "ROE大于12%，市净率低于2倍"])
def test_spaces_between_single_characters_change_nothing(q):
    spaced = re.sub(r"(?<=[\u4e00-\u9fff，])(?=[\u4e00-\u9fff，])", " ", q)
    assert spaced != q and understand(spaced)[0] == understand(q)[0]


def test_unread_words_are_located_even_when_spaces_were_dropped():
    q = "  市 盈 率 低于15倍， 看 缘 分"
    seg = next(s for s in parse(q, INDUSTRIES) if s.spot)
    assert rewrite(q, seg) == "  市 盈 率 低于15倍， "


@pytest.mark.parametrize("q", ["有息负债率低于30%", "即使市盈率低于100倍", "市盈率低于20倍的一半", "家用电气行业，市盈率低于20倍", "低空经济概念，市盈率低于20倍",
                               "急跌的股票，市盈率低于20倍", "成交价低于20元，市盈率低于15倍", "速动比率大于1"])
def test_removal_is_not_offered_when_it_would_change_the_request(q):
    segs = [s for s in parse(q, INDUSTRIES) if s.kind == "unsupported"]
    assert segs and not any(s.spot and not s.suggest for s in segs), [(s.text, s.spot) for s in segs]


@pytest.mark.parametrize("q", ["现金流差的公司", "净利润环比增长20%以上", "高估值的股票", "增长慢的公司"])
def test_the_opposite_is_never_offered_as_a_correction(q):
    assert not any(s.suggest for s in parse(q, INDUSTRIES))


def test_several_periods_can_share_one_requirement():
    up20, up60, up250 = ("ret_20d", ">", "0.0", "absolute"), ("ret_60d", ">", "0.0", "absolute"), ("ret_250d", ">", "0.0", "absolute")
    for q, want in (("近一个月和近三个月都上涨", [up20, up60]), ("近一个月、近三个月、近一年涨幅都为正", [up20, up250, up60])):
        assert understand(q)[0]["conditions"] == want, q
    assert understand("近20日和近60日涨幅分别大于5%和10%")[0]["conditions"] == [("ret_20d", ">", "5.0", "absolute"), ("ret_60d", ">", "10.0", "absolute")]
    for q in ("近一周和近一个月都上涨", "近一个月和近半年涨幅都大于10%", "近一年和近三个月波动率都低于30%"):      # 有一个期间做不到，就都不执行
        got, codes = understand(q)
        assert got is None and "unsupported_window" in codes, q
    assert understand("近一年都在涨")[0] is None and understand("近一年都是涨的")[0] is None          # 一直在涨不等于整段涨了


@pytest.mark.parametrize("name", ["市盈率", "市净率", "市销率", "市现率"])
def test_the_word_listed_is_not_carved_out_of_a_ratio(name):
    assert understand(f"股息率3%以上{name}2倍以下")[0] == understand(f"股息率3%以上，{name}2倍以下")[0] == understand(f"股息率3%以上，再加上{name}2倍以下")[0]


def test_growth_said_with_small_words_still_means_growth():
    grew = {"还在", "仍然", "正在", "有所", "实现", "保持", "也在", "却在"}
    for word in grew:
        assert understand(f"营收{word}增长")[0]["conditions"] == [("rev_yoy", ">", "0.0", "absolute")], word
        assert understand(f"净利润{word}下降")[0]["conditions"] == [("np_yoy", "<", "0.0", "absolute")], word
    both = [("np_yoy", ">", "0.0", "absolute"), ("rev_yoy", ">", "0.0", "absolute")]
    for q in ("营收和净利润都在增长", "营收、净利润都还在涨", "净利润和营收都有增长"):
        assert understand(q)[0]["conditions"] == both, q
    assert understand("营收和净利润都没有下降")[0]["conditions"] == [("np_yoy", ">=", "0.0", "absolute"), ("rev_yoy", ">=", "0.0", "absolute")]
    assert understand("净利润没有增长")[0]["conditions"] == [("np_yoy", "<=", "0.0", "absolute")]
    # 说的是好几期，或者后面还有没认出来的话：不能只当成“增长”执行
    for q in ("营收一直在增长", "营收持续增长", "营收连续增长", "营收稳步增长", "净利润没有增长空间", "净利润没有增长到20%", "净利润没有下降超过10%", "营收没有上涨过"):
        assert understand(q)[0] is None, q


def test_compared_with_last_year_is_year_over_year_growth_for_revenue_and_profit_only():
    for q in ("净利润比去年同期增长20%以上", "净利润比去年增长20%以上", "净利润较上年同期上涨20%以上", "净利润和去年同期相比增加20%以上", "净利润比去年高20%以上"):
        assert understand(q)[0]["conditions"] == [("np_yoy", ">=", "20.0", "absolute")], q
    assert understand("营收和净利润都比去年低")[0]["conditions"] == [("np_yoy", "<", "0.0", "absolute"), ("rev_yoy", "<", "0.0", "absolute")]
    for q in ("毛利率比去年高", "ROE比去年高", "股息率比去年高", "去年净利润增长20%以上", "净利润比去年四季度增长", "净利润比去年全年高", "净利润和去年持平"):
        assert understand(q)[0] is None, q


def test_lower_than_a_number_or_median_is_a_comparison():
    assert understand("市盈率比行业中位数低")[0]["conditions"] == [("pe_ttm", "<", "1.0", "industry_median")]
    assert understand("ROE比15%还高")[0]["conditions"] == [("roe_ann", ">", "15.0", "absolute")]
    assert understand("市盈率比10倍高，比20倍低")[0]["conditions"] == [("pe_ttm", "<", "20.0", "absolute"), ("pe_ttm", ">", "10.0", "absolute")]
    for q in ("市盈率比行业中位数低一点", "市盈率比行业中位数低很多", "市盈率比行业中位数低一半", "市盈率比行业中位数低20%", "市盈率比同行低", "毛利率比净利率高", "近一年涨幅比沪深300高"):
        assert understand(q)[0] is None, q


def test_do_not_recommend_and_cannot_buy_mean_exclude():
    for q in ("别给我推荐银行股，股息率大于3%", "别再推荐银行了，股息率大于3%", "公司不让买银行股，股息率大于3%", "我不能买银行，股息率大于3%"):
        got = understand(q)[0]
        assert got and got["excluded"] == ["银行"] and got["industries"] == [], q
    for q in ("我没有权限买北交所，股息率大于3%", "没开北交所权限，股息率大于3%"):
        assert understand(q)[0]["bj"] is True, q
    for q in ("什么股票不能买", "哪些银行股不能买", "银行股能不能买", "别推荐高股息的", "别推荐我买银行", "推荐我买哪只"):
        assert understand(q)[0] is None, q


def test_no_function_is_silently_replaced_by_a_later_one_with_the_same_name():
    """同一个类或模块里重名的函数，后写的会悄悄盖掉先写的，静态检查也不报。"""
    import ast
    from pathlib import Path

    import mingshai
    twice = []
    for path in Path(mingshai.__file__).parent.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for scope in [tree, *(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef))]:
            names = [f.name for f in scope.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and not f.decorator_list]
            twice += [f"{path.name}: {n}" for n in set(names) if names.count(n) > 1]
    assert not twice


def test_friendly_emoji_are_ignored_but_disapproving_ones_are_asked_about():
    plain = understand("股息率高于3%的银行股")[0]
    for q in ("股息率高于3%的银行股😀", "😊股息率高于3%🙏的银行股👍🏻", "股息率高于3%的银行股，谢谢🙏"):
        assert understand(q)[0] == plain and not [s for s in parse(q, INDUSTRIES) if s.unread], q
    for q in ("银行股👎，股息率高于3%", "❌银行，股息率高于3%", "白酒💩，股息率高于3%", "银行股😡，股息率高于3%"):
        segs = [s for s in parse(q, INDUSTRIES) if s.unread]
        assert segs and not any(s.spot for s in segs), q     # 可能是“不要”，只能请用户写清楚，也不给“去掉”按钮
