"""反复重复同一小段也要很快读完。

正则里只要有一处“同样的字有两种切法”（“股票”既能当“股票”又能拆成“股、票”），重复几十个字就会成倍变慢，
一条 100 字的请求能把整个服务卡住。这里单独开一个进程跑，真卡住了也只是这条测试失败。
"""
from __future__ import annotations

import subprocess
import sys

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
