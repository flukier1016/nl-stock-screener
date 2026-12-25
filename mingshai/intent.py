"""Conservative intent checks shared by both parsers and the execution gate.

Unsupported logic is a blocking issue, never an invitation to drop a word.
This release deliberately accepts conjunctions and industry exclusions. It
does not attempt to flatten boolean expressions into a conjunction.
"""
from __future__ import annotations

import re

from . import lexicon as lx
from .dsl import IntentIssue

_N = r"(?:\d+|[一二两三四五六七八九十百]+)"
_DROP = r"(?:不要|不看|不选|不考虑|不买|不碰|剔除掉?|排除掉?|去掉|过滤掉?)(?=\s*(?:了|的|吧)*\s*(?:[,;。、!?]|$))"
_REST = r"(?:的)?(?:其他|其余|别的|剩下)?(?:的)?(?:行业|公司|股票|板块)?(?:都|全都?|全部|一律|一概|统统|通通)*"
# “最高 20 倍”“最少 3%”是比较，“最高的 20 只”是排名
_NOT_BOUND = (r"(?!回撤|\s*(?:只|仅|不|别|可|能|要|也|就|得|是|为|到|在)*\s*(?:超过|高于|低于|大于|小于)?\s*"
              r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千点]+)\s*(?:倍|%|个?点|个百分点|成|[亿万]|年|天)|\s*百分之)")

_RULES: list[tuple[str, str, str]] = [
    ("unsupported_or",
     r"或(?!者?(?:等于|以上|以下|以内|更[高低多少大小]|之上|之下))(?:者|是)?|抑或|(?<![a-z])or(?![a-z])|\|{1,2}|任一|要么|"
     r"(?:任意|任何|随便)(?:其中)?(?:一|1|两|二|2)(?:项|条|个|种)|[二两三四五六]选[一二两三四]|其一即可|"
     r"至少(?:满足|符合|达到|具备|有)?(?:其中)?的?(?:一|1|两|二|2|三|3)(?:项|条|个(?!月|交易|点|百分|亿))|"
     r"(?:满足|符合|达到|具备|占)(?:其中)?的?(?:一|1|两|二|2)(?:项|条|个)(?!月|交易|点|百分)(?:条件|要求|标准)?(?:就|即|便)?(?:行|可以?|好|够|成)?|"
     r"(?<=[倍%上下内万亿年])的?(?:也|都)(?:可以|行|成)(?=\s*(?:的|了|吧)*\s*(?:[,;。、!?]|$))|不是[^,。;]{1,12}?,?\s*就是(?!说|要)",
     "这句话包含“或”的逻辑。本版本只执行同时满足的条件，请拆成两次筛选，或改写后重新解析。"),
    ("complex_negation",
     r"不是不|并非不|不要不|不能不|(?:别|不要|不用|不必|勿)再?把[^,。;!?]{1,16}?(?:剔除|排除|去掉|删掉|踢掉|踢出去?|过滤|拿掉|漏)|"
     r"(?:不(?:用|必|需要?|要|想|打算|能|会|应该?)?|无需|无须|没必要|没有?|别|勿)(?:再|去)?(?:排除|剔除|去掉|去除|过滤|踢掉|删掉|避开|回避|排斥|反对|介意|拒绝|抵触|抗拒)|"
     rf"除了?[^,。;]{{1,16}}?(?:以外|之外|外)?\s*[,]?\s*(?:别的|其他|其它|其余)?的?(?:都|全都?)不(?:要|用|想)?(?:给我)?(?:看|选|买|碰|推荐)|除了?[^,。;]{{1,16}}?(?:以外|之外|外)?\s*[,]?\s*{_REST}{_DROP}|(?:以外|之外|除外)\s*[,]?\s*{_REST}{_DROP}",
     "这句话的否定范围需要确认，请明确写出要保留或剔除的行业、指标。"),
    ("dividend_history_unavailable",
     r"(?:分红|派息|股息率?)(?:很|比较|较|要|也|又|都|一直|持续|长期|得|不错|多|高|好|大方|而且|并且|而|且|、|\s)*(?:稳定|连续|稳健|持续)|(?:稳定|持续|长期|坚持|连年|历年)(?:的)?(?:分红|派息)|"
     rf"连续(?:多年|数年|{_N}年)?(?:都|有|坚持)*(?:分红|派息)|(?:每年|年年)(?:都|有|坚持|稳定)*(?:分红|派息|分钱)",
     "多年分红稳定性需要逐年分红记录，不能用近12个月股息率替代。请明确改用股息率，或移除这项要求后重新解析。"),
    ("unsupported",
     r"中小盘|中大盘|大中盘|(?:大中|中小|中大)市值",
     "“中小盘”“大中盘”跨两个股票池，一次只能选一个：沪深300（大盘）、中证500（中盘）或中证1000（小盘）。"),
    ("unsupported",
     r"(?:19|20)\d\d年?(?:以?后|之后|以?前|之前|以来|起)?(?:才|就|新)?上市",
     "不能按上市年份筛选，可以写“上市超过 5 年”或“上市不到 3 年”。"),
    ("unsupported_financial_period",
     r"一季报|三季报|(?<!半)季报|(?<!半)年报|年度报告|(?<![a-z])q[1-4](?![0-9a-z])|(?<![近去个])[一二三四1234]季度|单季度?|当季|本季度|"
     r"上个?季度|环比|ttm\s*roe|roe\s*\(?ttm\)?|扣非|去年|前年|上一?年度|下半年|全年|(?:19|20)(?:[01]\d|2[0-5])年",
     "这项财务口径尚未支持；本版本财务条件统一使用2026中报。请改写后重新解析。"),
    ("unsupported_history_or_ranking",
     rf"第{_N}[名位]|(?<=[率额润幅利益值])(?:的)?第一(?!是|,|、|:)|排名|排行|排序|排列|排前|名列|倒数|榜单?|(?<![a-z])top\s*\d*|(?<![目之以年日月当先提])前\s*{_N}\s*(?:大|强|名|只|家|位|支|个(?!交易日|月|季度|星期)|%|的|(?=\s*(?:[,;。、!?]|$)))|"
     r"(?:从|由)[高低大小多少]到[高低大小多少]|倒序|升序|降序|"
     r"最(?!近|好|新|后|终|起码|[高低大小多少])(?:便宜|赚钱|值钱|划算|热门|活跃|强势|抗跌|优质|稳[定健]|安全|[\u4e00-\u9fff])|最好(?=的|[只家个支几]|\s*(?:[,;。、!?]|$))|"
     rf"最(?:高|低|大|小|多|少){_NOT_BOUND}|(?:取|挑|选|来|给我|要|推荐|找|列)(?:出|出来)?\s*(?:\d+|[二两三四五六七八九十]+)\s*(?:只|支|家|个(?!月|点|百分|交易|亿))|"
     r"(?<![\d.])(?:\d+|[二两三四五六七八九十]+)\s*(?:只|支)(?=股票|个股|银行|[,;。、!?]|$)",
     "这项排名或取前几名的要求尚未支持。可以先写筛选条件，出结果后点结果表的列名排序。"),
    ("unsupported_history_or_ranking",
     rf"历史(?:估值)?(?:百?分位|[高低]位|最[高低]|新[高低]|均值|平均|中枢|水平)|自(?:身|己)历史|百?分位|创?新[高低](?!能)|估值.{{0,4}}[高低]位|"
     rf"连续(?:{_N}|几|多|数)个?(?:季度|年|天|日|月|周)|(?:近|过去|最近)(?:[二两三四五六七八九十几多数]+|\d+)年(?!的?.{{0,4}}(?:涨|跌|回报|波动|回撤|股息|殖利))|逐年|逐季|复合增长率?|(?<![a-z])cagr(?![a-z])|年均增长",
     "这项排名或历史序列要求尚未支持，不能只执行其中的单期指标。请改写后重新解析。"),
    # “我从来不买银行”是剔除，不是在说历史
    ("unsupported_history_or_ranking",
     r"(?:从未|从不|从没|从来(?:没|未|不|都不|就不))(?!有?(?:想|打算|要|喜欢|考虑|去|会|再)*(?:碰|买|看|选|投|沾|要|考虑|喜欢|玩|做))|"
     r"上市以来(?!\s*的?\s*(?:股价|累计)?(?:涨|跌|上涨|下跌|回报|波动|最大回撤|回撤|成交))|一直以来",
     "只有最近一期的数据，不能判断“从未”“上市以来”这类历史情况，请改成当前的指标后重新解析。"),
]
_COMPILED = [(code, re.compile(pat), msg) for code, pat, msg in _RULES]

def scan(text: str) -> list[tuple[str, int, int, str]]:
    """在归一化后的原文里找出不支持的逻辑：(代码, 起, 止, 说明)，按位置排序。"""
    u = lx.fold(text)
    # “顺序无所谓”提到了顺序，但不是要排名；“营收比去年同期增长”说的是同比，不是去年的财报
    calm = [m.span() for rx in (lx.NO_RANKING, lx.YEAR_AGO) for m in rx.finditer(u)]
    hits = [(code, m.start(), m.end(), msg) for code, rx, msg in _COMPILED
            if (m := next((m for m in rx.finditer(u) if not any(a <= m.start() < b for a, b in calm)), None))]
    for a, b, why in lx.window_hits(u):
        # A window immediately attached to a metric has a precise meaning; a
        # different window must not silently become the supported one.
        hits.append(("unsupported_window", a, b, f"“{text[a:b].strip()}”{'的' if why.startswith('时间窗口') else ''}{why}"))
    for m in lx.LOOSE_WINDOW.finditer(u):
        hits.append(("unsupported_window", m.start(), m.end(), f"“{text[m.start():m.end()].strip()}”的时间窗口尚未支持，不能替换成相近的期间。{lx.WINDOWS_NOTE}"))
    return sorted(hits, key=lambda h: (h[1], -h[2]))


def inspect_intent(query: str) -> list[IntentIssue]:
    text = lx.normalize(query)
    out: dict[tuple[str, str], IntentIssue] = {}
    for code, a, b, message in scan(text):
        shown = text[a:b].strip()
        out.setdefault((code, shown), IntentIssue(code=code, text=shown, message=message))
    return list(out.values())
