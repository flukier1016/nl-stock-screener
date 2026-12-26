"""要求旁边的字：只放行已知不改变意思的说法，其余停下来问。

:mod:`mingshai.scope` 的规则拦的是“已经知道会读错”的说法，换个词、多个空格就可能绕过去。
这里反过来：按标点切成小句，看每项要求之前、之间、之后剩下的字，必须整段由下面几张表里的说法拼成；
哪怕每个字单看都无害，拼不出来就问：

    按银行股的标准找煤炭股      “按……的标准找”
    又是银行股，想看煤炭股      “又是”
    负债率高于 70% 也看         “也看”

表里只收“去掉以后意思完全不变”的说法。要加新说法，先想清楚它会不会是在放宽、举例、提问、说自己或说现状。
字母的意思见 scope 模块开头。
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from . import lexicon as lx
from .scope import ASKS, CHANGED, EITHER, IF, SEVERAL, Token

UNSURE = "和旁边的要求放在一起，看不准是什么意思；请去掉这几个字，或者把要求直接写成“市盈率低于 15 倍”这样"
ASIDE = "看不准是不是要求；不是就去掉这几个字，是就直接写成“市盈率低于 15 倍”这样"
BACKGROUND = "这一句像是在说现状，后面才是要找的；两样都要满足，请写成“……的公司”，或者放在同一句里"
LISTED = "分不清是接着剔除，还是要保留，请写成“只看……”或“不要……”"
MYSELF = "读起来是在说自己的情况，不是要剔除；想剔除请写“不要……”"
RANKED = "读起来是分先后的，这里不分先后；想一起看请写成“银行股、煤炭股”"
WHOSE = "读起来是这类公司想要找，不是要找这类公司；想看这个行业请写“只看……”，不想限制就去掉它"

NEEDS, SCOPES, DROPS = "CDWV", "IJUOA", "XYFGEZ"

# ── 说法表 ───────────────────────────────────────────────────────────
_NOUN = r"(?:上市)?(?:公司|企业)|个?股票?|标的|品种|(?<!股)票"
_HUM = r"[呃嗯额啊呀哦噢嘛呗哈啦哟诶哎唉嘿喂嗨哇]|那个啥?|怎么说呢|(?:相对|总的?|总体|整体|一般|简单|具体|大致|大体)(?:来说|来讲|而言|说)(?:就是)?|说白了(?:就是)?|说实话|话说|讲真|对了(?=\s*$)"
_CALL = (r"请?问(?:一?下)?|请|(?:如果|若|要是)?(?:可以|方便|有|能|行)的话|劳驾|拜托|感谢|多谢|谢谢(?:你|您|大家)?|(?:你|您|大家|各位|老师)们?好|在吗|hello|hey|hi|哈喽|辛苦(?:你|您|大家)?了?|麻烦(?:你|您|大家|各位|老师)?|老师们?(?!的|说|推荐|要|让)|帮忙|(?:想|请)?(?:请教|咨询|问)一?下|兄弟们?|老铁|老哥|大佬们?|大神|打扰(?:一?下|了)?|不好意思|"
         r"(?:能不能|可不可以|能否|可否)(?=(?:再|请|麻烦|你|您|帮我?|帮忙|给我|替我)*(?:找|筛|选|挑|列|查|搜|整理|捞|弄|搞))|"
         rf"{lx.FOR_THEM}|"
         r"(?:帮|给|替|为)(?:我?爸妈?|我?妈|(?:我|咱)?(?:老婆|老公|对象)|我们?|客户|朋友|老板|领导|同事|同学|家里人|家人)们?|[帮给](?=[找筛选看查列挑搜整捞弄来推])|新手(?:求问?|求助|问)?")
_TIME = r"在?(?:本次|此次|这次)(?:筛选|选股)(?:里|中)|目前|现在|当前|最近|近期|近来|眼下|如今|今天|这次|本次|此次|这回|最新(?!上市)的?"
_VERB = r"[找看筛选挑查搜列买配来搞整弄求捞瞅瞧留投]"
_LOOK = (rf"(?:保留|留意|关注|考虑|了解|研究|锁定|限定|聚焦|侧重|偏重|筛选|挑选|选择|寻找|查找|查询|检索|搜索|推荐|给出|提供|列示|罗列|输出|返回|整理|"
         rf"看一看|找一找|选一选|挑一挑|筛一筛|查一查|搜一搜|列一列|filter|find|show|give|get|list|{_VERB})"
         r"(?!了|过|够|腻|好|中(?!证)|走|完|涨|跌)(?:出来?|到|下)?")
_SOME = r"一下|有?一?些|一?点儿?|有?几[只家个支](?!月)|一批|一(?:份|组|篮子|个)(?:名单|清单|列表)?|个(?:名单|清单|列表)|[一两][只家支](?!月)|(?:所有|全部)的?|各[种类]|(?:还|都)?有?(?:哪些|哪几?[只家个支]|什么|啥)(?!行业|板块|领域|样)(?:股票?|公司|票)?(?:是|属于)?|还?有没有|有无|那[种些类]|样的"
_WISH = (r"(?:我们?|咱们?)?(?:要|想要?|想?找)的(?:就|只)?是(?!不)|(?:我们?|咱们?|本人)(?=(?:现在|最近|目前|今天|就|只|还是|还|也|真的?|其实|主要|一般|比较|更|特别|很|挺|正|在)*(?:想|要|希望|打算|准备|需要|喜欢|偏好|倾向|关注|考虑|对\s*$|找|选|筛|挑|求|搜|看(?!了|过|够|好|中|到|重)))|"
         r"想要?|要(?!是)|希望(?:能|有|是)?|打算|准备|需要?|喜欢|偏好|倾向于?|在(?=[找看选筛挑])|还是(?=想|要|看|找|选)|(?:比较|特别|很|挺|更|真的?|其实)(?=想|喜欢|偏好|关注|要)")
_JOIN = (r"(?:还|也|再|另|并|且|同时)?要求(?!是)|(?>同时|需要?|必须|得|能够?|可以|都|要|应该|应当?)*(?:满足|符合|达到)(?=\s*$|:)|并且?|而且|同时|且|但是?|不过|然后|此外|另外|顺便|以及|外加|再?加上?|还有(?!点)|其中|首先|其次|再次|再者|最后|前提(?:条件)?是|最好|尽量|尽可能|必须|务必|一定|不仅仅?|不但|不光|"
         r"(?:还|也|又|都|只|既)(?=要(?!是)|得|需|应|必须|希望|想要|最好|$)|得(?=是|有|$)|[先再]?按照?(?=\s*$)|only")
_ONLY = r"[只仅]限于?|[只就仅单光](?=[找看筛选挑买留想要]|保留|关注|考虑)|专门?(?=[找看筛选挑买])|主要(?=[找看筛选挑买想要])|重点(?=[找看筛选挑])"
_IS = r"(?>就?是|为|有|包括|如下|(?:限定|限制|圈定|锁定|设定?)[在为]?|选择?|[仅只]?(?:保留|看|选|要))"
_TITLE = (rf"(?:我们?的?|[本此这]次的?)?(?:筛选|选股|研究|关注|分析|主要|基本|核心)?(?:(?:条件|要求|标准|范围|目标|对象|方向|股票池)(?:{_IS}*(?:\s*:|(?=\s|$))|{_IS}+)|(?:所[属在])?(?:行业|板块)(?:{_IS}+|\s*:))|"
          r"(?:还得|必须|最好|尽量|尽可能|需要?|得|只要?|就要?|首选|还要|也要)是|如下|:")
_MARKET = r"[在从]?(?:整个|全)?(?:a股|证券|股票)?(?:市场|上市公司)(?:[上里中内])?的?|[在从]?a股(?:里面?|中|市场)?的?(?!\s*(?:最近|现在|目前|近期|整体|今年))|(?:里(?:面|头|边)?|中|内)的?"
_REST = r"(?:其他|其它|别的|其余|剩下)的?(?:行业|公司|企业|股票|板块)?(?:里(?:面|头|边)?|中)?的?"
_IN = r"(?:里(?:面|头|边)?|当中|之中|范围内?|成分股?|[中内])的?"
_WHO = r"(?:还|都)?有?(?:哪些|哪几[只家个支])(?!行业|板块|特点|特征)呢?|有没有|有无|(?:都有)?谁"
_DO = r"(?:看一看|找一找|选一选|挑一挑|筛一筛|查一查|搜一搜|列一列)|(?:找|筛选?|选|挑选?|列|查|看|整|捞|搜|拉|扫|来|瞅|瞧|弄|搞)(?!了|过|够|好|中)(?:出来?|一下|一遍|下|到)?"
_THAT_IS = r"也?就是(?:说|指)?|即"
_ANY_FIELD = r"(?:不限|不分|不管|不论|无论|所有|全部|任何|什么|哪个|全)(?:什么|哪个|哪些)?(?:行业|板块)(?:都(?:行|可以|要|看))?|(?:所[属在])?(?:行业|板块)(?:不限|不管|不论|无所谓|随便|随意|都(?:行|可以))"
_EVERY_FIELD = re.compile(r"[在从]?(?:所有|全部|全|任何|各个?|不[限分]|(?:不管|不论|无论)(?:什么|哪个|哪些)?)的?行业(?P<in>里(?:面|头|边)?|当中|之中|中|内)?的?\s*$")
_THATS_ALL = r"就(?:行|好|可以|成|够|ok)了?|即可"


def _bag(*words: str) -> re.Pattern[str]:
    """任意顺序、任意多个，但必须整段拼满。用占有量词，拼不出来就算了，不回头重试。"""
    return re.compile("(?:" + "|".join(words) + r"|\s)*+")


_OPENING = ("荐", r"先(?=\s*(?:限定|圈定|锁定|选定|确定|[看选挑筛找从在剔排去]|$))", _CALL, _TITLE, _ONLY, _WISH, _JOIN, _SOME, _LOOK, _TIME, _MARKET, _HUM, _NOUN, "的")
_ENDING = ("荐", "的", _WHO, _NOUN, lx.BYE, r"那[种些类]", r"(?:都|全部?|全都|统统|一起|一块儿?)(?=[帮给找筛选挑列查看整捞搜拉来的]|$)", _CALL, _DO, r"我(?=看|瞧|瞅)|给我", r"有?几[只家个支]|一[下些遍]|一?点儿?",
           _THATS_ALL, _HUM, "吧", r"stocks?|companies|please|thanks?")
# 小句开头：“帮我找”“只看”“还要”；前面剔除过东西的，还可以说“其他行业里找”
LEAD = _bag(r"[#把将除]|(?:已经?|再)(?=\s*$)", *_OPENING)                                 # 单独一个“除”是解析器留下的记号：“除了甲，还要乙”两样都要
INTO_SCOPE = _bag(r"(?:[只仅就]?[在从]|对于|关于|针对|(?:股票|公司|标的)?(?:必须|须|需要?|应该?)?(?:属于|来自))(?=\s*$)", LEAD.pattern[3:-3])      # “从中证 1000 里挑”“关于银行股，……”
INTO_VAGUE = _bag(r"(?:比较|相对|较为?|特别|很|挺|蛮|相当|十分)(?=\s*$)", LEAD.pattern[3:-3])     # “比较便宜的”
AFTER_DROP = _bag(rf"[在从]?{_REST}", r"(?:[在从]|比较|相对)(?=\s*$)", r"[后再也了+&/|]|(?:以|之)后|而(?:是|要|看|选)?", *_OPENING)
BEFORE_DROP = _bag(r"(?:所有|全部)的?", r"有没有(?=\s*$)", r"#", r"(?:行业|板块)(?:方面|上)?\s*:?(?=\s*$)", _CALL, _HUM, _TIME, _JOIN, _TITLE, _MARKET, r"我们?|咱们?|从来|公司|想要?|希望|还是(?=$)|[也还都就把将得请先再是]|要(?!是)|只有|绝对|坚决|千万|特别|真的|其实|有些")
THE_REST = _bag(*_OPENING, BEFORE_DROP.pattern[3:-3])                               # “只看非银行股”“有没有银行以外的”“找一些不要 ST 的个股”；ST、亏损、次新股没有人会专门要，不怕读反
# “市盈率低于 15 倍的公司里挑”：从一批里再收窄
OUT_OF = rf"的?(?:{_NOUN})?(?:里(?:面|头|边)?|当中|之中|中)(?:再|去|来)*(?:挑选|筛选|寻找|[挑找选筛](?:出来?)?)(?!了|过|够|好|中)"
# 范围和要求之间：“银行股里市净率……”“银行股要高股息”
INTO = _bag(_IN, _WHO, r"且|并且?|而且|同时", r"(?:帮我|给我|替我|请|直接|再|来|去)(?=[帮给替请直再来去找看选筛挑查搜列寻检])", _LOOK, r"一下", r"还?有几[只家]|还有", _TIME, _HUM, r"我?(?:只|就|都|专门)?(?:要|想要?|看|找|选|挑|筛)(?!了|过|够|好|中(?!证)|是)", r"都?(?:必须|得|需要?|要求|最好)|只?要求", _NOUN, r"[这那]块|[这那]边|[的+&:/]")
# 要求和范围之间：“高股息的银行股”
ONTO = _bag(OUT_OF, r"一?[点些]的", rf"的?(?:{_NOUN})?{_IN}", "的", _HUM, _THATS_ALL, r"然后|另外|此外|顺便|顺带|再", r"要(?!是)", r"那[些种]|且|并且|[+&:]")
# 要求和要求之间；“高成长的要负债低”像是只给高成长的提要求，不算
ALONG = _bag(OUT_OF, rf"的?(?:{_NOUN})?(?:同时|并且?|而且|且|但是?|不过|而|然后|另外|此外|顺便|顺带|外加|再?加上|以及|[和与及跟+&])", rf"的(?:{_NOUN})?(?:{_IN})?(?!要|得|必须|需|就)", _NOUN, _HUM, _THATS_ALL, r"(?:又|也|还|都)(?:要|得|需要?|必须)?|(?<!的)(?:要|得|必须|需要?|最好)|and|with|:")
# 两个范围之间：“沪深 300 里的银行股”
WITHIN = _bag(_IN, _WHO, r"还?有(?=$)", _ONLY, _LOOK, r"且|并且|同时|[的+&:]")
NEED_THEN_DROP = _bag(rf"的?(?:{_NOUN})?{_IN}", rf"的?(?:{_NOUN})?(?:同时|并且?|而且|且|但是?|不过|而|然后|另外|此外|又(?=$)|再(?=$))", rf"的(?:{_NOUN})?", _NOUN, r"[把将+&/|]|得|必须|要")
SCOPE_THEN_DROP = _bag(_IN, _NOUN, _JOIN, r"[把将的+&/|]|得|必须|要|我|先|再|就")
# 小句末尾：“……的公司有哪些”“……就行”
_LISTING = r"的?(?:名单|清单|列表)"
TAIL = _bag(r"是(?:我的)?(?:底线|硬性?要求|硬指标|门槛|前提)|这[样种类]的?", _LISTING, rf"的?(?:{_NOUN})?{_IN}(?=\s*$)", *_ENDING)                        # 盈利能力强的公司里面，剔除白酒
IN_SCOPE = _bag(_IN, _LISTING, r"板块|行业|领域|赛道|方向|这块|那块|我?[只就]?要的?(?=\s*$)|(?:比较|很|特别|最)?感兴趣", *_ENDING)          # 银行股要，证券股都不要
DONE_DROP = _bag(r"(?:的?交易)?权限|等(?:行业|公司)?|之类的?|什么的|这些|那些|[这那]类|的?(?:其他|其它)?(?:行业|板块)|这[几两]个(?:行业)?|了|再(?:看|找|筛|选)|(?:以|之)?后|可以吗?|行吗?|好吗?|吗", *_ENDING)
DONE_REST = _bag(rf"的?(?:{_NOUN})?{_IN}(?=\s*$)", DONE_DROP.pattern[3:-3])                 # “军工以外的公司里，……”；“不要银行股里……”不是说剩下的
# 整个小句都不带要求：“麻烦帮我找一下”“条件如下”
ALONE = _bag(*_OPENING, *_ENDING, r"有(?:吗|么|没有?)(?=\s*$)", r"都要?(?:满足|符合|达标)|(?:这?[两三四几]个?(?:条件|要求)?)?缺一不可|(?:再|另外|补充)(?:加|说|补充)?一?个?(?:条件|要求|一点|一下)|" + _ANY_FIELD, r"[了呢是]|以下|下面|具体|大概|意思|满足|符合|条件|要求|就(?=那|这)|这[种样]|算是?|属于", _THAT_IS)
ALONE_NOT = re.compile(r"^(?>但?我|但|就|都|只|也|那就|还是|先)*(?:想?[要看找买]|保留|留下|加上)(?>看看?|点|的|了|吧|啊|呗|啦)*$|推荐|选的|等一?等|等一下|哎呀|[哪一][个条种只](?!行业|板块)|有?几[个条种项]就|^是$|其中|第[一二三]")
_MORE = re.compile(rf"\s*(?:再|另外|顺便|此外|还|然后|接着)+\s*(?:(?!要求)(?:再|也|请|帮我|给我|麻烦|想|要))*{_LOOK}")
_FROM_THEM = re.compile(r"(?:再|然后)?(?:[在从](?:其中|中|里面|这里面?|这[些当]中)|其中)再?(?=[挑选找筛看剔排去]|$)")              # 前面说过一批，再从里面挑
_ASKING = re.compile(r"(?:(?<!在)吗|(?<!什|这|那)么|(?<!有)没有?|(?<!要)不|(?<!哪些)(?<![只家个支])呢)(?:的|了|吧|啊)*$")
_MAY_ASK = re.compile(r"有没有|有(?!了|几|什么|哪)|[帮给]我|(?:能|可以|可否|能否)(?:不能|不可以)?(?=(?:只|仅)?看|[帮给找筛查列按])")
_REQUEST = re.compile(r"想(?!上市)|帮|求|[找筛挑]|有没有|哪些|给我|(?<![就只还])要(?=$|的|高|低|找|看|买)")
_POSITIVE = re.compile(r"[要看找选买想]")
_SUPPOSED = re.compile(r"要是|如果|假如|若是|若(?!干)")
_WONDERS = re.compile(r"是否|是不是|(?<![不没])怎么(?!也|都|得)|为何|为什么")
_HAVE_NOT = re.compile(r"没|无|不是|并非|不在")
_BYE_BYE = re.compile(rf"(?:\s+(?:{lx.BYE}|{_CALL}|(?:别的|其他|其它|再)?没有?(?:别的|其他|其它)?了))+\s*$")                      # “有吗 在线等”
_WANTS = re.compile(r"\s*(?:的(?:朋友|老师|同事|人))?(?:现在|最近|也|都)*(?:要|想要?|需要|打算|希望|推荐)(?P<verb>找|看|买|选|挑|求|推荐)?")
_WANTED = re.compile(r"[找看选筛挑要买想只仅限荐搜查列来就换捞整留]|几[只家个支]|(?<![这那哪])一?些|有没有|有哪|哪|而|但|保留|关注|考虑|给我|必须|一定|最好|尽量|希望|得?是|白名单|[在从]\s*$|filter|find|show")
_KIND = re.compile(r"\s*(?:股(?![息价东本权])|公司|企业|票)")
_SO_MANY = re.compile(r"[一二两三四五几\d]\s*(?:[只家支个批组份](?!月|条|要求)|篮子)")
_COMPANY = re.compile(r"(?:股票?|板块|行业|类|里|中)\s*$")
_THEIR = re.compile(r"\s*的(?:要求|标准|条件|需求|口径|规定)|(?<!公司)(?<!企业)\s*[帮替给]我")       # 保险公司的要求：……；计算机帮我筛一下……；“通信公司帮我找找”是要找它
_FOLLOWED = re.compile(r"(?:关注|研究|考虑|看好|留意|了解|收藏)的\s*$")                      # 我关注的银行股：那几只是哪几只，这里不知道
_ENOUGH = re.compile(r"(?:先|就)(?:先|就)?(?:这样|这些|这么多|这个)")
_SUCH = re.compile(r"[^,;。!?、]*?的(?:上市)?(?:公司|企业|个股|股票|标的|票)")
_BOTH = re.compile(r"\s*的?(?:股票?|公司|企业|票)?(?:里面?|中)?\s*(?:[和跟与及、]|以及|还有)*\s*")
_THEIRS = re.compile(rf"{lx.ERRAND.pattern}|{lx.FOR_THEM}")
_WHOM = re.compile(rf"{lx._THEY}|{lx._WORK}(?=(?:里|上)?(?:要|得|需要|等着|急着)?用)")
_MINE = re.compile(r"我(?:自己|个人|本人)(?!的)|我(?:也|还|倒|更)?(?:想|要)")
_ME = re.compile(r"(?:我们?|咱们?|本人|自己|手[里上头]|仓里|仓位里?)(?:现在|目前|还|也|都|其实|这边|里)*$")


_BULLETS = "-•·*–●○▪■◆"


@dataclass
class Clause:
    """一个小句：要求（字母）和它们之间剩下的字。words 比 toks 多一段，最后一段是句尾。"""

    toks: list[Token]
    words: list[tuple[int, int, str]]
    read: bool = False                        # 除了这些字，还有已经读懂的内容

    @property
    def shape(self) -> str:
        return "".join(t.letter for t in self.toks)

    @property
    def lead(self) -> str:
        return self.words[0][2]

    @property
    def tail(self) -> str:
        return self.words[-1][2]


def clauses(u: str, taken: list[bool], tokens: list[Token], marks: dict[int, str]) -> list[Clause]:
    out, cur = [], Clause([], [])
    at = {t.a: t for t in tokens}
    start, text, i = 0, "", 0

    def word(b: int) -> None:
        nonlocal text
        cur.words.append((start, b, text))
        text = ""

    while i <= len(u):
        ch = "," if i == len(u) or u[i] == "." and "." in (u[i - 1:i], u[i + 1:i + 2]) else marks.get(i, "" if taken[i] else u[i])
        cur.read = cur.read or not ch and not u[i].isspace()
        if i in at and i < len(u):
            word(i)
            cur.toks.append(at[i])
            i = start = max(at[i].b, i + 1)
            continue
        if ch and ch in _BULLETS and not text.rstrip().rstrip(":").strip() and not cur.toks and u[i + 1:i + 2].isspace():
            i += 1                                           # “- 中证 500”“• 剔除 ST”：列表前面的小圆点
            continue
        if ch and ch in ",;。!?()[]、…\"“”‘’【】<>《》~—|":
            word(i)
            out.append(cur)
            cur, start = Clause([], []), i + 1
        elif ch and not lx.EMOJI.match(ch):
            if not text.strip():
                start = i
            text += ch
        i += 1
    return out


def check(u: str, taken: list[bool], tokens: list[Token], marks: dict[int, str]) -> Iterator[tuple[int, int, str]]:
    """哪些字看不准：(起, 止, 原因)。"""
    cs = clauses(u, taken, tokens, marks)
    alone = sum(t.letter in NEEDS for t in tokens) == 1
    for n, c in enumerate(cs):
        if not c.toks:
            a, b, said = c.words[0]
            rest = lx.CLOSING.sub("", said).strip()
            if rest and (not c.read and ALONE_NOT.search(rest) or not ALONE.fullmatch(rest)):
                yield a, b, ASIDE
            continue
        yield from _one(u, c, cs[:n], cs[n + 1:], alone)
    yield from _across(u, cs)


def _one(u: str, c: Clause, earlier: list[Clause], later: list[Clause], alone: bool) -> Iterator[tuple[int, int, str]]:
    """一个小句里的字；只报第一处。earlier、later：前面和后面的小句；alone：整句只有一条要求。"""
    said_before = {t.letter for x in earlier for t in x.toks}
    seen, dropped, needed = bool(said_before), bool(said_before & set(DROPS)), bool(said_before & set(NEEDS))
    explains = bool(earlier) and not earlier[-1].toks and earlier[-1].read                       # 前一小句是个模糊说法，这一句在给它写口径
    tail = _BYE_BYE.sub("", c.tail)
    asks = _ASKING.search(tail)
    if asks and not any(_MAY_ASK.search(w) for _, _, w in c.words) and not (c.toks[-1].letter in DROPS and re.search(r"(?:可以|行|好)吗", c.tail)):
        yield c.words[-1][0], c.words[-1][1], ASKS
        return
    for t in c.toks:
        said = u[t.a:t.b]
        if t.letter in NEEDS and (why := IF if _SUPPOSED.search(said) else ASKS if _WONDERS.search(said) else ""):
            yield t.a, t.b, why
            return
    if c.toks[0].letter in "XE" and _ME.search(c.lead) and _HAVE_NOT.match(u, c.toks[0].a):
        yield c.words[0][0], c.toks[0].b, MYSELF                                 # 我没有银行股；我不是金融行业的
        return
    for t, (a, b, said), then in zip(c.toks, c.words[1:], [*c.toks[1:], None], strict=True):
        if t.letter in "IJ" and not _COMPANY.search(u[t.a:t.b]) and (_THEIR.match(u, t.b) or (m := _WANTS.match(said)) and (m["verb"] or then and then.letter in NEEDS)):
            yield t.a, b, WHOSE                                                  # 保险公司要找股息率高于 4% 的
            return
    if c.toks[0].letter in SCOPES and _FOLLOWED.search(c.lead):
        yield c.words[0][0], c.toks[0].b, UNSURE
        return
    if c.toks[0].letter == "Y" and _POSITIVE.search(re.sub(r"(?:只要|凡|但凡)是", "", c.lead)) and "," not in u[c.toks[0].a:c.toks[0].b]:
        yield c.words[0][0], c.toks[0].b, CHANGED                                # 就要银行股算了
        return
    if c.toks[0].letter in NEEDS and said_before & set(NEEDS + "IJ") and _MORE.match(c.lead) and not _step(earlier, c):
        yield c.words[0][0], c.toks[0].b, EITHER                                 # 低估值的，再看看高成长的
        return
    for k, (a, b, said) in enumerate(c.words):
        before, after = c.toks[k - 1].letter if k else "", c.toks[k].letter if k < len(c.toks) else ""
        if not after:
            said = _ASKING.sub("", tail) if asks else said
        if not before and "感兴趣" in c.words[1][2]:
            said = re.sub(r"我?(?:只|就|最|都|更|主要|特别|比较)*对\s*$", "", said)                                      # 只对电力和煤炭感兴趣
        if asks or not before and re.search(r"有没有", c.tail):
            said = _MAY_ASK.sub("", said)
        if seen and not before:
            said = _FROM_THEM.sub("", said)
        if not before and after == "X" and _SUCH.match(u, c.toks[len(c.shape) - len(c.shape.lstrip("X")) - 1].a) and not any(t.letter in "IJX" for x in later for t in x.toks):
            after = "E"                                                          # “找一些剔除钢铁的个股”和“找一些非钢铁股”是一回事；后面又提到别的行业就要问
        if not before and (m := _EVERY_FIELD.search(said)) and (m["in"] or c.tail.strip().startswith("的")):
            said = said[:m.start()]                                              # 所有行业里市盈率低于 15 倍的；没有“里”和“的”，像是在说整个行业的市盈率
        if not before and re.match(rf"\s*的?(?:{_NOUN})?(?:里|当中|之中|中)", c.words[1][2]):
            said = re.sub(r"[在从]\s*$", "", said)                                 # 从低估值的公司里挑高股息的
        if after in "XF" and before in NEEDS:
            said = re.sub(r"^\s*(?:和|与|及|以及|跟)", "", said)                      # 市盈率低于 15 倍和没有亏损；“和银行股不要”另有规则
        if not before and after in SCOPES and earlier and earlier[-1].tail.strip().startswith("的") and re.search(r"再\s*$", said):
            yield a, b, UNSURE                                                   # 市盈率低于 15 倍的，再银行股
            return
        if not before and ":" in said and not lx.CLOSING.sub("", said[:said.rfind(":")]).strip():
            said = said[said.rfind(":"):]                                        # 领导让我整理一份名单：……
        if explains and not before:
            said = re.sub(rf"^\s*(?:{_THAT_IS})", "", said)
        if (not before or not after and before not in SCOPES) and not _fits(said, before, after, dropped):
            said = lx.CLOSING.sub("", said)                                      # “金融小白”的“小白”是在说自己，不能当口水话去掉
        if alone and not after and before in NEEDS:
            said = re.sub(r"都(?:要|看看?|行|可以)\s*$", "", said)                  # 股息率高于 4% 的都要：只有一条要求，不会是二选一
        if not _fits(said, before, after, dropped or any(t.letter in DROPS for t in c.toks[:k])) or not before and needed and re.match(r"\s*就(?:要|得|必须)", said) and after in NEEDS:
            yield a, b, UNSURE
            return


def _step(earlier: list[Clause], c: Clause) -> bool:
    """“先选市盈率低于 15 倍的，再选股息率高于 3% 的”是一步步收窄；“先看低估值的，再看高成长的”是看两拨。"""
    first = next((x for x in reversed(earlier) if "先" in x.lead), None)
    return first is not None and not ("先看" in first.lead and set(first.shape) & set(NEEDS) and "的" in first.tail + c.tail)


def _fits(said: str, before: str, after: str, dropped: bool) -> bool:
    """这几个字拼不拼得出来。"""
    if not said.strip():
        return True
    if not before:
        table = (THE_REST if after in "EF" else BEFORE_DROP if after in DROPS else AFTER_DROP if dropped
                 else INTO_SCOPE if after in SCOPES else INTO_VAGUE if after == "V" else LEAD)
    elif not after:
        table = DONE_REST if before in "EZ" else DONE_DROP if before in DROPS else IN_SCOPE if before in SCOPES else TAIL
    elif after in DROPS:
        table = SCOPE_THEN_DROP if before in SCOPES else BEFORE_DROP if before in DROPS else NEED_THEN_DROP
    elif before in DROPS or before == "B":
        if after in NEEDS:                                                         # 没有亏损和市盈率低于 15 倍；“和负债率高于 70%”另有规则
            said = re.sub(r"^\s*(?:和|与|及|以及|跟)", "", said)
        return AFTER_DROP.fullmatch(said) is not None and not re.match(r"\s*(?:里|中|内|就)" if before != "E" else r"\s*就", said)
    elif before in SCOPES:
        table = INTO if after in NEEDS else WITHIN
    else:
        table = ONTO if after in SCOPES else ALONG
    return table.fullmatch(said) is not None


def _owns(u: str, c: Clause, k: int) -> bool:
    """“除了银行股市净率低于 0.6 倍，……”：后面的条件像是只给银行的。写了“以外”“里”，或者前面有大范围，就不会。"""
    said = u[c.toks[k].a:c.toks[k].b]
    return c.toks[k].letter == "E" and not (k and c.toks[k - 1].letter in SCOPES) and c.toks[k + 1].letter in NEEDS and said.startswith("除") and not re.search(r"外|里|中", said + c.words[k + 1][2])


def _names(u: str, t: Token) -> bool:
    """“红利股”“高股息的公司”说的是一类公司，“高股息”只是一条要求。"""
    return t.letter in NEEDS and (re.search(r"(?:股|公司|企业|票)\s*$", u[t.a:t.b]) or _KIND.match(u, t.b)) is not None


def _pairs(cs: list[Clause]) -> Iterator[tuple[Token, Token, str]]:
    """前后挨着的两项，和夹在中间的字。"""
    was: tuple[Token, str] | None = None
    for c in cs:
        if was and not c.toks:
            was = was[0], was[1] + c.lead
        for t, (_, _, before), (_, _, after) in zip(c.toks, c.words, c.words[1:], strict=False):
            if was:
                yield was[0], t, was[1] + before
            was = t, "" if t is not c.toks[-1] else after


def _across(u: str, cs: list[Clause]) -> Iterator[tuple[int, int, str]]:
    """要把几个小句连起来看的：先说现状再提要求、一拨一拨地要。"""
    if len([t for c in cs for t in c.toks if t.letter in NEEDS]) > 1:
        for x, y, gap in _pairs(cs):
            named = _names(u, x) and _names(u, y)
            mixed = bool({"V", "W"} & {x.letter, y.letter}) and re.search(r"和|跟|与|及|以及", gap) and (_names(u, x) != _names(u, y))
            if _BOTH.fullmatch(gap) and x.letter in NEEDS and y.letter in NEEDS and (named or mixed):
                yield y.a, y.b, EITHER                                             # 红利股和成长股；高股息和成长股
    for x, y, gap in _pairs(cs):
        if x.letter == "X" and y.letter in "IJ" and gap.strip() not in ("", "的") and not _WANTED.search(gap):
            yield y.a, y.b, LISTED                                                 # 不要银行股这类，煤炭股
    full = [c for c in cs if c.toks]
    for x, y in zip(full, full[1:], strict=False):
        if ".." in u[x.toks[-1].b:y.toks[0].a] and re.match(r"\s*(?:的|股|公司)*(?:吧|呢)", y.words[1][2]):
            yield y.toks[0].a, y.toks[0].b, CHANGED                                # 银行股……煤炭股吧
        if _ENOUGH.search(x.tail):
            yield x.words[-1][0], x.words[-1][1], UNSURE                           # 银行股就这样吧，再看看煤炭股
    if any(_THEIRS.search(c.lead) for c in cs) and any(_MINE.search(c.lead) for c in full) or len({m.group() for c in full if (m := _WHOM.search(c.lead))}) > 1:
        yield full[-1].toks[0].a, full[-1].toks[-1].b, EITHER                      # 老板让我找银行股，我自己想看煤炭股
    counted = [c for c in cs if set(c.shape) - set(DROPS) and _SO_MANY.search(c.lead + "|" + c.tail)]
    if len(counted) > 1:
        yield counted[1].toks[0].a, counted[1].toks[-1].b, EITHER                  # 一只低估值的，一只高股息的
    for c in cs:
        if c.toks and c.toks[0].letter in "IJ" and re.match(r"\s*按", c.lead) and any(t.letter in "IJ" for t in c.toks[1:]):
            yield c.toks[0].a, c.toks[-1].b, UNSURE                              # 按银行股找煤炭股：银行是参照，不是也要看
    for n, c in enumerate(cs):
        if c.toks and c.toks[0].letter in "IJU" and re.match(r"\s*(?:其次|次选|再次|第二)", c.lead) and any(t.letter in "IJU" for x in cs[:n] for t in x.toks):
            yield c.words[0][0], c.toks[0].b, RANKED                               # 首先银行股，其次煤炭股
    asks = [n for n, c in enumerate(cs) if set(c.shape) - set(DROPS) and _REQUEST.search(c.lead)]
    for n, c in enumerate(cs):
        if asks and n < asks[-1] and n not in asks and re.search(r"[IJUOA][^XYFGEZ]*[CDWV]", c.shape) and not re.search(r"的|公司|股票|就行|就好|即可", c.tail):
            yield c.toks[0].a, c.toks[-1].b, BACKGROUND
        if c.shape and c.shape[0] in NEEDS and "只要" in c.lead and not re.search(r"的|公司|股票|就行|就好|即可", c.tail) and any(
                t.letter in NEEDS and re.search(r"必须|需要?|应该?|得|要|至少|起码", u[t.a:t.b]) for x in cs[n + 1:] for t in x.toks):
            yield c.toks[0].a, c.toks[-1].b, IF                                    # 只要市盈率高于 30 倍，净利润增速要高于 50%
        if re.search(r"[IJ][^IJ]*[CDWV][^IJ]*[IJ]", c.shape) or any(_owns(u, c, k) for k in range(len(c.toks) - 1)):
            yield c.toks[0].a, c.toks[-1].b, SEVERAL
        if n and c.toks and cs[n - 1].toks and cs[n - 1].shape[-1] in NEEDS and c.shape[-1] in NEEDS and cs[n - 1].tail.strip().startswith("的") and re.search(r"的.*都", c.tail):
            yield c.words[-1][0], c.words[-1][1], EITHER                           # 低估值的、高股息的都找找
