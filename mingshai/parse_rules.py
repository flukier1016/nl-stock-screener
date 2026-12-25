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

from . import industries as ind
from . import lexicon as lx
from .dsl import Segment
from .guard import check_value
from .intent import scan
from .lexicon import normalize as normalize  # noqa: PLC0414 —— 大模型解析和测试都从这里取
from .registry import ASK_FOR_PICKS, CONCEPTS, CONCEPTS_BY_ID, METRICS_BY_ID, REFUSE_PATTERNS

_LIST_GAP = re.compile(r"\s*的?\s*(?:、|/|&|和|与|及|以及|跟|还有|\s)\s*")
_COMMA = re.compile(r"\s*,\s*")
_NOUN = r"\s*的?\s*(?:公司|企业|个股|股票?|票|标的|那[种些类]|这[种些类])*"
_NEXT_ITEM = re.compile(_NOUN + r"\s*[,;]\s*(?:以及|还有|包括|和|与|及|跟)?\s*")
_CLAUSE_END = re.compile(r"\s*(?:的)?\s*(?:[,;。、!?)]|$)")
_AND = re.compile(_NOUN + r"\s*(?:、|,?\s*(?:以及|还有|包括|和|与|及|跟))\s*$")
_AND_NEXT = re.compile(_NOUN + r"\s*(?:、|以及|还有|和|与|及|跟)\s*")
_WITHIN = re.compile(r"(?:行业|板块|产业|类|股票?|个股|公司|企业)*\s*(?:里面?|中|当中|之中|内)(?:的)?\s*,?\s*(?:只|就|仅)?(?:要|看|选|买|找|挑)?\s*")
_BOTH = re.compile(r"\s*(?:同时)?(?:都|均|双双|全都|分别)")
_RATIO = re.compile(r"\s*(?:/|除以|乘以|[×*])\s*")
_LOWER, _UPPER = {">", ">="}, {"<", "<="}
_TRIO = {"银行", "证券", "保险", "券商"}
NEG_NUMBER = "暂不对数值条件自动取反，请直接写需要保留的比较方向"
NEG_CONCEPT = "暂不支持对这一说法直接取反，请明确写出指标和比较方向"
ROUGH = "只说了大概，没有确切的数，请写成一个确定的数字"
_STILL = re.compile(r"\s*了?的?\s*,?\s*(?:不过|但是?|只是|而且|并且|同时|且)?\s*(?:这段时间|这?期间)?\s*")
HALF_ROE = "目录里的 ROE 是中报乘以 2 的年化值，和“中报 ROE”不是一个数，请写成“ROE 大于 15%”"
LISTED = "和要剔除的内容列在一起，分不清是也要剔除还是要保留；想保留请另起一句，写成“市盈率要低于 15 倍”这样"
KEEP_OR_DROP = "分不清“{}”是要保留还是剔除，请写成“只看……”或“不要……”"
EITHER = "读起来是满足其一就行，本版本只执行同时满足的条件，请拆成两次筛选"


@dataclass(frozen=True)
class _Mention:
    """一处指标。“营收和净利润增速”这种连写会带两个指标。"""

    a: int
    b: int
    metrics: tuple[tuple[str, int], ...]      # (指标编号, 方向)
    issue: str = ""                           # 认出了说法，但没有对应口径
    bare: str = ""                            # 不带数字时的含义：“近一年上涨的”是大于 0
    half: bool = False                        # 前面写了“中报”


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


@dataclass
class _Run:
    """一串并列的行业或剔除项，以及它前后的否定词。"""

    hits: list[tuple[int, int, str, str]]     # (起, 止, 类别, 写法)
    a: int
    b: int
    before: re.Match | None = None
    after: re.Match | None = None

    @property
    def kinds(self) -> set[str]:
        return {k for _, _, k, _ in self.hits}

    @property
    def start(self) -> int:
        return self.before.start() if self.before else self.a

    @property
    def end(self) -> int:
        return self.after.end() if self.after else self.b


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
        self.excluded_from: set[int] = set()           # “……都不要”往前管到的那一项从哪里开始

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

    def negated(self, a: int, b: int) -> tuple[int, int, str] | None:
        """这段话在不在否定范围里；在就返回连同否定词在内的范围，以及是不是夹在剔除清单里。

        剔除清单也算：“剔除 ST、市盈率高于 50 倍的”“小盘股和银行股都不要”里，条件和行业是并列的，
        不能只剔除行业、反过来把条件当成要求。“不要银行，还有股息率要高于 3%”写明了“要”，是另一条。
        """
        before, after = self.negation_before(a), lx.NEG_AFTER.match(self.u, b)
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
                else:
                    self.add(*m.span(), "refused", reason=why)

    def asks_for_picks(self) -> None:
        """“推荐几只股票”是要买卖建议；“推荐股息率高于 3% 的”只是在说“找”，条件写明了就照条件筛。"""
        if any(s.kind in ("explicit", "concept", "industry", "universe") for _, _, s in self.found):
            return
        for a, b in self.picks:
            self.add(a, b, "refused", reason="直接买卖建议")

    def ordinals(self) -> None:
        """“1. 股息率≥3%；2. 市盈率≤12 倍”里的序号不是数值。"""
        for m in lx.ORDINAL.finditer(self.u):
            if self.free(*m.span()):
                self.claim(*m.span())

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
            if has and not ind.pattern(self.table).match(rest[re.match(r"(?:要|想|得|看|买|选|有|可以|需要|考虑|包括|\s)*", rest).end():]):
                # “除了银行，还要 PE 低于 15 倍”：银行是保留还是剔除，两种读法都说得通
                if self.free(m.start(), m.end("what")):
                    self.add(m.start(), m.end("what"), "unsupported", reason="分不清这里是剔除还是保留，请写成“不要……”或“只看……”")
                continue
            self.claim(*m.span("verb"))
            if m["outside"]:
                self.claim(*m.span("outside"))

    # ── 2. 行业和剔除项 ─────────────────────────────────────────────────
    def items(self) -> None:
        runs: list[_Run] = []
        for hits in self._runs():
            r = _Run(hits, hits[0][0], hits[-1][1])
            if r.kinds == {"industry"} and (m := lx.COUNTED.match(self.u, r.b)) and (m["n"] == "几" or lx.cn_number(m["n"]) == len(hits)):
                r.b = m.end()
            if r.kinds == {"industry"} and (m := lx.ALL_WANTED.match(self.u, r.b)):
                r.b = m.end()
            r.before, r.after = self.negation_before(r.a), lx.NEG_AFTER.match(self.u, r.b)
            prev = runs[-1] if runs else None
            if prev and prev.kinds == r.kinds == {"industry"} and not r.before and not prev.after and _WITHIN.fullmatch(self.u, prev.hits[-1][0] + len(prev.hits[-1][3]), r.a):
                if self._codes(r) <= self._codes(prev):
                    runs[-1] = _Run(r.hits, prev.a, r.b, prev.before, r.after)  # 金融股里的银行：只要银行
                else:
                    self.add(prev.start, r.end, "unsupported", reason=f"“{prev.hits[-1][3]}”里没有“{r.hits[0][3]}”，请直接写要看的行业")
                    runs.pop()
                continue
            runs.append(r)
        chain: list[_Run] = []                               # 用逗号、分号一项一项列出来的
        for r in runs:
            if chain and (r.before or not _NEXT_ITEM.fullmatch(self.u, chain[-1].end, r.a)):
                self._settle(chain)
                chain = []
            chain.append(r)
        if chain:
            self._settle(chain)

    def _codes(self, r: _Run) -> set[str]:
        return {n for _, _, _, word in r.hits for n in ind.resolve(word, self.table)[0]}

    def _settle(self, chain: list[_Run]) -> None:
        """一列行业和剔除项，每一项是保留还是剔除。“剔除银行，券商”管到底，“银行，证券都不要”往前管，其余说不准的要问。"""
        last = chain[-1]
        sweeping = len(chain) > 1 and last.after is not None and not last.before and lx.SWEEP.search(last.after.group()) is not None
        opened = False                                       # 前面有“不要、剔除”打头
        for i, r in enumerate(chain):
            shown = self.t[r.a:r.b]
            alone = _CLAUSE_END.match(self.u, r.b) is not None
            if r.before and r.after and not (r.before["verb"] in lx.EXCEPT and r.after["outside"]):
                self.add(r.start, r.end, "unsupported", reason="这里有两层否定，请直接写要保留或要剔除的行业")
                opened = False
                continue
            excluded = bool(r.before or r.after)
            if not excluded and alone and "industry" in r.kinds:
                wanted = lx.WANTED.search(self.u[:r.a]) is not None
                if opened and chain[i - 1].kinds != {"industry"}:
                    self.add(r.a, r.b, "unsupported", reason=KEEP_OR_DROP.format(shown))
                    opened = False
                    continue
                if not opened and not wanted and not sweeping and any(x.after and "industry" in x.kinds for x in (*chain[max(i - 1, 0):i], *chain[i + 1:i + 2])):
                    self.add(r.a, r.b, "unsupported", reason=KEEP_OR_DROP.format(shown))        # 银行，保险不要
                    continue
                excluded = opened or (sweeping and not wanted)
            elif not excluded and alone:
                excluded = opened or sweeping
            self._add_run(r.hits, r.start, r.end, excluded)
            state = r.before is not None and lx.STATE_NOT.fullmatch(r.before["verb"]) is not None
            opened = opened or (r.before is not None and not (state and "industry" not in r.kinds))
            if excluded and (r.after or sweeping) and not opened:
                self.excluded_from.add(r.a)
            elif excluded and opened and not r.after and not state:
                self.excluded_until.add(r.end)               # “没亏损、负债率低于 60%”是两条描述，不是剔除清单

    def _runs(self) -> list[list[tuple[int, int, str, str]]]:
        """找出所有行业词和剔除项，把用顿号、“和”连着的归成一串。"""
        u, hits = self.u, []
        for m in ind.pattern(self.table).finditer(u):
            a, b = m.span()
            tail = re.compile(r"(?:行业|板块|产业|类)?(?:里的?|中的?)?(?:的)?(?:个?[股鼓谷骨](?![息价东权份本市])票?|公司|企业)?").match(u, b)
            hits.append((a, tail.end() if tail.group().strip("的里中") else b, "industry", m.group()))
        for flag, pat in lx.FLAGS:
            hits += [(m.start(), m.end(), flag, m.group()) for m in re.finditer(pat, u)]
        hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
        runs: list[list] = []
        last = -1
        for h in hits:
            if h[0] < last or not self.free(h[0], h[1]):
                continue
            joined = runs and (h[0] == last or _LIST_GAP.fullmatch(u, last, h[0]))
            if joined and h[0] == last and {runs[-1][-1][2], h[2]} != {"industry"}:
                joined = False                               # “非 ST 银行股”：ST 和银行是两回事
            if joined and u[last:h[0]].isspace() and runs[-1][-1][2] != h[2]:
                joined = False
            if joined and h[0] == last and re.search(r"[里中]的?$", u[:last]):
                joined = False                               # “金融行业中的银行”是范围套着范围
            (runs[-1].append(h) if joined else runs.append([h]))
            last = h[1]
        return runs

    def _add_run(self, run: list, start: int, end: int, excluded: bool) -> None:
        self.claim(start, end)
        for i, (a, b, kind, word) in enumerate(run):
            lo = start if i == 0 else a
            hi = end if i == len(run) - 1 and len(run) == 1 else b
            touching = [r for r in run if r is not run[i] and (r[0] == b or r[1] == a)]
            if touching and not {word, *(r[3] for r in touching)} <= _TRIO:
                self.add(lo, hi, "unsupported", reason=f"“{self.t[min(a, *(r[0] for r in touching)):max(b, *(r[1] for r in touching))]}”不是行业表里的名称，请写具体行业")
            elif kind == "industry":
                names, _ = ind.resolve(word, self.table)
                self.add(lo, hi, "exclude_industry" if excluded else "industry", industry="、".join(names) or word,
                         industry_codes=[self.table[n] for n in names],
                         reason=f"“{word}”按同花顺行业取：{'、'.join(names)}" if len(names) > 1 or (names and names[0] != word) else "")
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
            order = ("rev_yoy", "np_yoy") if m["rev"] else ("np_yoy", "rev_yoy")      # “分别”要按原文的先后配
            best = _Mention(i, m.end(), tuple((mid, -1 if m["down"] or m["less"] else 1) for mid in order), bare=self._grew(m.group()))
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
                best = _Mention(i, m.end(), ((mid, sign),), bare=self._grew(m.group()) if mid in lx.GROWTH else "")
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
            return _Pred(i, m.end(), kind="basis", issue="没有写明和同行的什么水平比，可以写“低于行业中位数”")
        if not m["stat"].startswith("中"):
            return _Pred(i, m.end(), kind="basis", issue="只支持和中位数比较，不支持平均值，可以写“低于行业中位数”")
        times = 1.0
        if m["times"]:
            times = lx._value(m["times"]) or 0.0
        elif m["share"]:
            times = (lx._value(m["share"]) or 0.0) / 100
        elif m["tenth"]:
            times = lx._DIGIT[m["tenth"]] / 10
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
                    return _Pred(i, p.b, op, basis=p.basis, times=p.times, kind="basis", issue=p.issue)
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
                after = extra.end() if extra else (self.suffix(end) or ("", 0))[1] if not tail else 0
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
        if n.rough:
            return _Pred(i, (self.suffix(n.b) or ("", n.b))[1], issue=ROUGH)
        if m := lx.APPROX_AFTER.match(u, n.b):
            return _Pred(i, m.end(), issue="“左右”没有明确边界，请写成“以上”“以下”或一个区间")
        if shares := self._shares(n.b, n):
            return replace(shares, a=i)
        if not op and lx.AT_LEAST.search(u, i, n.a):
            op = ">="
        if not op:
            return _Pred(i, n.b, issue="只写了数字，没有写是以上还是以下")
        end = n.b
        if s := self.suffix(end):
            if (s[0] in _LOWER) != (op in _LOWER):
                return _Pred(i, s[1], issue="前后两个方向不一致，请只保留一个")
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
            m = None if self.taken[i] else self.mention_at(i)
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
                if preds and (p.issue or p.side == "both" or p.side == preds[0].side or not self.fits(ms[k], p)):
                    break
                gap = re.compile(r"\s*的?\s*").match(self.u, p.b).end()
                nxt = next((n for n in range(k + 1, len(ms)) if ms[n].a == gap), None)
                if nxt is not None and not chain(nxt) and (preds or (self.fits(ms[nxt], p) and not self.fits(ms[k], p))):
                    break                                    # 3%以上股息率：数字属于后一个指标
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
            while not chain(k) and k + 1 < len(ms) and self._shared(ms[k], ms[k + 1]):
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
                if len(preds) == 1 and (last := self._revised(ms[k], b)):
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
        gap, both = self.u[cur.b:nxt.a], _BOTH.match(self.u, nxt.b) is not None
        return (both and _COMMA.fullmatch(gap) is not None) or (_LIST_GAP.fullmatch(gap) is not None and (both or not cur.bare))

    @staticmethod
    def _same_way(x: _Mention, y: _Mention) -> bool:
        """同一类指标、同一个方向：营收增长和净利润增长、近一年上涨和近一个月上涨。"""
        ids = {mid for m in (x, y) for mid, _ in m.metrics}
        return x.bare in ("<", ">") and (ids <= lx.GROWTH or ids <= lx.RETURNS) and {s for _, s in x.metrics} == {s for _, s in y.metrics}

    def _stands_alone(self, m: _Mention, nxt: list[_Mention]) -> bool:
        """“营收增长的公司”是大于 0；“营收增长快”“营收增长潜力”不是。涨跌幅后面的字会由最后一步检查。"""
        ends = lx.BARE_END.match(self.u, m.b) is not None or any(not self.u[m.b:x.a].strip() for x in nxt)
        return bool(m.metrics) and (m.metrics[0][0] not in lx.GROWTH or ends)

    def _leading(self, floor: int, end: int) -> _Pred | None:
        """数字写在指标前面：3%以上的股息率、低于 15 倍的市盈率。"""
        for s in range(max(floor, end - 24), end):
            if self.taken[s] or self.u[s].isspace() or (s and self.u[s - 1].isdigit() and self.u[s].isdigit()):
                continue
            p = self.predicate(s)
            if p and not p.issue and re.compile(r"\s*的?\s*").fullmatch(self.u, p.b, end) and self.free(s, end):
                return _Pred(s, end, p.op, p.nums, p.basis, p.times, p.kind)
        return None

    def _revised(self, mention: _Mention, end: int) -> _Pred | None:
        """改口后的那段比较；可能改了不止一次，取最后一次。后面跟着别的指标时，那个数字不是改口。"""
        last = None
        while (m := lx.REVISED.match(self.u, end)) and self.free(end, m.end()) and (p := self.predicate(m.end())):
            after = re.compile(r"\s*的?\s*").match(self.u, p.b).end()
            if not p.nums or not self.free(p.a, p.b) or not self.fits(mention, p) or self.mention_at(after):
                return None
            last, end = p, p.b
        return last

    def _add_numbers(self, group: list[_Mention], preds: list[_Pred], a: int, b: int, revised: str = "") -> None:
        if group[-1].metrics == (("listed_days", 1),) and preds[-1].op in _LOWER and (m := lx.OLD_FIRM.match(self.u, b)):
            b = m.end()
        issue = next((x.issue for x in (*group, *preds) if x.issue), "")
        if any(g.half for g in group) and any(mid == "roe_ann" for g in group for mid, _ in g.metrics):
            issue = issue or HALF_ROE
        if self.u[:group[-1].b].endswith("涨跌幅") and any(p.op == "<=" and re.search(r"内$", self.u[p.a:p.b].strip()) for p in preds):
            issue = issue or "分不清跌得更多的算不算，请写“涨跌幅在正负 20% 以内”或“涨幅不超过 20%”"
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
        if issue or not out:
            self.add(a, b, "unsupported", reason=issue or lx.NO_NUMBER)
            return
        if self._in_a_comma_list(a, b) and all(self._unwanted(mid, *got[:2]) for mid, _, got in out):
            self.add(a, b, "unsupported", reason=LISTED)
            return
        cut = [p.b for p in preds]
        for mid, p, (op, value, basis, note) in out:
            n = preds.index(p)
            lo, hi = (a, cut[0] if len(preds) > 1 else b) if n == 0 else (cut[0], b)
            self.add(lo, hi, "explicit", metric=mid, op=op, value=value, basis=basis, reason="；".join(x for x in (note, revised) if x))

    def _own_clause(self, b: int, out: list) -> bool:
        """“不要 ST、市盈率低于 15 倍、股息率不低于 3%”：后面没有“的”，方向又是通常想要的，是另起的要求，不在剔除清单里。"""
        return bool(out) and re.match(r"\s*的", self.u[b:]) is None and not any(mid in lx.RETURNS or self._unwanted(mid, *got[:2]) for mid, _, got in out)

    def _in_a_comma_list(self, a: int, b: int) -> bool:
        """“剔除 ST，负债率高于 70% 的，……”“市盈率高于 50 倍的，银行股都不要”：逗号隔开，紧挨着剔除清单。"""
        head, tail = re.search(_NEXT_ITEM.pattern + "$", self.u[:a]), _NEXT_ITEM.match(self.u, b)
        return bool(head and self._still_listing(head)) or bool(tail and tail.end() in self.excluded_from)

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
                for metric, op, value in conds:
                    self.add(*m.span(), "explicit", metric=metric, op=op, value=value, reason=why)

    def concepts(self) -> None:
        by_id = {c.id: c for c in CONCEPTS}
        hits: list[tuple[int, int, str, str | None]] = []
        for c in CONCEPTS:
            for s in c.synonyms:                             # “股息率高于……”不是“股息率高”
                hits += [(m.start(), m.end(), c.id, None) for m in re.finditer(re.escape(s.lower()) + r"(?!(?<=[高低大小多少])[于过])", self.u)]
        for cid, pat, option in (*lx.CONCEPT_PATTERNS, *lx.ENGLISH_CONCEPTS):
            hits += [(m.start(), m.end(), cid, option) for m in re.finditer(pat, self.u) if m.group()]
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
        else:
            self.add(a, b, kind, **kw)

    # ── 5. 夹在要求之间的字 ────────────────────────────────────────────
    def context(self) -> None:
        """有些字单看无害，放在要求旁边就改变了主语、范围或逻辑。意思确定的照着改，不确定的把那条要求拦下来。"""
        self.found.sort(key=lambda x: x[0])
        self._spelled_out()
        self._per_industry()
        for n, (a, b, s) in enumerate(self.found):
            if s.kind in ("explicit", "concept", "industry", "universe") and (why := self._twisted(n, a, b, s)):
                self._reject(n, why)
        self._either()

    def _reject(self, n: int, why: str) -> None:
        a, b, s = self.found[n]
        self.found[n] = (a, b, Segment(text=s.text, kind="unsupported", reason=why))

    def _spelled_out(self) -> None:
        """“低估值（市盈率低于 20 倍）”：写明了口径，就不再另加“低估值”的默认口径。"""
        for n, (a, b, s) in reversed(list(enumerate(self.found))):
            if s.kind != "concept":
                continue
            about = {c.metric for o in CONCEPTS_BY_ID[s.concept_id].options for c in o.conds}
            if m := lx.SPELLED_OUT.match(self.u, b):
                close = self.u.find(")", m.end()) if m["paren"] else -1
                span = (m.end(), close if close > 0 else len(self.u)) if m["paren"] else (m.end(), m.end() + 1)
                same = [k for k, (x, _, y) in enumerate(self.found) if y.kind == "explicit" and span[0] <= x < span[1]]
            elif head := re.search(r"\s*\(\s*(?:即|也就是|就是)?\s*$", self.u[:a]):
                same = [k for k, (_, x, y) in enumerate(self.found) if y.kind == "explicit" and x == head.start()]
            else:
                continue
            if any(self.found[k][2].metric in about for k in same):
                x, y, e = self.found[same[0]]
                note = f"“{s.text}”按这里写明的口径执行"
                self.found[same[0]] = (x, y, e.model_copy(update={"reason": "；".join(r for r in (e.reason, note) if r)}))
                del self.found[n]

    def _per_industry(self) -> None:
        """“银行股市盈率低于 8 倍，白酒股市盈率低于 25 倍”是两套条件，合在一起谁都不对。"""
        kept: set[str] = set()
        mixed = False
        for n, (_, _, s) in enumerate(self.found):
            if s.kind in ("explicit", "concept"):
                mixed = mixed or bool(kept)
            elif s.kind == "industry":
                if mixed and not set(s.industry_codes) <= kept:
                    self._reject(n, "两处行业中间夹着条件，分不清哪条管哪个行业；一次只能用同一套条件，请拆成两次筛选，或把行业写在一起")
                kept |= set(s.industry_codes)

    def _twisted(self, n: int, a: int, b: int, s: Segment) -> str:
        """这条要求前后的字有没有改变它的意思；有就返回原因。"""
        lo = a
        while lo > 0 and not self.taken[lo - 1] and not lx.SEPARATORS.match(self.u, lo - 1):
            lo -= 1
        gap, needs = self.u[lo:a], ("explicit", "concept")
        if s.kind == "industry" and self.u[a - 1:a] in ("-", "−") and not any(y == a - 1 and x.kind == "industry" for _, y, x in self.found):
            return "分不清前面的短横是“减去”还是连接号，想剔除请写“不要……”"
        if s.kind == "industry" and lx.ONLY.search(gap) and any(x.kind == "industry" for _, _, x in self.found[:n]):
            return "前面已经写了别的行业，这里又说“只看”，请只保留要看的行业"
        if why := next((why for rx, kinds, why in lx.BEFORE if s.kind in kinds and rx.search(gap)), ""):
            return why
        if s.kind in needs and lx.REST.search(gap) and any(x.kind in ("industry", "universe") for _, _, x in self.found[:n]):
            return "同一句里给不同范围提了不同的要求，请拆成两次筛选"
        if s.kind == "industry" and lx.AMONG.search(gap) and all(any(x.kind in needs for _, _, x in part) for part in (self.found[:n], self.found[n + 1:])):
            return "“其中”后面的条件只管这个行业，请拆成两次筛选"
        if s.kind in needs and gap == "中" and not (lo and self.taken[lo - 1]):
            return "没有这个中间档位，请改成具体的数字，例如“市盈率 15 到 25 倍”"
        if s.kind == "universe" and (s.text in ("大盘", "中盘", "小盘") or s.text.endswith("指数")) and n + 1 < len(self.found):
            nxt = self.found[n + 1]
            if nxt[0] == b and (nxt[2].kind == "explicit" or nxt[2].concept_id in ("mom_up", "not_hot", "px_stable")):
                return "读起来说的是指数，不是个股；想在这个范围里选股，请写“大盘股里……”或“沪深300成分股里……”"
        if s.concept_id == "px_stable" and self.u[a:b].strip() in lx.STEADY:
            before = n and re.fullmatch(r"[\s、,的且又并而也还很较]*", self.u[self.found[n - 1][1]:a]) and self._can_be_steady(self.found[n - 1][2])
            after = n + 1 < len(self.found) and re.fullmatch(r"[\s的]*", self.u[b:self.found[n + 1][0]]) and self._can_be_steady(self.found[n + 1][2])
            if before or after:
                return "没有写明是什么稳定：说股价可以写“走势平稳”；分红、盈利是否稳定要看逐年数据，目前没有"
        return ""

    @staticmethod
    def _can_be_steady(s: Segment) -> bool:
        return s.metric in lx.STEADY_METRICS or s.concept_id in lx.STEADY_CONCEPTS or "盈利" in s.text

    def _either(self) -> None:
        """“高股息还是低估值”“……，都可以”是满足其一；“银行、证券都可以”是两个行业都看。"""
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
            wanted = {s.text for _, x, s in self.found if x <= m.start() and s.kind in ("explicit", "concept")}
            fields = {s.text for _, x, s in self.found if x <= m.start() and s.kind == "industry"}
            if left[2].kind in ("explicit", "concept") and (len(wanted) > 1 or m["also"] == "也"):
                self.add(*m.span(), "unsupported", reason=EITHER, code="unsupported_or")
            elif left[2].kind == "industry" and m["also"] == "也" and len(fields) == 1:
                self.add(*m.span(), "unsupported", reason=f"分不清是只看{left[2].text}，还是不限{left[2].text}，请写成“只看……”，或去掉这个行业")
            else:
                self.claim(*m.span())

    # ── 6. 剩下的字 ──────────────────────────────────────────────────
    def leftovers(self) -> None:
        for m in lx.ALL_REQUIRED.finditer(self.u):
            if self.free(*m.span()):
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

    @staticmethod
    def _residue(piece: str) -> str:
        """去掉无害词以后还剩什么。否定词即使夹在口水话里也不能丢。"""
        if m := lx.MEANS_SOMETHING.search(piece):
            return m.group()
        piece = lx.CLOSING.sub("", piece)
        core = lx.HARMLESS.sub("", piece)
        return core or "".join(lx.CANNOT_DROP.findall(re.sub(r"有没有|不过|不仅仅?|不但|不光|不只|不限行业|行业不限|特别|别的", "", piece)))

    def _unknown(self, a: int, b: int, core: str) -> None:
        piece = self.u[a:b]
        lead = lx.OPENING.match(piece)
        lo = a + (lead.end() if lead and lead.end() < len(piece) and piece[lead.end():] else 0)
        text, spot, suggest = self.u[lo:b], (lo, b), ""
        reason = next((why for pat, why in (*lx.GAPS, *ind.VAGUE) if re.search(pat, text)), "")
        if not reason and (near := [n for n in self.table if len(core) >= 2 and core in n.lower()]):
            reason = f"行业表里相近的名称是{'、'.join(f'“{n}”' for n in near[:3])}，请用这个名称改写"
        if not reason and self.mention_anywhere(text):
            reason = lx.NO_NUMBER
        glued = next((s for x, y, s in self.found if s.kind == "explicit" and x == b), None)
        if reason or lx.CANNOT_DROP.search(text) or lx.NOT_ASIDE.search(text) or glued:
            spot = None                                      # 认出来了但做不到的要求、带否定或比较的话，去掉就变了意思；“有息负债率”去掉前两个字就成了另一个指标
        if not reason and (typo := self._one_off(text)):
            spot, suggest = (lo + typo[0], lo + typo[0] + len(typo[1])), typo[1]
            reason = f"没有认出来，是不是想写“{suggest}”？"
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

    def _one_off(self, text: str) -> tuple[int, str] | None:
        """只差一个字的行业、指标或概念：(位置, 正确写法)。只拿来问用户，不自动改：“毛利率”和“净利率”也只差一个字。

        差的那个字要是“好、快、高”这类定方向的字就不提：“现金流差”不是把“现金流好”写错了。
        """
        words = {w for w in (*(n.lower() for n in self.table), *lx.METRIC_WORDS, *(s.lower() for c in CONCEPTS for s in c.synonyms)) if len(w) >= 3}
        hits: dict[str, tuple[int, str]] = {}                # 改完以后的样子 → 改哪里；“股息率”和“股息率高”改出来一样，算一种
        for w in sorted(words, key=lambda w: (len(w), w)):
            for s in range(len(text) - len(w) + 1):
                off = [(x, y) for x, y in zip(text[s:s + len(w)], w, strict=True) if x != y]
                if len(off) == 1 and text[s:s + len(w)] not in words and off[0][1] not in lx.SIDES and not off[0][0].isdigit():
                    hits.setdefault(text[:s] + w + text[s + len(w):], (s, w))
        return next(iter(hits.values())) if len(hits) == 1 else None

    def mention_anywhere(self, text: str) -> bool:
        return any(rx.search(text) for rx, _, _ in lx.METRICS)

    def run(self) -> list[Segment]:
        self.blocked()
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
        self.found.sort(key=lambda x: x[0])
        return _dedupe([s for _, _, s in self.found])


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
