# 系统契约与架构规范（SPEC）

## 1. 业务目标与主链路

本系统处理「观众博物馆临展候选列表 + 展厅实时客流 + 闭展倒计时」输入，输出兼顾预约转化率、消防限流合规、题材滑动窗打散与临闭展/新展冷启保量的终排清单。

```
Visitor + Candidates (JSON)
   │
   ▼
[M1] gallery_feature_pack      ── 掩码对齐历史序列、脏值清洗、空候选安全封装
   │ (PackedExhibitVector[])
   ▼
[M2] booking_ctr_scorer        ── 数值稳定 Sigmoid/Softmax、温度缩放校准与拒识
   │ (CtrBatchScoreReport)
   ├──────────────────────────────────────────┐
   ▼                                          │
[M3] crowd_cap_arbiter  ◄── [M6] curator_quota_book (SQLite WAL 乐观锁版本 + Hamilton 配额)
   │ (CrowdArbitrationSummary)                │
   ▼                                          │
[M4] theme_window_mixer ◄─────────────────────┘
   │ (ThemeMixReport: 异构渠道校准 + 题材滑动窗打散 + 配额桶约束)
   ▼
[M5] closing_decay_boost       ── 闭展倒计时半衰期加权 + 新展冷启保量 + 维持滑动窗约束
   │ (ClosingScheduleResult)
   ▼
[M7] visit_rank_recorder       ── 6 项不变量对账 + SQLite WAL 台账落盘 + 原子 JSON 导出
```

## 2. 模块依赖 DAG 约束

- `core/gallery_wal_db.py`：独立基础设施层（WAL 连接管理、建表、`write_json_atomic`），不依赖 M1..M7。
- 业务模块依赖边严格无环：`M2 -> M1`、`M3 -> {M2, M6}`、`M4 -> {M3, M6}`、`M5 -> M4`、`M7 -> {M5, M6}`。
- 跨模块导入仅允许引用公开门面（`__init__.py`、`contracts.py`、`service.py`），禁止直接穿透同级模块的内部引擎实现文件。

## 3. 核心数据结构与字段字典

### 3.1 观众上下文（`VisitorContext`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `visitor_id` | `str` | 观众唯一标识 |
| `preferred_themes` | `tuple[str, ...]` | 显式偏好题材（`calligraphy`/`bronze`/`ceramic`/`digital_art`） |
| `recent_theme_history` | `tuple[str, ...]` | 历史观展题材变长序列 |
| `recent_dwell_minutes` | `tuple[float, ...]` | 对应历史观展停留时长（分钟） |
| `max_walk_minutes` | `float` | 观众可接受步行耗时上限（分钟） |
| `is_member` | `bool` | 是否为博物馆会员（影响预约制特展匹配度） |
| `party_size` | `int` | 同行人数（参与展厅剩余承载安全缓冲校验） |

### 3.2 临展候选（`ExhibitCandidate`）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `exhibit_id` | `str` | 临展唯一编号（空值将被 M1 拦截并记入 `dropped_invalid_ids`） |
| `theme` | `str` | 题材类别（自动归并同义别名如 `porcelain -> ceramic`） |
| `hall_id` | `str` | 所在展厅编号，用于匹配 M6 实时限流配置 |
| `recall_channel` | `str` | 召回渠道（`editorial`/`collaborative`/`spatial_nearby`/`closing_alert`） |
| `channel_raw_score` | `float \| None` | 渠道原始异构分（各渠道量纲不同，由 M4 统一校准至 `[0, 1]`） |
| `historical_ctr` / `booking_rate` | `float \| None` | 历史点击率与预约转化率 |
| `days_to_close` | `float` | 距离闭展剩余天数（`<= 0` 由 M3 硬拦截） |
| `days_since_open` / `daily_impressions` | `float` / `int` | 开馆天数与日均曝光量（驱动 M5 新展冷启保量曲线） |
| `hall_live_visitors` / `hall_capacity` | `int` | 实时在厅人数与物理容量 |
| `is_emergency_closed` | `bool` | 紧急闭厅检修标记（最高优先级 `P0` 拦截） |
| `curator_priority_tier` | `int` | 策展置顶等级（`>= 2` 触发 `P4` 提权，但不可覆盖 `P0/P1/P2/P3` 安全拦截） |

### 3.3 SQLite WAL 持久化表结构

- `quota_policies`：保存当前生效策略（`policy_id`、`version`、`total_slots`、`window_size`、`max_per_theme_in_window`、`hall_caps_json`、`theme_weights_json`），通过 `WHERE policy_id=? AND version=?` 原子 CAS 更新防止并发覆盖。
- `quota_revisions`：记录每次策略版本升级的 `from_version -> to_version` 快照与操作人审计。
- `rank_ledgers`：持久化终排批次结果、策略版本号、对账检查明细与原子导出路径。

## 4. 对账不变量清单（M7）

1. `policy_version_lineage`：终排清单全部展项、调度结果与配额分配的版本号与 M6 当前版本严格一致。
2. `unique_exhibits`：终排清单中无重复 `exhibit_id`。
3. `quota_conservation_sum`：Hamilton 分摊后的整数坑位总和严格等于 `policy.total_slots`（`conservation_delta == 0`）。
4. `slot_capacity_bound`：输出展项数不超过 `policy.total_slots`。
5. `finite_scores_and_positions`：全部最终得分有限（无 `NaN`/`Inf`）且排位严格连续 `1..N`。
6. `sliding_window_theme_diversity`：在候选包含多种题材时，任意长度为 `window_size` 的连续窗口内同一题材不超过 `max_per_theme_in_window`。
