"""要求旁边的字：默认先问，只有“去掉以后意思不变”的说法才放行（见 :mod:`mingshai.wording`）。

这里查四件事：

一、表里拼不出来的说法，哪怕每个字单看都无害，也要停下来问，而且原因说得对；
二、表里的说法怎么换、怎么组合，读法都不能变；
三、长得像、意思不同的说法（“一定要”和“不一定要”）不会跟着放行；
四、列表、填空式写法（“行业：银行；估值：低”）和平常的句子读成一样的意思。
"""
from __future__ import annotations

import importlib.util
import itertools
import json
import random
from pathlib import Path

import pytest

from mingshai import scope, wording

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_intent", ROOT / "eval" / "check_intent.py")
check_intent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_intent)
JUDGE = check_intent.Judge()


def reading(query: str) -> str | None:
    """会执行的内容；停下来问时是 None。"""
    shape, issues = JUDGE.got(query)
    return None if issues else json.dumps(shape, sort_keys=True, default=str)


# ── 一、拼不出来就问 ─────────────────────────────────────────────────────
ASKED: dict[str, str] = {
    wording.UNSURE: """按银行股的标准找煤炭股
按银行股找煤炭股
又是银行股，想看煤炭股
负债率高于70%也看，股息率高于5%
市盈率低于15倍的，再银行股
我关注的银行股市净率低于1倍的有哪些
银行股就这样吧，再看看煤炭股
有哪些亏损的不要""",
    wording.MYSELF: """我不是金融行业的，想找市盈率低于15倍的股票
我不在银行，想找股息率高于5%的
我没有银行股，想看高股息的""",
    wording.WHOSE: """保险公司要找股息率高于4%的
保险公司的要求：股息率高于4%，负债率低于60%
计算机帮我筛一下市盈率低于15倍的""",
    wording.LISTED: """剔除银行，另外煤炭，股息率高于5%
去掉银行，加上煤炭
不要银行股，其他的煤炭股""",
    wording.BACKGROUND: "银行股市盈率低于8倍，想找股息率高于5%的",
    wording.RANKED: """首先看银行股，其次看煤炭股
首先银行股，其次煤炭股""",
    scope.EITHER: """一只低估值的，一只高股息的
一个低估值，一个高股息
一批低估值的，一批高股息的
低估值的，再看看高成长的
低估值的找一找，高股息的找一找
破净股和成长股
红利股和成长股
高股息和成长股
高股息的公司和成长股
低估值的、高股息的都看看呗""",
    scope.CHANGED: """银行股……煤炭股吧，股息率高于5%
低估值……高股息吧
就看银行股算了，市净率低于1倍""",
    scope.IF: """市盈率高于30倍，净利润增速要高于50%
负债率高于70%，股息率要高于5%
只要市盈率高于30倍，净利润增速要高于50%
市盈率要是高于30倍，净利润增速要高于50%""",
    scope.ASKS: """银行股市盈率低于8倍吗
市盈率低于15倍是低估值吗
市盈率是不是低于15倍
银行股市净率怎么低于1倍""",
    scope.SEVERAL: """银行股里高股息的白酒股
除了银行股市净率低于0.6倍，股息率高于5%""",
    scope.NO_LIMIT: "行业：不限；银行股",
}


@pytest.mark.parametrize(("why", "query"), [(why, q) for why, text in ASKED.items() for q in text.split("\n")])
def test_what_the_tables_cannot_spell_is_asked_about_with_the_right_reason(why, query):
    _, issues = JUDGE.got(query)
    assert any(why in i["message"] for i in issues), (query, [i["message"] for i in issues])


# 放在要求前面、后面都会改变意思，或者看不出是什么意思的词
BEFORE = ["又是", "类似", "参照", "仿照", "好像", "比如", "除非", "万一", "据说", "听说", "曾经", "以前", "卖掉", "不止", "不一定要", "未必", "几乎", "差点", "再不", "不得不看", "懒得看", "别人说", "轮到", "等", "忘了"]
AFTER = ["的标准", "左右吧大概", "的反面", "的替代品", "的一半", "才怪", "就卖", "那种感觉的", "的话就好了", "的对手", "的客户", "也不一定", "再说", "倒是其次", "除非便宜"]


@pytest.mark.parametrize("item", ["银行股", "低估值", "市盈率低于15倍", "沪深300"])
def test_a_word_outside_the_tables_never_passes_unnoticed(item):
    alone = reading(item)
    assert alone
    unnoticed = [q for q in [*(w + item for w in BEFORE), *(item + w for w in AFTER)] if reading(q) == alone]
    assert not unnoticed, unnoticed


# ── 二、换着说，读法不变 ───────────────────────────────────────────────────
SAME: dict[str, str] = {
    "银行股，市净率低于1倍": """帮我看看银行股，市净率低于1倍
关于银行股，市净率低于1倍的有哪些
在银行股里找市净率低于1倍的
只在银行行业中寻找市净率低于1倍的股票
行业：银行；市净率：低于1倍
行业=银行，市净率<1
所属行业：银行；市净率（MRQ）<1
不要白酒，在银行股里选，市净率低于1倍
不要白酒，必须是银行股，市净率低于1倍
- 银行股\\n- 市净率低于1倍
• 银行股\\n• 市净率低于1倍
1. 银行股\\n2. 市净率低于1倍
请按以下条件筛选：\\n- 行业：银行\\n- 市净率低于1倍
白名单：银行；市净率低于1倍
先限定银行股，再要求市净率低于1倍
首先看银行股，其次市净率低于1倍
拜托！银行股，市净率低于1倍
银行股，市净率低于1倍，就这些，谢谢啦
限定在银行股里，市净率低于1倍
我对银行股感兴趣，市净率低于1倍
能不能帮我找银行股，市净率低于1倍的
银行股……市净率低于1倍的有吗
银行股的要求：市净率低于1倍
市净率低于1倍的银行股有吗 在线等
市净率低于1倍的银行公司帮我找找
市净率低于1倍的银行股 老铁帮个忙
有啥市净率低于1倍的银行股不
对了，银行股，市净率低于1倍
银行股里头呃市净率低于1倍的有没有啊""",
    "剔除银行，市盈率低于15倍": """在剔除银行的基础上，市盈率低于15倍
在不考虑银行股的情况下，市盈率低于15倍
黑名单：银行；市盈率低于15倍
剔除项：银行；市盈率低于15倍
排除名单=银行；市盈率低于15倍
剔除银行后，市盈率低于15倍
剔除银行以后，再看市盈率低于15倍的
这次剔除银行，找市盈率低于15倍的
行业：不要银行；市盈率低于15倍
• 剔除银行\\n• 市盈率低于15倍
* 剔除银行\\n* 市盈率低于15倍
银行股就算了，别放进来，市盈率低于15倍
市盈率低于15倍，银行股不包括在内
备注：不要银行；市盈率低于15倍""",
    "低估值，高股息": """估值：低；股息率：高
估值：低，股息率：高
特点：低估值、高股息
两个条件：低估值、高股息
关键词：低估值，高股息
既低估值又高股息的
低估值又高股息的公司
行业：不限；低估值，高股息
股票池：全部；低估值，高股息
首先低估值，其次高股息
以下条件都要满足：低估值，高股息
低估值，高股息，以上都要
低估值，高股息，缺一不可
两个条件都要满足：低估值，高股息
估值低的顺便分红也要高一点的""",
    "沪深300里剔除ST，市盈率大于0且低于20倍": """沪深300里剔除ST，市盈率为正、低于20倍
股票池：沪深300；剔除：ST；市盈率：大于0，低于20倍
范围：沪深300；市盈率为正且不到20倍
找沪深300里没有亏损、市盈率低于20倍的
沪深300，不亏损的，市盈率低于20倍
请找出沪深300里不亏损、市盈率低于20倍的公司""",
    "股息率3%以上，保险，证券": """股息率4%以上…不对 3%就够了 然后要保险和证券
股息率4%以上，不对，3%就够了，然后要保险和证券
股息率3%以上，然后要保险和证券""",
    "沪深300里的银行股，股息率高于3%，市盈率低于15倍": """沪深300里股息率高于3%、市盈率低于15倍的银行股
沪深300里股息率高于3% 市盈率低于15倍的银行股
银行股里股息率高于3%、市盈率低于15倍的沪深300成分股
沪深300成分股中，银行行业，股息率高于3%且市盈率低于15倍的有哪些""",
    "净利润增速大于0，市盈率低于20倍": """市盈率低于20倍，然后净利润要增长
先说下我的要求 市盈率低于20倍 净利润要增长 别的没了
成长方面，净利润增长；估值方面，市盈率低于20倍""",
}


@pytest.mark.parametrize(("plain", "query"), [(plain, q) for plain, text in SAME.items() for q in text.split("\n")])
def test_other_ways_of_saying_it_mean_the_same(plain, query):
    query = query.replace("\\n", "\n")
    assert reading(query) == reading(plain) is not None, JUDGE.got(query)


OPENERS = ["你好，", "请问", "麻烦", "帮我", "我想", "找几只", "看看", "有没有", "首先", "关于", "最近", "想找", "请给出", "重点关注", "打扰一下，", "能不能帮我找", "先", "只看", "A股里", "条件：", "公司", "一些", "那个", "就", "再", "还要"]
ENDINGS = ["", "的", "的有哪些", "的公司", "，谢谢", "就行", "吧", "哈", "，拜托了", "的名单", "都要", "有吗", "，帮我找找", "啊", "，就这些"]
WRAPPED = ["银行股", "低估值的白酒股", "市盈率低于15倍", "高股息，低估值", "不要银行股，市净率低于1倍", "沪深300里营收增速大于10%", "剔除ST，走势平稳", "没有亏损，ROE大于10%"]


def test_harmless_words_in_any_combination_never_change_the_reading():
    """放行就必须和原句一样；停下来问可以。同时要求大多数组合能放行，免得靠“全拦”过关。"""
    rng, ran, changed = random.Random(20261225), 0, []
    tries = [(q, "".join(rng.sample(OPENERS, rng.choice((1, 1, 2, 2, 3)))) + q + rng.choice(ENDINGS)) for q in WRAPPED for _ in range(75)]
    for plain, wrapped in tries:
        got = reading(wrapped)
        ran += got is not None
        if got is not None and got != reading(plain):
            changed.append(wrapped)
    assert not changed, changed[:8]
    assert ran >= 0.55 * len(tries), (ran, len(tries))


# ── 三、差一个字就不是一回事 ────────────────────────────────────────────────
@pytest.mark.parametrize(("fine", "not_fine"), [
    ("银行股，市盈率一定要低于15倍", "银行股，市盈率不一定要低于15倍"),
    ("再看看市净率低于1倍的", "再不看市净率低于1倍的"),
    ("已经破净的银行股", "已经不看破净的银行股"),
    ("两个条件：低估值、高股息", "两个名单：低估值、高股息"),
    ("估值：低；市盈率低于20倍", "估值：高；市盈率低于20倍"),
    ("成长：净利润增速大于20%", "成长：市盈率低于20倍"),
    ("行业：不限；股息率高于3%", "行业：不限；股息率高于3%，银行股"),
    ("剔除项：银行；股息率高于3%", "剔除项：市盈率高于30倍；股息率高于3%"),
    ("剔除银行后，近一年上涨的公司", "剔除银行，近一年上涨的公司"),
    ("没有亏损和市盈率低于15倍的", "没有亏损和市盈率高于50倍的"),
    ("沪深300里股息率高于3%、市盈率低于15倍的银行股", "沪深300里股息率高于3%，市盈率低于15倍的银行股、白酒股市净率低于5倍"),
    ("银行股帮我找市净率低于1倍的", "银行帮我找市净率低于1倍的"),
    ("近一年下跌，市盈率要低于15倍", "市盈率高于30倍，净利润增速要高于50%"),
    ("近一个月（20个交易日）涨幅超过10%", "近一个月（60个交易日）涨幅超过10%"),
    ("剔除上市不满一年的新股，股息率高于3%", "剔除上市不满两年的新股，股息率高于3%"),
])
def test_a_near_miss_is_not_let_through_with_it(fine, not_fine):
    assert reading(fine) is not None, JUDGE.got(fine)
    assert reading(not_fine) is None, not_fine


def test_a_finished_exclusion_does_not_swallow_what_comes_next():
    """“剔除银行后，白酒股”是要白酒；“剔除银行，白酒股”才是一列剔除清单。"""
    for no, after, sep in itertools.product(["剔除", "去掉", "排除"], ["后", "以后", "之后"], ["，", " ", ""]):
        assert reading(f"{no}银行{after}{sep}白酒股") == reading("白酒股"), (no, after, sep)
        assert reading(f"{no}银行{after}{sep}白酒也不要") == reading("剔除银行、白酒"), (no, after, sep)
    assert reading("剔除银行，白酒股") == reading("剔除银行、白酒") == reading("剔除银行、白酒吧")
    assert reading("不要银行，白酒股吧") is None                         # 像是换成看白酒，也像接着剔除


# ── 四、最普通的两两组合都要能用 ─────────────────────────────────────────────
VAGUE = ["高股息", "低估值", "高成长", "现金流好", "负债低", "走势平稳", "成交活跃", "估值合理", "高ROE", "破净", "便宜", "低波动"]
EXACT = ["市盈率低于30倍", "股息率高于3%", "负债率低于60%", "净利润增速大于20%", "近一年涨幅大于10%", "60日波动率低于30%", "日均成交额大于1亿", "上市超过3年", "PE<20", "最大回撤小于20%"]
SHAPES = ["{a}、{b}的银行股", "{b}、{a}的银行股", "{a}且{b}的公司", "沪深300里{a}、{b}的银行股", "银行股，{a}，{b}", "{a}的银行股，{b}", "帮我找{a}、{b}的公司", "剔除ST后，{a}、{b}的公司", "既{a}又{b}的公司", "{a}，并且{b}"]


@pytest.mark.parametrize("shape", SHAPES)
def test_a_vague_wish_and_a_number_can_always_be_combined(shape):
    """“高 ROE、负债率低于 60% 的银行股”这样的句子，拦下来等于不能用。"""
    pairs = list(itertools.product(VAGUE, EXACT)) if "既" not in shape else [(a, b) for a, b in itertools.permutations(VAGUE, 2)]
    stopped = [q for a, b in pairs if reading(q := shape.format(a=a, b=b)) is None]
    assert not stopped, (len(stopped), stopped[:6])
