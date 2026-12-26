"""反复重复同一小段也要很快读完。

正则里只要有一处“同样的字有两种切法”（“股票”既能当“股票”又能拆成“股、票”），重复几十个字就会成倍变慢，
一条 100 字的请求能把整个服务卡住。这里单独开一个进程跑，真卡住了也只是这条测试失败。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HEADS = ["高股息", "市盈率低于15倍的", "剔除银行", "近一年", ""]
PIECES = ("的股|股票|全都|全部|而且|之类的|有没有|都|的|也|公司|企业|行业|这些|那种|一直|还有|以及|和|、| |，|。|要|我们|给我|帮我|先|很|比较|一|1|零|年|个月|近一年|同比|增长|了|吧|不|没有|不要|别|"
          "至少|以上|以下|到|-|%|倍|(|)|并且|但|又|就|可以|是|银行|白酒、|ST、|剔除|除了|保留|高股息|低估值|市盈率|市盈率低于15倍|或者|如果|其他|\n|\u3000|𠮷|a|pe |>").split("|")
CODE = """
import sys, time
from mingshai.parse_rules import parse
from mingshai.store import load_demo
industries = load_demo().industries
for text in sys.stdin.read().split(chr(1)):
    start = time.process_time()
    parse(text, industries)
    print(round(time.process_time() - start, 3), flush=True)
"""


def test_repeating_a_phrase_never_stalls_the_parser():
    texts = [(head + piece * 300)[:296] + tail for head in HEADS for piece in PIECES for tail in ("", "高")]
    try:
        run = subprocess.run([sys.executable, "-c", CODE], input=chr(1).join(texts), capture_output=True, text=True, timeout=120, check=True)
        took = [float(x) for x in run.stdout.split()]
    except subprocess.TimeoutExpired as e:
        done = len((e.stdout or b"").split())
        raise AssertionError(f"卡在第 {done + 1} 句：{texts[done][:30]}……") from None
    assert len(took) == len(texts)
    slow = [(t, x[:20]) for t, x in zip(took, texts, strict=True) if t > 2]
    assert not slow, slow[:5]


# 上面是把已知的写法跑一遍，这里直接看正则本身：反复出现的词表里，同一串字只能有一种切法。
# “(?:也|就|也就)*”读“也就也就也就……”有成倍增长的切法，“(?>也|就|也就)*”每一轮只认一种，就不会卡。
LOOPS = r'''
import re, sys
from re import _constants as C, _parser as P
used, real = {}, re._compile
def keep(pattern, flags):
    if isinstance(pattern, str) and sys._getframe(2).f_globals.get("__name__", "").startswith("mingshai"):
        used[pattern] = flags
    return real(pattern, flags)
re._compile = keep
from mingshai import industries, intent, lexicon, parse_llm, parse_rules, scope, wording
from mingshai.store import load_demo
known = load_demo().industries
for text in sys.stdin.read().split(chr(1)):
    parse_rules.parse(text, known)
re._compile = real

def words(seq, cap=400):
    """这段正则能读出来的短串，太多就只留短的；前后查看当成空串。"""
    out = {""}
    for op, av in seq:
        if op is C.LITERAL: more = {chr(av)}
        elif op is C.IN:
            more = set()
            for kind, x in av:
                if kind is C.LITERAL: more.add(chr(x))
                elif kind is C.RANGE: more |= {chr(c) for c in range(x[0], min(x[1], x[0] + 9) + 1)}
                elif kind is C.CATEGORY: more.add(" " if x is C.CATEGORY_SPACE else "5" if x is C.CATEGORY_DIGIT else "x")
                elif kind is C.NEGATE: more = {"甲"}; break
        elif op in (C.NOT_LITERAL, C.ANY): more = {"甲"}
        elif op is C.SUBPATTERN: more = words(av[3], cap)
        elif op is C.ATOMIC_GROUP: more = words(av, cap)
        elif op is C.BRANCH: more = set().union(*(words(b, cap) for b in av[1]))
        elif op in (C.MAX_REPEAT, C.MIN_REPEAT, C.POSSESSIVE_REPEAT):
            low, high, one = av[0], int(av[1]), words(av[2], cap)
            more, now = ({""} if low == 0 else set()), {""}
            for k in range(1, min(high, max(low, 2)) + 1):
                now = {a + b for a in sorted(now, key=len)[:60] for b in sorted(one, key=len)[:60]}
                if k >= low: more |= now
        else: more = {""}
        out = set(sorted({a + b for a in out for b in more}, key=lambda w: (len(w), w))[:cap])
    return out

def ways(word, items, memo):
    if not word: return 1
    if word not in memo: memo[word] = sum(ways(word[len(i):], items, memo) for i in items if word.startswith(i))
    return memo[word]

def loops(seq):
    for op, av in seq:
        if op in (C.MAX_REPEAT, C.MIN_REPEAT):
            if av[1] > 3 and not (len(av[2]) == 1 and av[2][0][0] is C.ATOMIC_GROUP): yield av[2]
            yield from loops(av[2])
        elif op is C.POSSESSIVE_REPEAT: yield from loops(av[2])
        elif op is C.SUBPATTERN: yield from loops(av[3])
        elif op is C.ATOMIC_GROUP: yield from loops(av)
        elif op is C.BRANCH:
            for b in av[1]: yield from loops(b)
        elif op in (C.ASSERT, C.ASSERT_NOT): yield from loops(av[1])

for name, module in list(sys.modules.items()):
    if name.startswith("mingshai."):
        used |= {v.pattern: v.flags for v in vars(module).values() if isinstance(v, re.Pattern)}
print(len(used))
for pattern, flags in used.items():
    for body in loops(P.parse(pattern, flags & ~re.UNICODE)):
        items = {w for w in words(body) if w}
        twice = sorted((w for w in items if ways(w, items, {}) > 1), key=len)[:4]
        if twice: print(pattern[:60].replace("\n", " "), twice)
'''


def test_no_repeated_word_list_can_be_split_two_ways():
    texts = [c["q"] for c in json.loads((ROOT / "eval" / "intent_cases.json").read_text(encoding="utf-8"))["cases"]][::3]
    run = subprocess.run([sys.executable, "-c", LOOPS], input=chr(1).join(texts), capture_output=True, text=True, timeout=300, check=True)
    count, *twice = run.stdout.splitlines()
    assert int(count) > 200, "没有收集到正则，检查本身失效了"
    assert not twice, twice[:5]
