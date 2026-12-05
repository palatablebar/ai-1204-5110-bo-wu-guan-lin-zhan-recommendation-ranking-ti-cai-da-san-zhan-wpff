# 系统设计文档 · 博物馆临展推荐精排与题材打散展期时效重排（`exhibit_feed_rank`）

## 1. 系统定位与架构概览

- 项目名称：`exhibit_feed_rank`（博物馆临展推荐精排与题材打散展期时效重排）
- 领域：`AI/ML - 搜索与推荐`
- 运行环境：Python 3.11 纯标准库（零第三方依赖），SQLite WAL + `ThreadingHTTPServer` + CLI
- **业务对象与输出**：对象：观众博物馆临展候选列表与展厅限流闭展倒计时；结果：兼顾预约转化、展类滑动窗打散与临闭展优先的终排单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `gallery_feature_pack` | 观众/临展特征打包、变长序列掩码拼批一致性（关键边界）与空候选安全语义（关键边界） | 模块门面 `service.py` | `src/exhibit_feed_rank/gallery_feature_pack/contracts.py`, `src/exhibit_feed_rank/gallery_feature_pack/packer.py`, `src/exhibit_feed_rank/gallery_feature_pack/service.py` | `tests/test_gallery_feature_pack.py` |
| `booking_ctr_scorer` | 预约点击率精排打分、数值稳定 Sigmoid/Softmax（关键边界）与温度缩放校准拒识（关键边界） | 模块门面 `service.py` | `src/exhibit_feed_rank/booking_ctr_scorer/contracts.py`, `src/exhibit_feed_rank/booking_ctr_scorer/calibrator.py`, `src/exhibit_feed_rank/booking_ctr_scorer/service.py` | `tests/test_booking_ctr_scorer.py` |
| `crowd_cap_arbiter` | 展厅实时客流上限消费（来自 M6 WAL 版本）与多规则优先级冲突硬裁决拦截（关键边界） | 模块门面 `service.py` | `src/exhibit_feed_rank/crowd_cap_arbiter/contracts.py`, `src/exhibit_feed_rank/crowd_cap_arbiter/arbiter.py`, `src/exhibit_feed_rank/crowd_cap_arbiter/service.py` | `tests/test_crowd_cap_arbiter.py` |
| `theme_window_mixer` | 多路异构召回分数校准（关键边界）与书画/青铜/陶瓷/数字艺术题材滑动窗打散重排 | 模块门面 `service.py` | `src/exhibit_feed_rank/theme_window_mixer/contracts.py`, `src/exhibit_feed_rank/theme_window_mixer/mixer.py`, `src/exhibit_feed_rank/theme_window_mixer/service.py` | `tests/test_theme_window_mixer.py` |
| `closing_decay_boost` | 闭展倒计时指数半衰期加权、新展冷启保量提权与保滑动窗重排 | 模块门面 `service.py` | `src/exhibit_feed_rank/closing_decay_boost/contracts.py`, `src/exhibit_feed_rank/closing_decay_boost/decay_curve.py`, `src/exhibit_feed_rank/closing_decay_boost/service.py` | `tests/test_closing_decay_boost.py` |
| `revisit_fatigue_guard` | 已观常规展近度疲劳衰减、临闭重磅展二刷豁免保前排与闭馆余时可行性硬边界重排（关键边界） | 模块门面 `service.py` | `src/exhibit_feed_rank/revisit_fatigue_guard/contracts.py`, `src/exhibit_feed_rank/revisit_fatigue_guard/fatigue_guard.py`, `src/exhibit_feed_rank/revisit_fatigue_guard/service.py` | `tests/test_revisit_fatigue_guard.py` |
| `curator_quota_book` | SQLite WAL 策展配额版本乐观锁管理（关键边界）与最大余额法整数坑位守恒分摊（关键边界） | 模块门面 `service.py` | `src/exhibit_feed_rank/curator_quota_book/contracts.py`, `src/exhibit_feed_rank/curator_quota_book/quota_ledger.py`, `src/exhibit_feed_rank/curator_quota_book/service.py` | `tests/test_curator_quota_book.py` |
| `visit_rank_recorder` | 临展终排清单 SQLite WAL 落盘台账、7 项配额/版本谱系/闭馆余时可行性不变量对账及原子 JSON 导出 | 模块门面 `service.py` | `src/exhibit_feed_rank/visit_rank_recorder/contracts.py`, `src/exhibit_feed_rank/visit_rank_recorder/recorder.py`, `src/exhibit_feed_rank/visit_rank_recorder/service.py` | `tests/test_visit_rank_recorder.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | 展厅超载限流/紧急闭馆等安全规则与策展置顶提权规则同时命中时发生优先级冲突，朴素按顺序覆写会放行高危满载展厅 | 全量评估所有规则后严格按 `RulePriority` 降序与确定性规则名裁决，`P0/P1/P2/P3` 硬拦截不可被 `P4` 置顶覆盖，且结果与规则注册顺序无关 | `src/exhibit_feed_rank/crowd_cap_arbiter/arbiter.py:187` | `tests/test_crowd_cap_arbiter.py::TestCrowdCapArbiter::test_fire_code_cap_veto_overrides_curator_pin_conflict`, `tests/test_crowd_cap_arbiter.py::TestCrowdCapArbiter::test_rule_registration_order_invariance` |
| 离散配额舍入守恒分配 | 多名策展人员并发修改展厅限流与题材权重时，后写者基于陈旧版本直接覆盖先写者的限流调整 | 在 SQLite WAL `BEGIN IMMEDIATE` 事务中执行 `WHERE policy_id=? AND version=?` 乐观锁 CAS 更新，陈旧版本抛出 `QuotaVersionConflictError`（HTTP 409）并完整保留审计日志 | `src/exhibit_feed_rank/curator_quota_book/quota_ledger.py:199` | `tests/test_curator_quota_book.py::TestCuratorQuotaBook::test_optimistic_lock_rejects_stale_version_update` |
| 并发更新乐观锁冲突拦截 | 浮点题材权重直接四舍五入分配整数展示坑位会导致总坑位漂移（例如三等分 10 坑位变成 `3+3+3=9`） | 采用最大余额法（Hamilton Method）计算实数配额、向下取整后按余数降序与确定性 tie-break 补齐余量，保证 `sum(allocations) == total_slots` 恒成立 | `src/exhibit_feed_rank/curator_quota_book/quota_ledger.py:25` | `tests/test_curator_quota_book.py::TestCuratorQuotaBook::test_hamilton_largest_remainder_exact_slot_conservation`, `tests/test_curator_quota_book.py::TestCuratorQuotaBook::test_hamilton_asymmetric_remainders_and_deterministic_tie_break` |
| 极端得分数值溢出稳定性 | 极端 Logit（如 `±10000`）直接调用 `math.exp` 触发 `OverflowError` 或全下溢除零导致精排服务崩溃 | 实现分段分支 `stable_sigmoid` 与最大值平移 `stable_softmax`，隔离 `-745` 以下下溢项并对全非有限输入提供均匀概率回退 | `src/exhibit_feed_rank/booking_ctr_scorer/calibrator.py:31`, `src/exhibit_feed_rank/booking_ctr_scorer/calibrator.py:48` | `tests/test_booking_ctr_scorer.py::TestBookingCtrScorer::test_extreme_logits_sigmoid_and_softmax_numerical_stability` |
| 空集与零正样本安全评测 | 观众历史观展序列长短不一，混长拼批补零若直接参与衰减步数或均值分母会导致同条请求单推与批推特征漂移 | `MaskedHistoryEncoder` 为有效位与补零位施加严格二值掩码，衰减步数仅相对有效序列末位计算，单条与混长拼批特征漂移控制在 `1e-9` 以内 | `src/exhibit_feed_rank/gallery_feature_pack/packer.py:71`, `src/exhibit_feed_rank/gallery_feature_pack/packer.py:312` | `tests/test_gallery_feature_pack.py::TestGalleryFeaturePack::test_single_vs_mixed_length_padded_batch_invariance` |
| 置信度校准与分布外拒识 | 原始精排 Logit 存在过度自信，且缺失核心统计特征或处于 0.5 高熵边界时直接排序会放大误推 | 引入验证集 NLL 最小化温度缩放 `fit_temperature`，在置信度低于阈值、熵超限或核心特征降级时触发拒识并回退至保守先验概率 | `src/exhibit_feed_rank/booking_ctr_scorer/calibrator.py:107`, `src/exhibit_feed_rank/booking_ctr_scorer/calibrator.py:209` | `tests/test_booking_ctr_scorer.py::TestBookingCtrScorer::test_temperature_scaled_abstention_on_uncertain_and_degraded_inputs`, `tests/test_booking_ctr_scorer.py::TestBookingCtrScorer::test_temperature_calibration_reduces_overconfident_nll_and_ece` |
| 多路异构分数融合与位置纠偏 | 多路召回原始分数量纲差异巨大（如 `closing_alert` 在 `0..1000`，`collaborative` 在 `0..1`），直接加权融合会让高量纲渠道劫持榜单 | `calibrate_heterogeneous_channels` 按召回渠道分桶执行平局平均百分位秩与稳健 Z-score Logistic 融合，统一映射至 `[0, 1]` 后再与预约分融合并施加滑动窗题材打散 | `src/exhibit_feed_rank/theme_window_mixer/mixer.py:31` | `tests/test_theme_window_mixer.py::TestThemeWindowMixer::test_heterogeneous_channel_scale_calibration_prevents_hijack` |
| 单条与拼批推理结果一致性 | 空候选集、全部候选缺编号或空历史观众直接进入归一化与精排会触发 `ValueError: max() arg is an empty sequence` 或除零异常 | M1-M8 全链路实现空候选安全语义，返回带明确 `empty_reason` 的结构化空结果并正常通过台账对账 | `src/exhibit_feed_rank/gallery_feature_pack/packer.py:294` | `tests/test_gallery_feature_pack.py::TestGalleryFeaturePack::test_empty_candidates_safe_semantics`, `tests/test_gallery_feature_pack.py::TestGalleryFeaturePack::test_all_invalid_candidates_returns_safe_empty` |
| 复访疲劳与临闭二刷冲突 | 全量屏蔽已观展会误杀临闭重磅展的二刷机会，全量放行又会让刚看过的常规展反复上榜加重疲劳 | M8 对命中 `recent_exhibit_ids` 的常规展按近度位置施加带硬上限的指数半衰期衰减；临闭重磅展（展期阈值 + 策展等级双命中）豁免疲劳保留前排；两类展项均不被拦截，仅重排 | `src/exhibit_feed_rank/revisit_fatigue_guard/fatigue_guard.py:79` | `tests/test_revisit_fatigue_guard.py::TestRevisitFatigueGuardEngine::test_regular_revisited_exhibit_gets_fatigue_and_demoted`, `tests/test_revisit_fatigue_guard.py::TestRevisitFatigueGuardEngine::test_imminent_closing_blockbuster_is_exempt_and_keeps_front_rank` |
| 闭馆余时可行性越界 | 闭馆前仍按精排分推荐长耗时展，观众步行+观展耗时超过闭馆余时导致无法看完 | M8 以 `(闭馆时刻-入馆时刻)*60` 计算余时，将 `观展+步行` 超时展项整体沉底，可行/不可行分区内部各自保窗重排，硬性保证不可行展永不排在可行展之前，并由 M7 第 7 项不变量对账 | `src/exhibit_feed_rank/revisit_fatigue_guard/fatigue_guard.py:159` | `tests/test_revisit_fatigue_guard.py::TestRevisitFatigueGuardEngine::test_overtime_exhibit_never_ranks_ahead_of_feasible_one`, `tests/test_end_to_end.py::TestEndToEndPipeline::test_fatigue_guard_overtime_exhibit_sinks_below_feasible_e2e` |
| 策展换版后的排位/台账一致性 | 策展权重换版后若终排与台账未同步重算，会出现台账版本与在途排期错配；换版失败时若误覆盖旧版则丢失可对账历史 | 每次 rerank 读取 M6 当前活跃版本贯穿 M3/M4/M5/M8/M7 并落盘新版本台账；乐观锁 CAS 失败抛 `QuotaVersionConflictError` 且不写入任何新台账，旧版本策略与历史台账原样保留 | `src/exhibit_feed_rank/curator_quota_book/quota_ledger.py:198`, `src/exhibit_feed_rank/visit_rank_recorder/recorder.py:146` | `tests/test_end_to_end.py::TestEndToEndPipeline::test_policy_weight_switch_recomputes_rank_and_ledger_but_failed_switch_keeps_old` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
