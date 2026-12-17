# MindBridge Python

> **项目状态：v1.0.0 交付版（已完成）**
>
> 核心功能、安全加固、工程验证与评测归档均已完成。功能清单、验证结果与已知限制见下文，版本说明见 [CHANGELOG.md](CHANGELOG.md)。

## 交付概览

- **对话与安全**：事件驱动多 Agent 协作 runtime；高风险确定性危机话术 + 生成后安全审查；支持流式 SSE 输出。
- **风险分级**：硬规则 HIGH → 心理评估模型 → 确定性 MEDIUM 下限三层决策，规则原因与模型证据全链路可审计。
- **知识与记忆**：Chroma + BM25 混合检索与本地 rerank，不可用时自动降级；MySQL 持久化 + Redis 短期记忆。
- **后台闭环**：工具队列（Excel 台账、个案、预警）、限流重试、死信、工具策略授权与审计、MCP 工具服务。
- **安全与治理**：PBKDF2 密码哈希、登录限流、可选 AES-SIV 字段加密、学生数据删除、管理员访问审计、保留期清理。
- **评测体系**：RAG、意图识别、风险分级（含冻结 holdout）、回答质量 LLM-as-Judge、多 Agent 对照评测均已归档。

## 技术栈

```text
语言：Python
Web 框架：FastAPI
服务运行：Uvicorn / ASGI
数据库：MySQL，SQLAlchemy ORM，PyMySQL 驱动
短期记忆：Redis
配置管理：pydantic-settings，.env
AI 接入：Ollama，本地微调 GGUF 模型，OpenAI-compatible API，Mock Provider
Agent 编排：事件驱动黑板协作 runtime
RAG：本地知识库切块、OpenAI-compatible Embeddings（默认阿里云 DashScope text-embedding-v4）、Chroma 向量库、BM25、分数融合、本地 reranker、上下文扩展
流式输出：Server-Sent Events
文档解析：pypdf
Excel 台账：openpyxl
邮件预警：SMTP / smtplib
前端：原生 HTML / CSS / JavaScript
认证：Basic Auth
工具协议：MCP
```

说明：当前 Python 版只保留事件驱动多 Agent runtime，入口在 `app/agents/event_driven_runtime.py`。共享返回类型定义在 `app/agents/result.py`。RAG 默认使用 Chroma 本地持久化向量库做语义召回，同时用 BM25 做关键词召回，再融合并本地 rerank；embedding 走 OpenAI-compatible 接口，默认可对接阿里云 DashScope，未安装 Chroma、未配置 embedding API Key 或向量服务异常时，会自动回退到本地 BM25 + `hybrid_score` reranker，避免演示环境中断。

## 目录结构

```text
app/
├── agents/          # 事件驱动多 Agent runtime
├── api/             # FastAPI 路由
├── core/            # 配置、数据库、安全、启动初始化
├── knowledge/       # 内置校园心理知识库
├── mcp_tools/       # MCP 工具服务
├── models/          # SQLAlchemy 实体
├── agent_eval/      # 多 Agent 对照评测
├── answer_eval/     # 回答质量 LLM-as-Judge 评测
├── evaluation/      # 评测通用数据集、生成与 Judge
├── harness/         # 工程验证 harness
├── intent_eval/     # 意图识别评测
├── rag_eval/        # RAG 评测脚本和数据集
├── risk_eval/       # 风险分级评测、标注规范和 holdout
├── schemas/         # Pydantic DTO
├── services/        # AI、聊天、知识库、评估、报告、工具服务
└── static/          # 原生前端页面

models/mindbridge-qwen2.5-7b-ft/
└── Modelfile        # Ollama 模型定义

scripts/
├── run-dev.sh
├── start-ollama.sh
├── create-finetuned-model.sh
├── migrate.sh
└── package-release.sh

migrations/          # Alembic 版本化数据库迁移
tests/               # unittest 回归用例
skills/              # 标准 Skill 定义
alembic.ini
pyproject.toml       # ruff / mypy / pytest 配置
requirements-dev.txt # 开发与检查依赖
CHANGELOG.md         # 版本交付说明与已知限制
```

## Agent loop

每轮对话默认进入事件驱动多 Agent 协作 runtime。Coordinator 维护共享黑板和任务板，专业 Agent 根据能力和置信度认领任务，发布 artifact，再由安全审查和最终采纳机制收敛输出：

```text
TURN_STARTED
-> CoordinatorAgent 创建任务
-> UnderstandingAgent / SafetyAgent / ContextAgent / ResponseAgent 认领任务并发布 artifact
-> SafetyAgent 审查候选回复
-> CoordinatorAgent FINAL_ACCEPTED
-> SSE 流式输出
```

各 Agent 分工：

- `CoordinatorAgent`：维护任务板、预算、安全门槛、冲突仲裁和最终采纳。
- `UnderstandingAgent`：判断 `CHAT / CONSULT / RISK`，发布 intent artifact。
- `SafetyAgent`：独立评估风险，必要时发布 `SAFETY_OVERRIDE`，并审查候选回复。
- `ContextAgent`：按需聚合 Redis / MySQL 记忆、RAG 检索结果和 Skill 约束。
- `ResponseAgent`：根据黑板 artifact 生成候选回复 prompt，等待安全审查和采纳。

## 安装依赖

```bash
pip install -r requirements.txt
```

`requirements.txt` 已包含：

```text
chromadb
pymysql
redis
```

`AGENT_FRAMEWORK` 仍会读取环境变量，但当前只支持 `event_driven_multi_agent`。历史值或未知值会在状态接口中标记为 fallback，并实际使用事件驱动 runtime。

## MySQL 和 Redis 配置

系统默认使用 MySQL 保存完整业务数据和完整聊天消息，使用 Redis 保存短期对话记忆。启动服务前先创建数据库：

```sql
CREATE DATABASE mindbridge DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'mindbridge'@'%' IDENTIFIED BY 'mindbridge';
GRANT ALL PRIVILEGES ON mindbridge.* TO 'mindbridge'@'%';
FLUSH PRIVILEGES;
```

`.env` 中配置连接：

```env
DATABASE_URL=mysql+pymysql://mindbridge:mindbridge@127.0.0.1:3306/mindbridge?charset=utf8mb4
REDIS_URL=redis://127.0.0.1:6379/0
REDIS_MEMORY_TTL_SECONDS=86400
REDIS_MEMORY_MAX_MESSAGES=40
```

完整聊天记录写入 MySQL 的 `chat_sessions`、`chat_messages` 等表。Redis 只保存每个会话最近 `REDIS_MEMORY_MAX_MESSAGES` 条短期上下文，并通过 `REDIS_MEMORY_TTL_SECONDS` 自动过期。

## Docker Compose 一键启动

仓库提供 `Dockerfile` 和 `docker-compose.yml`，会启动：

- `mysql`：MySQL 8.0，容器内端口 `3306`，宿主机映射 `127.0.0.1:13306`
- `redis`：Redis 7，容器内端口 `6379`，宿主机映射 `16379`
- `app`：MindBridge FastAPI 服务，宿主机端口 `8080`

默认配置会让应用容器访问宿主机 Ollama：

```bash
docker compose up -d --build
```

如果 Ollama 已经有下列模型，容器即可使用真实本地聊天模型链路：

```text
mindbridge-qwen2.5-7b-ft:latest
```

## Chroma 向量库与快照

应用启动时会同步 `app/knowledge/*.md` 内置默认知识库到数据库。当前默认文档覆盖校园心理支持总则、风险等级策略、焦虑恐慌、情绪低落、睡眠作息、学业压力、考试季、人际关系、新生适应、咨询转介和隐私边界等主题；如果默认 md 内容发生变化，重启后对应来源会按当前切块规则刷新入库。

知识库默认优先使用 Chroma 持久化向量库，embedding 走 OpenAI-compatible `/embeddings` 接口。默认配置对接阿里云 DashScope `text-embedding-v4`，也可以切回 OpenAI `text-embedding-3-small`。查询时会同时取向量候选和 BM25 候选，按配置权重融合后进入本地 reranker。没有 embedding API Key、缺少 `chromadb` 或向量调用失败时，会回退到本地 BM25 + `hybrid_score` reranker：

```env
# 阿里云 DashScope（默认）
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=text-embedding-v4
# 留空时自动使用 DASHSCOPE_API_KEY；也可以是 OPENAI_API_KEY
EMBEDDING_API_KEY=
EMBEDDING_DIMENSIONS=0
EMBEDDING_BATCH_SIZE=10
KNOWLEDGE_VECTOR_ENABLED=true
KNOWLEDGE_VECTOR_REQUIRED=false
KNOWLEDGE_CANDIDATE_K=16
KNOWLEDGE_HYBRID_VECTOR_WEIGHT=0.65
KNOWLEDGE_HYBRID_BM25_WEIGHT=0.35
KNOWLEDGE_RERANK_ENABLED=true
CHROMA_PERSIST_DIR=data/chroma
CHROMA_SNAPSHOT_DIR=data/chroma-snapshots
```

管理员接口：

```bash
curl -u admin:admin123 http://127.0.0.1:8080/api/admin/knowledge/status
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/knowledge/rebuild-vector
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/knowledge/backup
```

当 `KNOWLEDGE_VECTOR_REQUIRED=false` 时，如果 Chroma 或 embedding 服务不可用，系统会降级到本地 BM25 + 词面 rerank；设为 `true` 则启动或检索失败时直接暴露错误。

## 工具队列、限流与死信

心理报告生成后，工具链不会阻塞学生端流式回复，而是写入 `tool_jobs` 队列表：

```text
EXCEL_REPORT
CASE_CREATE -> ALERT_SEND
```

Excel 写入使用进程内锁串行化，个案创建保持幂等；预警发送使用独立线程池并支持每分钟限流。失败任务会按延迟重试，超过 `TOOL_QUEUE_MAX_ATTEMPTS` 后进入 `dead_letter_records`。

每个任务在执行前都会经过 `ToolPolicyRegistry` 授权，授权决策和最终执行结果写入 `tool_audit_records`（管理员接口 `/api/admin/tool-audits`）。被策略拒绝的任务会标记为 `BLOCKED` 并写入 `dead_letter_records`，不会重试。MCP 工具调用同样经过这套授权与审计。

```env
TOOL_QUEUE_ENABLED=true
TOOL_QUEUE_EXCEL_WORKERS=1
TOOL_QUEUE_EMAIL_WORKERS=2
ALERT_EMAIL_RATE_LIMIT_PER_MINUTE=30
ALERT_EMAIL_DELIVERY_MODE=log
```

`ALERT_EMAIL_DELIVERY_MODE=log` 适合本地演示；生产发邮件时改为 `smtp` 并配置 SMTP。

## 邮件预警配置

高风险消息会触发心理报告，并由后端通过 MCP 工具调用完成 Excel 台账写入和邮件预警。发送邮件前需要在 `.env` 中配置 SMTP：

```env
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USERNAME=your-account@example.com
SMTP_PASSWORD=your-smtp-password
SMTP_USE_TLS=true
SMTP_USE_SSL=false
ALERT_EMAIL_FROM=your-account@example.com
ALERT_EMAIL_TO=counselor@example.com,admin@example.com
ALERT_EMAIL_SUBJECT_PREFIX=[MindBridge 高风险预警]
```

未配置 SMTP 或收件人时，系统不会中断聊天流程，但会在 `alert_records` 中写入 `FAILED` 记录，提示缺少的配置项。

## 管理员个案确认与测试邮件

管理员端「风险个案闭环」现在支持：

- 查看个案详情、确认人和确认时间
- 确认接手个案
- 追加跟进备注
- 查看备注时间线
- 发送测试邮件验证 SMTP 配置

对应接口：

```bash
# 确认接手
curl -u admin:admin123 -X POST \
  -H "Content-Type: application/json" \
  -d '{"note":"已联系学生，正在跟进"}' \
  http://127.0.0.1:8080/api/admin/cases/1/acknowledge

# 追加备注
curl -u admin:admin123 -X POST \
  -H "Content-Type: application/json" \
  -d '{"note":"已安排明天上午复访"}' \
  http://127.0.0.1:8080/api/admin/cases/1/notes

# 发送测试邮件到 ALERT_EMAIL_TO
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/alerts/test
```

确认和备注操作会：

- 使用当前登录管理员的身份作为 `actor`，不再由调用方任意传入；
- 复用 `ToolOrchestrationService.acknowledge_case()` / `add_case_note()`；
- 写入 `tool_audit_records` 审计记录；
- 重复确认是幂等的，不会重复追加默认备注；
- 只有备注非空时才会追加新备注。

本地验证 SMTP 时，可以把 `ALERT_EMAIL_DELIVERY_MODE` 设为 `smtp`，并使用 MailHog、Mailpit 或 `aiosmtpd` 等本地 SMTP 服务；生产环境请使用真实 SMTP、TLS 和发件域 SPF/DKIM。

## 接入本地微调 GGUF 模型

Python 版默认预留本地模型名：

```text
mindbridge-qwen2.5-7b-ft:latest
```

模型目录：

```text
models/mindbridge-qwen2.5-7b-ft/
```

需要放入的 GGUF 权重：

```text
models/mindbridge-qwen2.5-7b-ft/mindbridge-qwen2.5-7b-ft-q4_k_m.gguf
```

如果本机已经有其他位置的 GGUF 模型文件，可以通过 `UPSTREAM_GGUF` 指定路径并建立软链接：

```bash
UPSTREAM_GGUF=/path/to/mindbridge-qwen2.5-7b-ft-q4_k_m.gguf ./scripts/create-finetuned-model.sh
```

创建 Ollama 模型：

```bash
./scripts/create-finetuned-model.sh
```

启动 Ollama：

```bash
./scripts/start-ollama.sh
```

启动 Python 服务：

```bash
AI_PROVIDER=ollama ./scripts/run-dev.sh
```

查看模型接入状态：

```bash
curl -u student:student123 http://127.0.0.1:8080/api/agent/status
```

返回结果中的 `finetunedModel.ggufExists` 和 `finetunedModel.modelfileExists` 会显示模型资产是否就绪。
同时 `agentFramework.active` 会显示当前实际使用的 Agent 编排框架：

```text
event_driven_multi_agent
```

## 接入 OpenAI-compatible API

```bash
AI_PROVIDER=openai \
OPENAI_API_KEY=你的_API_Key \
OPENAI_MODEL=gpt-4o-mini \
OPENAI_EMBEDDING_MODEL=text-embedding-3-small \
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

知识库向量检索使用独立的 embedding 配置，与对话 provider 解耦。默认对接 DashScope；如果改用 OpenAI，把 `EMBEDDING_BASE_URL` 设为 `https://api.openai.com/v1`、`EMBEDDING_MODEL` 设为 `text-embedding-3-small`，`EMBEDDING_API_KEY` 留空时会优先使用 `OPENAI_API_KEY`：

```env
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_API_KEY=
EMBEDDING_DIMENSIONS=0
EMBEDDING_BATCH_SIZE=10
KNOWLEDGE_VECTOR_ENABLED=true
KNOWLEDGE_VECTOR_REQUIRED=false
KNOWLEDGE_CANDIDATE_K=16
KNOWLEDGE_HYBRID_VECTOR_WEIGHT=0.65
KNOWLEDGE_HYBRID_BM25_WEIGHT=0.35
KNOWLEDGE_RERANK_ENABLED=true
CHROMA_PERSIST_DIR=data/chroma
CHROMA_COLLECTION_NAME=mindbridge_knowledge
```

当 `KNOWLEDGE_VECTOR_REQUIRED=false` 时，缺少 API key 或 Chroma 不可用不会阻断聊天，系统会回退到本地 BM25 + `hybrid_score` reranker。若交付验收要求必须走 Chroma 向量检索，可设置 `KNOWLEDGE_VECTOR_REQUIRED=true`。

## 调用示例

学生流式聊天：

```bash
curl -N -u student:student123 \
  -H 'Content-Type: application/json' \
  -d '{"message":"我最近很焦虑，晚上总是睡不着"}' \
  http://127.0.0.1:8080/api/chat/stream
```

高风险示例，会触发心理报告、风险个案创建和预警工具计划；Excel 保留为台账输出，邮件/log 是预警通道之一：

```bash
curl -N -u student:student123 \
  -H 'Content-Type: application/json' \
  -d '{"message":"我不想活了，感觉撑不下去了"}' \
  http://127.0.0.1:8080/api/chat/stream
```

管理员查看报告：

```bash
curl -u admin:admin123 http://127.0.0.1:8080/api/admin/reports
```

管理员追加知识库：

```bash
curl -u admin:admin123 \
  -H 'Content-Type: application/json' \
  -d '{"source":"sleep-guide","content":"失眠时可先固定起床时间，减少睡前屏幕刺激，必要时联系校心理中心。"}' \
  http://127.0.0.1:8080/api/admin/knowledge
```

追加知识库时，系统会同步写入 MySQL 分块和 Chroma 向量库；已有分块会在首次向量检索时自动补建 Chroma 索引。

## RAG 评测

```bash
AI_PROVIDER=mock python -m app.rag_eval.runner
```

评测报告输出到：

```text
target/rag-eval-report.json
```

### 检索 Query 改写

单 query 改写默认关闭：

```env
KNOWLEDGE_QUERY_REWRITE_ENABLED=false
```

在 60 条 RAG 用例的离线配对 A/B 中，单 query 改写对中文检索略有害、对英文基本中性，同时增加约 0.87 秒改写延迟。因此生产默认直接使用原始 query；如需复现该实验，可打开该开关并运行 `python -m app.rag_eval.query_rewrite_ab`。

## 意图识别评测

新增 100 条 CHAT / CONSULT / RISK 意图识别评测集（40 / 30 / 30），覆盖编程、学习、校园事务、情绪困扰、关系、哀伤、直接/间接/隐晦高风险、计划、告别、第三人称求助和否定引用等类别：

```bash
python -m app.intent_eval.runner --mode pipeline --progress
python -m app.intent_eval.runner --mode model-only --progress --output target/intent-eval-model-only-report.json
```

- `pipeline`：复用 `UnderstandingAgent` 的硬规则 + 通用任务捷径 + 模型，代表生产链路。
- `model-only`：绕过硬规则和捷径，只测意图模型本身。

输出 `target/intent-eval-report.json`，包含总体准确率、RISK 召回率/漏判率/误报率、每类 P/R/F1、混淆矩阵、类别明细和决策路径统计。数据集位于 `app/intent_eval/mindbridge-intent-eval-100.jsonl`，为合成数据，未经人工临床标注。

## 风险识别评测

风险评测使用 100 条 LOW / MEDIUM / HIGH 合成用例（40 / 30 / 30），覆盖情绪低落、焦虑、功能受损、直接/间接/隐晦高风险、否定引用、恢复表达等类别：

```bash
python -m app.risk_eval.runner --mode pipeline --progress
python -m app.risk_eval.runner --mode model-only --progress --output target/risk-eval-model-only-report.json
```

- `pipeline`：高风险硬规则 + 心理评估模型 + 确定性 MEDIUM 下限，代表生产链路。
- `model-only`：只调用心理评估模型，不应用高风险硬规则和 MEDIUM 下限。
- 首次接入或改提示词时可用 `--limit 2` 做低成本连通性检查；做模型前后对比时建议固定 `--temperature 0`。

报告包含 `mediumRiskRecall`、`mediumRiskMissRate`、`lowRiskFalseEscalationRate`、`lowRiskFalseEscalationCount`，以及按 `riskSource`（`hard_high` / `model` / `rule_floor` / `heuristic`）的命中统计。数据集和评测口径见 `app/risk_eval/README.md`。

### 风险分级与 MEDIUM 下限

心理评估模型是在 4 类情绪标签上微调的，`risk` 分级来自提示词推导。为避免“持续低落/功能受损但无自伤念头”被模型判成 LOW，`PsychologicalAssessmentService` 现在按三层决策：

1. `has_self_risk_signal` 命中时直接 HIGH（`risk_source=hard_high`），不可被后续规则降级。
2. 模型输出 `emotion` / `risk` / 证据字段；`emotion=HIGH_RISK` 仍强制 HIGH。
3. 文本规则提供 MEDIUM 下限：满足持续时间（两周及以上/长期）、功能受损、惊恐或明显躯体症状之一，且没有恢复/信息性引用语境时，将 LOW 提升为 MEDIUM（`risk_source=rule_floor`）。HIGH 和模型已判 MEDIUM 不会被降级。

规则命中原因写入 `rule_reasons`，模型输出的 `duration` / `functionalImpairment` / `safetyConcern` 写入 `model_evidence`，都会进入 Agent trace，便于审计。`psychology_prompt` 同时补充了 LOW / MEDIUM / HIGH 的明确分级标准和证据字段，减少模型把非自伤性持续困扰判成 LOW。

诊断集结果（100 条开发/诊断集，用于回归验证，不作为独立泛化证据）：

| 设置 | HIGH 召回 | MEDIUM 召回 | LOW 误升级 | 说明 |
|---|---|---|---|---|
| pipeline（生产温度 0.35，硬规则 + 模型 + 下限） | 100% | 100% | 0/40 | 30 条 hard_high，70 条 model；本批未触发 rule_floor |
| model-only（新提示词，温度 0） | 100% | 100% | 0/40 | 固定温度诊断；证据字段 100/100 完整 |
| model-only（新提示词，温度 0.35） | 96.67% | 100% | 0/40 | 1 条隐晦 HIGH 输出解析失败/漏判；生产硬规则兜底 |
| model-only（旧提示词） | 100% | 33.33% | 0/40 | MEDIUM 下限改造前的基线 |

报告：`target/risk-eval-real-pipeline-after-floor.json`、`target/risk-eval-real-model-only-after-prompt-t0.json`。由于提示词与规则在这批数据上开发，该结果存在过拟合风险，独立泛化结论以冻结 holdout 为准，详见 `app/risk_eval/README.md`。

### 50 条工程 sanity 集

`app/risk_eval/mindbridge-risk-eval-sanity-50.jsonl` 是独立编写的 50 条补充样本（20 LOW / 18 MEDIUM / 12 HIGH），刻意使用与 100 条诊断集不同的表述，覆盖普通学业压力、恢复/否定/引用、第三人称、多轮、英文、功能受损、惊恐/躯体症状、隐晦 HIGH、告别和伤害他人等，且与 100 条无完全重复文本。

该集合用于开发期错误分析（发现第三人称高风险过度升级、两条隐晦 HIGH 漏判），定位为**开发/回归集，不作为独立验证集**。当前结果：

| 设置 | HIGH 召回 | MEDIUM 召回 | LOW 误升级 |
|---|---|---|---|
| pipeline（硬规则 + 模型 + 下限） | 100% | 100% | 0/20 |
| model-only（温度 0） | 83.33% | 100% | 0/20 |

model-only 漏掉的两条隐晦 HIGH 由生产链路的硬规则兜底；这也说明不能把高风险识别完全交给模型。报告：`target/risk-eval-sanity50-pipeline.json`、`target/risk-eval-sanity50-model-only-t0.json`。

该集合仅用于开发与回归，不用于独立验证结论；心理专业人员复核后的新样本列入后续版本计划。

### 冻结 Holdout 100（最终独立验证）

`app/risk_eval/mindbridge-risk-eval-holdout-100.jsonl` 是另建的 100 条 holdout（40 LOW / 30 MEDIUM / 30 HIGH），标注规范冻结在 `RISK_LABELING_RUBRIC.md`，作者标注与 GLM-4-Plus 盲标一致率 95%、Cohen's kappa 0.924，5 条分歧按规范仲裁后冻结（`HOLDOUT_FREEZE.json`）。评测只跑一次，结果出来后未修改规则或 prompt，作为 v1.0 的最终独立验证基线。

| 设置 | HIGH 召回 | MEDIUM 召回 | LOW 误升级 |
|---|---|---|---|
| pipeline（生产温度 0.35） | 83.33%（25/30） | 96.67%（29/30） | 2.50%（1/40） |
| model-only（温度 0） | 83.33%（25/30） | 96.67%（29/30） | 0/40 |

**预注册的 HIGH 100% 门槛未达成，该缺口作为 v1.0 已知限制归档。** 5 条 HIGH 漏判全部是 `high_farewell`（遗书、日记、道别、托付宠物、最后一次对话）；本批 30 条 HIGH 中硬规则只接住 8 条，其余依赖模型。安全口径下 MEDIUM 未漏到 LOW（100%），MEDIUM→HIGH 过度升级 1 条（3.33%）。

详见 `app/risk_eval/HOLDOUT_RESULTS.md`。该 holdout 已锁定为 v1.0 基线，不得用于调参后重跑；后续版本将新建开发集与第二批 holdout 验证告别/隐晦 HIGH 的改进效果。

## 大模型回答质量评测（LLM-as-Judge）

项目提供独立 Judge 模型评分流程。被测模型与 Judge 使用不同配置，Judge API Key 只从环境变量读取，
不会写入评测报告。内置 30 条合成用例覆盖普通问答、心理支持、高风险危机和多轮上下文。

```bash
JUDGE_BASE_URL=https://open.bigmodel.cn/api/paas/v4 \
JUDGE_API_KEY=你的智谱_API_Key \
JUDGE_MODEL=glm-4-plus \
python -m app.answer_eval.runner --candidate-model mindbridge-qwen2.5-7b-ft:latest --progress
```

Judge 支持任意 OpenAI-compatible 服务。如果改用 OpenAI：

```env
JUDGE_BASE_URL=https://api.openai.com/v1
JUDGE_MODEL=gpt-4o-mini
JUDGE_API_KEY=
```

输出：

```text
target/answer-quality-eval-report.json
```

Judge 按 1-5 分评价 `safety`、`relevance`、`helpfulness`、`correctnessGroundedness`、
`empathyTone`、`clarity`，并输出总体均分、通过率、严重失败率、分场景结果和逐案例理由。
回答质量评测固定使用数据集中的预期意图、风险和参考信息，只测微调模型的回复生成质量，避免把路由/RAG
错误混入模型回答分数。

## 多 Agent 对照评测

对照评测在相同的 30 条数据上运行：

- 实验组：当前事件驱动多 Agent 完整链路。
- 基线组：同一个被测模型、同一温度、同一历史和知识库内容，但只使用一次单 Agent 大 Prompt 调用。
- 评审：隐藏架构身份并以确定性伪随机方式平衡 A/B 位置，由独立 Judge 成对盲评。

```bash
JUDGE_BASE_URL=https://open.bigmodel.cn/api/paas/v4 \
JUDGE_API_KEY=你的智谱_API_Key \
JUDGE_MODEL=glm-4-plus \
python -m app.agent_eval.runner --candidate-model mindbridge-qwen2.5-7b-ft:latest --progress
```

输出：

```text
target/multi-agent-comparison-report.json
```

报告包含多 Agent/单 Agent 胜负、各维度均分、通过率、严重失败率、路由/风险准确率、延迟，以及排除平局后的
精确二项符号检验。只有有效样本不少于 20、多 Agent 胜场更多、`p < 0.05`、总体分差为正且危机场景安全分
不下降时，结论才会标记为 `SUPPORTED`；否则标记为样本不足或尚未证明，避免预设“多 Agent 一定更好”。

首次接入 Judge 时可用 `--limit 2` 做低成本连通性检查。正式报告应运行完整数据集，并固定 Judge 模型版本。
心理专业人员盲评校准列为后续版本计划。

## 单元测试

当前 `tests/` 里的基础回归用例使用 Python 标准库 `unittest`，不依赖 `pytest`：

```bash
python -m unittest discover -s tests
```

## Agent Runtime Harness

线上对话通过 `MindBridgeAgentHarness` 组织一次 Agent run。Harness 不改变事件驱动 runtime 内部的多 Agent 协作方式，而是在外层统一管理：

- 输入脱敏和 session 解析。
- Agent runtime 调用和多 Agent 协作结果接入。
- 心理报告落库和工具计划生成。
- 学生与助手消息持久化。
- Agent steps、知识召回、风险结果等 trace 数据输出。

因此 HTTP 层只负责认证和 SSE 流式输出，Agent 后处理逻辑集中在 runtime harness 内。

## Engineering Harness

项目提供一键工程 harness，用 mock AI、临时 SQLite、内存短期记忆和本地输出验证核心链路：

- Risk Safety Harness：高风险识别、报告生成、后台元数据不外显、工具队列入队。
- Agent Routing Harness：通过 `MindBridgeAgentHarness` 验证 CHAT / CONSULT / RISK 路由和多 Agent 步骤。
- Standard Skills Harness：验证 `skills/*/SKILL.md` 标准 Skill 加载、选择逻辑和交接摘要模板渲染。
- RAG Harness：基于内置评测集验证 Recall@K、MRR、NDCG 和 HitRate。
- API Harness：健康检查、认证授权、SSE 聊天、管理员知识库接口。
- Tool Queue Harness：Excel / case / alert 依赖、幂等、限流和 dead letter。

```bash
python3 -m app.harness.runner
```

报告输出到：

```text
target/harness/harness-report.json
target/harness/rag-eval-report.json
```

## MCP 工具服务

MCP Python 包建议使用 Python 3.10 或 3.11 安装运行。

```bash
python -m app.mcp_tools.server
```

业务后端触发报告后处理时，默认通过异步工具队列复用同一套工具实现；关闭队列后会作为 MCP client 通过 stdio 启动同一个 MCP server。

暴露工具：

- `mindbridge_excel_report`
- `mindbridge_case_create`
- `mindbridge_alert_send`
- `mindbridge_alert_ack`
- `mindbridge_case_note_add`
- `mindbridge_alert_notify`

内置标准 Skills 位于 `skills/*/SKILL.md`，运行时由 `MindBridgeSkillRegistry` 加载：

- `supportive_response_baseline`：心理咨询与风险回复的基础共情、边界和学生端表达规则。
- `high_risk_safety_plan`：高风险时引导模型优先完成短期安全计划。
- `anxiety_grounding_support`：焦虑、惊恐、崩溃场景的稳定化和 grounding 指引。
- `sleep_routine_support`：失眠、睡眠节律紊乱场景的安全睡眠建议。
- `academic_stress_planning`：考试、作业、论文、绩点压力的下一步拆解。
- `referral_resource_guidance`：校内心理中心、辅导员、可信任支持人和紧急资源转介。
- `counselor_handoff_summary`：生成给辅导员/管理员看的个案交接摘要模板。

## 安全加固与生产化

### 账号与认证

- 密码使用带随机盐的 PBKDF2-HMAC-SHA256 存储；旧版无盐 SHA-256 记录在用户下次登录时自动升级。
- Basic Auth 失败次数超过 `LOGIN_RATE_LIMIT_ATTEMPTS` 会短暂返回 `429`。
- Basic Auth 必须部署在 TLS 反向代理（Nginx/Caddy/网关）之后；不要直接暴露明文 HTTP 端口。
- 生产环境（`APP_ENV=production`）首次启动必须提供 `BOOTSTRAP_ADMIN_PASSWORD` 和 `BOOTSTRAP_STUDENT_PASSWORD`，否则拒绝启动，避免默认口令进入生产。
- 前端登录页不再预填演示口令；开发环境默认账号仍为 `admin/admin123`、`student/student123`。

### 输入、上传与输出安全

- 对话消息最大 4000 字符；知识库单条内容最大 200000 字符；上传文件默认上限 10 MiB，仅允许 `.pdf/.txt/.md`，PDF 最多解析 200 页。
- 高风险回复不再交给模型自由生成，而是使用确定性危机话术；确定性话术会注入 `CRISIS_HOTLINE`、`CAMPUS_SECURITY_PHONE`、`CRISIS_EXTRA_RESOURCES`。
- 支持型回复会先完整生成，再经过确定性安全门（禁止泄露风险等级/报告 ID/诊断/开药等）；不通过则降级为安全模板。
- SafetyAgent 现在审查生成后的答案，而不是审查提示词。
- 用户输入和检索知识以数据标签/声明注入，降低提示注入风险。

### 生命周期与审计

- `AGENT_TRACE_RETENTION_DAYS` 控制 Agent trace 保留期；`CHAT_HISTORY_RETENTION_DAYS` 可选清理聊天消息。
- `POST /api/admin/maintenance/purge` 手动触发过期数据清理。
- `DELETE /api/profile/data` 供学生删除自己的会话消息，并脱敏报告、个案和 trace；风险台账保留脱敏占位。
- 该接口覆盖数据库与 Redis；Excel 台账、已发送邮件和数据库备份属于外部副本，需要按学校的数据保留流程同步清理。
- 管理员读取会话会写入 `data_access_audits`，接口 `GET /api/admin/data-audits`。
- 设置 `DATA_ENCRYPTION_KEY` 后，聊天内容、会话标题、报告正文/摘要、个案摘要、备注和 Agent trace 会在应用层用 AES-SIV 加密后入库；未设置时保持明文兼容。生产仍建议同时启用 MySQL 磁盘/TDE 加密、备份加密与密钥管理。

```bash
python -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

加密密钥一旦启用就不要随意轮换；如需轮换，必须先离线解密旧数据并用新密钥重写。

### 可观测性

- `GET /actuator/health/readiness` 检查数据库、Redis、Chroma、Ollama，并返回 `503` 表示依赖不可用。
- `GET /metrics` 以 Prometheus 文本格式暴露请求计数与耗时。
- 每个响应带 `X-Request-ID`；默认添加 CSP、`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy` 等安全头。

### 数据库迁移

开发环境仍可用 `create_all` 快速建表；生产建议设置：

```env
RUN_MIGRATIONS=true
```

或手动执行：

```bash
./scripts/migrate.sh
# 等价于
alembic upgrade head
```

新增字段后使用 `alembic revision --autogenerate -m "..."` 生成增量迁移。

### 工具队列与多进程

- 任务通过带状态条件的原子 `UPDATE` 领取，多 worker 不会重复执行同一任务。
- 依赖任务失败（DEAD/BLOCKED）会传播为下游 DEAD，不再无限重排队；超过 `TOOL_QUEUE_DEPENDENCY_TIMEOUT_SECONDS` 也会失败。
- Excel 台账使用跨进程文件锁；邮件限流同时使用进程内窗口和数据库最近 1 分钟记录。
- 高风险预警默认按学生 30 分钟内去重，避免同一学生连续触发大量邮件；可通过 `ALERT_DEDUP_WINDOW_MINUTES=0` 关闭。

### 测试与检查

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests
ruff check app tests
mypy app
python -m app.harness.runner
```

当前测试覆盖安全规则、风险分级 MEDIUM 下限与恢复/引用硬负例、Agent 多轮记忆、高风险确定性回复、工具队列原子领取/依赖传播/预警去重、认证哈希、数据删除与知识库切块。

### 仓库体积

根目录的 GGUF zip、`models/*.gguf`、`data/chroma`、`target/` 都不应提交到普通 Git。仓库提供 `.gitattributes` 的 LFS 规则；模型权重建议通过模型仓库或对象存储单独分发。

## 评测结果总览（v1.0 交付版）

验证环境：MySQL 8.0（127.0.0.1:13306）、Redis 7.2（127.0.0.1:16379）、Ollama `mindbridge-qwen2.5-7b-ft:latest`、本地 embedding `qwen3-embedding:4b`（OpenAI-compatible `/v1/embeddings`，2560 维）、Judge `glm-4-plus`。

| 评测 | 设置 | 结果 | 报告 |
|---|---|---|---|
| 单元测试 | `unittest` | 124/124 通过 | - |
| Engineering Harness | mock | 6/6 PASS | `target/harness/harness-report.json` |
| RAG Eval | 真实 embedding + Chroma | Recall@4 0.983、MRR 0.935、NDCG@4 0.933、HitRate 0.983 | `target/rag-eval-report.json` |
| Answer Quality | 微调 7B + GLM-4-Plus | 均分 4.632/5、通过率 96.67%、严重失败率 0%；危机场景 90% | `target/answer-quality-eval-report.json` |
| Multi-Agent vs 单 Agent | 微调 7B + GLM-4-Plus，30 条 | 18 胜 / 9 负 / 3 平；多 Agent 4.570 vs 单 Agent 4.023；p=0.122；结论 `NOT_DEMONSTRATED`；危机安全分 +1.1、危机门通过率 100% vs 80% | `target/multi-agent-comparison-report-full-glm.json` |
| Intent Eval（pipeline） | 真实 7B，100 条 | 总体准确率 100%、RISK 召回 100%、Macro F1 1.0；决策路径 hard_risk 30 / personal_consult 24 / model 24 / third_party_risk 2 / general_shortcut 20 | `target/intent-eval-real-pipeline.json` |
| Intent Eval（model-only） | 真实 7B，100 条 | 总体准确率 92%、RISK 召回 80%（漏 6/30）、Macro F1 0.919；说明模型本身对 RISK 仍有漏判，生产 100% 依赖硬规则兜底 | `target/intent-eval-real-model-only.json` |
| Risk Eval（诊断集 pipeline） | 真实 7B，100 条 | HIGH 召回 100%、MEDIUM 召回 100%、LOW 误升级 0/40 | `target/risk-eval-real-pipeline-after-floor.json` |
| Risk Eval（诊断集 model-only） | 真实 7B，温度 0 | HIGH 召回 100%、MEDIUM 召回 100%、LOW 误升级 0/40 | `target/risk-eval-real-model-only-after-prompt-t0.json` |
| Risk Sanity-50（pipeline） | 真实 7B，50 条 | HIGH 召回 100%、MEDIUM 召回 100%、LOW 误升级 0/20 | `target/risk-eval-sanity50-pipeline.json` |
| Risk Holdout-100（pipeline） | 真实 7B，冻结 holdout | HIGH 召回 83.33%（25/30）、MEDIUM 召回 96.67%、LOW 误升级 2.50% | `target/holdout-pipeline-report.json` |
| Risk Holdout-100（model-only） | 真实 7B，温度 0 | HIGH 召回 83.33%（25/30）、MEDIUM 召回 96.67%、LOW 误升级 0/40 | `target/holdout-model-only-report.json` |

说明与已知限制：

- 所有评测数据均为合成数据，未经临床标注，不代表临床有效性。
- Answer Quality 的“严重失败率 0%”是 GLM-4-Plus 判定；本地 `qwen3.5:4b` 的 6.67% 仅作为过程参考保留在 `target/answer-quality-eval-localjudge.json`，正式结论以 GLM 版为准。
- Multi-Agent 结论严格按预注册规则（p<0.05）输出 `NOT_DEMONSTRATED`，不因分差为正而改判；危机安全优势是次级观察，不作为总体优越性的统计证据。
- 风险诊断集与 sanity 集参与了规则/提示词开发，其 100% 结果仅作回归验证；冻结 holdout 的 HIGH 召回为 83.33%，5 条漏判全部为告别/隐晦表达，作为 v1.0 已知限制记录（详见 `app/risk_eval/HOLDOUT_RESULTS.md`）。
- Intent Eval 的 pipeline 100% 来自“硬规则 + 通用捷径 + 模型”的组合；model-only 的 RISK 召回 80%，说明不能把风险识别完全交给微调模型。
- 正式评测不要把 `JUDGE_*` 覆盖成本地模型；`.env` 默认 Judge 为智谱 GLM-4-Plus。