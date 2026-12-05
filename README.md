> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 博物馆临展推荐精排与题材打散展期时效重排（`exhibit_feed_rank`）

面向大型博物馆临展推荐场景的纯 Python 3.11 标准库后端排序服务与命令行引擎。输入观众上下文、临展多路候选集及展厅实时客流状态，输出兼顾预约转化、展厅限流安全裁决、书画/青铜/陶瓷/数字艺术题材滑动窗打散、临闭展/新展冷启时效加权与复访疲劳/闭馆余时裁决的终排单，并在 SQLite WAL 中落盘可对账台账。

## 核心特性

- **零第三方依赖**：仅依赖 Python 3.11 标准库（`sqlite3`、`http.server`、`argparse`、`math`、`json`、`unittest`），无需 `pip`/`uv` 联网装包，原生兼容 Apple Silicon (`arm64`) 与 `x86_64`。
- **8 个物理独立领域子包**：严格遵循无环依赖图（DAG），跨模块仅通过公开 `contracts.py` / `service.py` / `__init__.py` 门面衔接。
- **复访疲劳与临闭二刷裁决（M8）**：刚看过的常规展按近度位置施加带硬上限的指数半衰期疲劳衰减，避免反复上榜；临闭重磅展（展期阈值 + 策展置顶等级双命中）豁免疲劳、保留靠前排位支持闭馆前二刷；`观展+步行` 耗时超出闭馆余时的展项整体沉底，绝不排在可行展之前。
- **跨模块策略版本传播**：`curator_quota_book`（M6）在 SQLite WAL 中维护乐观锁配额版本，修改展厅客流上限与题材权重后，新版本号自动传播至 `crowd_cap_arbiter`（M3）、`theme_window_mixer`（M4）、`closing_decay_boost`（M5）、`revisit_fatigue_guard`（M8）与 `visit_rank_recorder`（M7）对账台账；换版 CAS 失败时旧版策略与历史台账原样保留。
- **全链路防御性语义**：覆盖单条与混长拼批特征掩码一致性、空候选与脏指标安全降级、数值稳定 Softmax/Sigmoid、温度缩放校准拒识、多规则优先级冲突硬裁决、多路异构分数校准、最大余额法（Hamilton）整数坑位守恒分摊与 7 项台账对账不变量。

## 快速运行

```bash
# 1. 运行全量单元测试（纯标准库 unittest）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 2. 运行正常样本全链路演示（输出标准 JSON）
PYTHONPATH=src python3 -m exhibit_feed_rank.cli demo

# 3. 运行脏数据与降级样本演示（验证拒识、硬裁决与空缺安全语义）
PYTHONPATH=src python3 -m exhibit_feed_rank.cli degraded

# 4. 持久化 WAL 策展配额版本更新（带乐观锁 expected-version 校验）
PYTHONPATH=src python3 -m exhibit_feed_rank.cli --db /tmp/museum_rank.db \
  update-quota --expected-version 1 --hall-cap hall_east_01=130 --reason "节假日东厅限流"

# 5. 启动 HTTP 服务（默认端口 8000；Compose 映射宿主 18310:8000）
PYTHONPATH=src python3 -m exhibit_feed_rank.server --host 127.0.0.1 --port 8000
```

## HTTP API 路由

| 方法 | 路径 | 归属模块 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | Core | 健康检查、SQLite WAL 状态与当前生效配额版本号 |
| `GET` | `/routes` | Core | 机器可读路由清单 |
| `GET` | `/api/quota` | M6 | 查询当前策展配额策略与 Hamilton 整数坑位分摊 |
| `GET` | `/api/quota/revisions` | M6 | 查询策略版本历史审计记录 |
| `POST` | `/api/quota/update` | M6 | 乐观锁 CAS 更新展厅限流与题材权重（陈旧版本返回 HTTP 409） |
| `POST` | `/api/features/pack` | M1 | 观众/临展特征打包与质量标记 |
| `POST` | `/api/ctr/score` | M2 | 预约点击率精排打分、温度缩放与低置信拒识 |
| `POST` | `/api/crowd/arbitrate` | M3 | 展厅实时客流硬裁决与多规则优先级冲突仲裁 |
| `POST` | `/api/rerank` | M1-M8 | 执行完整精排+打散+展期重排+复访疲劳/闭馆余时裁决并落盘 WAL 对账台账 |
| `GET` | `/api/ledgers` | M7 | 查询近期终排对账台账列表 |
| `GET` | `/api/ledgers/<batch_id>` | M7 | 按批次号检索单条终排台账 |

## 容器部署

```bash
docker compose up --build
curl -s http://127.0.0.1:18310/healthz
```

## 文档索引

- 架构、契约与数据字典：[docs/SPEC.md](docs/SPEC.md)
- `docs/ARCHITECTURE.md`：子系统边界、关键工程约束与回归测试索引。
