# 测试说明

```bash
.venv/bin/python -m pytest               # 全部自动化测试（不联网：扶摇用 MockTransport，大模型用打桩）
.venv/bin/python eval/check_acceptance.py  # 39 条意图验收和 5 组手算名单
.venv/bin/python eval/check_intent.py      # 整句意图评测：开发用例加盲测集
.venv/bin/python eval/run_eval.py          # 早期 33 句开发集（规则）；加 --llm 会真实调用大模型并计费
```

当前结果（2026-12-26）：单元测试 1341 条通过，意图验收 39/39，手算名单 5/5，整句意图开发用例 1478/1478，日常说法 497/520（其余 23 句标了 known_gap），33 句开发集规则 33/33（这一轮之前是 26/33）。盲测成绩见 [`eval/README.md`](../eval/README.md)。CI 在推送和 PR 时跑前三项，加未使用导入检查和前端语法检查。

## 整句意图和解释链路

| 测什么 | 怎么测 | 自动化测试 |
|---|---|---|
| 换个说法，执行内容不变 | 任意拼接、调换顺序、加客套话、逐字打空格，结果和逐条执行的合并一致 | `test_joining_clauses_keeps_every_condition` `test_order_of_clauses_does_not_matter` `test_polite_wrapping_changes_nothing` `test_spaces_between_single_characters_change_nothing` |
| 加了否定，绝不反着执行 | 概念、行业、数值各配十几种否定说法；剔除清单里的条件不会变成要求 | `test_negated_concept_never_runs_as_the_concept` `test_negated_industry_is_always_excluded` `test_negated_numbers_are_blocked` `test_what_sits_in_an_exclusion_list_never_becomes_a_requirement` |
| 认不出来的字不会悄悄丢掉 | 随机文本不报错；原文里每个数字和否定词都有着落；夹进没意义的字必定暂停 | `test_every_digit_and_negator_is_accounted_for` `test_unrecognised_words_always_stop_the_run` `test_random_text_never_crashes_and_segments_quote_the_query` |
| 期间、单位、约数不替换成相近的 | 日历月、别的窗口、两三倍、两位数一律暂停；自然月只换算到目录里有的窗口 | `test_other_periods_and_ways_of_counting_are_not_replaced` `test_rough_numbers_are_never_read_as_exact` `test_calendar_months_convert_only_to_the_window_we_have` |
| 每个词都认得，合起来是不是这个意思 | 条件句、许可、两拨股票、只剔除其中一部分、提问，换几十种说法都要拦下来问 | `tests/test_scope.py` |
| 要求旁边的字 | 剩下的字必须能由已知不改变意思的说法拼出来，拼不出来就停下来问；换着说、读法不能变 | `tests/test_wording.py` |
| 从一句话到一份名单 | 按标注条件另算一份名单，和接口返回的入选名单逐句核对 | `tests/test_sentence_to_list.py` |
| 网格造句 | 指标 × 比较词 × 数字写法，要求 × 连接词 × 要求，答案由造句规则直接给出；放行就必须一字不差 | `tests/test_reading_grid.py` |
| 一键改字和去掉 | 把所有标注过的句子都点一遍按钮：该拦下的不会因此放行，该执行的不会变成别的意思；贴着要求的字、说清楚了但做不到的要求不给按钮；不会把反义词当成错字；提示里举的例句真的能跑 | `tests/test_buttons.py` `test_removal_is_not_offered_when_it_would_change_the_request` `test_the_opposite_is_never_offered_as_a_correction` |
| 大模型只能补，不能改 | 打桩让模型改方向、漏行业、凭空加条件、整句引用，都退回规则结果 | `tests/test_model_check.py` |
| 引擎判定 | 和一份独立重写的对照算法逐股一致；恰好等于门槛时按比较符判，不受浮点误差影响 | `test_engine_agrees_with_an_independent_reimplementation` `test_threshold_itself_follows_the_written_operator` `test_float_noise_does_not_decide_the_boundary` |
| 每只股票都讲得清 | 入选、差一点、被排除、缺失都有和分组一致的理由；区间条件说明差在哪一头、差多少 | `test_every_stock_has_a_reason_that_matches_its_category` `test_range_failure_says_which_side_and_by_how_much` |
| 阈值曲线和入选只数一致 | 每个指标、每种基准、每个比较符都查一遍 | `test_every_curve_passes_through_the_current_result` |
| 数据构建 | 送转后的每股分红折算、晚披露的财报隔几天重问、只取回一部分时不发布、日期按北京时间 | `tests/test_data_refresh.py` |

## 0.2版新增验收

- `tests/test_reliability.py`：行业排除、OR/期间/分红稳定性拦截、严格比较符、模型未保留字面条件时降级、鉴权健康状态、事实编号绑定及全部执行入口校验。
- `tests/test_snapshot_publication.py`：重启后选择经过验证的前驱、坏快照上传不覆盖当前文件、上市日期修复不改写市场时点、管理接口鉴权。
- `eval/check_acceptance.py`：意图验收和手算名单；用例来源、评分边界与独立验证计划见`eval/README.md`。

下文的20261015快照结果保留为历史记录。真实线上模型调用仍需有效凭据；合成测试、Mock接口和已知回归用例不能替代用户研究或模型盲测。

## 1. 主链路

| 场景 | 预期 | 自动化测试 |
|---|---|---|
| “经营改善、估值合理、走势相对稳定” | 解析出 3 个概念 → 默认方案编译成 7 条条件 → 筛选 → 证据卡 → 保存 → 转监控 | `test_main_chain_on_demo` `test_rules_canonical_query` |
| 在澄清面板换方案 / 不用某一条 | 条件随之改变；被跳过的概念不产生条件 | `test_compile_choices_and_skip` |
| 同一策略重复运行、改策略名称 | `run_id` 与入选名单完全一致；名称不影响结果编号 | `test_engine_is_deterministic` |
| 分组完整性 | 入选 + 差一点 + 被排除 + 缺失 = 股票池；入选无失败无缺失；差一点只差一条且差距 ≤ 20% | `test_categories_partition_universe` |
| 漏斗、去掉条件的影响、阈值曲线三者一致 | 漏斗末项 = 入选数；“去掉第 i 条多出 N 只”与真正去掉后重跑的结果一致；曲线在当前阈值处 = 入选数 | `test_funnel_and_removal_impact_are_consistent` `test_sweep_matches_engine_at_current_threshold` |
| 查一只不在股票池里的股票 | 说明它为什么没进股票池（不是成分股 / 行业不符 / ST / 次新） | `test_evidence_out_of_universe_explains_why` |
| 写明数字的条件 | “低于”→`<`，“不超过”→`<=`，“大于”→`>`，“不低于”→`>=`，区间、“以上 / 以下” | `test_rules_explicit_numbers_and_ops` |
| 同义词冲突 | “分红稳定”要看多年记录，暂停执行，既不当高股息也不被“稳定”抢走；同一概念出现两次只保留一次 | `test_rules_longest_synonym_wins` |

## 2. 数据缺失与接口失败

| 场景 | 预期 | 自动化测试 |
|---|---|---|
| 没有真实数据快照 | 所有筛选接口返回 503 `DATA_UNAVAILABLE`，页面显示原因和构建进度，不给任何结论；演示数据必须显式切换 | `test_live_without_snapshot_refuses_to_answer` |
| 某股票某指标缺失 | 该条件记为“缺失”，股票进入“数据缺失”组，**不算通过** | `test_missing_never_passes` |
| 行业可比公司不足 5 家 | 相对阈值无法计算，记为缺失并写明原因 | `test_industry_median_needs_enough_peers` |
| 扶摇返回业务错误（如 2001 未认证） | 不重试、原样抛出，台账记录 code 与 request_id，台账不含 Key | `test_client_raises_business_error_without_retry` |
| 扶摇限流（HTTP 429） | 退避后重试成功，统计限流与重试次数 | `test_client_retries_throttle_then_succeeds` |
| 上游持续不可用（5003） | 达到最大次数后抛出，构建终止，不替换旧快照 | `test_client_gives_up_after_max_attempts` |
| 下载链接接口返回结构未知 | 在返回体里找第一个 http(s) 链接；找不到就报错停止 | `test_find_url_in_unknown_shape` |
| 除权事件落在停牌日 | 顺延到之后第一个交易日 | `test_event_on_suspension_day_rolls_forward` |
| 送转比例单位理解错误 | 除权日出现大量假涨跌，体检发现后停止构建 | `test_wrong_bonus_unit_would_be_caught` |
| 行情不足 40 个交易日 | 波动率记为缺失 | `test_price_features_windows_and_missing` |
| 扶摇财务指标的同比字段为空 | 增速改用利润表原始金额自算；去年同期营收 ≤ 0 或利润为 0 时记为缺失；亏损收窄 / 扭亏记为正增长 | `test_growth_from_income_statement_amounts` |
| 大模型超时 / 返回非法 JSON | 自动退回规则解析，页面写明原因 | `test_llm_failure_falls_back_to_rules` |
| 大模型输出目录外的概念、越界数值 | 守门器整条拦下，页面展示被拦内容和原因；合法片段照常使用 | `test_llm_out_of_catalog_is_blocked` |
| 监控遇到同一数据快照 | 明确记录“没有新数据，名单不变”，不当作新一期结果 | `test_main_chain_on_demo` |

## 2.1 AI 调用总额度（默认 5 美元）

| 场景 | 预期 | 自动化测试 |
|---|---|---|
| 连续调用直到额度用完 | 每次按实际花费记账，累计从不超过上限；剩余不够一次最坏情况调用就切断，删除 Key 文件，账本里不出现 Key | `test_actual_cost_is_recorded_and_cut_off_deletes_key` |
| 剩余额度不够这一次的最坏情况 | 不发请求，当场切断；换一个进程读同一账本仍是切断状态 | `test_refuses_before_calling_when_worst_case_does_not_fit` |
| 调用超时（不知道是否已计费） | 按预留额度记账，宁可多记 | `test_timeout_is_charged_at_the_reservation` |
| 接口过载 529 等未计费错误 | 记 0，释放预留 | `test_unbilled_errors_cost_nothing_and_release_the_reservation` |
| 被拒后换模型重答 | 按 `usage.iterations` 逐段、按各自模型计价；价目表里没有的模型按贵一档记 | `test_fallback_iterations_are_priced_per_model` |
| 计价与实测对得上 | 首次写缓存约 0.034 美元、命中缓存约 0.012 美元一次 | `test_measured_calls_match_published_prices` |
| 启动时 Key 在环境变量里 | 搬进数据卷上的 Key 文件（权限 600），进程里只留文件这一份；切断后重启即使环境变量又出现 Key 也会清掉 | `test_prepare_key_moves_env_key_into_file_then_cut_off_keeps_it_gone` |
| 额度用完后继续解析 | 自动走规则解析，原因写“AI 额度已用完”；`/api/meta` 的 `llm.budget` 显示已切断 | `test_parse_falls_back_to_rules_with_budget_reason` |

## 2.2 安全

| 场景 | 预期 | 自动化测试 |
|---|---|---|
| 打开页面或调用接口 | 带内容安全策略（只允许本站脚本、禁止被嵌入）、`nosniff`、HSTS 等响应头；接口响应不缓存 | `test_security_headers_on_page_and_api` |
| 访问 `/docs` `/redoc` `/openapi.json` | 404，接口文档（含管理接口结构）不对外公开 | `test_api_docs_are_not_public` |
| 管理接口口令缺失、错误、少了 `Bearer`、多了字符 | 一律 401；服务端没配口令时也一律拒绝；口令按常量时间比对 | `test_admin_endpoints_need_the_exact_token` |
| 有人反复刷 AI 解析 | 同一来源 10 分钟最多 15 次，全站每小时最多 40 次；超限改用规则解析，不调用大模型 | `test_ai_gate_limits_per_origin_and_in_total` `test_parse_uses_rules_when_gate_says_no` |
| 前端出现内联脚本或 `onclick=` | 测试失败（内容安全策略会让它们失效） | `test_frontend_has_no_inline_scripts_or_handlers` |
| 仓库里出现密钥格式或本机绝对路径 | 测试失败 | `test_repo_has_no_secrets_or_personal_paths` |

## 3. 极端与合规边界

| 场景 | 预期 | 自动化测试 |
|---|---|---|
| “明天会涨停的股票” | 拒绝（预测未来涨跌），并给出可验证的替代说法；只剩拒绝片段时不生成任何条件 | `test_rules_refuse` `test_only_refused_query` |
| “稳赚不赔的”“推荐我买哪只”“目标价多少” | 分别按收益承诺、直接买卖建议、价格预测拒绝 | `test_rules_refuse` |
| 整句只有预测 / 承诺 / 建议类内容 | 规则层直接拒绝，大模型不会被调用（合规前置） | `test_pure_refusal_never_reaches_llm` |
| AI 白话解读里出现找不到出处的数字或买卖建议 | 整段丢弃，展示原因与草稿，改用模板摘要 | `test_number_guard` `test_compliance_guard` |
| 同一指标要求互斥（60 日涨幅 ≥ 30% 且 ≤ 20%） | 标记“冲突”，筛选结果必然为 0 | `test_interval_conflict_detected` |
| 同时要求大盘股和小盘股 | 标记“冲突”，先按第一个处理并提示确认 | `test_compile_flags_conflicting_universes` |
| 用资产负债率筛银行 | 标记“口径不适用”，建议改用市净率、股息率、ROE | `test_financials_applicability_warning` |
| 高成长 + 低估值 | 标记“张力”，给出各自满足和同时满足的真实只数 | `test_tension_reports_real_overlap` |
| 非法阈值（PE ≤ −5,000,000、区间上下限颠倒、相对阈值用区间） | 守门器报错，接口返回 422，不运行 | `test_check_value` `test_screen_rejects_illegal_strategy` |
| 无法量化的说法（“管理层靠谱”“护城河”） | 列为“无法转为数据条件”，不猜 | `test_rules_unknown_is_listed_not_guessed` |

## 4. 契约（漂移守门）

- 每个口径方案里的每条条件都必须是合法条件；每个概念恰好一个推荐方案；同义词不能跨概念重复（`test_every_option_condition_is_legal` `test_synonyms_are_unique_across_concepts`）。
- 每个指标都有来源、单位、口径期和定义（`test_metrics_have_source_unit_and_definition`）。
- 演示数据包含全部指标列，保证真实快照与演示数据走同一套派生逻辑（`test_demo_frame_has_all_metric_columns`）。

## 5. 真实数据联调检查（快照 20261015-0147）

- 规模：5,580 只 A 股（含北交所），16,722 次扶摇请求，成功 16,322 次，限流 0 次，
  “该期无数据”（5003）202 次，已按缺失处理；构建用时约 17 分钟。
- 行业：同花顺行业指数 320 个，自动识别出两级，取覆盖率 100% 的一级 90 组作为“行业中位数”分组。
- 复权体检：5,530 个除权除息日，|收益率| > 25% 的占比 0.0%，
  除权日收益率中位数 1.6%，说明送转、派息单位理解正确。
- 时点：估值快照 2026-10-15 13:30（盘中），行情截至 2026-10-14 收盘；交易日历显示最新交易日为
  2026-10-15，页面据此提示“当日行情尚未发布”。

覆盖率最低的 8 个指标：

| 指标 | 有数据的比例 |
|---|---|
| 毛利率同比变化 | 94.9% |
| ROE 同比变化 | 95.4% |
| 250 日涨跌幅 | 96.7% |
| 销售毛利率 | 97.8% |
| 流动比率 | 97.9% |
| 营收增速变化（较去年同期） | 98.5% |
| 利润增速变化（较去年同期） | 98.5% |
| ROE（中报年化） | 98.7% |

抽样核对（证据卡里同样展示原始金额与公式）：

| 股票 | 估值 | 成长（利润表自算） | ROE | 分红 |
|---|---|---|---|---|
| 贵州茅台 600519.SH | PE(TTM) 19.95，PB 6.46 | 上半年营收 907.03 亿（同比 +1.47%），归母净利润同比 -1.95% | ROE 原值 16.75% → 年化 33.50% | 股息率 4.04% |
| 工商银行 601398.SH | PE(TTM) 8.06，PB 0.76 | 上半年营收 4,658.59 亿（同比 +9.08%），归母净利润同比 +3.32% | ROE 原值 4.32% → 年化 8.63% | 股息率 3.67% |
| 宁德时代 300750.SZ | PE(TTM) 14.86，PB 3.33 | 上半年营收 2,769.17 亿（同比 +54.80%），归母净利润同比 +41.98% | ROE 原值 12.08% → 年化 24.16% | 股息率 2.99% |

主链路在真实数据上的结果（同一快照下可复现）：

| 一句话 | 股票池 | 入选 | 差一点 | 被排除 | 数据缺失 |
|---|---|---|---|---|---|
| 经营改善、估值合理、走势相对稳定 | 5,210 | 69 | 90 | 5,051 | 0 |
| 高股息、低波动的大盘股 | 299 | 62 | 23 | 214 | 0 |
| 银行股里市净率低于1倍、股息率5%以上的 | 42 | 12 | 13 | 17 | 0 |
| ROE大于15%、负债率不超过40%、现金流好的公司 | 5,210 | 79 | 134 | 4,995 | 2 |
