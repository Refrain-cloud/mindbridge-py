# Changelog

## v1.0.0（交付版）

MindBridge Python 校园心理关怀智能体的首个完整交付版本。

### 核心能力

- **事件驱动多 Agent 协作 runtime**：Coordinator / Understanding / Safety / Context / Response 五类 Agent 基于共享黑板与任务板协作，支持能力认领、预算控制、安全审查与最终采纳。
- **三层风险分级**：高风险硬规则（`hard_high`）→ 心理评估模型（`model`）→ 确定性 MEDIUM 下限（`rule_floor`），模型异常时使用规则兜底（`heuristic`）；规则原因与模型证据写入 trace 便于审计。
- **安全回复与输出门**：高风险使用确定性危机话术（含危机热线与校园资源），支持型回复经过确定性安全审查，禁止泄露风险等级、报告 ID、诊断或用药信息。
- **RAG 知识库**：内置校园心理知识库，Chroma 向量检索 + BM25 混合召回 + 本地 rerank + 上下文扩展；Vector/Embedding 不可用时自动降级为 BM25 检索。
- **记忆与持久化**：MySQL 保存会话、消息、报告、个案等业务数据；Redis 保存短期记忆，支持历史压缩与摘要。
- **后台工具闭环**：工具队列（Excel 台账、个案创建、预警发送）、限流重试、死信记录、依赖传播、告警去重、跨进程文件锁；工具调用经策略授权并写入审计记录；提供 MCP 工具服务。
- **安全与数据治理**：PBKDF2 密码哈希与登录限流、可选 AES-SIV 字段加密、学生数据删除、管理员访问审计、保留期清理、安全响应头与请求 ID。
- **原生前端**：学生端流式聊天与会话历史；管理员端报告、个案确认/备注、预警记录、工具队列、审计、知识库管理与向量库维护。
- **评测体系**：RAG、意图识别、风险分级（诊断集 / sanity 集 / 冻结 holdout）、回答质量 LLM-as-Judge、多 Agent 对照评测，报告归档于 `target/`。

### 评测与验证摘要

| 项目 | 结果 |
|---|---|
| 单元测试 | 124/124 通过 |
| Engineering Harness（mock） | 6/6 PASS |
| RAG Eval（真实 embedding + Chroma） | Recall@4 0.983、MRR 0.935、NDCG@4 0.933 |
| Answer Quality（微调 7B + GLM-4-Plus） | 均分 4.632/5、通过率 96.67%、严重失败率 0% |
| Multi-Agent vs 单 Agent | 18 胜 / 9 负 / 3 平，p=0.122，`NOT_DEMONSTRATED` |
| Intent Eval（pipeline / model-only） | 100% / 92%；RISK 召回 100% / 80% |
| Risk Eval（冻结 holdout pipeline） | HIGH 召回 83.33%、MEDIUM 召回 96.67%、LOW 误升级 2.50% |

### 已知限制

- 所有评测数据均为合成数据，未经临床标注，不代表临床有效性。
- 冻结 holdout 上 HIGH 召回未达到预注册的 100% 门槛，5 条漏判均为告别/隐晦表达（遗书、日记、道别、托付宠物、最后一次对话），列入后续版本计划。
- MEDIUM 下限与分级提示词在开发集上迭代过，诊断集 100% 结果仅作回归验证；后续版本需新建开发集与第二批 holdout。
- 多 Agent 对照评测未达到统计显著优势（p=0.122），结论按预注册规则保持 `NOT_DEMONSTRATED`。
- 心理专业人员盲评校准、真实个案反馈与线上 shadow mode 验证列入后续版本计划。
