"""规则解析器：大模型不可用时的兜底，也是大模型输出的对照组。

刻意做成**确定性、可读**的：词表在 :mod:`mingshai.lexicon`，行业说法在
:mod:`mingshai.industries`，这里只管句法。做法是“认领”：每一步把认出来的字标记为已认领，
最后检查还剩哪些字。

1. 不支持的逻辑（或、排名、多年历史……）和合规拦截（预测、承诺、买卖建议）先认领；
2. 行业和剔除项：先找出并列的一串，再判断整串是保留还是剔除；
3. 写明数字的条件：指标 + 比较 + 单位，支持区间、几个指标共用一个比较、数字写在前面；
4. 股票池、固定说法、模糊概念；前后有否定词的一律不执行，不自动取反；
5. 夹在要求之间的字：“其中”“除此以外”“可以”会改变范围或逻辑，意思确定的照着改，不确定的拦下那条要求；
6. 剩下的字只要不在“无害词”名单里，就列为未识别，整句暂停。

第 6 步是底线：以前剩下单个字或纯数字会被静默丢掉，“不是银行股”丢了“不是”就变成只选银行股。
现在宁可多问一句，也不悄悄丢字。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from functools import cache
from math import inf

from . import industries as ind
from . import lexicon as lx
from . import scope, wording
from .dsl import Segment
from .guard import check_value
from .intent import scan
from .lexicon import normalize as normalize  # noqa: PLC0414 —— 大模型解析和测试都从这里取
from .registry import ASK_FOR_PICKS, CONCEPTS, CONCEPTS_BY_ID, METRICS_BY_ID, REFUSE_PATTERNS

_LIST_GAP = re.compile(r"\s*的?\s*(?>(?:、|/|&|和|与|及|以及|跟|还有|\s)\s*)+")
_COMMA = re.compile(r"\s*,\s*")
_NOUN = r"\s*的?\s*(?>公司|企业|个股|股票?|(?<!股)票|标的|那[种些类]|这[种些类])*"
_DROPS_HERE = re.compile(rf"(?:{lx._NEG_VERB})[^,;。!?]*$")                        # 同一小句里前面说过“剔除、不要”
_NEXT_ITEM = re.compile(_NOUN + r"\s*[,;]\s*(?:以及|还有|包括|和|与|及|跟)*\s*")
_CLOSED_LIST = re.compile(r"\s*的?\s*(?:等等?|这些|这类|这种|那些|那类|之类的?)\s*[,;]\s*")   # “不要银行股这类，煤炭股”：清单已经收住，后面那项是接着剔除还是要保留，要问
_GARBLED = re.compile(r"[\s,;的]*[以及还有和与跟再加并股了除][以及还有和与跟再加并股了除\s,;的]*")      # “剔除银行，还还有保险”：连接词打乱了
_AFTER_STOP = re.compile(_NOUN + r"\s*。\s*(?:以及|还有|包括|和|与|及|跟)?\s*")
_CLAUSE_STOP = re.compile(r"[,;。!?()\[\]]|$")
_LIST_TAIL = re.compile(r"(?:\s*(?:等等?|这些|这类|这种|那些|那类|之类的?|什么的|在内))?的?(?>行业|板块|领域|方向|股票?|(?<!股)票|公司|企业|个股|标的)*")
_SWITCHED = re.compile(r"[\s,;吧了]*(?:还是|改成?|换成?|就|那)*(?:只?看看?|要|选|买|找)?\s*")
_ANOTHER_NOT = re.compile(rf"\s*、\s*(?:{lx._NEG_VERB})")                     # 剔除钢铁和煤炭、不要 ST
_CLOSED = re.compile(r"和|与|及|跟|还有")                                  # “甲、乙和丙”：到丙就列完了
_GOES_ON = re.compile(r"\s*(?:$|且|并|而且|同时|然后|再(?!加)|另外|还要|还得|[\s.:~…·—&/-])")          # 清单说完了，后面是另一件事
_SUCH_AS = re.compile(r"\s*的?\s*(?:等等?|之类|这些|这类|这种|那些|那类|一类|这样)的?\s*")               # 银行、券商等金融股
_THEN = re.compile(r"\s*(?:吧|呗|咋样|怎么样|如何|呢)(?=\s*(?:[,;。!?)]|$))")                   # “不要银行，保险吧”：是接着剔除，还是换成看保险
_ONLY_THAT = re.compile(r"\s*也?就?(?:行|可以|好|成|要)(?=\s*(?:的|了|吧)*\s*(?:[,;。!?)]|$))")
_BARE_LEAD = re.compile(r"(?:[\s:、]|(?:请|麻烦|帮我|给我|帮忙)*[把将]|像|什么|比如说?|例如|那些?|这些?|至于|关于|对于|以及|还有|和|跟|与|及|我们?|所有的?|全部的?|凡是)*")
_KEEP_IT = re.compile(r"(?!就(?:行|好|可以|是))(?:的|我|也|都|还是?|就|可以|能|倒是?|要|得|继续|照常|照样|仍然?|单独|一起|一块儿?|一并|帮我|给我|再)*"
                      r"(?:保留|留下来?|留着?|要|看看?|看一?下|找找?|列(?:出来?|一下)?|考虑|可以|行|没问题|不动|不变|算|正常)(?:的|了|吧|啊|就行|就好|一下)*(?=\s*(?:[,;。、!?()\s]|$))")
_QUIET = re.compile(r"(?>[\s的了吧啊哈哦嘛呀啦]|多?谢谢?(?:你|您|大家)?|感谢|拜托|辛苦|麻烦(?:你|您)?|就(?:行|好|可以|是)|即可|即刻)*")       # “……的票，谢谢”
_REST_OF = re.compile(r"\s*,?\s*(?:的|那|其他|其它|别的|其余|剩下|所有|全部|这些?|那些?|\s)*")                       # 除了银行，其他金融股都不要
_KEPT_AFTER = re.compile(r"\s*(?:我们?|还|也|都|就|可以|单独)*(?:要|保留|留下?|留着|看看?|选|买|考虑)(?=\s*(?:的|了|吧)*\s*(?:[,;。、!?)\s]|$))")
_ASIDE = re.compile(r"[\s,;、。(]*(?:但是?|不过|只是|其中|而)?\s*")
_AS_NOUN = re.compile(r"\s*(?:的(?:公司|企业|股票?|票)?|股票?|公司)?\s*(?=[,;。、!?)\s]|$)")
_AND = re.compile(_NOUN + r"\s*(?:、|,?\s*(?:以及|还有|包括|和|与|及|跟))\s*$")
_AND_NEXT = re.compile(_NOUN + r"\s*(?:、|以及|还有|和|与|及|跟)\s*")
_WITHIN = re.compile(r"(?:行业|板块|产业|类|股票?|个股|公司|企业)*\s*(?:里面?|中|当中|之中|内)(?:的)?\s*,?\s*(?:只|就|仅)?(?:要|看|选|买|找|挑|保留|留下?)?\s*")
_BOTH = re.compile(r"\s*(?:同时)?(?:都|均|双双|全都|分别)")
_RATIO = re.compile(r"\s*(?:/|除以|乘以|[×*])\s*")
_LOWER, _UPPER = {">", ">="}, {"<", "<="}      # 写的是下限、写的是上限
_TRIO = {"银行", "证券", "保险", "券商"}
NEG_NUMBER = "暂不对数值条件自动取反，请直接写需要保留的比较方向"
NEG_CONCEPT = "暂不支持对这一说法直接取反，请明确写出指标和比较方向"
ROUGH = "只说了大概，没有确切的数，请写成一个确定的数字"
NO_SIDE = "只写了数字，没有写是以上还是以下"
OPPOSITE = "前后两个方向不一致，请只保留一个"
WHOSE = "分不清这个数说的是前面那一项还是后面那一项，请把指标和数字写在一起，例如“ROE 大于 20%，营收下降”"
# 这几个概念后面单写一个数，说的就是对应的指标
NUMBERED = {"div_high": "div_yield", "roe_high": "roe_ann", "debt_low": "debt_ratio"}
_STILL = re.compile(r"\s*了?的?\s*,?\s*(?:不过|但是?|只是|而且|并且|同时|且)?\s*(?:这段时间|这?期间)?\s*")
_PRICED = {"pe_ttm", "pb_mrq", "ps_ttm", "pcf_ttm"}          # 都是估值，可以互相替代
_DAYS = re.compile(r"_(\d+)d$")                               # 指标按多少个交易日算
HALF_ROE = "目录里的 ROE 是中报乘以 2 的年化值，和“中报 ROE”不是一个数，请写成“ROE 大于 15%”"
KEEP_OR_DROP = "分不清“{}”是要保留还是剔除，请写成“只看……”或“不要……”"
LISTED, EITHER = scope.LISTED, scope.EITHER


@dataclass(frozen=True)
class _Mention:
    """一处指标。“营收和净利润增速”这种连写会带两个指标。"""

    a: int
    b: int
    metrics: tuple[tuple[str, int], ...]      # (指标编号, 方向)
    issue: str = ""                           # 认出了说法，但没有对应口径
    bare: str = ""                            # 不带数字时的含义：“近一年上涨的”是大于 0
    half: bool = False                        # 前面写了“中报”
    ratio: bool = False                       # “经营现金流净额/净利润”：写的是倍数，指标的单位是 %


@dataclass(frozen=True)
class _Pred:
    """一段比较：低于 15 倍、10 到 20 倍、为正、低于行业中位数……"""

    a: int
    b: int
    op: str = ""
    nums: tuple[lx.Num, ...] = ()
    basis: str = "absolute"
    times: float = 1.0
    kind: str = "num"                         # num / range / sign / doubled / basis
    issue: str = ""
    grew: bool = False                        # 数字前写了“涨了、增长了”，只能接在增速和涨幅后面

    @property
    def side(self) -> str:
        return "low" if self.op in _LOWER else "high" if self.op in _UPPER else "both"


def _wider(mine: Segment, default) -> bool:
    """自己写的数有没有放宽默认口径：任何一头比默认的更远就算。"""
    def ends(op: str, value) -> tuple[float, float]:
        if op == "between":
            return float(value[0]), float(value[1])
        return (float(value), inf) if op in _LOWER else (-inf, float(value))

    (lo, hi), (at_least, at_most) = ends(mine.op, mine.value), ends(default.op, default.value)
    if hi <= at_least or lo >= at_most:
        return False                                         # 低估值，市盈率高于 30 倍：自相矛盾，留给冲突检查
    return (hi != inf and hi > at_most) or (lo != -inf and lo < at_least)


@dataclass
class _Run:
    """一串并列的行业或剔除项，以及它前后的否定词。"""

    hits: list[tuple[int, int, str, str]]     # (起, 止, 类别, 写法)
    a: int
    b: int
    before: re.Match | None = None
    after: re.Match | None = None
    spared: set[str] = field(default_factory=set)             # “剔除金融股，银行除外”：不剔除的那几个
    counted: bool = False                     # “银行和保险两个板块都不要”：点明了是哪几个，不往前管
    wanted: bool = False                      # “银行、证券都可以”
    done: bool = False                        # “剔除银行后，白酒股”：清单到“后”为止，后面说的是要什么
    upto: int = 0
    since: int = -1                           # “除了银行，其他金融股都不要”：从“除了”说起

    @property
    def kinds(self) -> set[str]:
        return {k for _, _, k, _ in self.hits}

    @property
    def start(self) -> int:
        return self.since if self.since >= 0 else self.before.start() if self.before else self.a

    @property
    def end(self) -> int:
        return max(self.upto, self.after.end() if self.after else self.b)


@dataclass
class Reading:
    """一句话读完以后：每个字是认出来了、无害，还是没认出来。大模型的补充要按位置和它核对。"""

    text: str = ""
    segments: list[Segment] = field(default_factory=list)
    known: list[bool] = field(default_factory=list)          # 规则已经认出来的字
    unread: list[tuple[int, int]] = field(default_factory=list)

    def fills(self, quote: str) -> list[tuple[int, int]]:
        """一段引文落在哪些没认出来的字上。只要沾到规则已经认出来的字就不算：不能拿整句话当出处。"""
        q = lx.normalize(quote)
        spots = [m.span() for m in re.finditer(re.escape(q), self.text)] if q else []
        return [(a, b) for a, b in spots if not any(self.known[a:b]) and any(a < y and x < b for x, y in self.unread)]

    def unexplained(self, quotes: list[str]) -> list[str]:
        """这些引文都解释过之后，还有哪些字没人解释。"""
        done = [False] * len(self.text)
        for a, b in (span for q in quotes for span in self.fills(q)):
            done[a:b] = [True] * (b - a)
        out = []
        for a, b in self.unread:
            rest = "".join(" " if done[i] else self.text[i] for i in range(a, b))
            out += [x for x in re.split(r"[\s,;。、!?]+", rest) if _Parser._residue(lx.fold(x))]
        return out


class _Parser:
    def __init__(self, query: str, industries: dict[str, str]):
        self.raw = query
        self.t = lx.normalize(query)
        self.u = lx.fold(self.t)
        self.fixed = lx.correct(self.t)                # 只改错字、不动提问的字，用来告诉用户按什么理解
        self.table = industries
        self.taken = [False] * len(self.t)
        self.found: list[tuple[int, int, Segment]] = []
        self.unread: list[tuple[int, int]] = []        # 没认出来的字
        self.picks: list[tuple[int, int]] = []         # “推荐”两个字的位置，最后再定是拒绝还是当“找”理解
        self.excluded_until: set[int] = set()          # 剔除清单里每一项的结尾，后面接“、和”的还在清单里
        self.excluded_from: set[int] = set()           # “……不要”往前管到的那一项从哪里开始
        self.swept_from: set[int] = set()              # 同上，但写了“都不要”，前面隔着逗号的也算
        self.shape: dict[int, tuple[str, int]] = {}    # 行业和剔除项在骨架里是哪个字母、属于哪一串
        self.marks: dict[int, str] = {}                # 认领掉、但骨架里还要留着的字
        self.has_not: set[int] = set()                 # “没有 ST”“无亏损”的结尾：后面用顿号接着的，可能也是“没有”

    # ── 基础动作 ─────────────────────────────────────────────────────
    def free(self, a: int, b: int) -> bool:
        return a < b and not any(self.taken[a:b])

    def claim(self, a: int, b: int) -> None:
        self.taken[a:b] = [True] * (b - a)

    def add(self, a: int, b: int, kind: str, **kw) -> None:
        """认领一段原文并记录它的意思。同一段文字可以产生多条（“营收和净利润增速都超过 20%”）。"""
        text = self.t[a:b].strip(" ,、。;")
        if self.fixed[a:b] != self.t[a:b] and kind == "explicit":
            kw["reason"] = "；".join(x for x in (kw.get("reason"), f"按“{self.fixed[a:b].strip()}”理解") if x)
        self.claim(a, b)
        self.found.append((a, b, Segment(text=text, kind=kind, **kw)))

    def negation_before(self, a: int) -> re.Match | None:
        """紧挨在前面的否定词。"""
        m = lx.NEG_BEFORE.search(self.u[:a])
        return m if m and not any(self.taken[m.start():a]) else None

    def negation_after(self, b: int) -> re.Match | None:
        """紧跟在后面的“……不要”“……除外”。已经归了别的行业的不算。"""
        m = lx.NEG_AFTER.match(self.u, b)
        return m if m and not any(self.taken[b:m.end()]) else None

    def negated(self, a: int, b: int) -> tuple[int, int, str] | None:
        """这段话在不在否定范围里；在就返回连同否定词在内的范围，以及是不是夹在剔除清单里。

        剔除清单也算：“剔除 ST、市盈率高于 50 倍的”“小盘股和银行股都不要”里，条件和行业是并列的，
        不能只剔除行业、反过来把条件当成要求。“不要银行，还有股息率要高于 3%”写明了“要”，是另一条。
        """
        before, after = self.negation_before(a), self.negation_after(b)
        lo = before.start() if before else a
        if not before and (j := _AND.search(self.u[:a])) and self._still_listing(j) and not re.search(r"[要得需]|必须|至少", self.u[a:b]):
            lo = j.start()
        ahead = _AND_NEXT.match(self.u, b)
        if lo == a and not after and not (ahead and ahead.end() in self.excluded_from):
            return None
        return lo, (after.end() if after else b), "" if before or after else LISTED

    def _still_listing(self, joint: re.Match) -> bool:
        """这个顿号、逗号或“和”前面，是不是剔除清单里的一项。"""
        return any(i in self.excluded_until for i in range(joint.start(), joint.end()))

    # ── 1. 不支持的逻辑、合规 ─────────────────────────────────────────────
    def blocked(self) -> None:
        for m in lx.NO_RANKING.finditer(self.u):
            self.claim(*m.span())
        for code, a, b, message in scan(self.t):
            if not self.free(a, b):
                continue
            if code == "unsupported_window" and (p := self.predicate(b)):
                b = p.b
            self.add(a, b, "unsupported", reason=message)
        for pat, why in REFUSE_PATTERNS:
            for m in re.finditer(pat, self.u):
                if not self.free(*m.span()):
                    continue
                if pat == ASK_FOR_PICKS:
                    self.picks.append(m.span())
                    self.claim(*m.span())
                    self.marks[m.start()] = "荐"             # “券商推荐的……”和“推荐几只……”不是一回事，留给最后一步看
                else:
                    self.add(*m.span(), "refused", reason=why)

    def asks_for_picks(self) -> None:
        """“推荐几只股票”是要买卖建议；“推荐股息率高于 3% 的”只是在说“找”，条件写明了就照条件筛。"""
        if any(s.kind in ("explicit", "concept", "industry", "universe") for _, _, s in self.found):
            return
        for a, b in self.picks:
            self.add(a, b, "refused", reason="直接买卖建议")

    def slips(self) -> None:
        """漏字、重复、颠倒：指出来问，不猜。"""
        field = f"(?:{ind.pattern(self.table).pattern})"
        near = [(re.compile(rf"(?<=[,;。!?])\s*股(?=除|不|别|剔|去|{field})"), "“股”像是打错了位置，请检查前后两句"),
                (re.compile(rf"[要再]不(?={field})"), "“要不、再不”分不清是“或者”还是“不要”，请写成“只看……”或“不要……”")]
        for rx, why in (*lx.SLIPS, *near):
            for m in rx.finditer(self.u):
                if self.free(*m.span()):
                    self.add(*m.span(), "unsupported", reason=why.format(self.t[m.start():m.end()].strip()))

    def ordinals(self) -> None:
        """“1. 股息率≥3%；2. 市盈率≤12 倍”里的序号不是数值。"""
        last = 0
        for m in lx.ORDINAL.finditer(self.u):
            n = lx._value(re.sub(r"[^\d一二三四五六七八九十]", "", m.group()))
            if n is not None and self.u[:m.start()].strip() and n != last + 1:
                continue                                     # “PE 低于 1 2、……”“市盈率低 20、……”：不接着前一个序号，就还是数字
            last = int(n or 0)
            if self.free(*m.span()) and not re.search(r"(?:[于过到为是在约超达<>=≤≥]|至少|最[多少高低])\s*$", self.u[:m.start()]):     # “低于 20、”里的 20 不是序号
                self.claim(*m.span())
                self.marks[m.start()] = ";"

    def keep_out(self) -> None:
        """“别把医药股算进来”：先把后半截认领掉，前面的“别把”按剔除处理。"""
        for m in lx.KEEP_OUT.finditer(self.u):
            if self.free(*m.span("tail")):
                self.claim(*m.span("tail"))

    def additive(self) -> None:
        """“除了高股息，还要低估值”两样都要：“除了……以外”只是连接词，认领掉就行。"""
        for m in lx.ADDITIVE.finditer(self.u):
            what, rest = m["what"], self.u[m.end("more"):]
            if re.match(r"[^,。;!?]*?(?:不(?:要|看|选|买|碰|考虑)|别要|剔除|排除|去掉)(?:[的了吧掉]|$|[,。;!?])", rest):
                continue                                     # “除了银行，还有保险也不要”：两个都剔除
            has = ind.pattern(self.table).search(what) or any(re.search(p, what) for _, p in lx.FLAGS)
            if m["verb"] == "除" and not m["outside"] or has and m["more"] not in ("还", "也"):       # “除银行，还有保险”：是“除了”还是“剔除”
                if self.free(*(span := (m.start(), m.end("outside" if m["outside"] else "what")))):
                    self.add(*span, "unsupported", reason="分不清这里是剔除还是保留，请写成“不要……”或“只看……”")
                continue
            named = ind.pattern(self.table).match(rest, re.match(r"(?:要|想|得|看|买|选|有|可以|需要|考虑|包括|\s)*", rest).end())
            if has and (not named or re.compile(r"[^,。;!?]*?(?:(?<!除)[之以]?外(?!资|贸)|除外)").match(rest, named.end())):
                # “除了银行，还要 PE 低于 15 倍”“除了券商，还要银行以外的”：前一个是保留还是剔除，两种读法都说得通
                if self.free(*(span := (m.start(), m.end("outside" if m["outside"] else "what")))):
                    self.add(*span, "unsupported", reason="分不清这里是剔除还是保留，请写成“不要……”或“只看……”")
                continue
            self.claim(*m.span("verb"))
            self.marks[m.start()] = "除"
            if m["outside"]:
                self.claim(*m.span("outside"))

    # ── 2. 行业和剔除项 ─────────────────────────────────────────────────
    def items(self) -> None:
        runs: list[_Run] = []
        for hits in self._runs():
            for r in self._split(hits):
                if not (runs and self._belongs(runs, r)):
                    runs.append(r)
        runs = self._over_a_stop(runs)
        chain: list[_Run] = []                               # 用逗号一项一项列出来的
        for r in runs:
            closed = chain and not r.before and _CLOSED_LIST.fullmatch(self.u, chain[-1].end, r.a)
            if chain and (r.before or closed or not _NEXT_ITEM.fullmatch(self.u, chain[-1].end, r.a)):
                gap = _GARBLED.fullmatch(self.u, chain[-1].end, r.a)
                unclear = (closed or gap) and not r.before and not r.after and self._dropped(chain)
                self._settle(chain)
                chain = []
                if unclear:                                  # 剔除银行，还还有保险；不要银行股这类，煤炭股
                    self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[r.a:r.b]))
                    continue
            chain.append(r)
        if chain:
            self._settle(chain)

    def _over_a_stop(self, runs: list[_Run]) -> list[_Run]:
        """“不要银行。保险，券商之类的”“银行。证券，保险都不要”：隔着句号，分不清前后是不是一列，要问。"""
        kept: list[_Run] = []
        for k, r in enumerate(runs):
            before = runs[k - 1] if k else None
            stop = before and not r.before and _AFTER_STOP.fullmatch(self.u, before.end, r.a)
            semi = before and not r.before and ";" in self.u[before.end:r.a] and _NEXT_ITEM.fullmatch(self.u, before.end, r.a)
            wanted, had = (lx.WANTED.search(self.u[max(self.u.rfind(c, 0, x.a) for c in ",;。!?") + 1:x.a]) for x in (r, before or r))
            swept = next((x.after for x in runs[k:] if x.after or x.before), None)
            goes_on = stop and self._dropped(runs[:k]) and before.before and not r.after and self._alone(r.b)
            goes_back = (stop or semi) and swept and lx.SWEEP.search(swept.group()) and not self._dropped(runs[:k]) and not had and not runs[-1].counted
            if not wanted and (goes_on or goes_back):
                self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[r.a:r.b]))
                continue
            kept.append(r)
        return kept

    def _run(self, hits: list, negated: bool = True) -> _Run:
        """给一串并列的行业或剔除项配上前后的否定词。“银行和保险这两个行业”“都要”只是把前面再数一遍。"""
        r = _Run(hits, hits[0][0], hits[-1][1])
        if r.kinds == {"industry"}:
            if (m := lx.COUNTED.match(self.u, r.b)) and (m["n"] == "几" or lx.cn_number(m["n"]) == len(hits)):
                r.b, r.counted = m.end(), True
            m = lx.ALL_WANTED.match(self.u, r.b)
            if m and (not re.search(r"行|可以", m.group()) or (len(hits) > 1 and not lx.WHETHER.search(self.u[:r.a]))):
                r.b, r.wanted = m.end(), True
        if negated:
            r.before = self.negation_before(r.a)
        r.after = self.negation_after(r.b)
        if r.before and not r.after and (m := lx.AFTERWARDS.match(self.u, r.b)):
            r.b, r.done = m.end(), True
        return r

    def _split(self, hits: list) -> list[_Run]:
        """一串里有的要、有的不要时拆开；分不清就拦下。"""
        r = self._run(hits)
        shown = self.t[r.a:r.b]
        spaced = max((i for i in range(1, len(hits)) if self.u[hits[i - 1][1]:hits[i][0]].isspace()), default=0)
        if r.before and r.wanted and r.before["verb"] in lx.EXCEPT and not spaced:
            r.wanted = False                                 # 除了银行、券商都可以：“都可以”说的是剩下的
        if r.before and r.wanted:                            # 不含医药 银行、证券都可以
            if spaced:
                return [self._run(hits[:spaced]), self._run(hits[spaced:], negated=False)]
            self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(shown))
            return []
        if r.before and r.after and spaced and lx.TOO.match(r.after.group()):          # 不要银行 白酒也不要
            return [self._run(hits[:spaced]), self._run(hits[spaced:], negated=False)]
        kept = self._kept(r) if r.before and not r.after else None
        if (len(hits) > 1 and r.before and not r.after and r.before["verb"] not in lx.EXCEPT and self._alone(r.b) and not self._quiet(r.b)       # 剔除金融股、银行保留
                or kept and ("留" in kept.group() or r.before["verb"] in lx.EXCEPT) and not re.match(r"\s*(?:都|全)", kept.group())):                                     # 除了银行保留，其他都不要
            self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(shown))
            return []
        cut = next((i for i, h in enumerate(hits) if (h[2] == "industry") != (hits[0][2] == "industry")), 0)
        if cut and r.before and lx.STATE_NOT.fullmatch(r.before["verb"]):       # 非 ST、银行股：“非”只管 ST
            if r.before["verb"] not in lx.HAS_NOT:
                return [self._run(hits[:cut]), self._run(hits[cut:], negated=False)]
            self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(shown))
            return []
        if len(hits) > 1 and r.after and not r.before and lx.SWEEP.search(r.after.group()) and not self._listed_bare(r):
            self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(shown))         # 看券商 银行股都不要
            return []
        if len(hits) > 1 and r.after and not r.before and not lx.SWEEP.search(r.after.group()):
            spaced = self.u[hits[-2][1]:hits[-1][0]].isspace()
            if lx.WANTED.search(self.u[:r.a]) and spaced:                        # 只看银行 保险不要
                return [self._run(hits[:-1]), self._run(hits[-1:])]
            if spaced or not self._listed_bare(r):
                self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(shown))
                return []
        return [r]

    def _belongs(self, runs: list[_Run], r: _Run) -> bool:
        """后一串是在说前一串：范围套范围、例外，或者中间的“不要”归前面那个。返回 True 表示已经并进去或拦下了。"""
        prev = runs[-1]
        if (prev.before and not prev.after and not r.before and not r.after and "industry" not in prev.kinds and "industry" in r.kinds and re.search(r"[^的\s]\s+$", self.u[prev.a:r.a])
                and not lx.STATE_NOT.fullmatch(prev.before["verb"])):
            self.add(prev.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[r.a:r.b]))           # 排除：ST 银行 证券
            runs.pop()
            return True
        if prev.kinds != {"industry"}:
            verb = lx.DROPPED_RIGHT_AWAY.match(self.u, prev.b) if r.before and not prev.before else None
            if verb and verb.end() >= r.before.end("verb") and not self.u[r.before.start() - 1].isspace() and " " in self.u[r.before.end("verb"):r.a]:
                prev.after, r.before = prev.after or verb, None                 # 亏损的去掉 银行股：“去掉”贴着前面，只管前面
                return False
            return self._not_that(runs, r)
        near = lx.DROPPED_RIGHT_AWAY.match(self.u, prev.b)
        shared = r.before and near and prev.b <= r.before.start("verb") < near.end()            # 金融股一律剔掉 军工；白酒股我不碰银行股看看：同一个词，只能管一头
        if r.before and r.before.start() >= prev.b and (shared or not self.u[prev.b:r.before.start()].strip(" 的股票都也全")):
            mine = self._whose_not(prev, r)
            if mine == "?":
                self.add(prev.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[prev.a:r.b]))
                runs.pop()
                return True
            if mine == "prev":                               # 白酒不要 银行；银行不要券商要
                prev.after, r.before = lx.DROPPED_RIGHT_AWAY.match(self.u, prev.b), None
                if m := _KEPT_AFTER.match(self.u, r.b):
                    r.b, r.after = m.end(), None
                return False
            prev.after = None
        if r.kinds != {"industry"}:
            return False
        inner, outer = self._codes(r.hits), self._codes(prev.hits)
        apart = r.after and r.after["outside"] and (r.after["outside"] == "除外" or re.match(r"\s*(?:[,;。!?)]|$)", self.u[r.end:]))       # “银行以外的破净股”不是例外
        kept = not r.before and not r.after and self._kept(r)                # 剔除金融股，银行保留
        aside = kept or r.after and (apart or "不算" in r.after.group()) or r.before and r.before["verb"] in lx.EXCEPT | lx.NOT_INCLUDING
        paired = r.before and r.after and not (r.before["verb"] in lx.EXCEPT and r.after["outside"])      # “非银行除外”是两层否定，“除了银行以外”不是
        if aside and not paired and inner < outer and self._dropped(runs) and _ASIDE.fullmatch(self.u, prev.end, r.start):
            prev.spared, prev.upto = self._names(r.hits), kept.end() if kept else r.end          # 剔除金融股，银行除外
            return True
        spared = prev.before and prev.before["verb"] in lx.EXCEPT or prev.after and prev.after["outside"]
        dropped = r.after and not r.after["outside"] or r.before and r.before["verb"] not in lx.THE_REST
        if spared and dropped and not (r.before and r.after) and outer < inner and not self._dropped(runs[:-1]) and _REST_OF.fullmatch(self.u, prev.end, r.start):
            if prev.after and "," in self.u[prev.end:r.start]:                   # 保险除外，不要金融股
                self.add(prev.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[prev.a:prev.b]))
                runs.pop()
                return True
            r.spared, r.since = self._names(prev.hits), prev.start               # 除了银行，其他金融股都不要；银行以外的金融股都不要
            runs[-1] = r
            return True
        if spared and r.after and lx.SWEEP.search(r.after.group()) and not r.before and _NEXT_ITEM.fullmatch(self.u, prev.end, r.a):
            self.add(prev.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[prev.a:prev.b]))     # 除了银行，白酒都不要
            runs.pop()
            return True
        if self._not_that(runs, r):
            return True
        if r.before or prev.after or not _WITHIN.fullmatch(self.u, prev.hits[-1][0] + len(prev.hits[-1][3]), r.a):
            return False
        listed = [self._codes([h]) for h in prev.hits]
        again = [self._codes([h]) for h in r.hits]
        if len(listed) > 1 and all(c in listed for c in again) and not prev.before:
            runs[-1] = _Run(r.hits, prev.a, r.b)             # 银行、白酒里只看白酒：从列出来的几个里挑
            runs[-1].upto = r.b
            return True
        if again == listed[-1:] and len(runs) > 1 and runs[-2].kinds == {"industry"}:
            self.add(r.a, r.end, "unsupported", reason="前面已经写了别的行业，这里又从里面挑，请只保留要看的行业")
            return True                                      # 银行，白酒里只看白酒
        if not inner <= self._codes(prev.hits[-1:]):
            self.add(prev.start, r.end, "unsupported", reason=f"“{prev.hits[-1][3]}”里没有“{r.hits[0][3]}”，请直接写要看的行业")
            runs.pop()
            return True
        if r.after:                                          # 金融股里银行不要：大类留着，只去掉一个
            return False
        whole = _Run([*prev.hits[:-1], *r.hits], prev.a, r.b, prev.before)
        whole.upto = r.b
        runs[-1] = whole                                     # 医药和金融股里的银行：“里的”只管最后那个大类
        return True

    def _not_that(self, runs: list[_Run], r: _Run) -> bool:
        """“剔除银行、券商，而不是保险”“不要银行、保险，除了券商”：后面这个是例外还是也要剔除，两种读法都有。"""
        head = next((x for x in reversed(runs) if x.before or x.after), None)
        if not r.before or r.before["verb"] not in lx.THE_REST or not self._dropped(runs) or not _ASIDE.fullmatch(self.u, runs[-1].end, r.start):
            return False
        if head and head.before and head.before["verb"] in lx.THE_REST and self.u[r.before.start() - 1] != "而":
            return False                                     # 不是银行，不是保险：说法一样，都剔除
        if r.before["verb"] == "非" and {*runs[-1].kinds, *r.kinds} != {"industry"}:
            return False                                     # 剔除 ST，非次新
        self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(self.t[r.a:r.b]))
        return True

    def _dropped(self, runs: list[_Run]) -> bool:
        """最后这一项是不是要剔除的：自己带着否定，或者跟在“剔除……，”后面。"""
        for k in range(len(runs) - 1, -1, -1):
            if runs[k].before or runs[k].after:
                return True
            if not k or not _NEXT_ITEM.fullmatch(self.u, runs[k - 1].end, runs[k].a):
                return False
        return False

    def _whose_not(self, prev: _Run, r: _Run) -> str:
        """夹在两个行业中间的“不要”管哪一个：看空格贴着谁，再看前面有没有“看”、后面有没有“要”。"""
        u, neg = self.u, r.before
        near_prev, near_next = not u[neg.start() - 1].isspace(), not u[neg.end("verb"):r.a].count(" ")
        if not r.kinds <= {"industry"}:
            return "r"                                       # 银行股不要 ST
        if not lx.DROPPED_RIGHT_AWAY.match(u, prev.b):
            return "r"
        if near_prev and _KEPT_AFTER.match(u, r.b):
            return "prev"                                    # 银行不要券商要
        if near_prev and re.search(r"\s(?:我|就|只)*要$", u[neg.end("verb"):r.a]):
            return "prev"                                    # 白酒股就不要了 要银行股
        if u[neg.end("verb"):r.a].strip().endswith("要") or near_prev and near_next and re.match(r"\s*(?:股票?|的)*(?:就|先|我|也|都|全|一律|统统|一概)|.*了\s*$", u[prev.b:r.a]):
            return "?"                                       # 金融股不要要银行；金融股就不要了银行市盈率低于 10 倍
        if near_prev and not near_next and not lx.WANTED.search(u[:prev.a]):
            return "prev"                                    # 白酒不要 银行；金融股不看 银行里……
        if self._codes(r.hits) < self._codes(prev.hits) or lx.WANTED.search(u[:prev.a]):
            return "r"                                       # 金融股不要银行；看银行不要券商
        if near_prev != near_next:
            return "prev" if near_prev else "r"              # 白酒不要 银行；白酒 不要银行
        return "?"

    def _names(self, hits: list) -> set[str]:
        return {n for _, _, _, word in hits for n in ind.resolve(word, self.table)[0]}

    def _codes(self, hits: list) -> set[str]:
        return {self.table[n] for n in self._names(hits)}

    def _kept(self, r: _Run) -> re.Match | None:
        """后面跟着“保留、留着、看看、也可以”。"""
        return _KEEP_IT.match(self.u, _LIST_TAIL.match(self.u, r.b).end())

    def _alone(self, b: int) -> bool:
        """这一项后面直到逗号，只有“等行业、这些、的票、谢谢”之类的话，没有接着提要求。"""
        rest = self._rest(b)
        return _GOES_ON.match(rest) is not None or not self._residue(rest)

    def _quiet(self, b: int) -> bool:
        """后面直到逗号只有“等行业、的票、谢谢”，或者已经另起一件事。别的话哪怕单看无害，也可能是在说这一项要留着。"""
        rest = self._rest(b)
        return _GOES_ON.match(rest) is not None or _QUIET.fullmatch(rest) is not None

    def _rest(self, b: int) -> str:
        """这一项后面、直到逗号的字，去掉“等行业、的票”。"""
        while b < len(self.u) and self.taken[b]:             # 别把银行“算进来”：后半截已经认领了
            b += 1
        rest = self.u[b:_CLAUSE_STOP.search(self.u, b).start()]
        return rest[_LIST_TAIL.match(rest).end():]

    def _loosely(self, chain: list[_Run], i: int) -> bool:
        """逗号后面这一项还算不算剔除清单里的：“除了白酒，半导体公司”“不是银行股，券商股”“不含医药，芯片 毛利 60% 以上”都说不准。"""
        r, head = chain[i], next((x for x in chain[:i] if x.before), None)
        if r.wanted or not head or chain[-1].after or "," not in self.u[chain[i - 1].end:r.a]:
            return False
        rest = self.u[r.b:_CLAUSE_STOP.search(self.u, r.b).start()]
        if rest[:1].isspace() and self._residue(rest[_LIST_TAIL.match(rest).end():]):
            return True
        after = self.u[chain[-1].end:]
        return head.before["verb"] in lx.EXCEPT | {"不是", "不属于", "并非", "非"} and not re.match(r"[\s,]*(?:的?(?:其他|其它|别的|其余|剩下)|(?:以|之)?外|都|也)", after)

    def _listed_bare(self, r: _Run) -> bool:
        """这一项前面、同一小句里没有别的话，“都不要”才能往前管到它。"""
        lo = max(self.u.rfind(c, 0, r.start) for c in ",;。!?") + 1
        return _BARE_LEAD.fullmatch(self.u, lo, r.start) is not None

    def _instead(self, b: int) -> bool:
        """“看银行股，算了，看券商”：后面紧接着换了一个行业。"""
        at = _SWITCHED.match(self.u, b)
        return at is not None and ind.pattern(self.table).match(self.u, at.end()) is not None

    def _open_ended(self, r: _Run) -> bool:
        """“不要白酒、银行股、市盈率低于 8 倍”：最后一项是一起剔除，还是接着说要什么，两种读法都通。"""
        if not r.before or r.after or len(r.hits) < 2 or r.hits[-1][2] != "industry":
            return False
        gap, rest = self.u[r.hits[-2][1]:r.hits[-1][0]], self.u[r.b:]
        if gap.strip() in ("/", "&") and rest.lstrip().startswith(gap.strip()):
            return True                                      # 不要白酒 & 银行股 & 市盈率低于 8 倍
        if gap.isspace():                                    # 不要白酒 银行股 市盈率低于 8 倍；剔除银行 金融股
            return set() < self._codes(r.hits[:-1]) < self._codes(r.hits[-1:]) or bool(self._residue(rest[_LIST_TAIL.match(rest).end():_CLAUSE_STOP.search(rest).start()]))
        if self._alone(r.b) or _ANOTHER_NOT.match(self.u, r.b):
            return False
        return not (rest.startswith("的") or rest.lstrip().startswith("、") and _CLOSED.search(gap))

    def _settle(self, chain: list[_Run]) -> None:
        """一列行业和剔除项，每一项是保留还是剔除。“剔除银行，券商”管到底，“银行，证券都不要”往前管，其余说不准的要问。"""
        last = chain[-1]
        swept = last.after is not None and not last.before and lx.SWEEP.search(last.after.group()) is not None
        sweeping = len(chain) > 1 and swept and not last.counted
        opened = 0                                           # 前面有“不要、剔除”打头，已经剔除了几项
        for i, r in enumerate(chain):
            shown = self.t[r.a:r.b]
            alone = self._alone(r.b)
            if r.before and r.after and not (r.before["verb"] in lx.EXCEPT and r.after["outside"]):
                self.add(r.start, r.end, "unsupported", reason="这里有两层否定，请直接写要保留或要剔除的行业")
                opened = 0
                continue
            if r.after and re.search(r",.*算了", r.after.group()) and not self._instead(r.end):     # 看银行股，算了，看市盈率低于 20 倍的
                self.add(r.start, r.end, "unsupported", reason=scope.CHANGED)
                opened = 0
                continue
            excluded = bool(r.before or r.after)
            unsure = self._open_ended(r)
            if not excluded and "industry" in r.kinds:
                wanted = r.wanted or lx.WANTED.search(self.u[:r.a]) is not None or re.search(r"[里中内](?:头|面|间)?的?$", self.u[r.a:r.b]) is not None      # 银行板块里，亏损的都不要
                if not wanted and (opened or sweeping) and alone and not self._quiet(r.b):       # 不要白酒股，银行股保留：只看银行，还是不剔除它
                    unsure = True
                elif opened and not wanted:
                    # 剔除 ST，银行股，……；不要银行，保险，券商市盈率……；不要银行；白酒；不要银行，券商就行
                    split = ";" in self.u[chain[i - 1].end:r.a] and (len(chain) == 2 or re.match(r"\s*的?\s*;", self.u[last.end:]))
                    also = not alone and re.search(r"还有|以及|[和与及跟]", self.u[chain[i - 1].end:r.a])      # 剔除银行，还有保险市盈率低于 15 倍
                    unsure = bool(also) or self._loosely(chain, i) or set() < self._codes(chain[i - 1].hits) < self._codes(r.hits) or (alone and (chain[i - 1].kinds != {"industry"} or split or _ONLY_THAT.match(self.u, r.b) or opened == 1 and r is last and _THEN.match(self.u, r.b))) or (not alone and opened > 1)
                elif sweeping and r is not last and not opened and not wanted and alone and (not self._listed_bare(r) or "industry" not in last.kinds):
                    unsure = True                            # 净利下滑超过 20% 的白酒，银行股都不要；帮我列出银行股，ST 都不要；银行股，ST 都不要
                elif not wanted and not sweeping and alone:
                    unsure = any(x.after and "industry" in x.kinds and not (x.after["outside"] and self._codes(x.hits) < self._codes(r.hits))
                                 for x in (*chain[max(i - 1, 0):i], *chain[i + 1:i + 2]))    # 银行，保险不要；“金融股，银行除外”只有一种读法
                excluded = alone and not wanted and (bool(opened) or sweeping)
            elif not excluded and alone:
                excluded = bool(opened) or sweeping
            if unsure:
                self.add(r.start, r.end, "unsupported", reason=KEEP_OR_DROP.format(shown))
                opened = 0
                continue
            self._add_run(r, excluded)
            state = r.before is not None and lx.STATE_NOT.fullmatch(r.before["verb"]) is not None
            if r.before and r.before["verb"] in lx.HAS_NOT:
                self.has_not.add(r.end)
            if opened or (r.before is not None and not (state and "industry" not in r.kinds)):
                opened += 1
            if excluded and (r.after or sweeping) and not opened:
                self.excluded_from.add(r.a)
                if swept:
                    self.swept_from.add(r.a)
            elif r.done:
                opened = 0
            elif excluded and opened and not r.after and not state:
                self.excluded_until.add(r.end)               # “没亏损、负债率低于 60%”是两条描述，不是剔除清单

    def _runs(self) -> list[list[tuple[int, int, str, str]]]:
        """找出所有行业词和剔除项，把用顿号、“和”连着的归成一串。"""
        u, hits = self.u, []
        for m in ind.pattern(self.table).finditer(u):
            a, b = m.span()
            tail = re.compile(r"(?:行业|板块|产业|业(?![务绩态主内])|类)?(?:里的?|中的?)?(?:的)?(?:个?[股鼓谷骨](?![息价东权份本市])票?|公司|企业)?").match(u, b)
            hits.append((a, tail.end() if tail.group().strip("的里中") else b, "industry", m.group()))
        for flag, pat in lx.FLAGS:
            hits += [(m.start(), m.end(), flag, m.group()) for m in re.finditer(pat, u)]
        hits += [(*m.span(), "new", m.group()) for m in lx.UNDER_A_YEAR.finditer(u) if _DROPS_HERE.search(u, 0, m.start())]
        hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
        runs: list[list] = []
        last = -1
        for h in hits:
            if h[0] < last or not self.free(h[0], h[1]):
                continue
            joined = runs and (h[0] == last or _LIST_GAP.fullmatch(u, last, h[0]))
            if runs and not joined and runs[-1][-1][2] == h[2] == "industry" and _SUCH_AS.fullmatch(u, last, h[0]):
                joined = self._codes(runs[-1]) <= self._codes([h])                  # 银行、券商等金融股：说的是整个大类
            if joined and h[0] == last and {runs[-1][-1][2], h[2]} != {"industry"}:
                joined = False                               # “非 ST 银行股”：ST 和银行是两回事
            if joined and not u[last:h[0]].strip(" 的") and runs[-1][-1][2] != h[2]:
                joined = False                               # “剔除 ST 的 银行股”：“的”后面多打了一个空格
            if joined and re.search(r"[里中内](?:头|面|间)?的?$", u[runs[-1][-1][0]:last]):
                joined = False                               # “金融行业中的银行”“银行板块里、ST 除外”是范围套着范围
            (runs[-1].append(h) if joined else runs.append([h]))
            last = h[1]
        return runs

    def _add_run(self, r: _Run, excluded: bool) -> None:
        self.claim(r.start, r.end)
        if not excluded and r.kinds == {"new"} and lx.YOUNG.search(self.u):
            return                                           # 次新股，上市不到 1 年：后面写明了多新才算新
        fields = {h[3] for h in r.hits if h[2] == "industry"}
        behind = r.after is not None and r.before is None
        if not excluded:
            letter = "J" if len(fields) > 1 else "I"
        elif r.after and r.after["outside"] and behind:
            letter = "Z"
        elif r.before and (r.before["verb"] in lx.THE_REST or r.kinds == {"loss"} and r.before["verb"] == "不"):
            letter = "E"                                     # “不亏损的公司”和“非 ST 股”一样，说的是一种公司，不是一个动作
        else:
            letter = ("Y" if behind else "X") if fields else ("G" if behind else "F")
        for i, (a, b, kind, word) in enumerate(r.hits):
            lo = r.start if i == 0 else a
            hi = r.end if len(r.hits) == 1 else b
            self.shape[lo] = (letter, r.a)
            touching = [x for x in r.hits if x is not r.hits[i] and (x[0] == b or x[1] == a)]
            if touching and not {word, *(x[3] for x in touching)} <= _TRIO:
                self.add(lo, hi, "unsupported", reason=f"“{self.t[min(a, *(x[0] for x in touching)):max(b, *(x[1] for x in touching))]}”不是行业表里的名称，请写具体行业")
            elif kind == "industry":
                names = [n for n in ind.resolve(word, self.table)[0] if n not in r.spared]
                note = f"“{word}”按同花顺行业取：{'、'.join(names)}" if len(names) > 1 or (names and names[0] != word) else ""
                self.add(lo, hi, "exclude_industry" if excluded else "industry", industry="、".join(names) or word, industry_codes=[self.table[n] for n in names],
                         reason="；".join(x for x in (note, f"不剔除{'、'.join(sorted(r.spared))}" if r.spared else "") if x))
            elif not excluded:
                self.add(lo, hi, "unsupported", reason=lx.FLAG_ONLY[kind])
            elif kind == "loss":
                self.add(lo, hi, "explicit", metric="pe_ttm", op=">", value=0.0, reason="“不要亏损”= 市盈率(TTM) 为正")
            else:
                self.add(lo, hi, "exclude", metric=kind)

    # ── 3. 写明数字的条件 ───────────────────────────────────────────────
    def mention_at(self, i: int) -> _Mention | None:
        u = self.u
        if m := lx.HALF_YEAR.match(u, i):
            inner = self.mention_at(m.end())
            if inner and not inner.issue:
                ids = {mid for mid, _ in inner.metrics}
                if ids <= lx.HALF_YEAR_OK:
                    return replace(inner, a=i, half=True)
                if "roe_ann" in ids:
                    return _Mention(i, inner.b, inner.metrics, HALF_ROE)
        best: _Mention | None = None
        if m := lx.GROWTH_PAIR.match(u, i):
            order, fell = ("rev_yoy", "np_yoy") if m["rev"] else ("np_yoy", "rev_yoy"), m["down"] or m["less"]      # “分别”要按原文的先后配
            best = _Mention(i, m.end(), tuple((mid, -1 if fell else 1) for mid in order), bare=self._grew(m.group()),
                            issue="前面说的是增速，后面说的是下降，分不清“下降”管几项，请分开写" if fell and (m["own"] or m["own2"]) else "")
        for m in lx.windows(u, i):
            hit = lx.window_metric(m)
            found = _Mention(i, m.end(), (), hit) if isinstance(hit, str) else _Mention(i, m.end(), (hit,), bare=lx.BARE_MOVE.get(m["label"], ""))
            best = found if best is None or found.b > best.b else best
        if run := lx.window_list(u, i):
            end, hits, label = run
            bad = next((h for h in hits if isinstance(h, str)), "")
            best = _Mention(i, end, () if bad else tuple(dict.fromkeys(hits)), bad, bare="" if bad else lx.BARE_MOVE.get(label, ""))
        for rx, mid, sign in lx.METRICS:
            if (m := rx.match(u, i)) and (best is None or m.end() > best.b):
                again = lx.SAME_NAME[mid].match(u, m.end()) if mid in lx.SAME_NAME else None          # 市盈率（PE）
                best = _Mention(i, again.end() if again else m.end(), ((mid, sign),), bare=self._grew(m.group()) if mid in lx.GROWTH else "")
        if m := lx.CASH_RATIO.match(u, i):
            best = _Mention(i, m.end(), (("cash_content", 1),), ratio=True)
        if best is None and (m := lx.BARE_RETURN.match(u, i)):
            best = _Mention(i, m.end(), (), "没有写明看多长时间的涨跌，目前支持近 20、60、250 个交易日，例如“近 60 日涨幅大于 10%”")
        return best

    @staticmethod
    def _grew(text: str) -> str:
        """“营收增长”本身就是一个完整的意思（大于 0），“营收增速”不是。"""
        m = lx.GREW_BARE.search(text)
        return "" if not m else ">" if m["up"] else "<"

    def median(self, i: int) -> _Pred | None:
        m = lx.MEDIAN.match(self.u, i)
        if not m:
            return None
        if m["stat"] is None:
            return _Pred(i, m.end(), kind="basis", issue="没有写明和同行的什么水平比，可以写“市盈率低于行业中位数”")
        if not m["stat"].startswith("中"):
            return _Pred(i, m.end(), kind="basis", issue="只支持和中位数比较，不支持平均值，可以写“市盈率低于行业中位数”")
        times = 1.0
        if m["times"]:
            times = lx._value(m["times"]) or 0.0
        elif m["share"]:
            times = (lx._value(m["share"]) or 0.0) / 100
        elif m["tenth"]:
            times = lx._DIGIT[m["tenth"]] / 10
        elif m["off"]:                                       # 八折、八五折、85 折
            times = float("0." + "".join(str(lx._DIGIT.get(c, c)) for c in m["off"]))
        elif m["half"]:
            times = 0.5
        if lx.read_number(self.u, m.end()):
            return _Pred(i, m.end(), kind="basis", issue="不清楚这个数字是中位数的几倍还是再低多少，可以写“低于行业中位数的 0.8 倍”")
        return _Pred(i, m.end(), basis="industry_median" if m["ind"] else "market_median", times=times, kind="basis")

    def suffix(self, i: int) -> tuple[str, int] | None:
        for op, rx in lx.SUFFIX_OPS:
            if m := rx.match(self.u, i):
                return op, m.end()
        return None

    def predicate(self, i: int) -> _Pred | None:
        """从位置 i 读一段比较；读不出来返回 None，读出来但不能执行的带上原因。"""
        p = self._predicate(i)
        if p and not p.issue and any(n.rough for n in p.nums):
            return replace(p, issue=ROUGH)
        if p and any(n.odd for n in p.nums):
            return replace(p, issue=lx.ODD_NUMBER)
        return p

    def _predicate(self, i: int) -> _Pred | None:
        u = self.u
        j = lx.LINK.match(u, i).end()
        for rx, op in ((lx.POSITIVE, ">"), (lx.NEGATIVE, "<")):
            if m := rx.match(u, j):
                return _Pred(i, m.end(), op, kind="sign", grew=bool(m["grew"]))
        if m := lx.DOUBLED.match(u, j):
            return _Pred(i, m.end(), ">=", kind="doubled")
        if (m := lx.PLUS_MINUS.match(u, j)) and (n := lx.read_number(u, m.end())) and n.value > 0:
            tail = lx.RANGE_TAIL.match(u, n.b) or self._inside(n.b)
            low = lx.Num(-n.value, n.unit, n.a, n.b)
            return _Pred(i, tail.end() if tail else n.b, "between", (low, n), kind="range")
        if (m := lx.APPROX_BEFORE.match(u, j)) and (p := self.predicate(m.end())):
            return _Pred(i, p.b, issue="“大概”“左右”没有明确边界，请写成“以上”“以下”或一个区间")
        for op, rx in lx.PREFIX_OPS:
            if m := rx.match(u, j):
                k = lx.LINK.match(u, m.end()).end()
                if p := self.median(k):
                    s = self.suffix(p.b)                      # 低于行业中位数的八折以下
                    wrong = OPPOSITE if s and (s[0] in _LOWER) != (op in _LOWER) else ""
                    return _Pred(i, s[1] if s else p.b, op, basis=p.basis, times=p.times, kind="basis", issue=p.issue or wrong)
                if grew := lx.GREW.match(u, k):
                    k = grew.end()
                n = lx.read_number(u, k)
                return replace(self._closed(i, op, n), grew=bool(grew)) if n else None
        if m := lx.THAN.match(u, j):
            p, n = self.median(m.end()), lx.read_number(u, m.end())
            if (end := p.b if p else n.b if n else 0) and (side := lx.THAN_SIDE.match(u, end)):
                op = "<" if side["low"] else ">"
                if side["vague"] or (by := lx.read_number(u, side.end())):
                    return _Pred(i, side.end() if side["vague"] else by.b, issue="不清楚要低多少或高多少，可以写“低于行业中位数的 0.8 倍”这样的界限")
                return _Pred(i, side.end(), op, basis=p.basis, times=p.times, kind="basis", issue=p.issue) if p else _Pred(i, side.end(), op, (n,))
            return p if p and p.issue else None
        if p := self.median(j):
            if s := self.suffix(p.b):
                return _Pred(i, s[1], s[0], basis=p.basis, times=p.times, kind="basis", issue=p.issue)
            return None
        n = lx.read_number(u, j)
        if n is None:
            return None
        sep = lx.RANGE_SEP.match(u, n.b)
        if sep and (n2 := lx.read_number(u, sep.end())):
            tail = lx.RANGE_TAIL.match(u, n2.b)
            if tail or not sep["weak"] or "介于" in u[i:j]:
                end = tail.end() if tail else n2.b
                extra = lx.APPROX_AFTER.match(u, end)
                again = None if tail or u[end:].lstrip().startswith("+") else self.suffix(end)
                after = extra.end() if extra else again[1] if again else 0
                if after:
                    return _Pred(i, after, issue="区间后面又写了方向，请只保留一种写法")
                if not n.unit and u[n2.b - 1:n2.b] == "成":              # 三到五成：前一个数也是“成”
                    n = replace(n, value=n.value * 10, unit="pct")
                if not n.unit and n2.unit in lx.AMOUNT and n.value > n2.value:             # 5000 到 1 亿：前一个数的单位没写
                    return _Pred(i, end, issue="区间前面的数比后面大，像是漏写了单位，请两个数都写上单位")
                if shares := self._shares(end, n2):
                    return shares
                return _Pred(i, end, "between", (n, n2), kind="range")
        if s := self.suffix(n.b):
            if m := lx.APPROX_AFTER.match(u, n.b):
                return _Pred(i, max(m.end(), s[1]), issue="“左右”没有明确边界，请写成“以上”“以下”或一个区间")
            return _Pred(i, s[1], s[0], (n,))
        return self._closed(i, "", n)

    def _inside(self, i: int) -> re.Match | None:
        return re.compile(r"\s*(?:以下|内|的范围内?)").match(self.u, i)

    def _shares(self, end: int, n: lx.Num) -> _Pred | None:
        """“5000 万股”说的是股数，不是金额。"""
        m = re.compile(r"\s*(?:股(?![息票价东权份本市民])|手(?!上|里))").match(self.u, end)
        return _Pred(end, m.end(), issue="成交额按金额统计，不按股数") if m and n.unit in lx.AMOUNT else None

    def _closed(self, i: int, op: str, n: lx.Num) -> _Pred:
        """数字后面还可能跟着“左右”或重复的“以上”。"""
        u = self.u
        if n.rough or n.odd:
            return _Pred(i, (self.suffix(n.b) or ("", n.b))[1], issue=ROUGH if n.rough else lx.ODD_NUMBER)
        if m := lx.APPROX_AFTER.match(u, n.b):
            return _Pred(i, m.end(), issue="“左右”没有明确边界，请写成“以上”“以下”或一个区间")
        if shares := self._shares(n.b, n):
            return replace(shares, a=i)
        if not op and lx.AT_LEAST.search(u, i, n.a):
            op = ">="
        if not op:
            return _Pred(i, n.b, "", (n,), issue=NO_SIDE)
        end = n.b
        if (s := self.suffix(end)) and not (op in _UPPER and u[end:s[1]].strip() == "+"):      # “低于 15 倍+ 股息率……”的加号是“和”
            if (s[0] in _LOWER) != (op in _LOWER):
                return _Pred(i, s[1], issue=OPPOSITE)
            end = s[1]
        elif (sep := lx.RANGE_SEP.match(u, end)) and not sep["weak"] and (n2 := lx.read_number(u, sep.end())):
            return _Pred(i, n2.b, issue="比较词和区间写在了一起，请只保留一种写法")
        return _Pred(i, end, op, (n,))

    def fits(self, mention: _Mention, p: _Pred) -> bool:
        return not p.issue and bool(mention.metrics) and all(isinstance(self.convert(mid, sign, p), tuple) for mid, sign in mention.metrics)

    def convert(self, metric: str, sign: int, p: _Pred) -> tuple[str, float | list[float], str, str] | str:
        """(比较符, 数值, 基准, 说明)；单位对不上或有歧义时返回原因。"""
        m = METRICS_BY_ID[metric]
        if p.grew and (metric not in lx.GROWTH | lx.RETURNS or sign < 0):
            return f"“{m.name}”后面写“涨了、增长了”说的是变化，不是数值本身，请写成“{m.name}高于……”，或者改用增速"
        op, note = p.op, "按“年化 ROE（中报 × 2）”理解" if metric == "roe_ann" else ""
        if p.kind == "basis":
            if sign < 0:
                return "“下降”和中位数放在一起容易误解，请改用“增速”或“涨幅”"
            return check_value(metric, op, p.times, p.basis) or (op, p.times, p.basis, note)
        if p.kind == "doubled":
            if metric not in lx.GROWTH | lx.RETURNS or sign < 0:
                return "“翻倍”只能用于增速或涨幅"
            return op, 100.0, "absolute", "“翻倍”= 增长 100% 以上"
        if p.kind == "sign":
            return (lx.FLIP[op] if sign < 0 else op), 0.0, "absolute", note
        units = {n.unit for n in p.nums if n.unit}
        fallback = units.pop() if len(units) == 1 else ""
        values = []
        for n in p.nums:
            word = self.u[n.a:n.b].strip()
            if m.unit == "%" and not n.unit and (not fallback or n is p.nums[-1]) and metric != "div_yield" and re.fullmatch(r"[一二两三四五六七八九]", word):
                return f"“{word}”后面没有写单位，分不清是 {n.value:g}% 还是{word}成（{n.value * 10:g}%），请写明"
            v = _to_unit(metric, m.unit, n.value, n.unit or fallback)
            if isinstance(v, str):
                return v
            values.append(v)
            if m.unit == "亿元" and (n.unit or fallback) != "yi":
                note = f"按 {v:g} 亿元执行"
            elif m.unit == "天" and (n.unit or fallback) == "year":
                note = "一年按 365 天计算"
        if min(values) < 0 and (sign < 0 or metric == "mdd_120d"):
            return "跌幅和回撤请写成正数，例如“回撤不超过 20%”"
        if sign < 0:
            values, op = [-v for v in values], lx.FLIP[op]
            note = f"“{'跌' if metric in lx.RETURNS else '下降'} N%”按涨跌为负执行"
        value: float | list[float] = sorted(values) if op == "between" else values[0]
        if err := check_value(metric, op, value):
            return err
        return op, value, "absolute", note

    def numbers(self) -> None:
        ms: list[_Mention] = []
        i = 0
        while i < len(self.u):
            m = None if self.taken[i] or self.u[i].isspace() else self.mention_at(i)
            if m and self.free(m.a, m.b):
                ms.append(m)
                i = m.b
            else:
                i += 1

        ms = [self._same_window(x, m) for x, m in zip([None, *ms], ms, strict=False)]

        @cache
        def chain(k: int) -> tuple[_Pred, ...]:
            """第 k 处指标后面跟着的比较，最多一低一高两段。后面紧跟别的指标时，要判断数字归谁。"""
            preds: list[_Pred] = []
            pos = ms[k].b
            while len(preds) < 2:
                p = self.predicate(lx.CHAIN.match(self.u, pos).end() if preds else pos)
                if p is None or not self.free(pos, p.b):
                    break
                p = self._from_inside(ms[k], p) if not preds else p
                if ms[k].ratio:
                    unclear = any(not n.unit and 10 < abs(n.value) < 30 for n in p.nums)          # 15 是 15 倍还是 15%，看不出来
                    p = replace(p, nums=tuple(_as_percent(n) for n in p.nums), issue=p.issue or ("没有写是倍还是 %，可以写“大于 1 倍”或“大于 100%”" if unclear else ""))
                both = preds and p.side == preds[0].side and (p.kind == "basis") != (preds[0].kind == "basis")       # 不超过 30 倍且低于行业中位数
                if preds and (p.issue or p.side == "both" or p.side == preds[0].side and not both or not self.fits(ms[k], p)):
                    break
                if preds and re.search(r"[,;、]", self.u[pos:p.a]) and not _AS_NOUN.match(self.u, p.b) and not (
                        (of := re.compile(r"\s*的\s*").match(self.u, p.b)) and ind.pattern(self.table).match(self.u, of.end())):
                    break                                    # 负债率低于 60%，5% 以上的高股息：5% 说的不是负债率；“大于 0、低于 20 倍的保险股”是
                gap = re.compile(r"\s*的?\s*").match(self.u, p.b).end()
                nxt = next((n for n in range(k + 1, len(ms)) if ms[n].a == gap), None)
                if nxt is not None and not chain(nxt):
                    if self._next_owns(ms[k], ms[nxt], p, pos if preds else -1) is True:
                        break                                # 3%以上股息率：数字属于后一个指标
                    if self._next_owns(ms[k], ms[nxt], p, pos if preds else -1) is None:
                        p = replace(p, issue=WHOSE)
                preds.append(p)
                pos = p.b
                if p.issue or p.kind in ("range", "doubled"):
                    break
            return tuple(preds)

        k, floor = 0, 0
        while k < len(ms):
            group = [ms[k]]
            nxt = ms[k + 1] if k + 1 < len(ms) else None
            if nxt and not chain(k) and _RATIO.fullmatch(self.u, ms[k].b, nxt.a) and not _BOTH.match(self.u, nxt.b):
                floor = chain(k + 1)[-1].b if chain(k + 1) else nxt.b
                self.add(ms[k].a, floor, "unsupported", reason="读起来是两个指标相除或相乘，目录里没有这类比值；如果是两个都要满足，请分开写")
                k += 2
                continue
            while not chain(k) and k + 1 < len(ms) and self._shared(ms[k], ms[k + 1]) and not (ms[k + 1].bare and self._leading(floor, group[0].a)):      # 5% 以上的股息率、净利润增长
                k += 1
                group.append(ms[k])
            preds, a, b = list(chain(k)), group[0].a, group[-1].b
            if each := self._respectively(group):
                floor = each
                k += 1
                continue
            revised = ""
            if preds:
                b = preds[-1].b
                if len(preds) == 1 and (last := self._revised(ms[k], b, preds[0])):
                    revised = f"按最后说的“{self.t[last.a:last.b].strip()}”执行"
                    preds, b = [last], last.b
                if any(p.kind == "sign" for p in preds) and any(s < 0 for _, s in ms[k].metrics):
                    preds = [_Pred(a, b, issue="“下降为负”“跌幅为正”容易读反，请直接写增速或涨跌幅大于 0 还是小于 0")]
                if group[-1].bare in ("<=", ">=") and "没" in self.u[group[-1].a:group[-1].b]:
                    preds = [_Pred(a, b, issue="“没涨、没跌”后面又写了数字，请改写成“涨幅不超过……”")]
            elif lead := self._leading(floor, group[0].a):
                preds, a = [lead], lead.a
            elif group[-1].bare and self._stands_alone(ms[k], ms[k + 1:k + 2]):      # 近一年上涨的、营收增长的
                sign, nxt = ms[k].metrics[0][1], ms[k + 1] if k + 1 < len(ms) else None
                preds = [_Pred(a, b, lx.FLIP[ms[k].bare] if sign < 0 else ms[k].bare, kind="sign")]
                if any(mid not in lx.GROWTH | lx.RETURNS for g in group for mid, _ in g.metrics):
                    preds = [_Pred(a, b, issue="只有营收、净利润和股价有“增长、下降”的口径；毛利率、ROE 这类指标的变化没有对应的数据")]
                if nxt and chain(k + 1) and self._same_way(ms[k], nxt) and re.compile(r"\s*的?\s*(?:、|和|与|及|以及|跟|且|并|并且|而且|同时|\s)\s*").fullmatch(self.u, b, nxt.a):
                    preds = [_Pred(a, b, issue="分不清这一项是大于 0 就行，还是也要满足后面那个数，请写成“都……”或者分开写")]
            if lead := lx.SYMBOL_BEFORE.search(self.u, floor, a):  # 0<PE<15
                op = lx.FLIP[lx.SYMBOL.get(lead[3], lead[3])]
                num = lx.read_number(self.u, lead.start(1))
                p = _Pred(lead.start(), a, op, (num,)) if num else None
                if p and (not preds or (preds[0].side != p.side and len(preds) == 1)):
                    preds, a = [p, *preds], lead.start()
            if preds and self.free(a, b):
                self._add_numbers(group, preds, a, b, revised)
                floor = b
            k += 1

    def _same_window(self, prev: _Mention | None, m: _Mention) -> _Mention:
        """“近一个月是涨的，不过涨幅不超过 10%”：后一个涨幅没写期间，说的就是前面那个月。"""
        if m.metrics or not prev or prev.bare not in ("<", ">") or prev.metrics[0][0] not in lx.RETURNS or not _STILL.fullmatch(self.u, prev.b, m.a):
            return m
        return replace(m, metrics=prev.metrics, issue="") if self.u[m.a:m.b].endswith("涨幅" if prev.metrics[0][1] > 0 else "跌幅") and "涨跌" not in self.u[m.a:m.b] else m

    def _respectively(self, group: list[_Mention]) -> int:
        """“PE 和 PB 分别低于 15 倍和 1 倍”：几个指标按顺序各配一个数。返回认领到哪里，0 表示不是这种句式。"""
        u, pairs = self.u, [pair for g in group for pair in g.metrics]
        m = re.compile(r"\s*(?:都|要|得|需)*分别").match(u, group[-1].b)
        if not m or len(pairs) < 2:
            return 0
        pos, shared, preds = lx.LINK.match(u, m.end()).end(), "", []
        for op, rx in lx.PREFIX_OPS:
            if hit := rx.match(u, pos):
                shared, pos = op, hit.end()
                break
        while n := lx.read_number(u, pos):
            tail = self.suffix(n.b)
            preds.append(_Pred(n.a, tail[1] if tail else n.b, tail[0] if tail else "", (n,)))
            gap = re.compile(r"\s*(?:、|,|/|和|与|及|跟|以及)\s*").match(u, preds[-1].b)
            if not gap or not lx.read_number(u, gap.end()):
                break
            pos = gap.end()
        a, b = group[0].a, preds[-1].b if preds else m.end()
        ops = {p.op for p in preds if p.op} | ({shared} if shared else set())
        ok = len(preds) == len(pairs) and len(ops) == 1 and not lx.APPROX_AFTER.match(u, b)
        got = [self.convert(mid, sign, _Pred(p.a, p.b, next(iter(ops)), p.nums)) for (mid, sign), p in zip(pairs, preds, strict=False)] if ok else []
        bad = next((g for g in got if isinstance(g, str)), "" if ok else "“分别”后面的数字和前面的指标对不上，请一条一条写")
        if span := self.negated(a, b):
            a, b, bad = span
            bad = bad or NEG_NUMBER
        if bad:
            self.add(a, b, "unsupported", reason=bad)
        else:
            for (mid, _), (op, value, basis, note) in zip(pairs, got, strict=True):
                self.add(a, b, "explicit", metric=mid, op=op, value=value, basis=basis, reason=note)
        return b

    def _shared(self, cur: _Mention, nxt: _Mention) -> bool:
        """两个指标共用后面那个比较：PE 和 PB 都低于行业中位数。

        逗号隔开时必须写了“都”；前一项自己就说完整了（近一年上涨、营收下降）也一样，不能让它借走后一项的数字。
        """
        if self.u[cur.a - 1:cur.a] in ("高", "低"):
            return False                                     # 高股息、负债率低于 60%：“高股息”自己就说完了
        gap, both = self.u[cur.b:nxt.a], _BOTH.match(self.u, nxt.b) is not None
        if not both and any(s < 0 for _, s in cur.metrics) != any(s < 0 for _, s in nxt.metrics):
            return False                                     # 营收增、净利润下降超过 20%：一个说增一个说降，数字只归后一个
        both = both and (not cur.bare or self._same_way(cur, nxt))               # 近一年上涨，营收和净利润增速都超过 20%：20% 不管涨幅
        return (both and (not gap or _COMMA.fullmatch(gap) is not None)) or (_LIST_GAP.fullmatch(gap) is not None and (both or not cur.bare))

    @staticmethod
    def _same_way(x: _Mention, y: _Mention) -> bool:
        """同一类指标、同一个方向：营收增长和净利润增长、近一年上涨和近一个月上涨。"""
        ids = {mid for m in (x, y) for mid, _ in m.metrics}
        return x.bare in ("<", ">") and (ids <= lx.GROWTH or ids <= lx.RETURNS) and {s for _, s in x.metrics} == {s for _, s in y.metrics}

    def _stands_alone(self, m: _Mention, nxt: list[_Mention]) -> bool:
        """“营收增长的公司”是大于 0；“营收增长快”“营收增长潜力”不是。涨跌幅后面的字会由最后一步检查。"""
        spaced = self.u[m.b:m.b + 1].isspace() and not self._residue(self._rest(m.b))                 # 净利润要增长 别的没了
        ends = spaced or lx.BARE_END.match(self.u, m.b) is not None or any(not self.u[m.b:x.a].strip() for x in nxt)
        return bool(m.metrics) and (m.metrics[0][0] not in lx.GROWTH or ends)

    def _next_owns(self, mine: _Mention, after: _Mention, p: _Pred, pos: int) -> bool | None:
        """两个指标中间的数归后一个指标吗；看不出来时返回 None。pos：前一段比较到哪里为止，还没有就是 -1。"""
        if pos < 0:
            return self.fits(after, p) and not self.fits(mine, p)
        if not after.bare or not self.fits(after, p):
            return not after.bare                            # “近一年上涨”自己就说完整了，不用前面的倍数
        if self.u[p.b:after.a].endswith("的"):
            return True                                      # 负债率低于 60% 20% 以上的净利润增长
        before, behind = (any(c.isspace() for c in x) for x in (self.u[pos:p.a], self.u[p.b:after.a]))
        return None if before == behind else before          # 看空格挨着哪边：60%以下 20%以上净利润增长、10%以上20%以下 近一年上涨

    def _leading(self, floor: int, end: int) -> _Pred | None:
        """数字写在指标前面：3%以上的股息率、低于 15 倍的市盈率。"""
        for s in range(max(floor, end - 24), end):
            if self.taken[s] or self.u[s].isspace() or (s and self.u[s - 1].isdigit() and self.u[s].isdigit()):
                continue
            p = self.predicate(s)
            if p and not p.issue and re.compile(r"\s*的?\s*").fullmatch(self.u, p.b, end) and self.free(s, end):
                if self._awaits_number(s) and (self.u[end - 1].isspace() or "的" not in self.u[p.b:end]):
                    return _Pred(s, end, issue=WHOSE)         # ROE 高的，20 以上 营收下滑
                return _Pred(s, end, p.op, p.nums, p.basis, p.times, p.kind)
        return None

    def _awaits_number(self, i: int) -> bool:
        """前一小句是“ROE 高的”“要股息高的”这类还差一个数的说法。"""
        m = re.search(r"([^,;。]*?)\s*的?\s*(?:公司|企业|个股|股票?|票|那种)?(?:吧|啊|哈)?\s*,\s*$", self.u[:i])
        said = [pat for cid, pat, _ in lx.CONCEPT_PATTERNS if cid in NUMBERED] + [re.escape(w.lower()) for c in CONCEPTS if c.id in NUMBERED for w in c.synonyms]
        return bool(m) and any(re.search(rf"(?:{pat})$", m[1]) for pat in said)

    def _from_inside(self, mention: _Mention, p: _Pred) -> _Pred:
        """“一天至少成交两个亿”：比较词夹在指标里面。"""
        side = lx.INNER_SIDE.search(self.u, mention.a, mention.b)
        if not side:
            return p
        op = ">=" if side["least"] else "<="
        if p.issue == NO_SIDE:
            return replace(p, op=op, issue="")
        return replace(p, issue=OPPOSITE) if p.op and (p.op in _LOWER) != (op in _LOWER) else p

    def _revised(self, mention: _Mention, end: int, first: _Pred) -> _Pred | None:
        """改口后的那段比较；可能改了不止一次，取最后一次。后面跟着别的指标时，那个数字不是改口。"""
        last = None
        while (m := lx.REVISED.match(self.u, end)) and self.free(end, m.end()) and (p := self.predicate(m.end())):
            was, said = last or first, p
            if p.issue == NO_SIDE and was.kind == "num" and was.op:                # 15 倍以下，算了放宽到 20 吧：方向和单位照旧
                p = replace(p, op=was.op, issue="", nums=tuple(n if n.unit else replace(n, unit=was.nums[0].unit) for n in p.nums))
            looser, tighter = m["looser"] or m["looser2"], m["tighter"] or m["tighter2"]
            if (looser or tighter) and p.kind != was.kind:
                return None                                  # 从“10 到 20 倍”收紧到“15 倍以下”，10 倍那头还要不要看不出来
            if (looser or tighter) and p.kind == "num" and p.nums and not p.issue:
                if (p.op in _LOWER) != (was.op in _LOWER):
                    return None                              # 从“15 倍以下”放宽，不会变成“20 倍以上”
                more = p.nums[0].value > was.nums[0].value
                if p.nums[0].unit == was.nums[0].unit and (more == (was.op in _UPPER)) != bool(looser):
                    return None                              # 说的是放宽，数字却更严
            if (m["up"] or m["down"]) and p.nums and p.nums[0].unit == was.nums[0].unit and (p.nums[0].value > was.nums[0].value) != bool(m["up"]):
                return None                                  # 从 3% 往上到 5%，说的却是“调低”
            after = re.compile(r"\s*的?\s*").match(self.u, p.b).end()
            if not p.nums or not self.free(p.a, p.b) or not self.fits(mention, p) or self.mention_at(after):
                return None
            if self._meant_another(mention, was, p, said, bool(looser), bool(tighter), re.search(r"不对|说错", m.group()) is not None):
                return None
            last, end = p, p.b
        return last

    def _meant_another(self, mention: _Mention, was: _Pred, now: _Pred, said: _Pred, looser: bool, tighter: bool, at_once: bool) -> bool:
        """“市盈率低于 15 倍，市净率低于 2 倍，放宽到 20”：前面另一条要求也接得上这个数，就分不清改的是哪一条。

        单位、方向都接得上才算；新数字离最后那条明显更近（“不对，5% 以上”离得近就行）时，仍按最后那条。
        """
        def step(new: float, old: float) -> float:
            return max(new / old, old / new) if new * old > 0 else 1.0

        own = {mid for mid, _ in mention.metrics}
        near = step(now.nums[0].value, was.nums[0].value) if was.nums and was.nums[0].unit == now.nums[0].unit else 1.0
        for _, b, s in self.found:
            if b > mention.a or s.kind != "explicit" or s.metric in own or s.basis not in (None, "", "absolute") or s.op not in _LOWER | _UPPER:
                continue
            got = self.convert(s.metric, 1, replace(said, op=said.op or s.op, issue=""))
            if isinstance(got, str) or not isinstance(got[1], float) or (got[0] in _LOWER) != (s.op in _LOWER):
                continue
            if (looser or tighter) and ((got[1] < s.value) == (s.op in _LOWER)) != looser:      # 下限调低、上限调高才叫放宽
                continue
            if step(got[1], s.value) < near * (1 if at_once else 3):
                return True
        return False

    def _add_numbers(self, group: list[_Mention], preds: list[_Pred], a: int, b: int, revised: str = "") -> None:
        if group[-1].metrics == (("listed_days", 1),) and preds[-1].op in _LOWER and (m := lx.OLD_FIRM.match(self.u, b)):
            b = m.end()
        issue = next((x.issue for x in (*group, *preds) if x.issue), "")
        if any(g.half for g in group) and any(mid == "roe_ann" for g in group for mid, _ in g.metrics):
            issue = issue or HALF_ROE
        if group[-1].bare and any(mid not in lx.GROWTH | lx.RETURNS for g in group[:-1] for mid, _ in g.metrics):
            issue = issue or f"分不清“{self.t[group[-1].a:group[-1].b].strip()}”后面的数管不管前面那一项，请一项一项写，例如“毛利率高于 20%，净利润增长 20% 以上”"
        if self._mixed_windows(group):
            issue = issue or "前一项写了期间，后一项没写，分不清是不是同一段时间，请一项一项写。" + lx.WINDOWS_NOTE
        if self.u[:group[-1].b].endswith("涨跌幅") and len(preds) == 1 and preds[0].op in _UPPER and preds[0].nums and preds[0].nums[0].value > 0:
            issue = issue or "分不清跌得更多的算不算，请写“涨跌幅在正负 20% 以内”或“涨幅不超过 20%”"
        if any(p.op in _UPPER and p.kind == "num" and p.nums[0].value < 0 and re.search(r"内|不超过|至多|最多", self.u[p.a:p.b]) for p in preds):
            issue = issue or "“负 10% 以内”分不清是跌幅不超过 10%，还是跌得比 10% 更多，请写成“跌幅不超过 10%”或“涨幅低于 -10%”"
        if len({METRICS_BY_ID[mid].unit for g in group for mid, _ in g.metrics}) > 1 and any(not n.unit for p in preds for n in p.nums):
            issue = issue or "前面几项的单位不一样（倍、%），这个数分不清怎么用，请一项一项写"
        if group[-1].metrics == (("listed_days", 1),) and "交易日" in self.u[preds[0].a:preds[-1].b]:
            issue = issue or "上市时间按自然日算，没有按交易日算的口径，可以写“上市超过 1 年”"
        out = []
        for mid, sign in (pair for g in group for pair in g.metrics):
            for p in preds:
                got = issue or self.convert(mid, sign, p)
                if isinstance(got, str):
                    issue = issue or got
                    continue
                out.append((mid, p, got))
        span = self.negated(a, b)
        if span and not (span[2] and span[0] < a and self._own_clause(b, out)):
            self.add(*span[:2], "unsupported", reason=span[2] or NEG_NUMBER)
            return
        issue = issue or self._senseless(a, group, out)
        if issue or not out:
            self.add(a, b, "unsupported", reason=issue or lx.NO_NUMBER)
            return
        noun = _AS_NOUN.match(self.u, b)
        if self._in_a_comma_list(a, b) and all(self._unwanted(mid, *got[:2]) for mid, _, got in out) or (
                noun and noun.group().strip() and all(mid in lx.RETURNS for mid, _, _ in out) and self._in_a_comma_list(a, b, self.swept_from)):
            self.add(a, b, "unsupported", reason=LISTED)
            return
        cut = [p.b for p in preds]
        for mid, p, (op, value, basis, note) in out:
            n = preds.index(p)
            lo, hi = (a, cut[0] if len(preds) > 1 else b) if n == 0 else (cut[0], b)
            self.add(lo, hi, "explicit", metric=mid, op=op, value=value, basis=basis, reason="；".join(x for x in (note, revised) if x))
            moved = re.search(r"([涨跌增升降长滑落加少])了", self.u[max(a, p.a - 2):p.a + 1])
            if moved and p.op in _UPPER and p.kind == "num" and basis == "absolute" and mid in lx.GROWTH | lx.RETURNS and value:
                fell = value < 0                             # “跌了不到 20%”：已经跌了，只是没跌那么多
                self.add(lo, hi, "explicit", metric=mid, op="<" if fell else ">", value=0.0, reason=f"“{moved[1]}了”说的是已经{'下跌' if fell else '上涨'}" if mid in lx.RETURNS else f"“{moved[1]}了”说的是已经{'下降' if fell else '增长'}")

    def _mixed_windows(self, group: list[_Mention]) -> bool:
        """“近一年涨幅和最大回撤都不超过 20%”：回撤按固定的 120 日算，和前面写的一年不是一回事。"""
        head, days = lx.WINDOW_HEAD.match(self.u, group[0].a), [_DAYS.search(g.metrics[0][0]) for g in group if g.metrics]
        return bool(head) and any(d and days[0] and d[1] != days[0][1] and not lx.WINDOW_HEAD.match(self.u, g.a) for g, d in zip(group, days, strict=False))

    def _senseless(self, a: int, group: list[_Mention], out: list) -> str:
        """单条看都合法，合起来却不可能是这个意思：两头没有交集、像是整个市场的成交额、“市盈率可以达到 30 倍”。"""
        lows = [got[1] for _, p, got in out if p.side == "low" and got[2] == "absolute"]
        highs = [got[1] for _, p, got in out if p.side == "high" and got[2] == "absolute"]
        if len(group[-1].metrics) == 1 and len(group) == 1 and lows and highs and max(lows) > min(highs):
            return "两头的数字没有交集；" + EITHER
        if any(p.kind == "basis" and p.times < 0.5 and "%" in self.u[p.a:p.b] for _, p, _ in out):
            return "分不清是比中位数高出、低出这么多，还是中位数的百分之几，可以写“低于行业中位数的 0.8 倍”"
        for mid, p, (op, value, _, _) in out:
            if mid == "amt_20d" and op in _LOWER and value > 3000:
                return "单只股票的日均成交额没有这么大，读起来说的是整个市场；这里只能按个股筛选"
            if self._unwanted(mid, op, value) and re.search(r"(?<!不)(?:可以|能够?|允许)(?:达到?|做到|到|有|在|[高低大小]于|超过?)?\s*$", self.u[a:p.a] + re.split(r"\d", self.u[p.a:p.b])[0]):
                return scope.ALLOW
        return ""

    def _own_clause(self, b: int, out: list) -> bool:
        """“不要 ST、市盈率低于 15 倍、股息率不低于 3%”：后面没有“的”，方向又是通常想要的，是另起的要求，不在剔除清单里。"""
        return bool(out) and re.match(r"\s*的", self.u[b:]) is None and not any(mid in lx.RETURNS or self._unwanted(mid, *got[:2]) for mid, _, got in out)

    def _in_a_comma_list(self, a: int, b: int, upto: set[int] | None = None) -> bool:
        """“剔除 ST，负债率高于 70% 的，……”“市盈率高于 50 倍的，银行股都不要”：逗号隔开，紧挨着剔除清单。"""
        head, tail = re.search(_NEXT_ITEM.pattern + "$", self.u[:a]), _NEXT_ITEM.match(self.u, b)
        return bool(head and self._still_listing(head)) or bool(tail and tail.end() in (self.excluded_from if upto is None else upto))

    @staticmethod
    def _unwanted(metric: str, op: str, value: float | list[float]) -> bool:
        """通常是拿来剔除的方向：高估值、高负债、负增长。这样的条件夹在剔除清单里，多半是想剔除而不是想要。"""
        if op == "between":
            return False
        if value == 0:
            return op in _UPPER                              # “市盈率大于 0”是不要亏损的，“市盈率为负”才是
        return (op in _LOWER) == (metric in lx.LOWER_IS_BETTER) if metric not in lx.RETURNS else op in _UPPER and value < 0

    # ── 4. 股票池、固定说法、模糊概念 ─────────────────────────────────────────
    def pools(self) -> None:
        for pat, uid in lx.UNIVERSES:
            for m in re.finditer(pat, self.u):
                self._positive(*m.span(), "universe", universe_id=uid)
        for m in lx.SH_SZ_ONLY.finditer(self.u):
            self._positive(*m.span(), "exclude", metric="bj", reason="沪深两市不含北交所")

    def phrases(self) -> None:
        for pat, conds, why in lx.PHRASES:
            for m in re.finditer(pat, self.u):
                if not self.free(*m.span()):
                    continue
                if span := self.negated(*m.span()):
                    self.add(*span[:2], "unsupported", reason=span[2] or NEG_CONCEPT)
                    continue
                if self._listed_noun(*m.span(), "的公司股票"):
                    self.add(*m.span(), "unsupported", reason=LISTED)
                    continue
                for metric, op, value in conds:
                    self.add(*m.span(), "explicit", metric=metric, op=op, value=value, reason=why)

    def concepts(self) -> None:
        by_id = {c.id: c for c in CONCEPTS}
        hits: list[tuple[int, int, str, str | None]] = []
        for c in CONCEPTS:
            for s in c.synonyms:                             # “股息率高于……”不是“股息率高”
                hits += [(m.start(), m.end(), c.id, None) for m in re.finditer(re.escape(s.lower()) + r"(?!(?<=[高低大小多少])[于过])", self.u)]
                if ":" in self.u and (q := lx.QUALITY.fullmatch(s.lower())):            # 估值：低；波动：小
                    hits += [(m.start(), m.end(), c.id, None) for m in re.finditer(rf"(?:(?<=^)|(?<=[,;。!?(]))\s*{re.escape(q['noun'])}(?:水平|要求|方面)?\s*:\s*(?:要|较|偏|比较|相对)?{q['how']}(?=\s*(?:[,;。、!?)]|$))", self.u)]
        for cid, pat, option in (*lx.CONCEPT_PATTERNS, *lx.ENGLISH_CONCEPTS):
            hits += [(m.start(), m.end(), cid, option) for m in re.finditer(pat, self.u) if m.group() and not (self.u[m.start() - 1:m.start()] in ("高", "低") and m.group()[0] not in "又也还都就不没别")]      # “低估值又低波动”里没有“估值又低”
        # 长的说法优先：“分红稳定”不会被“稳定”抢走，“比同行便宜”不会只认出“便宜”
        for a, b, cid, option in sorted(hits, key=lambda h: (h[0] - h[1], h[0])):
            c = by_id[cid]
            if c.universe:
                self._positive(a, b, "universe", universe_id=c.universe, concept_id=c.id)
            else:
                self._positive(a, b, "concept", concept_id=c.id, option_id=option or c.default_option.id)

    def _positive(self, a: int, b: int, kind: str, **kw) -> None:
        if not self.free(a, b):
            return
        span = self.negated(a, b)
        if span and span[2] and span[0] < a and lx.OWN_SUBJECT.match(self.u, a) and not re.match(r"\s*的", self.u[b:]):
            span = None                                      # 不要 ST、走势稳定、市盈率低于 15 倍
        if span:
            self.add(*span[:2], "unsupported", reason=span[2] or NEG_CONCEPT)
        elif self._listed_noun(a, b, "股票") if kind == "concept" else "盘" in self.u[a:b] and self._listed_pool(a, b):
            self.add(a, b, "unsupported", reason=LISTED)
        else:
            self.add(a, b, kind, **kw)

    def _listed_pool(self, a: int, b: int) -> bool:
        """“剔除 ST，次新，小盘，……”“没有 ST、小盘股”：小盘股常被拿来剔除，沪深300 成分股很少，所以只管前者。"""
        joint = re.search(r"\s*、\s*$", self.u[:a])
        return bool(joint and joint.start() in self.has_not) or (_AS_NOUN.match(self.u, b) is not None and self._in_a_comma_list(a, b, self.swept_from))

    def _listed_noun(self, a: int, b: int, endings: str) -> bool:
        """“剔除 ST，小盘股”：写成名词、又挨着剔除清单，分不清是要还是不要。“剔除 ST，高股息的”是在说要什么。"""
        noun = _AS_NOUN.match(self.u, b)
        return bool(noun) and self.u[a:noun.end()].rstrip()[-1] in endings and self._in_a_comma_list(a, b, self.swept_from)

    # ── 5. 夹在要求之间的字 ────────────────────────────────────────────
    def context(self) -> None:
        """有些字单看无害，放在要求旁边就改变了主语、范围或逻辑。意思确定的照着改，不确定的把那条要求拦下来。"""
        self.found.sort(key=lambda x: x[0])
        for m in lx.CRITERIA.finditer(self.u):
            if self.free(*m.span()):
                self.claim(*m.span())
        for m in lx.ON_TOP.finditer(self.u):                 # 前面要先有要求，否则不知道“此”指什么
            if self.free(*m.span()) and any(b <= m.start() for _, b, _ in self.found):
                self.claim(*m.span())
        pools = {s.universe_id for _, _, s in self.found if s.kind == "universe"}
        for m in lx.SIZE.finditer(self.u):
            if self.free(*m.span()) and ("hs300" if m["big"] or m["big2"] else "zz1000") in pools and not lx.INSIDE.search(self.u[:m.start()]):
                self.claim(*m.span())                        # “沪深 300 里大一点的”是在池子里再挑，不是换个说法
        self._spelled_out()
        self._own_number()
        self._narrowed()
        self._steady()
        self._either()
        self.found.sort(key=lambda x: x[0])
        wrong = scope.check(self.u, self.fixed, self.taken, self._tokens(), self.marks)
        for n, why, code in wrong:
            self._reject(n, why, code)
        if any(why == scope.IF for _, why, _ in wrong):      # 原因已经写在那条要求上，“如果”两个字不用再单独报一次
            for m in lx.SUPPOSE.finditer(self.u):
                if self.free(*m.span()):
                    self.claim(*m.span())

    def _reject(self, n: int, why: str, code: str = "") -> None:
        a, b, s = self.found[n]
        if s.kind not in ("unsupported", "refused"):
            self.found[n] = (a, b, Segment(text=s.text, kind="unsupported", reason=why, code=code))

    def _tokens(self) -> list[scope.Token]:
        """把认出来的要求换成骨架里的字母。同一句话产生的几条、并列的一串行业，合成一个字母。"""
        out: list[scope.Token] = []
        for n, (a, b, s) in enumerate(self.found):
            letter, run = self.shape.get(a, ("", -1)) if s.kind != "unsupported" else ("", -1)
            key = frozenset(s.industry_codes) if letter in ("I", "J") else frozenset()
            if s.kind in ("unsupported", "refused"):
                letter = "B"
            elif s.kind == "universe":
                index_like = re.fullmatch(r"[大中小]盘|.*指数的?", s.text) is not None
                letter, key = "O" if index_like else "A" if s.universe_id == "all_a" else "U", frozenset([s.universe_id or ""])
            elif s.kind == "concept":
                letter = "W" if s.concept_id in ("mom_up", "not_hot", "px_stable") else "V"
            elif s.kind == "explicit" and not letter:
                moved = s.metric in lx.GROWTH | lx.RETURNS and s.value == 0
                letter = "D" if self._unwanted(s.metric, s.op, s.value) else "W" if moved else "C"
            elif not letter:
                continue                                     # 沪深两市：只是不含北交所
            last = out[-1] if out else None
            if last and ((a, b) == (last.a, last.b) or (run >= 0 and run == self.shape.get(last.a, ("", -2))[1])):
                last.b, last.key = max(b, last.b), last.key | key
            elif last and a == last.b and s.kind == "explicit" and self.found[last.n][2].metric == s.metric:
                last.b, last.letter = b, "C"                 # 10 倍以上 20 倍以下，是一个区间
            else:
                out.append(scope.Token(a, b, letter, n, key))
        return out

    def _spelled_out(self) -> None:
        """“低估值（市盈率低于 20 倍）”：写明了口径，就不再另加“低估值”的默认口径。"""
        for n, (a, b, s) in reversed(list(enumerate(self.found))):
            if s.kind != "concept":
                continue
            about = {c.metric for o in CONCEPTS_BY_ID[s.concept_id].options for c in o.conds}
            at = b
            if field := next((y for x, y, z in self.found if z.kind == "industry" and x >= b and not self.u[b:x].strip(" 的")), 0):
                at = field                                   # 高股息的银行股（股息率 2% 以上）
            if one := self._number_next(s, at):
                self.found[n] = (a, one[0], one[1])
                self.claim(b, one[0])
                continue
            if m := lx.SPELLED_OUT.match(self.u, at):
                close = min((i for i in (self.u.find(c, m.end()) for c in ")]】」}") if i > 0), default=len(self.u)) if m["paren"] else -1
                span = (m.end(), close) if m["paren"] else (m.end(), m.end() + 1)
                same = [k for k, (x, _, y) in enumerate(self.found) if y.kind == "explicit" and span[0] <= x < span[1]]
                if not same and m["paren"] and (one := self._only_a_number(s, *span)):
                    self.found[n] = (a, close, one)
                    self.claim(b, close)
                    continue
            elif head := lx.SPELLED_BEFORE.search(self.u[:a]):
                same = [k for k, (_, x, y) in enumerate(self.found) if y.kind == "explicit" and x == head.start()]
            else:
                continue
            about |= _PRICED if about & _PRICED else set()                      # 低估值（市销率低于 1 倍）：用哪个估值指标由用户定
            if any(self.found[k][2].metric in about for k in same):
                x, y, e = self.found[same[0]]
                note = f"“{s.text}”按这里写明的口径执行"
                self.found[same[0]] = (x, y, e.model_copy(update={"reason": "；".join(r for r in (e.reason, note) if r)}))
                del self.found[n]

    def _own_number(self) -> None:
        """“低估值，市盈率低于 20 倍”：自己写的数比默认口径（15 倍）宽，说明口径由用户定了；再叠加默认口径，20 倍就白写了。"""
        for n, (_, _, s) in reversed(list(enumerate(self.found))):
            if s.kind != "concept":
                continue
            concept = CONCEPTS_BY_ID[s.concept_id]
            option = next((o for o in concept.options if o.id == s.option_id), concept.default_option)
            for c in option.conds:
                wider = [k for k, (_, _, e) in enumerate(self.found) if e.kind == "explicit" and e.metric == c.metric and e.basis == c.basis == "absolute" and _wider(e, c)]
                main = lx.MAIN_METRIC.get(s.concept_id, c.metric)
                if wider and c.metric != main and not any(e.kind == "explicit" and e.metric == main for _, _, e in self.found):
                    self._reject(n, f"“{s.text}”主要说的是{METRICS_BY_ID[main].name}，这里只写了{METRICS_BY_ID[c.metric].name}，两样合在一起说不准，请把{METRICS_BY_ID[main].name}也写成数字")
                    break
                if wider:
                    x, y, e = self.found[wider[0]]
                    note = f"“{s.text}”按这里写的数执行，不再叠加默认口径"
                    self.found[wider[0]] = (x, y, e.model_copy(update={"reason": "；".join(r for r in (e.reason, note) if r)}))
                    del self.found[n]
                    break

    def _number_next(self, s: Segment, b: int) -> tuple[int, Segment] | None:
        """“要股息高的，5 个点以上”：下一小句只有一个数，方向也一致，说的就是前面那一项。"""
        gap = re.compile(r"\s*的?\s*(?:公司|企业|个股|股票?|票|那种)?(?:吧|啊|哈)?\s*,\s*").match(self.u, b)
        end = _CLAUSE_STOP.search(self.u, gap.end()).start() if gap else 0
        end = min([end, *(x for x, _, z in self.found if gap and x > gap.end() and z.kind in ("industry", "universe"))])      # ……，5 个点以上的银行股
        one = self._only_a_number(s, gap.end(), end) if end and self.u[gap.end():end].strip() else None
        return (self.predicate(gap.end()).b, one) if one else None       # 只认到数字为止，后面的“的行业”留给整句骨架去看

    def _only_a_number(self, s: Segment, a: int, b: int) -> Segment | None:
        """“高股息（2% 以上）”：括号里只有一个数，说的就是这个概念的那项指标。"""
        metric = NUMBERED.get(s.concept_id or "")
        p = self.predicate(a) if metric and self.free(a, b) else None
        got = self.convert(metric, 1, p) if p and not p.issue and not self._residue(self.u[p.b:b]) else ""
        if isinstance(got, str) or self._unwanted(metric, *got[:2]):
            return None
        return Segment(text=self.t[a:b].strip(), kind="explicit", metric=metric, op=got[0], value=got[1], basis=got[2],
                       reason=f"“{s.text}”按后面写明的数执行")

    def _narrowed(self) -> None:
        """“金融股里市盈率低于 8 倍的银行股”“金融股（银行、保险）”：后面点了名，就只看点名的；没说清是包含还是补充的要问。"""
        kept = [(n, a, b, s) for n, (a, b, s) in enumerate(self.found) if s.kind == "industry"]
        drop = []
        for (_, _, b, s), (n, a, _, note) in zip(kept, kept[1:], strict=False):
            if set(s.industry_codes) < set(note.industry_codes) and self.u[b:a].strip() == "(":      # 银行股（金融行业）：括号里只是注明大类
                drop.append(n)
        for n, a, b, wide in kept:
            later = next((x for x in kept if x[0] > n and set(x[3].industry_codes) < set(wide.industry_codes)
                          and (self.shape[x[1]][1] != self.shape[a][1] or not self.u[b:x[1]].strip(" 的"))), None)      # “金融行业的 银行”不是并列
            if not later:
                continue
            gap = self.u[b:later[1]]
            if re.match(r"\s*(?:里面?|中|当中|之中|\(|,?\s*其中)", gap) or lx.WANTED.search(gap):
                drop.append(n)
            else:
                self._reject(n, f"“{wide.text}”已经包含“{later[3].text}”，请只写要看的那一个")
        for n in sorted(drop, reverse=True):
            del self.found[n]

    def _steady(self) -> None:
        """只说“稳定”、又挨着分红、盈利、增速时，多半是说它们稳定，不是股价稳定。"""
        for n, (a, b, s) in enumerate(self.found):
            if s.concept_id != "px_stable" or self.u[a:b].strip() not in lx.STEADY:
                continue
            before = n and re.fullmatch(r"[\s、,的且又并而也还很较]*", self.u[self.found[n - 1][1]:a]) and self._can_be_steady(self.found[n - 1][2])
            after = n + 1 < len(self.found) and re.fullmatch(r"[\s的]*", self.u[b:self.found[n + 1][0]]) and self._can_be_steady(self.found[n + 1][2])
            if before or after:
                self._reject(n, "没有写明是什么稳定：说股价可以写“走势平稳”；分红、盈利是否稳定要看逐年数据，目前没有")

    @staticmethod
    def _can_be_steady(s: Segment) -> bool:
        return s.metric in lx.STEADY_METRICS or s.concept_id in lx.STEADY_CONCEPTS or "盈利" in s.text

    def _either(self) -> None:
        """“高股息还是低估值”“……，都可以”是满足其一；“银行、证券都可以”是几个行业都看，“除了银行都可以”是只剔除银行。"""
        def nearest(i: int) -> tuple[int, int, Segment] | None:
            i = len(self.u[:i].rstrip(" ,、的吧呢"))
            return next((f for f in self.found if f[0] < i <= f[1]), None)

        for m in re.finditer("还是", self.u):
            k = m.end() + len(self.u[m.end():]) - len(self.u[m.end():].lstrip(" 是"))
            if self.free(*m.span()) and nearest(m.start()) and k < len(self.u) and self.taken[k]:
                self.add(*m.span(), "unsupported", reason=EITHER, code="unsupported_or")
        for m in lx.ANY_OK.finditer(self.u):
            left = nearest(m.start())
            if not left or not self.free(*m.span()):
                continue
            clause = max(self.u.rfind(c, 0, m.start()) for c in ",;。!?") + 1
            if lx.WHETHER.search(self.fixed[clause:m.start()]):              # 有没有高股息都可以：那就不是要求
                self.add(*m.span(), "unsupported", reason=scope.ALLOW)
                continue
            prev = max((f for f in self.found if f[1] <= left[0]), key=lambda f: f[1], default=None)
            if prev and _LIST_GAP.fullmatch(self.u, prev[1], left[0]) and {prev[2].kind, left[2].kind} != {"industry"}:
                self.add(*m.span(), "unsupported", reason=EITHER, code="unsupported_or")          # 大盘股、高股息都可以
                continue
            wanted = {s.text for _, x, s in self.found if x <= m.start() and s.kind in ("explicit", "concept")}
            fields = {s.text for _, x, s in self.found if x <= m.start() and s.kind == "industry"}
            if left[2].kind in ("explicit", "concept"):
                if len(wanted) > 1 or m["also"] == "也":
                    self.add(*m.span(), "unsupported", reason=EITHER, code="unsupported_or")
                else:
                    self.claim(*m.span())
            elif left[2].kind == "industry" and (m["also"] != "也" or not wanted) and len(fields) > 1:
                self.claim(*m.span())
            elif self.shape.get(left[0], ("",))[0] in ("E", "Z") and m["also"] != "也":      # “不是银行股都可以”是剔除，“不是银行股也可以”不是
                self.claim(*m.span())

    # ── 6. 剩下的字 ──────────────────────────────────────────────────
    def headings(self) -> None:
        """小标题和“在……的基础上”：说的就是后面、前面那条要求，自己不添内容。"""
        for m in lx.CAPTION.finditer(self.u):
            if self.free(*m.span("what")) and lx.heading(m["what"]):
                self.claim(*m.span("what"))
        for m in lx.NO_LIMIT.finditer(self.u):
            if self.free(*m.span()):
                named = any("industry" in s.kind or s.kind == "universe" for _, _, s in self.found)
                self.add(*m.span(), "unsupported", reason=scope.NO_LIMIT) if named else self.claim(*m.span())
        for rx, about in lx.TOPIC:
            for m in rx.finditer(self.u):
                near = next((s for a, _, s in self.found if a >= m.end()), None)
                if near and self.free(*m.span()) and about & self._about(near):
                    self.claim(*m.span())
        for m in lx.GIVEN.finditer(self.u):
            start = max(self.u.rfind(c, 0, m.start()) for c in ",;。!?") + 1
            said = [a for a, b, _ in self.found if a >= start and b <= m.start("what")]
            if said and self.free(*m.span("what")) and (at := self.u.rfind("在", start, said[0])) >= 0 and self.free(at, at + 1):
                self.claim(*m.span("what"))
                self.claim(at, at + 1)
        for m in lx.AS_DAYS.finditer(self.u):
            last = next((s for _, b, s in reversed(self.found) if b <= m.start()), None)
            if last and lx.DAYS.get(last.metric or "") == int(m[1]) and self.free(*m.span()):
                self.claim(*m.span())
        for m in lx.ANY_NOT.finditer(self.u):
            if self.free(*m.span("not")):
                self.claim(*m.span("not"))

    @staticmethod
    def _about(s: Segment) -> set[str]:
        if s.kind == "concept":
            return {c.metric for o in CONCEPTS_BY_ID[s.concept_id].options for c in o.conds}
        profit = s.metric == "pe_ttm" and s.op in (">", ">=") and s.value == 0          # 盈利：不亏损
        return {"industry"} if "industry" in s.kind else {"universe"} if s.kind == "universe" else {"profit" if profit else s.metric or ""}

    def leftovers(self) -> None:
        self.found.sort(key=lambda x: x[0])
        self.headings()
        for rx in (lx.ALL_REQUIRED, lx.POLITE_IF):
            for m in rx.finditer(self.u):
                if self.free(*m.span()):
                    self.claim(*m.span())
        for m in lx.REST_DROPPED.finditer(self.u):
            if self.free(*m.span()) and any(x <= m.start() and s.kind in ("industry", "universe") for _, x, s in self.found):
                self.claim(*m.span())
        for m in lx.OTHERWISE.finditer(self.u):
            if self.free(*m.span()) and self.found and not re.search(rf"\d|{lx.CN_NUM}|(?:也|都)(?:行|可以|成|好|要)", m.group()) and not self._why(m.group())[0]:
                self.claim(*m.span())
        for m in lx.TRAILING.finditer(self.u):
            if self.free(m.start() + 1, m.end() - 1) and any(x <= m.start() and not self.u[x:m.start()].strip() and s.metric in ("pe_ttm", "ps_ttm", "pcf_ttm", "div_yield") for _, x, s in self.found):
                self.claim(*m.span())
        u, i, n = self.u, 0, len(self.u)
        while i < n:
            if self.taken[i] or lx.SEPARATORS.match(u, i):
                i += 1
                continue
            j = i
            while j < n and not self.taken[j] and not lx.SEPARATORS.match(u, j):
                j += 1
            if core := self._residue(u[i:j]):
                self._unknown(i, j, core)
            i = j
        self._join_unread()

    def wording(self) -> None:
        """每个字都认得，合起来却不在已知安全的说法里：停下来问。前面已经有别的问题要问时，就不再多问。"""
        if any(s.kind in ("unsupported", "refused") for _, _, s in self.found):
            return
        self.found.sort(key=lambda x: x[0])
        for a, b, why in list(wording.check(self.fixed, self.taken, self._tokens(), self.marks)):
            self.found.append((a, b, Segment(text=self.t[a:b].strip(" ,、。;:"), kind="unsupported", reason=why)))

    def _join_unread(self) -> None:
        """“港股我习惯看 free cash flow”被空格切成几截，合成一处来问，只给一个“去掉”按钮。"""
        out: list[tuple[int, int, Segment]] = []
        for a, b, s in sorted(self.found, key=lambda x: x[0]):
            x, y, last = out[-1] if out else (0, 0, None)
            if last and all(z.unread and z.spot and not z.suggest for z in (last, s)) and self.u[y:a].isspace():
                reason, drop = self._why(self.u[x:b])        # “dividend yield 要 decent”拼起来才看得出说的是股息率
                out[-1] = (x, b, last.model_copy(update={"text": self.t[x:b].strip()[:60], "spot": [last.spot[0], s.spot[1]] if drop else [], "reason": reason or lx.UNKNOWN}))
            else:
                out.append((a, b, s))
        self.found = out

    @staticmethod
    def _residue(piece: str) -> str:
        """去掉无害词以后还剩什么。否定词即使夹在口水话里也不能丢。"""
        if m := lx.MEANS_SOMETHING.search(piece):
            return m.group()
        piece = lx.CLOSING.sub("", piece)
        core = lx.HARMLESS.sub("", piece)
        return core or "".join(lx.CANNOT_DROP.findall(re.sub(r"有没有|不过|不仅仅?|不但|不光|不只|不[限分]行业|不[管论](?:什么|哪个)行业|行业不限|缺一不可|特别|别的", "", piece)))

    def _unknown(self, a: int, b: int, core: str) -> None:
        piece = self.u[a:b]
        lead = lx.OPENING.match(piece)
        lo = a + (lead.end() if lead and lead.end() < len(piece) and piece[lead.end():] else 0)
        text, spot, suggest = self.u[lo:b], (lo, b), ""
        reason, drop = self._why(text, core)
        if not drop or not self._is_aside(lo, b):
            spot = None                                      # 认出来了但做不到的要求、带否定或比较的话，去掉就变了意思
        if not reason and (typo := self._one_off(text)):
            spot, suggest = (lo + typo[0], lo + typo[0] + len(typo[1])), typo[1]
            reason = f"没有认出来，是不是想写“{suggest}”？"
        if not reason and re.search(rf"{lx.ANY_NUM}\s*(?:倍|%|个?百分点|个点)", text):
            reason = lx.ONLY_NUMBER
        if len(core) < 2:                                    # 只剩一两个字时连同整个小句一起显示，否则看不懂
            while a > 0 and not lx.SEPARATORS.match(self.u, a - 1):
                a -= 1
            while b < len(self.u) and not lx.SEPARATORS.match(self.u, b):
                b += 1
            reason = reason or f"“{core}”没有认出来，不能确定整句的意思，请换个写法"
            lo = a
        shown = re.sub(r"^(?:的|有|是)+|(?:的|吧|呢)+$", "", self.t[lo:b].strip()) or self.t[lo:b].strip()
        at = lx.positions(self.raw) if spot else []
        self.unread.append((lo, b))
        self.found.append((lo, b, Segment(text=shown[:60], kind="unsupported", reason=reason or lx.UNKNOWN, unread=True, suggest=suggest,
                                          spot=[at[spot[0]], at[spot[1] - 1] + 1] if at else [])))

    def _why(self, text: str, core: str = "") -> tuple[str, bool]:
        """没认出来的话：能说清的原因，以及去掉它会不会改变意思。"""
        reason = next((why for pat, why in (*lx.GAPS, *ind.VAGUE) if re.search(pat, text)), "")
        if not reason and len(core) >= 2 and (near := [n for n in self.table if core in n.lower()]):
            reason = f"行业表里相近的名称是{'、'.join(f'“{n}”' for n in near[:3])}，请用这个名称改写"
        if not reason and self.mention_anywhere(text):
            reason = lx.NO_NUMBER
        return reason, not (reason or lx.CANNOT_DROP.search(text) or lx.NOT_ASIDE.search(text))

    def _is_aside(self, a: int, b: int) -> bool:
        """没认出来的话是不是自成一小句。贴着某项要求的几个字多半在修饰它，去掉就变了意思：

        “市盈率 15 倍以上的过”去掉“过”正好相反，“有息负债率”去掉“有息”成了另一个指标。只有一两个汉字的小句也一样（“银行股，免”）。
        """
        u = self.u
        alone = (a == 0 or lx.SEPARATORS.match(u, a - 1) or self._said_nothing(a)) and (b == len(u) or lx.SEPARATORS.match(u, b))
        broken = re.search(r"[^\s,;。、!?]\s+$", u[:a]) and re.fullmatch(rf"\s*{lx.ANY_NUM}\s*", u[a:b])    # “PE 低于 1 2”“市盈率低 20”：孤零零的数字贴着前一项
        return bool(alone) and not broken and not re.fullmatch(r"[\u4e00-\u9fff]{1,2}", u[a:b].strip())

    def _said_nothing(self, a: int) -> bool:
        """同一小句里，前面只有“帮我找”这类话。"""
        i = a
        while i > 0 and not lx.SEPARATORS.match(self.u, i - 1):
            i -= 1
        return not self._residue(self.u[i:a]) and not any(x < a and i < y for x, y, _ in self.found)

    def _one_off(self, text: str) -> tuple[int, str] | None:
        """只差一个字的行业、指标或概念：(位置, 正确写法)。只拿来问用户，不自动改：“毛利率”和“净利率”也只差一个字。

        差的那个字要是“好、快、高”这类定方向的字就不提：“现金流差”不是把“现金流好”写错了。
        """
        words = {w for w in (*(n.lower() for n in self.table), *lx.METRIC_WORDS, *(s.lower() for c in CONCEPTS for s in c.synonyms)) if len(w) >= 3}
        hits: dict[str, tuple[int, str]] = {}                # 改完以后的样子 → 改哪里；“股息率”和“股息率高”改出来一样，算一种
        for w in sorted(words, key=lambda w: (len(w), w)):
            for s in range(len(text) - len(w) + 1):
                off = [(x, y) for x, y in zip(text[s:s + len(w)], w, strict=True) if x != y]
                if len(off) == 1 and text[s:s + len(w)] not in words and not {*off[0]} & {*lx.SIDES, *"能要会可想该"} and not off[0][0].isdigit():
                    hits.setdefault(text[:s] + w + text[s + len(w):], (s, w))
        return next(iter(hits.values())) if len(hits) == 1 else None

    def mention_anywhere(self, text: str) -> bool:
        return any(rx.search(text) for rx, _, _ in lx.METRICS)

    def run(self) -> list[Segment]:
        self.blocked()
        self.slips()
        self.ordinals()
        self.keep_out()
        self.additive()
        self.items()
        self.numbers()
        self.pools()
        self.phrases()
        self.concepts()
        self.asks_for_picks()
        self.context()
        self.leftovers()
        self.wording()
        self.found.sort(key=lambda x: x[0])
        return _dedupe([s for _, _, s in self.found])


def _as_percent(n: lx.Num) -> lx.Num:
    """两个金额相除，大于 1 就是大于 100%；写成 80 的，说的是 80%。"""
    return replace(n, value=n.value * 100, unit="pct") if n.unit == "bei" or not n.unit and abs(n.value) <= 10 else n


def _to_unit(metric: str, unit: str, v: float, given: str) -> float | str:
    """把用户写的数字换算成指标的单位；对不上就返回原因，不猜。"""
    name = METRICS_BY_ID[metric].name
    if unit == "亿元":
        if given in lx.AMOUNT:
            return round(v * lx.AMOUNT[given], 10)
        return f"{name}要写明金额单位，例如“1 亿”“5000 万”" if not given else f"{name}的单位是金额，不能用“{lx.UNIT_NAME.get(given, given)}”"
    if unit == "天":
        if given in ("", "day"):
            return v if given else f"{name}要写明单位，例如“3 年”“500 天”"
        return v * 365 if given == "year" else f"上市时间请用“年”或“天”，不能用“{lx.UNIT_NAME.get(given, given)}”"
    if unit == "%":
        if given == "bei" and metric in lx.GROWTH | lx.RETURNS:
            return v * 100                                   # 增长 2 倍 = 增长 200%
        if given == "bp":
            return v / 100
        if given == "" and 0 < abs(v) <= (3 if metric in ("cash_content", "ocf_to_rev") else 1):
            return f"分不清 {v:g} 是 {v:g}% 还是 {v * 100:g}%，请写上百分号"
        return v if given in ("", "pct") else f"{name}的单位是 %，不能用“{lx.UNIT_NAME.get(given, given)}”"
    return v if given in ("", "bei") else f"{name}的单位是{unit}，不能用“{lx.UNIT_NAME.get(given, given)}”"


def read(query: str, industries: dict[str, str] | None = None) -> Reading:
    if not (query or "").strip():
        return Reading()
    p = _Parser(query, industries or {})
    segments = p.run()
    # 只剩一两个字时，未识别的范围会扩到整个小句；其中已经认出来的字仍算认出来
    return Reading(p.t, segments, list(p.taken), p.unread)


def parse(query: str, industries: dict[str, str] | None = None) -> list[Segment]:
    return read(query, industries).segments


def _dedupe(segs: list[Segment]) -> list[Segment]:
    out, seen = [], set()
    for s in segs:
        if s.kind == "concept":
            key = ("concept", s.concept_id)
        else:
            key = (s.kind, s.concept_id, s.metric, s.op, str(s.value), s.basis, s.universe_id, s.industry, s.text)
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out
