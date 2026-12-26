"""“去掉……再解析”“改成……再解析”：点了以后，剩下的要求必须还是原来的意思。

没认出来的话贴着某项要求时，多半在修饰它：“市盈率 15 倍以上的过”去掉“过”就正好相反。所以只有自成一小句的闲话才给按钮。
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from mingshai import lexicon as lx
from mingshai.parse_rules import parse

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_intent", ROOT / "eval" / "check_intent.py")
check_intent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_intent)
JUDGE = check_intent.Judge()
CASES = [c for f in [ROOT / "eval" / "intent_cases.json", ROOT / "eval" / "natural_cases.json", *sorted((ROOT / "eval" / "blind").glob("set*.json"))]
         for c in json.loads(f.read_text(encoding="utf-8"))["cases"]]


def rewrite(query: str, segs: list) -> str:
    """和页面 rewrite() 同一个做法：从后往前按位置改字或去字，再收拾多出来的标点。"""
    for s in sorted(segs, key=lambda s: s.spot[0], reverse=True):
        query = query[:s.spot[0]] + s.suggest + query[s.spot[1]:]
    if segs and all(s.suggest for s in segs):
        return query
    query = re.sub(r"([，。、；,;]\s*)(?:的?\s*[，。、；,;]\s*)+", r"\1", query)
    return re.sub(r"^[\s，。、；,;]+|[\s，。、；,;]+$", "", query)


def press(query: str, rounds: int = 6) -> str:
    """把“去掉”按钮都点掉，直到没有按钮。不点“改成”，那是用户认可了另一种写法。"""
    for _ in range(rounds):
        segs = [s for s in parse(query, JUDGE.ds.industries) if s.spot and not s.suggest]
        if not segs:
            break
        query = rewrite(query, segs)
    return query


@pytest.mark.skipif(not shutil.which("node"), reason="本机没有 node")
def test_the_page_edits_the_same_characters_as_these_tests():
    """页面里那段 JS 和上面的 Python 对同一批句子改出来必须一样；表情符号在 JS 里占两个位置，最容易错位。"""
    source = (ROOT / "mingshai" / "static" / "app.js").read_text(encoding="utf-8")
    body = re.search(r"function rewrite\(q, \.\.\.segs\) \{[\s\S]*?\n\}", source)[0]
    said = ["地铁上随手打的，股息率超过5%的银行股，老妈昨晚唠叨", "😡看缘分，股系率高于3%，🔥看缘分", "看缘分，市盈率低于15倍，看缘分", "股系率高于3%的银行股", " 市盈率低于15倍 ，  看 缘 分  ", "看缘分"]
    jobs = []
    for q in said:
        segs = [s for s in parse(q, JUDGE.ds.industries) if s.spot]
        assert segs, q
        jobs += [(q, [s]) for s in segs] + [(q, segs)] + [(q, [s for s in segs if not s.suggest])]
    asked = json.dumps([[q, [{"spot": s.spot, "suggest": s.suggest} for s in segs]] for q, segs in jobs])
    run = subprocess.run(["node", "-e", body + "\nconsole.log(JSON.stringify(JSON.parse(process.argv[1]).map(([q, segs]) => rewrite(q, ...segs))));", asked],
                         capture_output=True, text=True, check=True, timeout=30)
    for (q, segs), got in zip(jobs, json.loads(run.stdout), strict=True):
        assert got == (rewrite(q, segs) if segs else ""), (q, [s.text for s in segs])


def test_pressing_remove_never_releases_a_sentence_labeled_block():
    released = {}
    for c in CASES:
        if "block" in c and (left := press(c["q"])) != c["q"]:
            shape, issues = JUDGE.got(left)
            if not issues and not JUDGE.empty(shape):
                released[c["q"]] = left
    assert not released


def test_pressing_remove_never_changes_what_a_runnable_sentence_asks_for():
    wrong = {c["q"]: left for c in CASES if "run" in c and (left := press(c["q"])) != c["q"] and JUDGE.judge({**c, "q": left})["outcome"] == "misread"}
    assert not wrong


CHAT = ["地铁上随手打的", "老妈昨晚唠叨", "hello world", "哈士奇拆家", "刚泡完茶", "隔壁老王推门进来"]


def test_small_talk_can_be_pressed_away_and_the_requirements_stay():
    """能执行的句子前后夹一句闲话：或者直接认出是闲话，或者点一下按钮，结果和原句一样；不许变成别的意思。"""
    runnable, pressed, stuck = [c for c in CASES if "run" in c and "known_gap" not in c], 0, []
    for i, c in enumerate(runnable):
        q, chat = c["q"].rstrip("。！？?!，, "), CHAT[i % len(CHAT)]
        said = f"{q}，{chat}" if i % 2 else f"{chat}，{q}"
        left = press(said)
        pressed += left != said
        outcome = JUDGE.judge({**c, "q": left})["outcome"]
        assert outcome != "misread", (said, left)
        if outcome != "ok":
            stuck.append(said)
    assert pressed > len(runnable) * 0.6 and len(stuck) <= len(runnable) * 0.02, (pressed, len(runnable), stuck[:10])


@pytest.mark.parametrize("q", [
    "市盈率15倍以上的过", "市盈率15倍以上的，过", "银行股，也行，股息率高于3%", "银行股，pass，股息率高于3%", "银行股，免，股息率高于3%",
    "黄金铜这些挖矿的，市净率低于3倍", "市盈率8倍以下的，估计全是银行吧？那把银行去掉瞅瞅", "酒和药里头ROE高的", "股息率超过5%的银行股莎啦列出来就行",
    "ROE高于15%，dividend yield要decent", "申万电子里市销率低于3倍的", "扭亏，中证1000", "腰斩了的沪深300", "不要排名靠后的，市盈率低于15倍",
])
def test_words_that_may_change_a_requirement_get_no_button(q):
    segs = [s for s in parse(q, JUDGE.ds.industries) if s.kind in ("unsupported", "refused")]
    assert segs and not any(s.spot and not s.suggest for s in segs), [(s.text, s.spot) for s in segs]


def test_words_split_by_spaces_get_one_button():
    q = "港股我习惯看free cash flow，市现率低于10倍"
    [seg] = [s for s in parse(q, JUDGE.ds.industries) if s.unread]
    assert q[slice(*seg.spot)] == "港股我习惯看free cash flow" and not JUDGE.got(press(q))[1]


EXAMPLES = sorted({(why, ex) for _, why in lx.GAPS for said in re.findall(r"(?:可以写|例如|写成)((?:[、或]?“[^”]+”)+)", why) for ex in re.findall(r"“([^”]+)”", said)})


@pytest.mark.parametrize(("why", "example"), EXAMPLES)
def test_the_wording_we_suggest_really_runs(why, example):
    shape, issues = JUDGE.got(example)
    assert not issues and not JUDGE.empty(shape), (example, [i["message"] for i in issues])
