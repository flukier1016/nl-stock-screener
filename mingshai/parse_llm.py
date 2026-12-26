"""大模型意图解析：把一句模糊的话，映射到口径字典里的概念、方案、指标。

大模型能做的事被限定为"在目录里挑选"：

* 输出被 JSON Schema 约束；每个片段再过一遍 :func:`mingshai.guard.check_segment`，
  引用了目录外的 id、数值越界的片段整条拦下，原因展示给用户；
* 不允许输出任何股票代码、公司名或关于具体公司的数字——选股由确定性引擎完成；
* 同一句话同时跑规则解析作为对照，前端可以展开看两者差异（AI 验证记录用的也是它）；
* 规则能确定的部分（数字、行业、股票池、剔除项、否定、不支持的逻辑）以规则为准，见 :func:`_verify`。
  大模型只能补规则没认出来的说法：改了、漏了、凭空多了任何一项，都退回规则解析；
* 补上的说法要放回原句再读一遍（见 :func:`_put_back`）：“护城河深”解释对了，“如果护城河深，……就行”仍然是条件句。

大模型不可用、超时、返回非法 JSON 时，自动退回规则解析，并在页面上写明原因。
"""
from __future__ import annotations

import json
import re

from . import industries as ind
from . import llm
from .dsl import ParseResult, Segment
from .guard import check_segment
from .parse_rules import Reading, normalize
from .parse_rules import read as rule_read
from .registry import CONCEPTS, CONCEPTS_BY_ID, METRICS, REFUSE_HINT, UNIVERSES

SCHEMA = {
    "type": "object",
    "properties": {
        "paraphrase": {"type": "string"},
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": ["concept", "explicit", "universe", "industry", "exclude_industry",
                                                        "exclude", "unsupported", "refused"]},
                    "concept_id": {"type": ["string", "null"]},
                    "option_id": {"type": ["string", "null"]},
                    "metric": {"type": ["string", "null"]},
                    "op": {"anyOf": [{"type": "string", "enum": ["<=", ">=", "<", ">", "between"]}, {"type": "null"}]},
                    "value": {"type": ["number", "null"]},
                    "value_hi": {"type": ["number", "null"]},
                    "basis": {"type": "string", "enum": ["absolute", "industry_median", "market_median"]},
                    "universe_id": {"type": ["string", "null"]},
                    "industry": {"type": ["string", "null"]},
                    "reason": {"type": "string"},
                },
                "required": ["text", "kind", "concept_id", "option_id", "metric", "op", "value", "value_hi",
                             "basis", "universe_id", "industry", "reason"],
                "additionalProperties": False,
            },
        },
        "clarify": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["paraphrase", "segments", "clarify"],
    "additionalProperties": False,
}


def _catalog_text(industries: list[str]) -> str:
    lines = ["## 模糊概念（concept_id → 可选方案 option_id，★ 为推荐）"]
    for c in CONCEPTS:
        if c.universe:
            lines.append(f"- {c.id}「{c.label}」同义：{'、'.join(c.synonyms)} → 这是股票池概念，输出 kind=universe, universe_id={c.universe}")
            continue
        opts = "；".join(f"{'★' if o.recommended else ''}{o.id}={o.label}" for o in c.options)
        lines.append(f"- {c.id}「{c.label}」同义：{'、'.join(c.synonyms)}｜方案：{opts}")
    lines.append("\n## 指标（metric，用于用户写明了数字的条件）")
    for m in METRICS:
        lines.append(f"- {m.id}：{m.name}（{m.unit}；{m.definition}）")
    lines.append("\n## 股票池（universe_id）")
    for u in UNIVERSES:
        lines.append(f"- {u.id}：{u.label}")
    lines.append("\n## 同花顺行业（industry 只能从这里原样抄名称）")
    lines.append("、".join(industries) if industries else "（当前快照没有行业表）")
    return "\n".join(lines)


SYSTEM_TMPL = """你是“所以然”选股产品的意图解析器。你的唯一工作：把用户一句关于选股的话，切成片段，
并把每个片段映射到下面目录里的 id。真正的筛选和所有数字由确定性引擎完成，不由你完成。

规则：
1. 只能使用目录里出现的 concept_id / option_id / metric / universe_id / 行业名称。目录里没有的，
   输出 kind=unsupported，并在 reason 里用一句话说明为什么无法转成数据条件、可以怎么换说法。
2. 预测涨跌、承诺收益、要买卖建议、打听目标价或内幕的片段，输出 kind=refused，reason 写明类别
   （预测未来涨跌 / 收益承诺 / 直接买卖建议 / 价格预测或非公开信息）。
3. 模糊说法（如“经营改善”“估值合理”）输出 kind=concept；option_id 默认选 ★ 推荐方案，
   只有当用户原话明显更贴近另一个方案时才换，并在 reason 里说明理由。
4. 用户写明了数字的条件输出 kind=explicit：填 metric、op、value（区间用 op=between，value=下限，value_hi=上限）。
   “ROE”一律对应 roe_ann（中报年化），reason 里注明。百分数只写数字（15% → 15）。
5. 保留某行业输出 kind=industry；“不要银行”“剔除券商”等行业排除输出 kind=exclude_industry。
   industry 填目录里最接近的行业名称原文；大盘/中盘/小盘用 kind=universe。
6. “剔除 ST / 次新 / 北交所”输出 kind=exclude，metric 分别填 st / new / bj。
7. 不要输出任何股票代码、公司名称，也不要编造任何关于具体公司的数字。
8. text 字段必须是用户原话里的连续片段；没有用到的字段填 null，basis 默认 absolute。
9. paraphrase：用一句中文复述你理解的选股意图；clarify：最多 3 个需要用户确认的问题，没有就给空数组。
10. 当前条件列表只表示“同时满足”；遇到“或者/任一”、不支持的时间窗口、多年分红稳定性，
    必须输出 unsupported，不能改成 AND、不能把20日改成60日，不能把分红稳定改成高股息。
只输出一个 JSON 对象，格式：
{{"paraphrase": "…", "clarify": ["…"], "segments": [{{"text": "…", "kind": "concept", "concept_id": "…", "option_id": "…",
  "metric": null, "op": null, "value": null, "value_hi": null, "basis": "absolute", "universe_id": null, "industry": null, "reason": "…"}}]}}

{catalog}
"""


def parse(query: str, industries: dict[str, str], gate=None) -> ParseResult:
    """gate：调用大模型前的限流检查，返回原因时改用规则解析。"""
    reading = rule_read(query, industries)
    shadow = _rules(reading, industries)
    # 合规前置：整句只有预测涨跌、承诺收益、买卖建议这类内容时，规则层直接拒绝，不调用大模型
    meaningful = [s for s in shadow if s.kind != "unsupported"]
    if meaningful and all(s.kind == "refused" for s in meaningful):
        return ParseResult(query=query, mode="rules", segments=shadow,
                           fallback_reason="合规拦截：这句话只有预测或建议类内容，在调用大模型之前就被规则层拒绝")
    if not llm.available():
        return ParseResult(query=query, mode="rules", segments=shadow, rules_shadow=None,
                           fallback_reason=f"{llm.unavailable_reason()}，使用规则解析")
    if gate is not None and (why := gate()):
        return ParseResult(query=query, mode="rules", segments=shadow, fallback_reason=f"{why}，使用规则解析")
    system = SYSTEM_TMPL.format(catalog=_catalog_text(sorted(industries)))
    try:
        data, info = llm.complete_json(system, f"用户原话：{query}", SCHEMA)
        items, paraphrase, questions = _shape(data)
    except llm.BudgetError as e:
        return ParseResult(query=query, mode="rules_fallback", segments=shadow, fallback_reason=f"{e}，已改用规则解析")
    except llm.LLMError as e:
        return ParseResult(query=query, mode="rules_fallback", segments=shadow,
                           fallback_reason=f"大模型解析失败（{e}），已改用规则解析")
    raw, pre_blocked = [], []
    for item in items:
        source_text = str(item.get("text") or "")
        if not source_text.strip() or normalize(source_text) not in normalize(query):
            pre_blocked.append({"segment": item, "reason": "片段不是用户原句中的连续文字"})
            continue
        try:
            value = item.get("value")
            if item.get("op") == "between" and value is not None and item.get("value_hi") is not None:
                value = [float(value), float(item["value_hi"])]
            raw.append(Segment(
                text=source_text[:60], kind=item.get("kind"), concept_id=item.get("concept_id"),
                option_id=item.get("option_id"), metric=item.get("metric"), op=item.get("op"), value=value,
                basis=item.get("basis") or "absolute", universe_id=item.get("universe_id"),
                industry=item.get("industry"), reason=str(item.get("reason") or "")[:200], by="llm",
            ))
        except Exception as e:  # noqa: BLE001 —— 结构不合法的片段也要记录，而不是丢掉
            pre_blocked.append({"segment": item, "reason": f"结构不合法：{e}"})
    segs, blocked = _guarded(raw, industries)
    blocked = pre_blocked + blocked
    dropped = [str(b["segment"].get("text") or "") for b in blocked]
    if why := _verify(reading, shadow, segs, dropped, industries):
        return ParseResult(query=query, mode="rules_fallback", segments=shadow, fallback_reason=f"{why}，已采用规则解析；未识别部分需先确认。")
    left = reading.unexplained([*(s.text for s in segs), *dropped])
    if not blocked and not any(s.kind in ("unsupported", "refused") for s in segs):
        why, unknown = _put_back(reading, segs, industries)
        if why and not (unknown and left):
            return ParseResult(query=query, mode="rules_fallback", segments=shadow, fallback_reason=f"{why}。已采用规则解析，请改写后重新解析。")
        left = left if why else []                           # 整句都读通了：“不要造车新势力”里的“不要”由规则认出来
    for text in left:
        segs.append(Segment(text=text[:60], kind="unsupported", unread=True, by="llm",
                            reason="AI 和规则都没有解释这几个字，不能当作不存在，请改写或删去"))
    if blocked:
        # A dropped fragment may have been essential to the query. Retain a
        # blocking segment so a partial translation cannot yield normal output.
        segs.append(Segment(text=query, kind="unsupported", reason="AI 有输出未通过校验，请改写后重新解析", by="llm"))
    if query.strip() and not segs and not blocked:
        return ParseResult(query=query, mode="rules_fallback", segments=shadow,
                           fallback_reason="大模型没有解析出任何片段，已改用规则解析")
    for s in segs:
        if s.kind == "refused" and not s.reason:
            s.reason = REFUSE_HINT
    return ParseResult(
        query=query, mode="llm", model=info.get("model"), segments=segs, blocked=blocked,
        latency_ms=info.get("latency_ms"), rules_shadow=shadow,
        assumptions=[f"AI 复述：{paraphrase}"] + [f"待确认：{q}" for q in questions],
    )


def _shape(data) -> tuple[list[dict], str, list[str]]:
    """大模型返回的 JSON 是不是约定的样子：(片段, 复述, 待确认的问题)。不是就按解析失败处理，不能让页面报错。"""
    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise llm.LLMError("返回的内容不是约定的格式")
    items = [x if isinstance(x, dict) else {"text": str(x)[:60]} for x in data["segments"]]
    asks = data.get("clarify")
    return items, str(data.get("paraphrase") or ""), [q for q in asks if isinstance(q, str)][:3] if isinstance(asks, list) else []


def _rules(reading: Reading, industries: dict[str, str]) -> list[Segment]:
    """规则解析结果。没通过守门器的片段留成“未支持”，不能悄悄少一条。"""
    ok, blocked = _guarded(reading.segments, industries)
    return [*ok, *(Segment(text=b["segment"]["text"], kind="unsupported", reason=b["reason"]) for b in blocked)]


def _facts(segs: list[Segment]) -> dict[str, dict]:
    """把片段拆成可以逐项比较的事实：类别 → {内容: 来自哪段原话}。"""
    out: dict[str, dict] = {k: {} for k in ("数值条件", "行业", "行业排除", "股票池", "剔除项", "说法")}
    for s in segs:
        if s.kind == "explicit":
            value = tuple(map(float, s.value)) if isinstance(s.value, list) else s.value
            out["数值条件"][(s.metric, s.op, value, s.basis)] = s.text
        elif s.kind in ("industry", "exclude_industry"):
            out["行业" if s.kind == "industry" else "行业排除"].update(dict.fromkeys(s.industry_codes, s.text))
        elif s.kind == "universe":
            out["股票池"][s.universe_id] = s.text
        elif s.kind == "exclude":
            out["剔除项"][s.metric] = s.text
        elif s.kind == "concept":
            out["说法"][s.concept_id] = s.text
    return out


def _verify(reading: Reading, rules: list[Segment], model: list[Segment], dropped: list[str], industries: dict[str, str]) -> str:
    """大模型的理解和规则能确定的部分是否一致；不一致时返回原因。dropped：已被守门器拦下的片段原话。"""
    flagged = [t for t in map(normalize, [*(s.text for s in model if s.kind in ("unsupported", "refused")), *dropped]) if t]
    for s in rules:
        # 规则认出来、但确定做不到的（取反、不支持的期间、预测类），大模型不能当成普通条件放行
        text = normalize(s.text)
        if s.kind in ("unsupported", "refused") and not s.unread and not any(t in text or text in t for t in flagged):
            return f"AI 没有指出“{s.text}”暂不支持"
    ours, theirs = _facts(rules), _facts(model)
    # 已经有片段被拦下时整句本来就不会执行，只查写死的数字和行业排除，其余留给用户看拦截原因
    for name in ("数值条件", "行业排除") if dropped else ours:
        if missing := [text for key, text in ours[name].items() if key not in theirs[name]]:
            return f"AI 未完整保留原句写明的{name}（“{missing[0]}”）"
        for key, text in theirs[name].items():
            # 多出来的内容只能来自规则没认出来的那几个字。数字和剔除项必须能核验：
            # “剔除 ST”本来就默认生效，拿它去解释“护城河深”等于把这句话悄悄丢掉
            if key not in ours[name] and (name in ("数值条件", "剔除项") or not reading.fills(text) or (name.startswith("行业") and ind.named(text, industries))):
                return f"AI 添加了原句未能核验的{name}（“{text}”）"
    if not dropped:
        chosen = {s.concept_id: s.option_id for s in model if s.kind == "concept"}
        for s in rules:                                      # “比同行便宜”指定了和同行比，不能换成绝对的 15 倍
            if s.kind == "concept" and s.option_id != CONCEPTS_BY_ID[s.concept_id].default_option.id and chosen[s.concept_id] != s.option_id:
                return f"AI 换掉了“{s.text}”对应的口径"
    return ""


# 引文首尾的这些字说的是整句的结构，要留在原处由规则去判断，不能跟着生词一起换掉；夹在中间就分不清是不是同一个说法，不接受。
# “不锈钢、无人机、特别”里的否定字不是否定
_NOT = r"不(?!锈钢|动产)|没|未|非(?!常|银|金属|晶|标)|无(?!人[机驾]|线|纺|烟|锡|霸)|(?<![特分级])别(?!墅)|除(?!草|湿|尘|虫|菌)|剔"
_OUT = "除了|除去|除外|排除|剔除|剔掉|去掉|以外|之外|例外"
_ONLY_IF = "如果|假如|假使|倘若|万一|要是|若是|若|的话|只要|除非|即使|哪怕|就算|无论|不管|不论"
_WHICH = "或者|或是|或|还是|要么|要不|其他|其它|别的|其余|剩下|什么|哪|谁|怎|如何"
_WHEN = "以前|过去|曾经|曾|未来|将来|将|(?<![社机协委])会(?!计|议)|从来|一直"
_AND = "和|跟|与|及|以及|而且|并且|同时|但是|但|不过|只是|可以"
_FILLER = "也|都|全|就|才|还|再|又|先|只|仅|必须|需要|需|得|应该|最好|尽量|优先|希望|想要|想|要|喜欢|看|找|选|买|挑|来点|来|给我|帮我|请|我们?|是|有|的|那种|这种|那些|这些|一类|之类"
_NOUN = "公司|企业|个股|股票|股|票|标的|行业|板块"
_SPACE = r"[\s,;。、!?:()]"
_ENDS = re.compile(rf"(?P<head>(?:{_OUT}|{_NOT}|{_ONLY_IF}|{_WHICH}|{_WHEN}|{_AND}|{_FILLER}|{_NOUN}|{_SPACE})*+)(?P<core>.*?)"
                   rf"(?P<tail>(?:{_OUT}|{_NOT}|{_ONLY_IF}|{_WHICH}|{_AND}|{_FILLER}|{_NOUN}|就好|好了|行|成|了|[吗么呢吧啊]|{_SPACE})*+)", re.S)
# 引文里另有所指的：条件、否定、选择、时间、并列，还有数字、排名和比较。“分红率超过 70%”当成“高股息”，等于把用户写的数字丢了
_INSIDE = re.compile(rf"{_NOT}|{_ONLY_IF}|{_WHICH}|{_WHEN}|{_AND}|{_OUT}|[,;。、!?]|\d|最(?!近|新)|越|比(?!较|例)|[高低大小多少]于|超过|"
                     r"[一二两三四五六七八九十百千半几]+(?:倍|%|成|分之|个|年|月|季|天|亿|万|只|家|块|元)")
_HAVE = re.compile(r"(?:(?<![没只仅还也都])(?:具有|具备|拥有|有)着?(?:非常|十分|特别|比较|相当|很)?\s*)?$")
_AMONG = re.compile(r"(?:行业(?:里面?|中|内)?的?)?\s*$")
_SCOPE_WORDS = {"hs300": "大盘股", "zz500": "中盘股", "zz1000": "小盘股"}


def _put_back(reading: Reading, model: list[Segment], industries: dict[str, str]) -> tuple[str, bool]:
    """把大模型解释过的生词换成目录里的标准说法，再让规则把整句读一遍。返回 (读不通的原因, 是不是只因为还有生词)。

    规则不认识“护城河深”，也就看不出“如果护城河深，……就行”是条件句、“护城河深的银行股都不要”是部分剔除、
    “不要护城河深的”是取反。换成“盈利能力强”以后，这些和平常的句子一样判断。
    """
    words: dict[tuple[int, int], list[str]] = {}
    for s in model:
        for a, b in reading.fills(s.text):
            m = _ENDS.fullmatch(reading.text, a, b)
            lo, hi = m.span("core") if m["core"] else (a, b)                   # “好公司”全是虚字，整段换掉
            if s.kind == "concept" and not re.match(r"[^,;。!?]*[吗么呢?]", reading.text[hi:]):
                lo = _HAVE.search(reading.text, 0, lo).start()                     # “有很深的护城河”换成“盈利能力强”，“有”跟着一起换
            if s.kind == "universe" and "行业" in s.text:
                lo = _AMONG.search(reading.text, 0, lo).start()                    # “行业里的巨无霸”换成“大盘股”，不能剩下“行业”
            if _INSIDE.search(reading.text, m.start("core") if m["core"] else a, hi):
                return f"AI 把“{s.text}”整段当成了一个说法，里面还夹着数字、比较或者别的意思", False
            words.setdefault((lo, hi), []).append(_standard(s))
    text, at = "", 0
    for (a, b), names in sorted(words.items()):
        if a < at:
            return "AI 对同一段话给了几种互相重叠的解释", False
        text += reading.text[at:a] + "、".join(dict.fromkeys(names))
        at = b
    text += reading.text[at:]
    again = _rules(rule_read(text, industries), industries)
    if stops := sorted((s for s in again if s.kind in ("unsupported", "refused")), key=lambda s: s.unread):
        return f"AI 解释了没认出来的字，但放回原句以后（“{text}”）还是不能执行：{stops[0].reason.rstrip('。；; ')}", stops[0].unread
    ours, theirs = _facts(again), _facts(model)
    if any(set(ours[k]) - {"all_a"} != set(theirs[k]) - {"all_a"} for k in ours):
        return f"AI 解释了没认出来的字，但放回原句以后（“{text}”）意思不一样", False
    return "", False


def _standard(s: Segment) -> str:
    """这一项在目录里的标准说法，规则一定认得。"""
    if s.kind == "concept":
        return CONCEPTS_BY_ID[s.concept_id].label
    return _SCOPE_WORDS.get(s.universe_id or "", "全部A股") if s.kind == "universe" else s.industry or ""


def _guarded(segs: list[Segment], industries: dict[str, str]) -> tuple[list[Segment], list[dict]]:
    ok, blocked = [], []
    for s in segs:
        fixed, err = check_segment(s, industries)
        if err:
            blocked.append({"segment": json.loads(s.model_dump_json()), "reason": err})
        elif fixed is not None:
            ok.append(fixed)
    return ok, blocked
