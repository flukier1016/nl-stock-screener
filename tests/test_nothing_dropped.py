"""换一种查法：不看读得对不对，只看改动一处以后有没有反应。

一、把“不、非、除了、如果、去年”这类会改变意思的词插到句子的每个位置，读法必须变，或者停下来问；照旧放行就是把字悄悄丢了。
二、在每个位置加一个空格、把一个字打两遍、把相邻两个字打反，读法只能不变或停下来问；变成另一种读法就是错。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("check_intent", ROOT / "eval" / "check_intent.py")
check_intent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_intent)
JUDGE = check_intent.Judge()

SENTENCES = ["市盈率低于15倍，股息率高于3%的银行股", "剔除银行、证券，ROE大于15%", "高股息、低估值的公司", "近60日涨幅超过10%，日均成交额大于1亿",
             "沪深300里净利润增速大于20%的", "不要银行，毛利率高于30%", "负债率在40%到60%之间，现金流好", "营收增长的白酒股，市净率不超过5倍"]
CHANGES = ["不", "非", "没", "除了", "如果", "最", "曾经", "平均", "可能", "前十", "基金", "预计", "少于", "一半", "剔除", "扣非", "单季", "港股", "同行", "为什么",
           "环比", "单日", "第一", "新高", "除非", "不一定", "不需要", "无所谓", "三年", "每年", "ETF", "美股", "概念", "指数", "两倍", "部分", "而不是", "三季报"]
# 插进去以后确实还是原来的意思
SAME = {"最近60日涨幅超过10%，日均成交额大于1亿", "沪深300指数里净利润增速大于20%的",
        "剔除银行、剔除证券，ROE大于15%", "剔除银行、不证券，ROE大于15%", "剔除银行、没证券，ROE大于15%"}


def reading(query: str) -> str | None:
    shape, issues = JUDGE.got(query)
    return None if issues else json.dumps(shape, sort_keys=True, default=str)


@pytest.mark.parametrize("query", SENTENCES)
def test_a_word_that_changes_the_meaning_is_never_ignored(query: str):
    plain = reading(query)
    assert plain
    ignored = sorted({q for w in CHANGES for i in range(len(query) + 1) if (q := query[:i] + w + query[i:]) not in SAME and reading(q) == plain})
    assert not ignored, ignored[:12]


HARDER = ["市盈率有没有低于15倍的", "股息率能不能高于5%", "剔除金融，以及煤炭、钢铁，股息率大于3%", "金融行业中的银行和保险，市盈率低于8倍",
          "剔除金融股，银行除外", "ROE>=15%，PB<=2", "近一年涨了不到20%", "在证券市场里找市盈率低于15倍的", "PE低于12、股息率高于5%"]


def edits(query: str) -> set[str]:
    spaced = {query[:i] + " " + query[i:] for i in range(1, len(query))}
    twice = {query[:i] + ch + query[i:] for i, ch in enumerate(query) if not ch.isdigit()}
    swapped = {query[:i] + query[i + 1] + query[i] + query[i + 2:] for i in range(len(query) - 1) if not query[i].isdigit() and not query[i + 1].isdigit()}
    return (spaced | twice | swapped) - {query}


@pytest.mark.parametrize("query", [*SENTENCES, *HARDER])
def test_a_typing_slip_never_turns_into_another_reading(query: str):
    plain = reading(query)
    assert plain
    changed = sorted(q for q in edits(query) if (got := reading(q)) is not None and got != plain)
    assert not changed, changed
