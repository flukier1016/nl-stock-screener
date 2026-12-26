"""要求之间的字改变了范围或逻辑时，必须停下来问；只是语气词时，结果一个字都不能变。"""
from __future__ import annotations

import random

import pytest

from mingshai import scope
from mingshai.compile import compile_strategy
from mingshai.guard import check_segment, check_strategy
from mingshai.parse_rules import parse
from mingshai.store import load_demo

DS = load_demo()
NAMES = {code: name for name, code in DS.industries.items()}


def outcome(query: str) -> tuple[dict | None, str]:
    """(真正会执行的内容, 拦截原因)；被拦下时第一项为 None。"""
    segs = [s for s, err in (check_segment(s, DS.industries) for s in parse(query, DS.industries)) if s and not err]
    strategy, _, _ = compile_strategy(query, segs)
    why = " ".join(i["message"] for i in check_strategy(strategy, set(NAMES)) if i["severity"] == "error")
    if why:
        return None, why
    u = strategy.universe
    return {"conditions": sorted((c.metric, c.op, str(c.value), c.basis) for c in strategy.conditions), "universe": u.base,
            "industries": sorted(NAMES[c] for c in u.industries), "excluded": sorted(NAMES[c] for c in u.excluded_industries)}, ""


def ran(query: str) -> dict:
    got, why = outcome(query)
    assert got is not None, (query, why)
    return got


# ── 规则表：每一行至少有一句例句，而且原因说得对 ────────────────────────────
EXAMPLES: dict[str, str] = {
    scope.IF: """如果是银行股，市盈率要低于8倍
市盈率高于30倍的话，净利润增速高于50%
负债率高于70%的公司就要ROE高于20%
市盈率高于30倍，那净利润增速要高于50%""",
    scope.ALLOW: """负债率70%以上可以，股息率高于3%
不要银行股，市盈率低于5倍的可以
市盈率低于15倍，大盘股也行
市盈率低于15倍，大盘股都行
股息率高于3%，银行、证券也可以
不要银行也行，股息率高于3%
可以是小盘股，股息率高于3%
市盈率低于10倍的银行股，其他行业也可以""",
    scope.EITHER: """可以是市盈率低于15倍的，也可以是股息率高于5%的
市盈率低于15倍的公司和股息率高于5%的公司
市盈率低于15倍的公司，和股息率高于5%的公司
低估值的 高股息的都要
有没有低估值的？有没有高股息的？
银行股和高股息股
高股息的银行股和高成长的小盘股
沪深300和银行股
市盈率低于15倍，还有银行股
市盈率低于8倍的银行股，股息率高于5%的也要
低估值的、高股息的都要
沪深300，还有银行股，市盈率低于8倍
银行股，还有股息率高于5%的股票
市盈率低于15倍的，还有市净率低于1倍的
市盈率低于15倍的公司，另外还要银行股
市盈率低于15倍的公司、高股息的公司
市盈率低于15倍的公司、银行股
市盈率低于15倍的列一下，股息率高于5%的也列一下
市盈率低于15倍的，市净率低于1倍的，都列出来
低估值、高股息，这两个都看看
低估值、高股息哪种都要
一些低估值的，一些高股息的
有低估值的，也有高股息的
有的要高股息，有的要低估值
先列市盈率低于15倍的，再列股息率高于5%的
市盈率低于15倍的有哪些？股息率高于5%的有哪些？""",
    scope.SEVERAL: """银行股市净率低于1倍，其他行业看市盈率低于15倍
银行股市净率低于1倍，白酒股市盈率低于25倍
市盈率低于15倍，银行股市净率低于1倍
银行股，市盈率低于15倍的白酒股
高股息的银行股、高成长的银行股
朋友要低估值的，我要高股息的""",
    scope.SLASH: "低估值/高股息\n银行股/市盈率低于15倍",
    scope.CHANGED: "股息率高于5%，还是要股息率高于3%\n银行股，还是看煤炭股吧",
    scope.ALSO: """市盈率低于15倍，银行股也看看
市盈率低于15倍，也看看银行股
市盈率低于15倍，银行股也想看
市盈率低于15倍，也看一下银行股
市盈率低于15倍，里面要有银行股
市盈率低于15倍，银行股要有
市盈率低于15倍，再看看银行股""",
    scope.OTHERS: "银行股市净率低于1倍，其他行业都行\n银行股以及其他行业，市盈率低于10倍\n银行股，其他的也要\n银行股，其他都要\n市盈率低于15倍的都是银行股，想看别的",
    scope.NO_LIMIT: "银行股，不分行业\n行业不限，银行股市盈率低于8倍\n银行股市盈率低于8倍，行业不限",
    scope.SUCH_AS: "银行这样的高股息股票\n银行、煤炭等高股息股票\n银行这样的股票，市盈率低于15倍",
    "其中": "市盈率低于20倍，其中银行股市净率低于1倍",
    scope.PART: """市盈率高于50倍的半导体不要
小盘银行股不要
不要银行股里市盈率高于10倍的
不含银行股里市盈率高于50倍的
不要银行股市盈率高于10倍
不要银行高股息
不要银行股市盈率低于8倍的公司
剔除银行股且市盈率低于5倍的""",
    scope.LISTED: "没有亏损、负债率高于70%的公司\n没有ST，负债率高于70%的公司\n剔除白酒股 负债率高于70%的\n剔除ST、股息率高于3%、银行股",
    "分不清“+”": "不要白酒+银行股+股息率高于5%",
    scope.EXEMPT: """负债率低于60%（银行除外）
剔除亏损的，银行除外
不要ST，但银行除外
不要银行股，但市盈率低于5倍的保留
白酒不要，银行除外""",
    "分不清这里是剔除还是保留": "除了市盈率高于50倍的，还要把ST过滤掉\n除了市盈率低于15倍的，还可以看什么",
    scope.WHOLE: """低估值的行业
行业目前市盈率低于20倍
股息率高于4%的是哪些行业
市场现在走势强，看银行股""",
    "说的是指数": "大盘现在市盈率低于15倍",
    scope.WHICH: """其中股息率高于5%的
从名单里挑股息率高于5%的
这些里面股息率高于5%的
我的股票里股息率高于5%的
我的股票股息率高于5%的""",
    scope.ASKS: """什么是低估值
怎么定义低估值
高股息是什么意思
高股息是什么
市盈率高于50倍的你要吗
市盈率高于50倍的有谁看
不是银行股吗
不看银行股看什么
券商股近一年涨了吗""",
    scope.FORECAST: "将要破净的公司\n会高增长的公司\n还能高增长的公司",
    "“从来”": "从来都盈利的公司",
    scope.COMPARES: """和白酒股比较，市盈率低于20倍
比较银行股和白酒股
相对银行股市盈率低于20倍
银行股和白酒股比较，市盈率低于20倍""",
    "和指数比较": "相对沪深300，近60日涨幅大于10%",
    "分不清前后哪个要": "银行不券商要",
    "“相对市盈率”": "相对市盈率低于1倍\n相对PE低于0.8倍",
    "只是像": "类银行股，股息率高于3%\n银行股风格的公司，股息率高于3%",
    "已经有了": "银行股我有了，股息率高于4%",
    "你自己的工作": "我是做半导体的，想找股息率高于4%的",
    "又说“只看”": "银行股，白酒股，只看白酒股",
    "“不只”": "不光看银行股，股息率高于4%",
    "短横": "市盈率低于15倍 -银行",
    "中间档位": "中市盈率低于20倍",
}
CASES = [(q, why) for why, lines in EXAMPLES.items() for q in lines.splitlines()]


@pytest.mark.parametrize(("query", "why"), CASES)
def test_words_between_requirements_stop_the_run(query, why):
    got, message = outcome(query)
    assert got is None and why in message, message


def test_every_rule_is_needed(monkeypatch):
    """一行规则至少要有一句例句非它不可：去掉这一行，那句就会放行，或者说不出原因。用不上的规则删掉。"""
    texts, now = {}, []
    check = scope.check

    def watch(u, asked, *rest):
        now.append(scope.skeleton(u, *rest)[0])
        return check(u, asked, *rest)

    with monkeypatch.context() as m:
        m.setattr(scope, "check", watch)
        for query, _ in CASES:
            now.clear()
            parse(query, DS.industries)
            texts[query] = list(now)
    idle = []
    for rule in scope.RULES:
        with monkeypatch.context() as m:
            m.setattr(scope, "RULES", [r for r in scope.RULES if r is not rule])
            used = [(q, why) for q, why in CASES if any(rule[0].search(t) for t in texts[q])]
            if not any(why not in outcome(q)[1] for q, why in used):
                idle.append((rule[0].pattern[:90], [q for q, _ in used][:3]))
    assert idle == []


# ── 换个说法，结果不许翻转 ────────────────────────────────────────────────
TAILS = ["", "这些", "等", "等行业", "这类", "之类的", "什么的", "了", "吧", "谢谢", "的票", "的股票", "这几个行业"]


@pytest.mark.parametrize("no", ["不要", "剔除", "别买", "不看", "不碰", "避开", "去掉", "不考虑", "排除"])
@pytest.mark.parametrize("sep", ["、", "，", "和", "以及"])
def test_a_tail_never_brings_an_excluded_industry_back(no, sep):
    """“剔除银行，券商，保险等行业”曾经被读成只看券商和保险。"""
    want = {"conditions": [], "universe": "all_a", "industries": [], "excluded": ["保险", "证券", "银行"]}
    for tail in TAILS:
        for more, conditions in (("", []), ("，市盈率低于20倍", [("pe_ttm", "<", "20.0", "absolute")])):
            query = f"{no}{sep.join(['银行', '券商', '保险'])}{tail}{more}"
            assert ran(query) == want | {"conditions": conditions}, query


@pytest.mark.parametrize("group", ["金融股", "金融板块", "金融行业"])
def test_an_example_list_with_its_category_means_the_whole_category(group):
    for query in (f"剔除银行、券商等{group}", f"不要银行等{group}", f"银行、券商等{group}不要", f"不包括银行、保险之类的{group}"):
        assert ran(query)["excluded"] == ["保险", "证券", "银行"], query
    for query in (f"剔除{group}，银行除外", f"{group}都不要，除了银行"):
        assert ran(query)["excluded"] == ["保险", "证券"], query
    assert ran(f"只看{group}，银行除外")["industries"] == ["保险", "证券"]


@pytest.mark.parametrize("inside", ["里", "里面", "中", "当中"])
def test_choosing_from_a_written_list_keeps_only_the_choice(inside):
    for query in (f"白酒、银行{inside}只看银行", f"从银行、白酒{inside}只挑银行", f"金融股{inside}只要银行", f"金融和白酒{inside}的银行"):
        got, _ = outcome(query)
        assert got is None or "银行" in got["industries"] and not {"证券", "保险"} & set(got["industries"]), query
    assert ran(f"白酒、银行{inside}只看银行")["industries"] == ["银行"]


KEPT, GONE = {"只看银行": "银行", "看证券股": "证券", "电力股保留": "电力", "白色家电看看": "白色家电"}, {"不要钢铁": "钢铁", "剔除半导体": "半导体", "煤炭除外": "煤炭开采加工", "白酒不要": "白酒", "非保险股": "保险"}
OTHER = ["市盈率低于20倍", "高股息", "大盘股", "负债率高于70%", "不要ST", "近一年上涨", "净利润增长"]
GLUE = ["，", "、", " ", "；", "的", "和", "也", "都", "可以", "也要", "的话", "其他", "还有", "再加上", "就行", "其中", "等", "这些", "除了", "吗", "如果", "以及", "/", "（", "）"]


def test_whatever_stands_between_polarity_never_flips_and_no_industry_vanishes():
    """写明“不要”的行业不会变成要看的，写明“只看”的不会变成剔除的，点过名的行业不会悄悄消失。"""
    rng, released = random.Random(11), 0
    for _ in range(2500):
        parts = rng.sample([*KEPT, *GONE, *OTHER], rng.randint(2, 4))
        query = "".join(p + rng.choice(GLUE[:4] if rng.random() < .5 else GLUE) for p in parts)
        got, _ = outcome(query)
        if got is None:
            continue
        released += 1
        named = {(KEPT | GONE)[p] for p in parts if p in KEPT or p in GONE}
        assert not {GONE[p] for p in parts if p in GONE} & set(got["industries"]), query
        assert not {KEPT[p] for p in parts if p in KEPT} & set(got["excluded"]), query
        assert named <= set(got["industries"]) | set(got["excluded"]), query
    assert released > 300


@pytest.mark.parametrize(("concept", "metric", "text", "wider", "stricter"), [
    ("低估值", "pe_ttm", "市盈率低于{}倍", 20, 10), ("高股息", "div_yield", "股息率高于{}%", 2, 5),
    ("盈利能力强", "roe_ann", "ROE高于{}%", 10, 20), ("负债低", "debt_ratio", "负债率低于{}%", 60, 30)])
def test_a_wider_number_replaces_the_default_of_the_concept(concept, metric, text, wider, stricter):
    """“低估值，市盈率低于20倍”：用户自己定了口径，不再套默认的 15 倍；写得更严时两条都要。"""
    for shape in ("{}，{}", "{1}的{0}股票", "{}（{}）"):
        got = ran(shape.format(concept, text.format(wider)))
        assert [(m, v) for m, _, v, _ in got["conditions"]] == [(metric, f"{wider:.1f}")], got
        got = ran(shape.format(concept, text.format(stricter)))
        assert (metric, f"{stricter:.1f}") in [(m, v) for m, _, v, _ in got["conditions"]]
