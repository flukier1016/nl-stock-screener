"""整句的骨架：要求之间的字，有没有改变范围或逻辑。

解析器逐项认领以后，把每一项换成一个字母，没认领的字照抄：

    市盈率高于 30 倍的话，银行股也可以   →   D的话,I也可以

“可以、的话、其他、还有”单看都无害，夹在要求旁边就变了意思。这里只看字母之间的字：
意思不确定的，把那条要求拦下来问，不按字面执行。规则都写在 RULES 一张表里，一行一种说法，方便逐条审。

字母的意思：

* 要求：C 写明数字的条件，D 其中通常拿来剔除的方向（高估值、高负债、负增长），W 不带数字的涨跌增减，V 模糊说法
* 范围：I 一个行业，J 几个行业，U 股票池，O 像在说指数的“大盘”“中证500指数”，A 全市场
* 剔除：X “不要银行”，Y “银行不要”，E “除了银行、非银行”，Z “银行除外、银行以外”（说的是剩下的那些），F “不要 ST”，G “ST 不要”
* B 已经拦下的；“除”保留“除了……还……”里的那个字
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field


@dataclass
class Token:
    """骨架里的一个字母，对应原文里的一段。"""

    a: int
    b: int
    letter: str
    n: int                                    # 第几条要求
    key: frozenset[str] = field(default_factory=frozenset)      # 范围是哪些行业、哪个股票池


R, S, DROP = "[CDWV]", "[IJUO]", "[XYFG]"
_NOUN = r"(?:的?(?:那[种些类]|这[种些类])?的?(?:上市)?(?:公司|企业|个股|股票|股|票|标的))"
_END = r"(?=\s*(?:的|了|吧|啊|哈|呢|哦|嘛|呀)*\s*(?:[,;。、!?)\s]|$))"
_FINE = r"(?:可以|行|成|ok|可|没关系|没问题|没事|无所谓|不要紧|能要|能看|能买|能接受|能考虑)(?>看看?|考虑(?:一下)?|要|有|买|选|关注|接受|进来|保留|留下来?|留着?)*"
_KEEP = r"(?:要|留|保留|看|选|考虑|列|来|买|找|除外|例外|不算|不剔|不排)"
_STATE = r"的|整体|平均|目前|现在|当前|眼下|最近|近期|最新|今天|这几天|很|比较|挺|非常|还|也|都|又|已经|走|表现|是|有点|太|要求?|得|必须|普遍|基本|属于|在"
_NOW = rf"(?:里|中|内|{_STATE})"
_JOIN = r"\s*(?:和|跟|与|及|以及|还有)\s*"
_OTHER = r"(?:其他|其它|其余|(?<!没)(?<!没有)(?<!无)别的|剩下)的?"
_REST = _OTHER + r"(?:行业|公司|企业|股票|个股|板块)?"
_FREE = r"(?:的|都|也|就|我|先|全|一律|可以)*(?:不限|不管|不论|无所谓|随便|随意|都行|都可以|没有?要求|没限制|不(?:用|想|再)?(?:看|要|选|买|考虑|碰)|免谈|算了|跳过|略过)"
_DO = (r"(?:我|也|都|就|再|先|全部?|帮我|给我|可以)*(?:要|看看?|列(?:一下|出来)?|筛(?:一下|出来)?|找(?:一下|出来)?|来(?:几[只家个支]|点|一些)?|算上|可以|行|给我(?:看看?)?|[选挑]出来)"
       r"(?:几[只家个支]|就行|就好)?")
_BESIDES = r"(?:还有|再加上?|以及|外加|加上|另外(?:还|再|也)?(?:给我)?(?:要|来|加|看|找)?(?:点|些|几[只家个支])?|再(?:给我)?来(?:点|些|几[只家个支])?)"
_ANYSCOPE, _ANY = "[IJUO]", "[CDWVIJUO]"

SEVERAL = "同一句里给不同范围提了不同的要求，合在一起谁都不对，请拆成两次筛选"
IF = "“如果……就……”这种条件句做不到：这里只能把每条要求同时加在所有股票上，请直接写要满足的条件"
EITHER = "读起来是满足其一就行，本版本只执行同时满足的条件，请拆成两次筛选"
ALLOW = "读起来是“这样也可以”，不是必须满足；不想限制就删掉这一句，想限制请写成“要……”或“只看……”"
PART = "像是只想剔除其中一部分，这里做不到“剔除某类里的某一部分”，请改写成要保留什么样的公司"
WHOLE = "读起来说的是整个行业、指数或组合，不是个股；这里只能按个股自己的数据筛选"
WHICH = "不知道这里指的是哪些股票：工具看不到你手里的名单，请把行业或股票池写出来"
ASKS = "读起来是在提问，不是在说选股要求，请直接写要什么样的公司"
FORECAST = "只有已经公布的数据，不做预测，请换成已经发生的指标"
COMPARES = "不支持和某个行业或指数作比较，请直接写指标和数字，或者和行业中位数比"
OTHERS = "“其他”说的是另外的行业或股票，和前面的范围放在一起就不是同一次筛选了，请拆成两次；不想限制行业，就不要写具体行业"
NO_LIMIT = "前面说行业不限，又点了具体行业，分不清要不要限制；只想看这个行业，请去掉“行业不限”"
ALSO = "分不清是只看这个范围，还是把它也加进来；只看它请写“只看……”，都要请拆成两次筛选"
SUCH_AS = "读起来是举例，不是只看这几个行业；只看它们请写“只看……”，不限行业就去掉行业名"
SLASH = "“/”分不清是都要满足还是满足其一；都要满足请用逗号隔开"
LISTED = "和要剔除的内容列在一起，分不清是也要剔除还是要保留；想保留请另起一句，写成“市盈率要低于 15 倍”这样"
EXEMPT = "分不清是剔除这个行业，还是它不受这条限制；想剔除请写“不要……”"
CHANGED = "像是中途改了口，或者是二选一，请只保留最后确定的要求"

# (写法, 原因, 代码)。(?P<x>…) 圈出要拦下的那一项
_RULES: list[tuple[str, str, str]] = [
    # 条件句
    (r"(?:如果|(?<![需还只都主必须定也就又既得])要是|假如|假使|倘若|万一|若是?)(?!(?:可以|方便|行|能|有)(?:的话)?(?:请|帮|麻烦))[^,;。!?A-Z]{0,16}(?P<x>[A-Z])", IF, ""),
    (rf"(?P<x>[CDWVXYFGEZ]){_NOUN}?的话(?!\s*,?\s*(?:就|最|那?就)?(?:行|好|可以))", IF, ""),
    (rf"(?P<x>D){_NOUN}?的?(?:就|也|则|那么?|必须|需|应该?|得|要)+[CWV]", IF, ""),
    (rf"(?P<x>D){_NOUN}?的?\s*,\s*(?:那么?|则)[^A-Z,;。]{{0,3}}[CWV]", IF, ""),                              # 市盈率高于 30 倍，那净利润增速要高于 50%
    # 放宽和许可
    (rf"(?P<x>[DVIUO]){_NOUN}?的?(?:也|都|全|还|倒是?|其实|我们?|咱们?)*{_FINE}{_END}", ALLOW, ""),
    (rf"{DROP}[^A-Z]*,[^A-Z]*(?P<x>[CWV])的{_NOUN}?(?:也|还|倒是?|其实)*{_FINE}{_END}", ALLOW, ""),        # 不要银行股，市盈率低于 5 倍的可以
    (rf"{DROP}[^A-Z]*(?:但是?|不过|只是|可是|然而)(?=[^,;。]*{_KEEP})[^A-Z,;。]*(?P<x>[CDWVIJUO])", EXEMPT, ""),   # 不要银行股，但市盈率低于 5 倍的可以保留
    (rf"可以是(?P<x>{_ANY}).*也可以是", EITHER, "unsupported_or"),
    (rf"(?P<x>J){_NOUN}?(?:也|还|倒)*{_FINE}{_END}", ALLOW, ""),
    (rf"(?P<x>{DROP}){_NOUN}?(?:也|都|全)*{_FINE}{_END}|(?P<y>[EZ])的?{_NOUN}?(?:我|倒|还)*也(?:都|全)*{_FINE}{_END}", ALLOW, ""),
    (r"(?:可以|允许|能接受)(?:是|有|选|看看?|要|买|包括|考虑|接受)?(?P<x>[IJUODVXFYG])", ALLOW, ""),
    (rf"(?P<x>{S})[^A-Z]*?(?:其他|其它|别的|其余)(?:的?(?:行业|板块|公司|股票|范围)的?(?:也|都)*|的?也){_FINE}", ALLOW, ""),
    # 满足其一
    (rf"(?P<x>{R})(?:的{_NOUN}?|{_NOUN}){_JOIN}[^A-Z,;。]{{0,3}}{R}(?:的|{_NOUN})", EITHER, "unsupported_or"),
    (rf"[IJ]{_NOUN}?{_JOIN}(?P<x>[CDWVUO])", EITHER, "unsupported_or"),
    (rf"[UO]{_NOUN}?{_JOIN}(?P<x>[CDWVIJ])", EITHER, "unsupported_or"),              # 两个股票池由编译那一步报冲突
    (rf"{R}{_NOUN}?的?\s*,?\s*(?:还有|再加上?|以及|外加|加上|和|跟|与)\s*(?P<x>{S})", EITHER, "unsupported_or"),
    (rf"(?P<x>{R})的{_NOUN}\s*,\s*(?:和|跟|与|及|以及)\s*{R}的{_NOUN}", EITHER, "unsupported_or"),            # 市盈率低于 15 倍的公司，和股息率高于 5% 的公司
    (rf"(?:朋友|同事|同学|家人|家里人?|老[婆公爸妈板]|爸爸?|妈妈?|客户|领导|别人|有人|他们?|她们?)[^A-Z,;。]{{0,6}}(?:要|看|找|喜欢|想)[^A-Z,;。]{{0,4}}(?P<x>{_ANY})[^,;。]*[,;。][^A-Z,;。]{{0,3}}(?:我|自己|本人)[^A-Z,;。]{{0,6}}{_ANY}", SEVERAL, ""),
    (rf"(?P<x>{R})的{_NOUN}?也(?:要|看看?|来点?|算上?|找|选|列|给我){_END}", EITHER, "unsupported_or"),
    (rf"{R}的?{_NOUN}?{S}{_NOUN}?\s*(?:和|跟|与|及|以及|还有|、)\s*(?P<x>{R})的?{_NOUN}?{S}", SEVERAL, ""),
    (rf"(?:[IJ]{_NOUN}?\s*,?\s*{_BESIDES}\s*(?P<x>[UO])|[UO]{_NOUN}?\s*,?\s*{_BESIDES}\s*(?P<y>[IJ]))", EITHER, "unsupported_or"),
    (rf"{S}{_NOUN}?\s*,?\s*{_BESIDES}\s*(?P<x>{R})的{_NOUN}?{_END}", EITHER, "unsupported_or"),            # 银行股，还有股息率高于 5% 的股票
    (rf"{R}的{_NOUN}?\s*,?\s*{_BESIDES}\s*(?P<x>{R})的{_NOUN}?{_END}", EITHER, "unsupported_or"),
    (rf"{R}(?:的{_NOUN}?|{_NOUN})\s*,?\s*{_BESIDES}\s*(?P<x>{S})", EITHER, "unsupported_or"),
    (rf"{R}{_NOUN}?\s*[,;]?\s*(?:另外|再)(?:还|再)?(?:给我|帮我)?(?:来(?:点|些|几[只家个支])?|看看|加上?)(?:一?[点些])?(?P<x>{S})", ALSO, ""),
    (rf"{R}的(?:公司|企业|个股|股票|票|标的)\s*、\s*(?:(?P<x>{R})(?:的?(?:公司|企业|个股|股票|股|票|标的)){_END}|(?P<y>{S}))", EITHER, "unsupported_or"),
    (rf"{R}的{_NOUN}?{_DO}\s*[,;、]\s*[^A-Z,;、]{{0,4}}(?P<x>{R})的{_NOUN}?{_DO}{_END}", EITHER, "unsupported_or"),     # ……的列一下，……的也列一下
    (rf"{R}的{_NOUN}?\s*[,、\s]\s*(?P<x>{R})的{_NOUN}?\s*,?\s*(?:都|全都?|一起|各){_DO}{_END}", EITHER, "unsupported_or"),
    (rf"(?:[CDWVUO]\s*[、,和]\s*(?P<x>{_ANY})|[IJ]\s*[、,和]\s*(?P<y>[CDWVUO]))的?{_NOUN}?\s*,?\s*(?:这?[两几三]个?种?|哪[个种])?都(?:要看看?|能[要看]|看看?|给我看看?){_END}", EITHER, "unsupported_or"),
    (rf"哪[个种]都(?:要|行|可以|看看?){_END}.*(?P<x>[A-Z])|(?P<y>{_ANY})的?{_NOUN}?哪[个种]都(?:要|行|可以|看看?){_END}", EITHER, "unsupported_or"),
    (rf"(?:一些|几[只个家支]|有的|有些)(?:想要|要|得|是|选|看)*{_ANY}的?.*?(?:一些|几[只个家支]|有的|有些)(?:想要|要|得|是|选|看)*(?P<x>{_ANY})", EITHER, "unsupported_or"),
    (rf"{S}(?P<x>X)要{_END}", "分不清前后哪个要、哪个不要，请写成“要……，不要……”", "complex_negation"),      # 银行不券商要
    (r"相对的?(?P<x>C)", "“相对市盈率”“相对涨幅”是和指数比出来的数，目录里没有，可以写“市盈率低于行业中位数”", ""),
    (rf"有{_ANY}的{_NOUN}?\s*[,、]?\s*[也还]有(?P<x>{_ANY})的", EITHER, "unsupported_or"),
    (rf"列[^A-Z,;、]{{0,4}}{R}的.*?列[^A-Z,;、]{{0,4}}(?P<x>{R})的", EITHER, "unsupported_or"),
    (rf"(?:{R}[^A-Z,;。、]{{0,4}}/\s*(?P<x>{_ANY})|{S}[^A-Z,;。、]{{0,4}}/\s*(?P<y>{R}))", SLASH, "unsupported_or"),
    (rf"{R}[^A-Z]*还是(?:要|看|选|用|按|得|就)*(?P<x>{R})", CHANGED, ""),
    (rf"{_ANY}[^A-Z]*还是(?:只)?(?:要|看|选|用|按|得|就)*(?P<x>{S})", CHANGED, ""),                              # 银行股，还是看煤炭股吧
    # 也要、要有：是只看它，还是把它加进来
    (rf"(?P<x>{S}){_NOUN}?(?:也|都也)[^A-Z,;。]{{1,8}}{_END}", ALSO, ""),                                     # 银行股也看看；银行股也想看
    (rf"^(?:(?!既).)*也(?!就是|即)[^A-Z,;。]{{0,8}}(?P<x>{S})", ALSO, ""),                                    # 也看一下银行股
    (rf"(?:要|得|必须|需要|最好)有(?P<x>{S})", ALSO, ""),
    (rf"(?P<x>{S}){_NOUN}?(?:也|都)?(?:要|得|必须|需要)有{_END}", ALSO, ""),
    # 其他行业、行业不限
    (rf"(?P<x>{S})[^。]*?{_OTHER}(?:行业|板块|公司|企业|股票|个股|范围)(?!{_FREE})", OTHERS, ""),
    (rf"(?P<x>[IJ])[^。]*?{_OTHER}(?:行业|板块)的?(?:也|都|全)*(?:要(?!求)|看(?!不)|行(?!业)|可以|好|成|ok|不限|不论|无所谓|随便|随意|没有?要求)", OTHERS, ""),
    (rf"(?P<x>{S})[^A-Z]*?{_OTHER}(?:也|都|全)*(?:要(?!求)|看看?|来点?|列|找|考虑|可以|行(?!业)|好|算)(?!不)[^A-Z,;。]{{0,4}}{_END}", OTHERS, ""),     # 银行股，其他都要
    (rf"(?P<x>{S})[^A-Z]*?(?:看看?|要|找|选|换)[^A-Z,;。]{{0,2}}{_OTHER}{_END}", OTHERS, ""),                  # ……都是银行股，想看别的
    (rf"(?:(?:行业|板块){_FREE}|(?:不限|不分|不管|不论|无论|所有|全部|任何)(?:什么|哪个|哪些)?的?(?:行业|板块)(?!(?:里面?|中|当中|之中)的?(?:只|仅))).*?(?P<x>[IJ])", NO_LIMIT, ""),
    (r"(?P<x>[IJ]).*?(?:不限|不分|不管|不论|无论|任何)(?:什么|哪个|哪些)?的?(?:行业|板块)", NO_LIMIT, ""),
    (rf"(?P<x>[IJ]).*?(?<!其他)(?<!其它)(?<!其余)(?<!别的)(?<!的)(?:行业|板块){_FREE}", NO_LIMIT, ""),
    # 举例：银行这样的高股息股票
    (rf"(?P<x>[IJ])(?:股票?|行业|板块)?(?:等等?|这样|那样|这种|那种|这类|那类|一类|之类)的?[^A-Z,;。、]{{0,2}}{R}", SUCH_AS, ""),
    (rf"(?P<x>[IJ])(?:股票?|行业|板块)?(?:这样|那样)的?{_NOUN}?{_END}", SUCH_AS, ""),                          # 银行这样的股票，市盈率低于 15 倍
    # 不同范围各有各的条件
    (rf"(?:{S}|A).*{_REST}(?>的|里面?|中|则|就|都|全|要求?|得|也|只要?|看|按|用|需要|放宽到?|可以|是|[\s,:;])*(?P<x>{R})", SEVERAL, ""),
    (rf"{R}.*其中(?:的|有|包括)*(?P<x>[IJ]).*{R}", "“其中”后面的条件只管这个行业，请拆成两次筛选", ""),
    # 剔除其中一部分
    (rf"(?P<x>{R})(?>的|公司|企业|个股|股票?|(?<!股)票|标(?=的)|上市|里面?|中|那[种些类]|这[种些类])*[YGZ]", PART, "complex_negation"),
    (rf"(?P<x>[UO])的?{_NOUN}?[YGZ]", PART, "complex_negation"),
    (rf"(?P<x>[XF]){_NOUN}?(?:里面?|中|当中|之中|里头|那种|这种|那些|内)的?[^A-Z,;。!?、\s]{{0,3}}[CDWVUO]", PART, "complex_negation"),
    (rf"(?P<x>E){_NOUN}?(?:里面?|中|当中|之中|里头|内)的?D", PART, "complex_negation"),
    (rf"(?P<x>[XF]){_NOUN}?的?D", PART, "complex_negation"),
    (r"(?P<x>X)(?:股票?|公司)?[VUO]", PART, "complex_negation"),
    (rf"[XF]{_NOUN}?\s*(?:且|并且?|而且|同时|又)[^A-Z,;。]{{0,2}}(?P<x>{R})的", PART, "complex_negation"),    # 剔除银行股且市盈率低于 5 倍的
    (rf"(?P<x>X){_NOUN}?[CW]的(?:公司|股票|票)?{_END}", PART, "complex_negation"),
    (rf"[XYFGEZ](?:的|{_NOUN})?\s*(?:、|和|与|及|以及|跟|,?\s*还有)\s*(?P<x>D)", LISTED, "complex_negation"),
    (rf"[XF](?:的|{_NOUN})?\s+(?P<x>D)的{_NOUN}?{_END}", LISTED, "complex_negation"),                        # 剔除白酒股 负债率高于 70% 的
    (rf"F(?:的|{_NOUN})?\s*,\s*(?P<x>D)的{_NOUN}?{_END}", LISTED, "complex_negation"),                      # 没有 ST，负债率高于 70% 的公司
    (rf"[XF]{_NOUN}?\s*、(?:[^A-Z,;。!?]*[CWV][^A-Z,;。!?]*、)+\s*(?P<x>{S}){_NOUN}?(?=\s*(?:[,;。、!?]|$))", LISTED, "complex_negation"),   # 剔除 ST、股息率高于 3%、银行股
    (r"[XF][^A-Z,;。、]{0,2}\+\s*(?P<x>[IJ])", "分不清“+”后面是一起剔除还是要保留，请写成“只看……”或“不要……”", "complex_negation"),
    (r"[CDW]\s*\((?:但是?|其中|不过)?(?P<x>Z)", EXEMPT, ""),
    (r"除(?P<x>[DUO])", "分不清这里是剔除还是保留，请写成“不要……”或“只看……”", "complex_negation"),
    (rf"除(?P<x>[CWV]){_NOUN}?[^A-Z]*?还(?:可以|能|有|要)*(?:看|买|选|要|有|把|剩)*(?:什么|啥|哪些|谁|把)", "分不清这里是剔除还是保留，请写成“不要……”或“只看……”", "complex_negation"),
    # 主语不是个股
    (rf"(?P<x>{R}){_NOUN}?的?(?:那些|这些|哪些|什么|几个)?(?:行业|板块|赛道|指数|基金|etf)(?!\s*(?:不限|无所谓|随便|随意|都|不重要|没要求|无要求|中位|平均))", WHOLE, ""),
    (rf"(?<!其他)(?<!其它)(?<!其余)(?<!别的)(?<!剩下的)(?<!剩下)(?<!所有)(?<!全部)(?<!任何)(?<!不限)(?<!各)(?<!各个)(?<!全)(?<!每个)(?<!这些)(?<!这几个)(?<!这两个)(?<!上述)(?<!以上)"
     rf"(?:行业|板块|组合|指数){_NOW}*(?P<x>{R})", WHOLE, ""),
    (rf"(?P<x>{R}){_NOUN}?的?(?:都|大多|主要|一般)*(?:是|在|属于|分布在?|来自|集中在)(?:哪些|什么|哪几?个|哪)(?:行业|板块|领域|赛道)", WHOLE, ""),
    (rf"(?:市场|大市|股市|行情)(?:的|{_NOW})*(?<![里中内])(?P<x>{R})", WHOLE, ""),
    (rf"(?P<x>O)\s*(?:(?:{_STATE})(?:{_STATE}|\s)*{R}|[CDW])", "读起来说的是指数，不是个股；想在这个范围里选股，请写“大盘股里……”或“沪深300成分股里……”", ""),
    # 指向工具不知道的名单
    (r"^[^A-Z]*?(?:其中|其余|其他|别的|剩下)(?:的|里面?|中|股票|公司|行业)*(?P<x>[A-Z])", WHICH, ""),
    (r"^[^A-Z]*?(?:这些|那些|上面|上述|以上|刚才|之前|前面|这个|那个|这批|这几[只个]|从|在)*的?(?<!所有)(?<!全部)(?<!所有的)(?<!全部的)(?:股票池|股票|名单|组合|(?<!股)票|(?<!上市)公司|标的|列表|结果|清单|条件)(?:的?基础)?(?:里面?|中|当中|之中|上|内)[^A-Z]*(?P<x>[A-Z])", WHICH, ""),
    (r"^[^A-Z]*?(?:这些|那些|它们|他们|这里|那里|上面)的?(?:里面?|中|当中|之中|里头)[^A-Z]*(?P<x>[A-Z])", WHICH, ""),
    (r"(?:我们?|自己|本人)的?(?:股票池|股票|名单|组合|票|自选|持仓)(?:里面?|中|当中|之中|上|内)?[^A-Z,;。]*(?P<x>[A-Z])", WHICH, ""),
    # 提问
    (r"(?<!有)(?:什么|啥)(?:是|叫)(?P<x>[CDWVIJUO])", ASKS, ""),
    (r"(?:怎么|如何)(?:定义|算|看待?|理解|判断)(?P<x>[CDWVIJUO])", ASKS, ""),
    (rf"(?P<x>[CDWVIJUO]){_NOUN}?(?:到底)?(?:是|算|指)?(?:的是)?(?:什么|啥|怎么|如何)(?:意思|定义|算的?|概念|标准|回事|来的|看)", ASKS, ""),
    (rf"(?P<x>{_ANY}){_NOUN}?(?:到底)?是(?:什么|啥|多少)(?=\s*(?:[,;。!?]|呢|啊|$))", ASKS, ""),
    (rf"(?P<x>{_ANY}){_NOUN}?的?有?谁(?:会|敢|想|还)*(?:要|看|买|选|碰)", ASKS, ""),
    (rf"(?P<x>{DROP}){_NOUN}?(?:那|还|就|应该|该|能|可以|又)*(?:看|买|选|要)点?(?:什么|啥|哪些|哪个|谁)(?:好|合适|呢)*(?=\s*(?:[,;。!?]|$))", ASKS, ""),
    # 预测、历史、比较
    (rf"(?:将(?:要|会|有|能)|将(?![^,;。]*(?:列|找|筛|选|挑|查|展示|显示|给我))|快要?|即将|应该(?:会|能|可以))(?:有|是|继续|保持|持续)*(?P<x>{R})", FORECAST, ""),
    (rf"(?<!机)(?<!不)会(?:有|是|继续|持续|保持)*(?P<x>{R})", FORECAST, ""),
    (r"(?:还|仍|未来|以后|将来)能够?(?:继续|保持|持续)*(?P<x>[VW])|(?<!希望)(?<!想要)(?<!最好)(?<!要)(?<!想)能够?(?:继续|保持|持续)*(?P<y>[VW])", FORECAST, ""),
    (rf"从来(?:都|就)?(?:是|有)?(?P<x>{R})", "只有最近一期的数据，不能判断“从来”“一直”这类历史情况", "unsupported_history_or_ranking"),
    (rf"(?:和|跟|与|同|相对于?|相比于?|较|比起?)(?P<x>[IJUOA]){_NOUN}?(?:的|平均|水平)*(?:比较?|相比|对比|比起来|差不多|一样|类似)", COMPARES, ""),
    (r"(?:对比|比较)(?:一?下)?(?P<x>[IJUO])", COMPARES, ""),
    (r"(?:相对于?|相比于?|相较于?|对比)(?P<x>[IJ])", COMPARES, ""),
    (rf"(?P<x>J){_NOUN}?(?:做|作|的|一下|互相|之间)*(?:比较|对比|相比){_END}", COMPARES, ""),
    (r"(?:相对于?|相比于?|相较于?|对比)(?P<x>[UOA])", "不支持和指数比较，可以写“近 60 日涨幅大于 10%”，或者和全市场中位数比", ""),
    (r"(?<![分种这那同各二此])类(?P<x>[IJ])", "“类……”只是像，不是这个行业，请写明具体要看什么", ""),
    (rf"(?P<x>[IJ]){_NOUN}?的?(?:风格|特征|特点|属性|特性|气质|逻辑)", "“……风格、……特征”只是像，不是这个行业，请写明具体要看什么", ""),
    # 说的是自己，不是要求
    (rf"(?P<x>[IJ]){_NOUN}?(?:我们?|咱们?)?(?:已经|都|也|早就?)*(?:有(?![哪什啥没多谁几一])|看够|够|看过|买过|买|配|拿|持有|满仓)(?:了|着|不少|很多|够)*{_END}", "像是已经有了、不想再看，请写成“不要……”，或者去掉这个行业", ""),
    (rf"我(?:们|自己|本人)?(?:是|在|做|搞|干|从事|来自)(?:做|搞|干|从事|在)*(?P<x>[IJ])(?!{_NOUN}?(?:里|中|当中|之中))", "读起来是在说你自己的工作，不是要看的行业；想看这个行业请写“只看……”", ""),
    # 只看、不只看
    (r"[IJ].*(?:只|仅|光)(?:要|看|选|买|找|挑|限|留)?(?:的是)?(?P<x>[IJ])", "前面已经写了别的行业，这里又说“只看”，请只保留要看的行业", ""),
    (rf"(?:不仅仅?|不光|不只是?|不单单?|不止|不但)(?:是|要|看|选|买|限于|考虑|包括|有|想|找|筛)*(?P<x>{S})", "“不只”表示还有别的范围，请把要看的行业或股票池都写出来", ""),
    (r"(?<![IJ])[-−](?P<x>[IJ])|(?P<y>[IJ])\s*[-−](?=\s*(?:[,;。、]|$))", "分不清前面的短横是“减去”还是连接号，想剔除请写“不要……”", ""),
    (rf"(?:^|(?<=[,;。、!?\s:]))中(?P<x>{R})", "没有这个中间档位，请改成具体的数字，例如“市盈率 15 到 25 倍”", ""),
]
RULES = [(re.compile(pat), why, code) for pat, why, code in _RULES]
_WITH_MUST = re.compile(rf"D的{_NOUN}?\s*,?\s*(?P<then>[CWV])|^[^A-Z]*(?P<high>D)\s*[,;]\s*(?P<next>[CWV])")
_MUST = re.compile(r"必须|需要?|应该?|得|要|至少|起码")
_EXCEPTED = re.compile(rf"[CDWVXYFG]{_NOUN}?的?[\s,;、。(]*(?:但是?|不过|只是|其中)?\s*(?P<x>Z)")
_DROPS = re.compile(r"(?:剔除|剔掉|排除|去掉|去除|过滤掉?|踢掉|不要|不看|不买|不选|不碰|不考虑|别要|别选|别买)(?:掉|所有|那些|这些|的)*(?:$|(?=.))")
_ASK = re.compile(r"来点|来几[只个家支]|来一?些|整点|搞点|几[只支](?!股)|哪些|有什么|有没有|有吗|各来|再(?:帮我|给我|来)?找|找一找|看一看|选一选|挑一挑|筛一筛|查一查|搜一搜|列一列")
_ONCE_MORE = re.compile(r"^(?!.*(?:里|其中|从中)).*再(?:帮我|给我|来)?找")
# 顿号和空格连着的几条要求（“沪深 300 里高股息、低估值的银行股”）说的是同一批股票，不拆开
_CLAUSE = re.compile(r"[,;。!?()\[\]]+[,;。!?()\[\]、\s]*|(?:(?<![CDWV])(?<![CDWV]的)[、\s]|[、\s]+(?![CDWV、\s]))[,;。!?()\[\]、\s]*")


def skeleton(u: str, taken: list[bool], tokens: list[Token], marks: dict[int, str]) -> tuple[str, list[int]]:
    """(骨架, 骨架里每个字是第几个字母；照抄的原文是 -1)。marks 是认领掉、但还要留在骨架里的字。"""
    out: list[str] = []
    who: list[int] = []
    at = {t.a: k for k, t in enumerate(tokens)}
    i = 0
    while i < len(u):
        if i in at:
            out.append(tokens[at[i]].letter)
            who.append(at[i])
            i = max(tokens[at[i]].b, i + 1)
            continue
        if i in marks or not taken[i]:
            out.append(marks.get(i, u[i]))
            who.append(-1)
        i += 1
    return "".join(out), who


def check(u: str, asked: str, taken: list[bool], tokens: list[Token], marks: dict[int, str]) -> list[tuple[int, str, str]]:
    """哪几条要求被旁边的字改变了意思：[(第几条要求, 原因, 代码)]，每条最多报一次。asked 是还没把“有没有”换成空格的原文。"""
    text, who = skeleton(u, taken, tokens, marks)
    out: dict[int, tuple[int, str, str]] = {}
    for rx, why, code in RULES:
        for m in rx.finditer(text):
            k = who[next(m.start(g) for g in ("x", "y") if g in rx.groupindex and m[g])]
            out.setdefault(k, (tokens[k].n, why, code))
    for k, why, code in (*_twice(*skeleton(asked, taken, tokens, marks)), *_inner(text, who, tokens, u), *_groups(text, who, tokens), *_excepted(text, who, tokens, u)):
        out.setdefault(k, (tokens[k].n, why, code))
    return [out[k] for k in sorted(out)]


def _twice(text: str, who: list[int]) -> Iterator[tuple[int, str, str]]:
    """“来点低估值的，也来点高股息的”“……有哪些？……有哪些？”：问了两回，是两拨股票。"""
    asked, named = 0, False                                  # named：前面点过要找什么
    for a, b in _clauses(text, r"[,;。!?]+"):
        k = next((who[i] for i in range(a, b) if text[i] in "CDWVIJUO"), None)
        if k is not None and _ASK.search(text[a:b]):
            asked += 1
            if asked == 2 or named and _ONCE_MORE.search(text[a:b]):
                yield k, EITHER, "unsupported_or"
                return
        named = named or k is not None and re.search(r"[CDWVIJUO][^XYFGEZ]*$", text[a:b]) is not None


def _inner(text: str, who: list[int], tokens: list[Token], u: str) -> Iterator[tuple[int, str, str]]:
    """“市盈率高于 30 倍的，净利润增速要高于 50%”是条件句：后一条里有没有“要、必须”，得看原文才知道。"""
    for m in _WITH_MUST.finditer(text):
        first, after = tokens[who[m.start("high") if m["high"] else m.start()]], tokens[who[m.start("next") if m["high"] else m.start("then")]]
        if _MUST.search(u[after.a:after.b]) and not (m["high"] and (_MUST.search(u[first.a:first.b]) or re.search(r"[涨跌近]", u[first.a:first.b]))):
            yield who[m.start("high") if m["high"] else m.start()], IF, ""      # 市盈率高于 30 倍，净利润增速要高于 50%；“近一年下跌，市盈率要低于 15 倍”只有一种读法


def _excepted(text: str, who: list[int], tokens: list[Token], u: str) -> Iterator[tuple[int, str, str]]:
    """“剔除亏损的，银行除外”：是银行也剔除，还是亏损的银行可以留下。“市盈率低于 20 倍，银行除外”前面不是剔除，只有一种读法。"""
    for m in _EXCEPTED.finditer(text):
        before = tokens[who[m.start()]]
        if before.letter in "XYFG" or _DROPS.match(u, before.a) or _DROPS.search(u[max(0, before.a - 4):before.a]):
            yield who[m.start("x")], EXEMPT, ""


def _groups(text: str, who: list[int], tokens: list[Token]) -> Iterator[tuple[int, str, str]]:
    """“银行股市盈率低于 8 倍，白酒股低于 25 倍”：不同范围各有各的条件。

    一个小句里既有范围又有要求，就算这个范围自带条件。允许的只有：范围和要求各说各的（银行股，市盈率低于 8 倍），
    或者自始至终只有一个范围带条件（银行股市净率低于 1 倍，股息率高于 5%）。
    """
    named: dict[str, frozenset[str]] = {}                    # 说过哪些范围：行业合在一起算
    owners: list[frozenset[str]] = []                        # 自带条件的范围
    alone = after = False                                    # 有没有还没提范围就说了的要求、提了行业之后才说的要求
    for a, b in _clauses(text, _CLAUSE.pattern):
        part = [(text[i], who[i]) for i in range(a, b) if text[i].isupper()]
        scopes = [(ch, k) for ch, k in part if ch in "IJUOA"]
        needs = [ch for ch, _ in part if ch in "CDWV"]
        first = next((ch for ch, _ in part if ch in "IJUOACDWV"), "")
        mine = frozenset().union(*(tokens[k].key for _, k in scopes)) if scopes else frozenset()
        fields = named.get("industry", frozenset())
        news = [k for ch, k in scopes if ch in "IJ" and not tokens[k].key <= fields]
        fields_here = [k for ch, k in part if ch in "IJ"]
        between = [k for j, k in zip(fields_here, fields_here[1:], strict=False) if tokens[j].key != tokens[k].key and any(ch in "CDWV" and j < n < k for ch, n in part)]
        if between:
            yield between[0], SEVERAL, ""                    # 银行股里高股息的白酒股
        if scopes and needs:
            k = scopes[0][1]
            if (any(mine != o for o in owners) or (first in "IJUOA" and alone)
                    or (any(ch in "IJ" for ch, _ in scopes) and fields and frozenset().union(*(tokens[x].key for ch, x in scopes if ch in "IJ")) != fields)
                    or (after and news)):
                yield k, SEVERAL, ""
            owners.append(mine)
        elif news and (after or owners):
            yield news[0], "两处行业中间夹着条件，分不清哪条管哪个行业；一次只能用同一套条件，请拆成两次筛选，或把行业写在一起", ""
        for ch, k in scopes:
            kind = "industry" if ch in "IJ" else "pool"
            named[kind] = named.get(kind, frozenset()) | tokens[k].key
        alone = alone or (bool(needs) and not named)
        after = after or (bool(needs) and "industry" in named)


def _clauses(text: str, sep: str) -> Iterator[tuple[int, int]]:
    at = 0
    for m in re.finditer(sep, text):
        if m.start() > at:
            yield at, m.start()
        at = m.end()
    if at < len(text):
        yield at, len(text)
