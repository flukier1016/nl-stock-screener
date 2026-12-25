"""把解析片段和用户在澄清面板里的选择，编译成可执行的 :class:`Strategy`。

这一步完全确定：同样的片段 + 同样的选择 → 同样的条件列表。用户之后在条件表里
改阈值、删条件、加条件，改的都是这里产出的 Strategy。
"""
from __future__ import annotations

from .dsl import Condition, IntentIssue, Segment, Strategy, UniverseSpec
from .intent import inspect_intent
from .registry import CONCEPTS_BY_ID, METRICS_BY_ID, REPORT_LABELS, REPORT_LATEST, UNIVERSES_BY_ID

SKIP = "__skip__"
OP_TEXT = {"<=": "≤", ">=": "≥", "<": "<", ">": ">", "between": "介于"}


def describe(metric_id: str, op: str, value, basis: str = "absolute") -> str:
    m = METRICS_BY_ID[metric_id]
    if basis == "industry_median":
        v = "行业中位数" if value == 1 else f"行业中位数 × {value:g}"
        return f"{m.name} {OP_TEXT[op]} {v}"
    if basis == "market_median":
        v = "全市场中位数" if value == 1 else f"全市场中位数 × {value:g}"
        return f"{m.name} {OP_TEXT[op]} {v}"
    if op == "between":
        return f"{m.name} 介于 {value[0]:g}～{value[1]:g}{m.unit}"
    return f"{m.name} {OP_TEXT[op]} {value:g}{m.unit}"


def _lower(c: Condition) -> float:
    if c.op == "between":
        return c.value[0]
    return c.value if c.op in (">", ">=") else float("-inf")


def compile_strategy(query: str, segments: list[Segment], choices: dict[int, str] | None = None,
                     ) -> tuple[Strategy, list[str], list[dict]]:
    """返回 (策略, 默认假设, 编译期提示)。choices: 片段序号 → 方案 id 或 SKIP。"""
    choices = choices or {}
    notes: list[dict] = []
    universe = UniverseSpec()
    universes_seen: list[tuple[str, str]] = []
    conds: list[Condition] = []
    sig: set[tuple] = set()
    singles: list[str] = []         # 点名要的行业
    groups: list[str] = []          # 由大类展开来的行业
    asked_new = False               # 原话里写了“不要次新股”
    pending = inspect_intent(query)

    def push(metric, op, value, basis, **kw):
        key = (metric, op, str(value), basis)
        if key in sig:
            return
        sig.add(key)
        conds.append(Condition(id=f"c{len(conds) + 1}", metric=metric, op=op, value=value,
                               basis=basis, **kw))

    for i, seg in enumerate(segments):
        choice = choices.get(i)
        if choice == SKIP and seg.kind not in ("unsupported", "refused"):       # 做不到的要求只能改写，不能跳过
            continue
        if seg.kind in ("industry", "exclude_industry") and not seg.industry_codes:
            pending.append(IntentIssue(code="unsupported", text=seg.text, message=f"“{seg.text}”没有对应到行业代码，请刷新页面后重新解析。"))
        elif seg.kind == "universe" and seg.universe_id:
            universes_seen.append((seg.universe_id, seg.text))
        elif seg.kind == "industry":
            (groups if len(seg.industry_codes) > 1 else singles).extend(seg.industry_codes)
        elif seg.kind == "exclude_industry":
            universe.excluded_industries.extend(c for c in seg.industry_codes if c not in universe.excluded_industries)
        elif seg.kind in ("unsupported", "refused"):
            if not any(i.text == seg.text for i in pending):
                reason = seg.reason.rstrip("。；; ")
                pending.append(IntentIssue(code=seg.code or seg.kind, text=seg.text,
                                           message=f"“{seg.text}”：{reason}。请修改原句后重新解析。"))
        elif seg.kind == "exclude":
            if seg.metric == "st":
                universe.exclude_st = True
            elif seg.metric == "new":
                asked_new = True
            elif seg.metric == "bj":
                universe.exclude_bj = True
        elif seg.kind == "concept":
            c = CONCEPTS_BY_ID[seg.concept_id]
            opt = c.option(choice) if choice else None
            opt = opt or c.option(seg.option_id or "") or c.default_option
            if opt is None:
                continue
            for t in opt.conds:
                value = list(t.value) if isinstance(t.value, tuple) else t.value
                push(t.metric, t.op, value, t.basis, concept_id=c.id, option_id=opt.id,
                     label=c.label, origin="concept", source_text=seg.text)
        elif seg.kind == "explicit" and seg.metric:
            push(seg.metric, seg.op, seg.value, seg.basis, label="你写明的条件",
                 origin="explicit", source_text=seg.text)

    # “金融股，不要银行”是从大类里去掉一个，不是自相矛盾；点名的行业又被剔除，仍交给守门器报冲突
    kept = [c for c in groups if c not in universe.excluded_industries]
    universe.industries = list(dict.fromkeys(singles + (kept or groups)))
    # “上市不到 3 年”和默认的“上市满一年”是两回事：用户自己写了上市时间，就以用户写的为准
    ages = [c for c in conds if c.metric == "listed_days"]
    if ages and not asked_new and not any(_lower(c) >= universe.min_listed_days for c in ages):
        universe.min_listed_days = 0

    if universes_seen:
        ids = list(dict.fromkeys(u for u, _ in universes_seen))
        universe.base = ids[0]
        if len(ids) > 1:
            names = "、".join(UNIVERSES_BY_ID[u].label for u in ids)
            notes.append({"severity": "conflict", "condition_ids": [],
                          "message": f"同时提到了 {names}，两者没有重叠，先按 {UNIVERSES_BY_ID[ids[0]].label} 处理。"})
            pending.append(IntentIssue(code="multiple_universes", text=names,
                                       message="同时提到多个股票池，请明确选择一个后重新解析。"))

    if query.strip() and not pending and all(choices.get(i) == SKIP for i in range(len(segments))):
        pending.append(IntentIssue(code="no_condition", text="", message="没有识别出任何筛选条件，直接运行会列出全部股票。"
                                   "请写明指标、行业或说法，例如“市盈率低于 15 倍的银行股”，也可以在下方手动添加条件。"))

    u = UNIVERSES_BY_ID[universe.base]
    assumptions = [
        f"股票池：{u.label}" + (f"（{u.note}）" if u.note and universe.base != "all_a" else ""),
        "默认剔除 ST 和上市不满一年的新股，可在下方修改。" if universe.min_listed_days
        else "默认剔除 ST。你写明了上市时间，不再另外剔除上市不满一年的新股。",
        f"财务数据统一用 {REPORT_LABELS[REPORT_LATEST]}（三季报还在陆续发布）。",
    ]
    if any(c.basis != "absolute" for c in conds):
        assumptions.append("“行业中位数”按同花顺行业计算，可比公司不足 5 家时记为缺失。")
    strategy = Strategy(name=query[:40], query=query, universe=universe, conditions=conds,
                        intent_issues=list({i.code + i.text: i for i in pending}.values()))
    return strategy, assumptions, notes
