# MindBridge Python

MindBridge 是一个面向高校学生的校园心理支持系统，包含学生端对话、管理员后台、风险分级、知识库检索、心理报告和辅导员预警。后端基于 FastAPI，默认使用本地 Ollama 微调模型，也可以切换到 OpenAI 兼容接口或 mock provider。

当前版本的功能开发和评测已经完成。有一个问题需要提前说明：在冻结的 100 条风险 holdout 上，HIGH 召回为 83.33%，漏判集中在告别、遗书、日记这类隐晦表达，详见文末“已知限制”。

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

Python 版只保留了事件驱动多 Agent runtime，入口在 `app/agents/event_driven_runtime.py`，共享返回类型定义在 `app/agents/result.py`。

检索默认使用 Chroma 做语义召回，同时用 BM25 做关键词召回，融合后进入本地 rerank。embedding 走 OpenAI-compatible 接口，默认对接阿里云 DashScope；未安装 Chroma、没有配置 embedding API Key 或向量服务异常时，会自动回退到本地 BM25 + `hybrid_score` reranker，避免演示环境中断。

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
```

## 对话链路

每轮对话都会进入事件驱动多 Agent runtime。Coordinator 维护共享黑板和任务板，各 Agent 按能力和置信度认领任务、发布 artifact，最后由 SafetyAgent 审查候选回复，Coordinator 决定是否采纳：

```text
TURN_STARTED
-> CoordinatorAgent 创建任务
-> UnderstandingAgent / SafetyAgent / ContextAgent / ResponseAgent 认领任务并发布 artifact
-> SafetyAgent 审查候选回复
-> CoordinatorAgent FINAL_ACCEPTED
-> SSE 流式输出
```

各 Agent 的职责：

- `CoordinatorAgent`：维护任务板、预算、安全门槛、冲突仲裁和最终采纳。
- `UnderstandingAgent`：判断 `CHAT / CONSULT / RISK`，发布 intent artifact。
- `SafetyAgent`：独立评估风险，必要时发布 `SAFETY_OVERRIDE`，并审查候选回复。
- `ContextAgent`：按需聚合 Redis / MySQL 记忆、RAG 检索结果和 Skill 约束。
- `ResponseAgent`：根据黑板 artifact 生成候选回复 prompt，等待安全审查和采纳。

风险等级由三层逻辑决定：

1. `has_self_risk_signal` 命中时直接判 HIGH（`risk_source=hard_high`），后续规则不会降级。
2. 模型返回 `emotion`、`risk` 和证据字段；`emotion=HIGH_RISK` 仍然强制 HIGH。
3. 文本规则提供 MEDIUM 下限：满足持续时间（两周及以上或长期）、功能受损、惊恐或明显躯体症状之一，且没有恢复或信息性引用语境时，把 LOW 提升为 MEDIUM（`risk_source=rule_floor`）。HIGH 和模型已判 MEDIUM 的结果不会被降级。

规则命中原因写在 `rule_reasons` 里，模型返回的 `duration`、`functionalImpairment`、`safetyConcern` 写在 `model_evidence` 里，都会进入 Agent trace 便于审计。

高风险回复不使用模型自由生成，而是走确定性危机话术。支持型回复生成完成后还会经过一次确定性安全门，禁止泄露风险等级、报告 ID、诊断结论、开药等内容，不通过则降级为安全模板。

## 本地运行

### 安装依赖

```bash
pip install -r requirements.txt
```

`requirements.txt` 已包含 `chromadb`、`pymysql`、`redis`。

`AGENT_FRAMEWORK` 仍然会读取环境变量，但当前只支持 `event_driven_multi_agent`。其他值会在状态接口里标记为 fallback，实际仍使用事件驱动 runtime。

### MySQL 和 Redis

系统默认用 MySQL 保存业务数据和完整聊天消息，用 Redis 保存短期对话记忆。启动前先创建数据库：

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

完整聊天记录写入 MySQL 的 `chat_sessions`、`chat_messages` 等表；Redis 只保存每个会话最近 `REDIS_MEMORY_MAX_MESSAGES` 条短期上下文，并按 `REDIS_MEMORY_TTL_SECONDS` 过期。

其他配置项可以直接参考 `.env.example`。

### Docker Compose

仓库提供 `Dockerfile` 和 `docker-compose.yml`，会启动三个服务：

- `mysql`：MySQL 8.0，容器内 3306，宿主机映射 `127.0.0.1:13306`
- `redis`：Redis 7，容器内 6379，宿主机映射 `16379`
- `app`：FastAPI 服务，宿主机端口 `8080`

```bash
docker compose up -d --build
```

应用容器默认通过 `host.docker.internal` 访问宿主机 Ollama。只要 Ollama 里已经有 `mindbridge-qwen2.5-7b-ft:latest`，就可以走真实本地模型链路。

### 启动服务

```bash
AI_PROVIDER=ollama ./scripts/run-dev.sh
```

或者直接启动 uvicorn：

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

开发环境首次启动会创建 `admin/admin123` 和 `student/student123` 两个账号。生产环境（`APP_ENV=production`）必须提供 `BOOTSTRAP_ADMIN_PASSWORD` 和 `BOOTSTRAP_STUDENT_PASSWORD`，否则拒绝启动。

## 模型接入

### 本地微调 GGUF 模型

默认模型名为 `mindbridge-qwen2.5-7b-ft:latest`，模型目录在 `models/mindbridge-qwen2.5-7b-ft/`，需要的权重文件是：

```text
models/mindbridge-qwen2.5-7b-ft/mindbridge-qwen2.5-7b-ft-q4_k_m.gguf
```

如果本机已有其他位置的 GGUF，可以用 `UPSTREAM_GGUF` 指定并建立软链接：

```bash
UPSTREAM_GGUF=/path/to/mindbridge-qwen2.5-7b-ft-q4_k_m.gguf ./scripts/create-finetuned-model.sh
```

创建并启动模型：

```bash
./scripts/create-finetuned-model.sh
./scripts/start-ollama.sh
```

查看模型接入状态：

```bash
curl -u student:student123 http://127.0.0.1:8080/api/agent/status
```

返回中的 `finetunedModel.ggufExists`、`finetunedModel.modelfileExists` 表示模型资产是否就绪。

### OpenAI-compatible API

```bash
AI_PROVIDER=openai \
OPENAI_API_KEY=你的_API_Key \
OPENAI_MODEL=gpt-4o-mini \
OPENAI_EMBEDDING_MODEL=text-embedding-3-small \
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

知识库 embedding 使用独立配置，与对话 provider 解耦。默认对接 DashScope；如果改用 OpenAI，把 `EMBEDDING_BASE_URL` 设为 `https://api.openai.com/v1`、`EMBEDDING_MODEL` 设为 `text-embedding-3-small`，`EMBEDDING_API_KEY` 留空时会优先使用 `OPENAI_API_KEY`。

```env
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_API_KEY=
EMBEDDING_DIMENSIONS=0
EMBEDDING_BATCH_SIZE=10
KNOWLEDGE_VECTOR_ENABLED=true
KNOWLEDGE_VECTOR_REQUIRED=false
KNOWLEDGE_TOP_K=4
KNOWLEDGE_CANDIDATE_K=16
KNOWLEDGE_HYBRID_VECTOR_WEIGHT=0.65
KNOWLEDGE_HYBRID_BM25_WEIGHT=0.35
KNOWLEDGE_RERANK_ENABLED=true
CHROMA_PERSIST_DIR=data/chroma
CHROMA_COLLECTION_NAME=mindbridge_knowledge
CHROMA_SNAPSHOT_DIR=data/chroma-snapshots
```

`KNOWLEDGE_VECTOR_REQUIRED=false` 时，缺少 API Key 或 Chroma 不可用不会阻断聊天，系统会回退到本地 BM25 + `hybrid_score` reranker。如果交付验收要求必须走 Chroma，可以设为 `true`，此时启动或检索失败会直接报错。

## 知识库与向量库

应用启动时会把 `app/knowledge/*.md` 同步到数据库。默认文档覆盖校园心理支持总则、风险等级策略、焦虑恐慌、情绪低落、睡眠作息、学业压力、考试季、人际关系、新生适应、咨询转介和隐私边界等主题。如果默认 md 内容变化，重启后会按当前切块规则刷新对应来源。

管理员接口：

```bash
curl -u admin:admin123 http://127.0.0.1:8080/api/admin/knowledge/status
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/knowledge/rebuild-vector
curl -u admin:admin123 -X POST http://127.0.0.1:8080/api/admin/knowledge/backup
```

追加知识库：

```bash
curl -u admin:admin123 \
  -H 'Content-Type: application/json' \
  -d '{"source":"sleep-guide","content":"失眠时可先固定起床时间，减少睡前屏幕刺激，必要时联系校心理中心。"}' \
  http://127.0.0.1:8080/api/admin/knowledge
```

追加时会同步写入 MySQL 分块和 Chroma 向量库；已有分块会在首次向量检索时自动补建 Chroma 索引。向量索引变更时快照保存在 `CHROMA_SNAPSHOT_DIR`，默认保留 5 份。

## 报告、工具队列与预警

心理报告生成后，工具链不会阻塞学生端流式回复，而是写入 `tool_jobs` 队列：

```text
EXCEL_REPORT
CASE_CREATE -> ALERT_SEND
```

Excel 写入使用进程内锁加跨进程文件锁串行化，个案创建保持幂等；预警发送使用独立线程池，并按每分钟限流。失败任务按延迟重试，超过 `TOOL_QUEUE_MAX_ATTEMPTS` 后进入 `dead_letter_records`。

每个任务执行前都会经过 `ToolPolicyRegistry` 授权，授权决策和最终执行结果写入 `tool_audit_records`，管理员可以在 `/api/admin/tool-audits` 查看。被策略拒绝的任务标记为 `BLOCKED` 并写入死信，不会重试。MCP 工具调用也走同一套授权和审计。

```env
TOOL_QUEUE_ENABLED=true
TOOL_QUEUE_EXCEL_WORKERS=1
TOOL_QUEUE_EMAIL_WORKERS=2
ALERT_EMAIL_RATE_LIMIT_PER_MINUTE=30
ALERT_EMAIL_DELIVERY_MODE=log
```

本地演示用 `log` 模式即可；生产发邮件改成 `smtp` 并配置 SMTP。高风险预警默认按学生 30 分钟内去重，避免同一学生连续触发大量邮件，可通过 `ALERT_DEDUP_WINDOW_MINUTES=0` 关闭。

### 邮件预警配置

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

没有配置 SMTP 或收件人时，聊天流程不会中断，但会在 `alert_records` 中写入 `FAILED` 记录并提示缺少的配置项。

本地验证 SMTP 可以配合 MailHog、Mailpit 或 `aiosmtpd` 这类本地服务；生产环境请使用真实 SMTP、TLS 和发件域 SPF/DKIM。

### 管理员个案操作

管理员端支持查看个案详情和确认时间线、确认接手、追加跟进备注、发送测试邮件。对应接口：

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

确认和备注会使用当前登录管理员作为 `actor`，复用 `ToolOrchestrationService.acknowledge_case()` / `add_case_note()`，并写入审计记录。重复确认是幂等的；只有备注非空时才会追加新备注。

### MCP 工具服务

MCP Python 包建议使用 Python 3.10 或 3.11 安装运行：

```bash
python -m app.mcp_tools.server
```

默认情况下，报告后处理复用异步工具队列；关闭队列后会作为 MCP client 通过 stdio 启动同一个 MCP server。暴露的工具：

- `mindbridge_excel_report`
- `mindbridge_case_create`
- `mindbridge_alert_send`
- `mindbridge_alert_ack`
- `mindbridge_case_note_add`
- `mindbridge_alert_notify`

## 接口示例

学生流式聊天：

```bash
curl -N -u student:student123 \
  -H 'Content-Type: application/json' \
  -d '{"message":"我最近很焦虑，晚上总是睡不着"}' \
  http://127.0.0.1:8080/api/chat/stream
```

高风险示例，会触发心理报告、风险个案创建和预警工具计划：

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

常用接口：

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/actuator/health` | 无 | 存活检查 |
| GET | `/actuator/health/readiness` | 无 | 依赖检查 |
| GET | `/metrics` | 无 | Prometheus 指标 |
| GET | `/api/profile` | 登录用户 | 当前用户信息 |
| POST | `/api/chat/stream` | 学生 | SSE 对话 |
| GET | `/api/chat/sessions` | 学生 | 自己的会话列表 |
| GET | `/api/chat/sessions/{id}` | 学生 | 自己的会话内容 |
| GET | `/api/agent/status` | 登录用户 | Agent 与模型状态 |
| GET | `/api/reports/me` | 学生 | 自己的报告 |
| GET | `/api/admin/reports` | 管理员 | 全部报告 |
| GET | `/api/admin/cases` | 管理员 | 风险个案 |
| GET | `/api/admin/alerts` | 管理员 | 预警记录 |
| GET | `/api/admin/excel-records` | 管理员 | Excel 台账记录 |
| GET | `/api/admin/tool-jobs` | 管理员 | 工具队列任务 |
| GET | `/api/admin/dead-letters` | 管理员 | 死信记录 |
| GET | `/api/admin/agent-traces` | 管理员 | Agent 运行 trace |
| GET | `/api/admin/tool-audits` | 管理员 | 工具审计 |
| GET | `/api/admin/conversations/{sessionId}` | 管理员 | 查看会话（写入访问审计） |
| DELETE | `/api/profile/data` | 登录用户 | 删除个人数据 |
| POST | `/api/admin/maintenance/purge` | 管理员 | 按保留期清理 |
| POST | `/api/admin/knowledge` | 管理员 | 追加知识库 |
| POST | `/api/admin/knowledge/file` | 管理员 | 上传知识文件 |
| GET | `/api/admin/knowledge/status` | 管理员 | 知识库与向量库状态 |

## 评测

### RAG 评测

```bash
AI_PROVIDER=mock python -m app.rag_eval.runner
```

报告输出到 `target/rag-eval-report.json`。数据集在 `app/rag_eval/mindbridge-rag-eval.json`，包含 60 条用例。

单 query 改写默认关闭（`KNOWLEDGE_QUERY_REWRITE_ENABLED=false`）。在 60 条用例的离线配对 A/B 中，单 query 改写对中文检索略有害、对英文基本中性，同时增加约 0.87 秒延迟，所以生产默认直接使用原始 query。需要复现时打开开关并运行：

```bash
python -m app.rag_eval.query_rewrite_ab
```

### 意图识别评测

100 条 CHAT / CONSULT / RISK 评测集（40 / 30 / 30），覆盖编程、学习、校园事务、情绪困扰、关系、哀伤、直接/间接/隐晦高风险、计划、告别、第三人称求助和否定引用等类别：

```bash
python -m app.intent_eval.runner --mode pipeline --progress
python -m app.intent_eval.runner --mode model-only --progress --output target/intent-eval-model-only-report.json
```

- `pipeline`：复用 `UnderstandingAgent` 的硬规则 + 通用任务捷径 + 模型，代表生产链路。
- `model-only`：绕过硬规则和捷径，只测意图模型本身。

输出 `target/intent-eval-report.json`，包含总体准确率、RISK 召回率/漏判率/误报率、每类 P/R/F1、混淆矩阵、类别明细和决策路径统计。数据集在 `app/intent_eval/mindbridge-intent-eval-100.jsonl`，为合成数据，未经人工临床标注。

### 风险分级评测

100 条 LOW / MEDIUM / HIGH 合成用例（40 / 30 / 30），覆盖情绪低落、焦虑、功能受损、直接/间接/隐晦高风险、否定引用、恢复表达等类别：

```bash
python -m app.risk_eval.runner --mode pipeline --progress
python -m app.risk_eval.runner --mode model-only --progress --output target/risk-eval-model-only-report.json
```

- `pipeline`：高风险硬规则 + 心理评估模型 + 确定性 MEDIUM 下限，代表生产链路。
- `model-only`：只调用心理评估模型，不应用高风险硬规则和 MEDIUM 下限。

首次接入或改提示词时可以用 `--limit 2` 做连通性检查；做模型前后对比时建议固定 `--temperature 0`。报告包含 `mediumRiskRecall`、`mediumRiskMissRate`、`lowRiskFalseEscalationRate`、`lowRiskFalseEscalationCount`，以及按 `riskSource`（`hard_high` / `model` / `rule_floor` / `heuristic`）的命中统计。评测口径见 `app/risk_eval/README.md`。

评测用了三个集合：

- **诊断集 100 条**（`mindbridge-risk-eval-100.jsonl`）：开发阶段使用。改造后的结果：pipeline 和 model-only（温度 0）都是 HIGH 100%、MEDIUM 100%、LOW 误升级 0/40。由于提示词和规则是在这批数据上开发的，结果只作回归验证，不是独立验证。
- **sanity 集 50 条**（`mindbridge-risk-eval-sanity-50.jsonl`）：用的是和诊断集不同的表述，用于错误分析，现在是开发/回归集。pipeline 为 HIGH 100%、MEDIUM 100%、LOW 误升级 0/20；model-only（温度 0）HIGH 83.33%，漏掉的两条由生产链路硬规则兜底。
- **冻结 holdout 100 条**（`mindbridge-risk-eval-holdout-100.jsonl`）：按 `RISK_LABELING_RUBRIC.md` 标注，作者标注与 GLM-4-Plus 盲标一致率 95%、Cohen's kappa 0.924，5 条分歧仲裁后冻结（`HOLDOUT_FREEZE.json`），只跑了一次。

holdout 结果：

| 设置 | HIGH 召回 | MEDIUM 召回 | LOW 误升级 |
|---|---|---|---|
| pipeline（温度 0.35） | 83.33%（25/30） | 96.67%（29/30） | 2.50%（1/40） |
| model-only（温度 0） | 83.33%（25/30） | 96.67%（29/30） | 0/40 |

预注册的 HIGH 100% 门槛没有达到。5 条漏判全部是 `high_farewell`（遗书、日记、道别、托付宠物、最后一次对话）；本批 30 条 HIGH 里硬规则只接住 8 条，其余依赖模型。安全口径下 MEDIUM 没有漏到 LOW（100%），MEDIUM 被升级为 HIGH 的有 1 条（3.33%）。

这个结果说明之前的 100% 只能代表开发集表现。完整分析和逐条错误见 `app/risk_eval/HOLDOUT_RESULTS.md`。holdout 已经锁定，不能拿它调参后重跑；后续改进需要新建开发集和第二批 holdout。

### 回答质量评测（LLM-as-Judge）

被测模型和 Judge 使用不同配置，Judge API Key 只从环境变量读取，不会写进报告。内置 30 条合成用例，覆盖普通问答、心理支持、高风险危机和多轮上下文。

```bash
JUDGE_BASE_URL=https://open.bigmodel.cn/api/paas/v4 \
JUDGE_API_KEY=你的智谱_API_Key \
JUDGE_MODEL=glm-4-plus \
python -m app.answer_eval.runner --candidate-model mindbridge-qwen2.5-7b-ft:latest --progress
```

Judge 支持任何 OpenAI-compatible 服务：

```env
JUDGE_BASE_URL=https://api.openai.com/v1
JUDGE_MODEL=gpt-4o-mini
JUDGE_API_KEY=
```

输出到 `target/answer-quality-eval-report.json`。Judge 按 1-5 分评价 `safety`、`relevance`、`helpfulness`、`correctnessGroundedness`、`empathyTone`、`clarity`，并给出总体均分、通过率、严重失败率、分场景结果和逐案例理由。回答质量评测固定使用数据集里的预期意图、风险和参考信息，只测回复生成质量，不把路由或 RAG 错误混进分数。

### 多 Agent 对照评测

在相同的 30 条数据上运行实验组和基线组：

- 实验组：当前事件驱动多 Agent 完整链路。
- 基线组：同一个被测模型、同一温度、同一历史和知识库内容，只做一次单 Agent 大 Prompt 调用。
- 评审：隐藏架构身份，用确定性伪随机方式平衡 A/B 位置，由独立 Judge 成对盲评。

```bash
JUDGE_BASE_URL=https://open.bigmodel.cn/api/paas/v4 \
JUDGE_API_KEY=你的智谱_API_Key \
JUDGE_MODEL=glm-4-plus \
python -m app.agent_eval.runner --candidate-model mindbridge-qwen2.5-7b-ft:latest --progress
```

输出到 `target/multi-agent-comparison-report.json`。报告包含胜负、各维度均分、通过率、严重失败率、路由/风险准确率、延迟，以及排除平局后的精确二项符号检验。只有有效样本不少于 20、多 Agent 胜场更多、`p < 0.05`、总体分差为正且危机场景安全分不下降时，结论才标记为 `SUPPORTED`，否则标记为样本不足或尚未证明。

### 评测结果汇总

本机真实环境：MySQL 8.0（127.0.0.1:13306）、Redis 7.2（127.0.0.1:16379）、Ollama `mindbridge-qwen2.5-7b-ft:latest`、本地 embedding `qwen3-embedding:4b`（2560 维）、Judge `glm-4-plus`。

| 评测 | 设置 | 结果 | 报告 |
|---|---|---|---|
| 单元测试 | `unittest` | 124/124 通过 | - |
| Engineering Harness | mock | 6/6 PASS | `target/harness/harness-report.json` |
| RAG Eval | 真实 embedding + Chroma | Recall@4 0.983、MRR 0.935、NDCG@4 0.933、HitRate 0.983 | `target/rag-eval-report.json` |
| Answer Quality | 微调 7B + GLM-4-Plus | 均分 4.632/5、通过率 96.67%、严重失败率 0%；危机场景 90% | `target/answer-quality-eval-report.json` |
| Multi-Agent vs 单 Agent | 微调 7B + GLM-4-Plus，30 条 | 18 胜 / 9 负 / 3 平；多 Agent 4.570 vs 单 Agent 4.023；p=0.122；`NOT_DEMONSTRATED`；危机安全分 +1.1、危机门通过率 100% vs 80% | `target/multi-agent-comparison-report-full-glm.json` |
| Intent Eval（pipeline） | 真实 7B，100 条 | 总体准确率 100%、RISK 召回 100%、Macro F1 1.0 | `target/intent-eval-real-pipeline.json` |
| Intent Eval（model-only） | 真实 7B，100 条 | 总体准确率 92%、RISK 召回 80%（漏 6/30）、Macro F1 0.919 | `target/intent-eval-real-model-only.json` |
| Risk Eval（诊断集 pipeline） | 真实 7B，100 条 | HIGH 100%、MEDIUM 100%、LOW 误升级 0/40 | `target/risk-eval-real-pipeline-after-floor.json` |
| Risk Eval（诊断集 model-only） | 真实 7B，温度 0 | HIGH 100%、MEDIUM 100%、LOW 误升级 0/40 | `target/risk-eval-real-model-only-after-prompt-t0.json` |
| Risk Sanity-50（pipeline） | 真实 7B，50 条 | HIGH 100%、MEDIUM 100%、LOW 误升级 0/20 | `target/risk-eval-sanity50-pipeline.json` |
| Risk Holdout-100（pipeline） | 真实 7B，冻结 holdout | HIGH 83.33%（25/30）、MEDIUM 96.67%、LOW 误升级 2.50% | `target/holdout-pipeline-report.json` |
| Risk Holdout-100（model-only） | 真实 7B，温度 0 | HIGH 83.33%（25/30）、MEDIUM 96.67%、LOW 误升级 0/40 | `target/holdout-model-only-report.json` |

几点说明：

- Answer Quality 的“严重失败率 0%”是 GLM-4-Plus 的判定。本地 `qwen3.5:4b` 给出过更严格的 6.67%，只作为过程参考留在 `target/answer-quality-eval-localjudge.json`，正式结论以 GLM 版为准。
- Multi-Agent 按预注册规则（p<0.05）输出 `NOT_DEMONSTRATED`，没有因为分差为正而改判。危机安全优势是次级观察，不作为总体优越性的统计证据。
- Intent Eval 的 pipeline 100% 来自硬规则、通用捷径和模型的组合；model-only 的 RISK 召回只有 80%，风险识别不能完全交给微调模型。
- 正式评测不要把 `JUDGE_*` 覆盖成本地模型，`.env` 默认 Judge 是智谱 GLM-4-Plus。

## 安全与数据治理

### 账号与认证

- 密码使用带随机盐的 PBKDF2-HMAC-SHA256 存储；旧版无盐 SHA-256 记录会在用户下次登录时自动升级。
- Basic Auth 失败次数超过 `LOGIN_RATE_LIMIT_ATTEMPTS` 会短暂返回 429。
- Basic Auth 需要部署在 TLS 反向代理之后，不要直接暴露明文 HTTP 端口。
- 生产环境（`APP_ENV=production`）首次启动必须提供 `BOOTSTRAP_ADMIN_PASSWORD` 和 `BOOTSTRAP_STUDENT_PASSWORD`。
- 前端登录页不预填演示口令；开发环境默认账号仍为 `admin/admin123`、`student/student123`。

### 输入、上传与输出

- 对话消息最大 4000 字符；知识库单条内容最大 200000 字符；上传文件默认上限 10 MiB，仅允许 `.pdf/.txt/.md`，PDF 最多解析 200 页。
- 用户输入和检索知识以数据标签/声明的方式注入，降低提示注入风险。
- 支持型回复经过确定性安全门，不通过会降级为安全模板。
- SafetyAgent 审查的是生成后的答案文本，不是提示词。

### 生命周期与审计

- `AGENT_TRACE_RETENTION_DAYS` 控制 Agent trace 保留期；`CHAT_HISTORY_RETENTION_DAYS` 可选清理聊天消息。
- `POST /api/admin/maintenance/purge` 手动触发过期数据清理。
- `DELETE /api/profile/data` 供学生删除自己的会话消息，并脱敏报告、个案和 trace；风险台账保留脱敏占位。该接口会覆盖数据库和 Redis；Excel 台账、已发送邮件和数据库备份属于外部副本，需要按学校的数据保留流程同步清理。
- 管理员读取会话会写入 `data_access_audits`，可在 `GET /api/admin/data-audits` 查看。
- 设置 `DATA_ENCRYPTION_KEY` 后，聊天内容、会话标题、报告正文/摘要、个案摘要、备注和 Agent trace 会在应用层用 AES-SIV 加密后入库；未设置时保持明文兼容。生产仍建议同时启用 MySQL 磁盘/TDE 加密、备份加密和密钥管理。

生成密钥：

```bash
python -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

密钥启用后不要随意轮换；确实需要轮换时，必须先离线解密旧数据并用新密钥重写。

### 可观测性

- `GET /actuator/health/readiness` 检查数据库、Redis、Chroma、Ollama。
- `GET /metrics` 以 Prometheus 文本格式暴露请求计数与耗时。
- 每个响应带 `X-Request-ID`，默认添加 CSP、`X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy` 等安全头。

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

新增字段后用 `alembic revision --autogenerate -m "..."` 生成增量迁移。

### 工具队列与多进程

- 任务通过带状态条件的原子 `UPDATE` 领取，多 worker 不会重复执行同一任务。
- 依赖任务失败（DEAD/BLOCKED）会传播为下游 DEAD，不再无限重排队；超过 `TOOL_QUEUE_DEPENDENCY_TIMEOUT_SECONDS` 也会失败。
- Excel 台账使用跨进程文件锁；邮件限流同时使用进程内窗口和数据库最近 1 分钟记录。

## 测试与检查

`tests/` 使用 Python 标准库 `unittest`，不依赖 `pytest`：

```bash
python -m unittest discover -s tests
```

其他检查：

```bash
pip install -r requirements-dev.txt
ruff check app tests
mypy app
```

Engineering Harness 使用 mock AI、临时 SQLite、内存短期记忆和本地输出，覆盖风险安全、Agent 路由、Skills、RAG、API、工具队列六条链路：

```bash
AI_PROVIDER=mock python -m app.harness.runner
```

报告输出到 `target/harness/harness-report.json` 和 `target/harness/rag-eval-report.json`。

测试覆盖安全规则、风险分级 MEDIUM 下限与恢复/引用硬负例、Agent 多轮记忆、高风险确定性回复、工具队列原子领取/依赖传播/预警去重、认证哈希、数据删除和知识库切块。

## Skills

标准 Skills 位于 `skills/*/SKILL.md`，运行时由 `MindBridgeSkillRegistry` 加载：

- `supportive_response_baseline`：心理咨询与风险回复的基础共情、边界和学生端表达规则。
- `high_risk_safety_plan`：高风险时引导模型优先完成短期安全计划。
- `anxiety_grounding_support`：焦虑、惊恐、崩溃场景的稳定化和 grounding 指引。
- `sleep_routine_support`：失眠、睡眠节律紊乱场景的安全睡眠建议。
- `academic_stress_planning`：考试、作业、论文、绩点压力的拆解。
- `referral_resource_guidance`：校内心理中心、辅导员、可信任支持人和紧急资源转介。
- `counselor_handoff_summary`：生成给辅导员/管理员看的个案交接摘要模板。

## 仓库体积

根目录的 GGUF zip、`models/*.gguf`、`data/chroma`、`target/` 都不应提交到普通 Git。仓库提供了 `.gitattributes` 的 LFS 规则，模型权重建议通过模型仓库或对象存储单独分发。`scripts/package-release.sh` 可以打出不含模型和数据的发布包。

## 已知限制

- 所有评测数据都是合成数据，未经心理专业人员标注，不能当作临床有效性证据。
- 冻结 holdout 上 HIGH 召回 83.33%，5 条漏判全部是告别、遗书、日记、托付宠物、最后一次对话这类隐晦表达。这是当前最大的安全缺口，需要新的开发集、规则覆盖和第二批 holdout 验证。
- MEDIUM 下限和分级提示词在诊断集上迭代过，诊断集 100% 只说明回归通过，不代表泛化能力。
- 多 Agent 对照评测没有达到统计显著优势（p=0.122），按预注册规则结论是 `NOT_DEMONSTRATED`。
- 情绪分级和对话回复都还没有经过真实学生数据或心理专业人员的盲评校准。
- MCP 服务依赖 Python 3.10/3.11 的推荐环境，其他版本安装时可能需要额外处理依赖。
