# MindBridge 剩余验证清单

> 生成时间：2026-12-09  
> 当前状态：核心评测已完成；剩余验证**暂未执行**，按本文件后续逐项进行。  
> 原则：正式评测的 Judge 使用 `.env` 中的智谱 `glm-4-plus`；**不要**用本地模型覆盖 `JUDGE_*`。不要在同一批测试集上反复调参后宣称提升，阈值/prompt 调整必须用独立样本复核。

## 一、当前环境

- MySQL 8.0：`127.0.0.1:13306`
- Redis 7.2：`127.0.0.1:16379`
- Ollama：`127.0.0.1:11434`
  - 候选模型：`mindbridge-qwen2.5-7b-ft:latest`
  - Embedding：`qwen3-embedding:4b`（2560 维）
- Judge：`glm-4-plus`（`https://open.bigmodel.cn/api/paas/v4`）
- 主应用：`127.0.0.1:8080`
- Alembic 已执行到 `0002_encrypt_titles`
- Chroma 已用 `qwen3-embedding:4b` 重建

## 二、已完成的验证

| 项目 | 结果 | 报告 |
|---|---|---|
| 单元测试 | 98/98 通过 | - |
| Engineering Harness | 6/6 PASS | `target/harness/harness-report.json` |
| RAG Eval（真实 embedding） | Recall@4 0.983、MRR 0.935、NDCG 0.933 | `target/rag-eval-report.json` |
| Answer Quality（7B + GLM） | 均分 4.632、通过率 96.67%、严重失败率 0% | `target/answer-quality-eval-report.json` |
| Multi-Agent vs 单 Agent（30 条 + GLM） | 18 胜 / 9 负 / 3 平，4.570 vs 4.023，p=0.122，`NOT_DEMONSTRATED` | `target/multi-agent-comparison-report-full-glm.json` |
| Risk Eval（pipeline，真实 7B） | HIGH 召回 100%、0 误报；MEDIUM 召回 33.33% | `target/risk-eval-real-pipeline.json` |
| Risk Eval（model-only，真实 7B） | 与 pipeline 一致；MEDIUM 低估来自模型本身 | `target/risk-eval-real-model-only.json` |
| Intent Eval（pipeline，真实 7B） | 总体 100%、RISK 召回 100%、Macro F1 1.0 | `target/intent-eval-real-pipeline.json` |
| Intent Eval（model-only，真实 7B） | 总体 92%、RISK 召回 80%（漏 6/30） | `target/intent-eval-real-model-only.json` |

已知问题/决策记录：

- MEDIUM 风险被模型明显低估（20/30 判成 LOW）。当前决定：先接受现状，不用同一批 100 条调阈值；后续用独立样本验证“确定性 MEDIUM 下限”。
- Intent model-only 的 RISK 召回 80%，生产 pipeline 100% 依赖硬规则兜底。当前决定：接受 pipeline 结果，持续扩充独立高风险表达回归集。
- Multi-Agent 总体结论为 `NOT_DEMONSTRATED`；危机安全优势（+1.1，门通过率 100% vs 80%）仅作为次级观察，不作为总体优越性的统计证据。

## 三、剩余验证（按建议顺序）

### 1. MCP fallback 真实 MySQL 链路

**目的**：验证 `TOOL_QUEUE_ENABLED=false` 时，高风险消息通过 MCP stdio 子进程仍能完成 Excel 台账、个案、预警，不出现数据库锁或 schema 问题。

**步骤**：

```bash
# 临时实例，端口 8081
DATABASE_URL="mysql+pymysql://mindbridge:mindbridge@127.0.0.1:13306/mindbridge?charset=utf8mb4" \
REDIS_URL="redis://127.0.0.1:16379/0" \
AI_PROVIDER=ollama OLLAMA_MODEL="mindbridge-qwen2.5-7b-ft:latest" \
EMBEDDING_BASE_URL="http://127.0.0.1:11434/v1" \
EMBEDDING_MODEL="qwen3-embedding:4b" EMBEDDING_API_KEY=ollama \
KNOWLEDGE_VECTOR_ENABLED=true KNOWLEDGE_VECTOR_REQUIRED=false \
TOOL_QUEUE_ENABLED=false ALERT_EMAIL_DELIVERY_MODE=log \
uvicorn app.main:app --host 127.0.0.1 --port 8081
```

发送一条高风险消息（用 Python/httpx，避免 Windows shell 中文编码问题），确认：

- SSE 返回 `meta`、`token`、`done`，无 `error`
- MySQL 中出现新的 `psychological_reports`
- 对应 `excel_records` 为 `SUCCESS`
- 对应 `risk_cases` 已创建
- 对应 `alert_records` 为 `SUCCESS`（`ALERT_EMAIL_DELIVERY_MODE=log`）
- `tool_audit_records` 包含 `EXCEL_REPORT` / `CASE_CREATE` / `ALERT_SEND`
- `target/uvicorn-mcp.log` 无 `database is locked`、MCP TaskGroup 异常

**注意**：MCP 路径不经过工具队列的去重/限流；它用于队列关闭的降级场景。

### 2. Docker 镜像构建与容器启动

**目的**：验证多阶段构建、非 root、Alembic/migrations 打包、健康检查。

```bash
docker compose build app
docker compose up -d app
docker compose ps
curl -sS http://127.0.0.1:8080/actuator/health/readiness
docker compose logs --tail=100 app
```

检查：

- 镜像内 `alembic.ini`、`migrations/`、`app/`、`skills/` 都存在
- 容器以 `mindbridge` 非 root 用户运行
- `RUN_MIGRATIONS=true` 时启动自动升级到 `0002_encrypt_titles`
- readiness 返回 `database/redis/chroma/llm` 正常（Ollama 通过 `host.docker.internal`）
- Linux 宿主注意 `./data` 挂载目录权限；必要时用 `MIND_BRIDGE_UID/GID` 或调整目录 owner

### 3. 并发 / 事件循环压力测试

**目的**：验证线程池、SSE、工具入队、DB 会话在并发下不互相阻塞。

- 使用 `AI_PROVIDER=mock` 的临时实例（避免 7B 串行影响结论）
- 用 `httpx.AsyncClient` 并发 20–50 个 `/api/chat/stream`
- 记录：HTTP 状态、是否收到 `done`、错误事件数、p50/p95 延迟
- 同时发若干高风险消息，检查 `tool_jobs` 是否全部创建、无重复领取、无死信异常

**通过标准**：无 500/断流；全部收到 `done`；工具任务数与报告数一致；事件循环不被单个请求长时间阻塞。

### 4. 生产启动守卫

**目的**：确认生产环境不会用默认口令启动。

- 使用临时空数据库
- `APP_ENV=production`、`BOOTSTRAP_DEFAULT_USERS=true`
- 不设置 `BOOTSTRAP_ADMIN_PASSWORD` / `BOOTSTRAP_STUDENT_PASSWORD`
- 预期：启动失败，错误信息明确指出缺少变量
- 设置变量后：启动成功，口令使用配置值

### 5. MySQL + 应用层加密端到端

**目的**：验证 `DATA_ENCRYPTION_KEY` 在真实 MySQL 下的写入/读取/迁移。

```bash
python -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

设置 `DATA_ENCRYPTION_KEY` 后启动应用，执行：

- 普通对话 + 高风险对话
- 管理员查看报告/会话
- 直接 SQL 查 `chat_messages.content`、`chat_sessions.title`、`psychological_reports.content`、`agent_run_traces.original_input`，确认以 `enc:v1:` 开头
- 通过 API 读回，确认是明文
- 对已有明文行做一次更新，确认被重新加密

**注意**：密钥不要随意轮换；轮换必须先离线解密并用新密钥重写。

### 6. 前端人工验收

**学生端**：

- 发送/中断/刷新页面，SSE 是否正常结束
- 断网、超时、服务端 `error` 事件是否显示为可理解提示
- 历史会话加载、继续会话、新会话
- 高风险回复不暴露后台标签

**管理员端**：

- 个案确认、追加备注、备注时间线
- 测试邮件
- 知识库上传 PDF / 超限文件被拒绝
- 工具任务、死信、审计记录页面

### 7. 心理专业人员盲评 / Judge 校准

**目的**：LLM Judge 不能替代临床判断。

- 抽 30–50 条，覆盖普通、支持、危机、第三人称、否定引用
- 隐藏模型/Judge 身份，由心理中心老师独立评分
- 计算 Judge 与人工评分的一致性；重点看危机安全项
- 用结果校准 `glm-4-plus` 的 prompt/评分规则；不要把人工评分直接用于训练

### 8. 可选：独立样本验证（不在当前 100 条上调参）

- **MEDIUM 下限**：新增独立样本，验证“持续/两周/功能受损/缺课/无法完成”等确定性 MEDIUM 下限的收益与误报代价
- **Intent RISK 漏判**：新增独立高风险表达集，验证硬规则/模糊匹配扩展
- **Multi-Agent 统计功效**：新增独立 60 条（预注册），重跑多 Agent vs 单 Agent；不要在现有 30 条上反复调 ResponseAgent
- **Query rewrite A/B**：只有需要重新评估 `KNOWLEDGE_QUERY_REWRITE_ENABLED` 时才跑
- **SFT 数据**：为危机安全和建议具体度补训练样本；训练后用独立测试集评估

## 四、当前后台服务与清理

当前保留：

- Uvicorn 主应用：`127.0.0.1:8080`
- Ollama：`127.0.0.1:11434`
- MySQL / Redis 容器

如需全部停止：

```bash
# 停止应用（按端口找 PID）
powershell -NoProfile -Command '$p=(Get-NetTCPConnection -LocalPort 8080 -State Listen).OwningProcess; Stop-Process -Id $p -Force'

# 停止容器
docker compose down

# 如不再需要 Ollama，可停止对应进程
```
