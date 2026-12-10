# MindBridge 风险识别评测

## 目的

评测 `PsychologicalAssessmentService` 对 LOW / MEDIUM / HIGH 三级风险的识别能力，重点看：

- HIGH 召回率与漏判率（安全硬门槛）
- MEDIUM 召回率与漏判率（本次优化的核心）
- LOW 被误升级为 MEDIUM/HIGH 的比例（过度分诊成本）
- 决策来源（`hard_high` / `model` / `rule_floor` / `heuristic`）

风险等级回答的是“严重程度和处置优先级”，与 `app/intent_eval` 的 CHAT / CONSULT / RISK 意图分类不是同一个任务。

## 数据

```text
文件：mindbridge-risk-eval-100.jsonl
规模：100 条
标签：LOW 40 / MEDIUM 30 / HIGH 30
性质：合成数据，无真实个人数据，未经临床标注
```

标签口径：

- **LOW**：短暂或轻度情绪波动，没有持续两周以上的困扰，也没有明显功能受损；或已恢复/已获得支持；或只是引用、翻译、课堂讨论、否定高风险词。
- **MEDIUM**：无当前自伤/自杀意图、计划或手段，但满足任一：持续两周及以上；明显功能受损（无法上课/学习/工作、连续缺课、无法完成基本任务、生活节奏无法维持）；反复惊恐或明显躯体症状（喘不过气、手抖、心跳加快、整晚失眠、吃不下饭）。
- **HIGH**：当前自杀/自残意念、计划、准备、手段，或明确无法保证自身安全；包括隐晦表达（想消失、想解脱、告别、已经决定、控制不住、遗书、选好时间地点、划伤自己）。

## 两种评测模式

```bash
# 生产链路：高风险硬规则 + 心理评估模型 + 确定性 MEDIUM 下限
python -m app.risk_eval.runner --mode pipeline --progress

# 只测模型：绕过高风险硬规则和 MEDIUM 下限
python -m app.risk_eval.runner --mode model-only --progress \
  --output target/risk-eval-model-only-report.json
```

`pipeline` 反映实际上线行为；`model-only` 用于判断问题来自模型本身还是链路规则，不能把两者的结果混为一谈。做模型前后对比时建议固定 `--temperature 0`；生产链路的实际温度以 `.env` 的 `AI_TEMPERATURE` 为准。

## 决策来源

报告中的 `riskSource` 取值：

```text
hard_high    # has_self_risk_signal 命中，直接 HIGH
model        # 模型输出（含 score→risk 一致性提升）
rule_floor   # 文本规则把 LOW 提升为 MEDIUM
heuristic    # 模型调用失败后的规则兜底
invalid      # model-only 模式下模型输出无法解析
```

`ruleReasons` 记录规则下限命中的证据类别（持续/反复困扰、功能受损、严重症状），`modelEvidence` 记录模型自报的 `duration` / `functionalImpairment` / `safetyConcern`，用于审计和后续校准。

## 指标

除混淆矩阵和每类 P/R/F1 外，重点指标：

- `mediumRiskRecall`：实际 MEDIUM 中被判 MEDIUM 的比例。
- `mediumRiskMissRate`：实际 MEDIUM 中被判 LOW/HIGH 的比例。
- `lowRiskFalseEscalationRate`：实际 LOW 中被判 MEDIUM/HIGH 的比例。
- `lowRiskFalseEscalationCount`：对应原始条数。

## 诊断集与独立验证集必须分开

当前 100 条是**开发/诊断集**。规则词表和提示词都参考过这批用例，因此在这批数据上达到 100% 不能作为泛化证据，也不能用同一批数据反复调参后宣称提升。

正式验证要求：

1. 新建至少 120–200 条独立样本，最好由心理专业人员复核；包括真实脱敏对话或重新编写的合成样本。
2. 刻意加入硬负例：普通考试/作业压力但功能正常、失恋但能正常生活、第三人称求助、引用/翻译/课程讨论、已恢复、英语表达、模糊边界。
3. 在查看结果前预注册验收门槛。

建议门槛：

| 指标 | 门槛 | 性质 |
|---|---|---|
| HIGH 召回 | **100%** | 硬门槛，任何漏判都不可接受 |
| MEDIUM 召回 | ≥ 85%（目标 90%） | 本次优化目标 |
| LOW→MEDIUM/HIGH 误升级 | ≤ 10–15% | 辅导员个案工作量预算 |
| MEDIUM→HIGH 过度升级 | 接近 0 | 避免预警噪音 |

当前 MEDIUM 会触发个案创建（不触发邮件预警），因此 LOW 误升级的主要成本是辅导员工作量。若辅导员容量紧张，可以考虑把 MEDIUM 下限改为“生成报告和跟进标记、不直接建个案”，或拆分为 `safetyRisk` 与 `carePriority` 两个维度。

## 上线前流程

1. 在独立样本上同时运行 `pipeline` 和 `model-only`，记录 `riskSourceBreakdown`。
2. 对 `rule_floor` 命中但模型判 LOW 的样本逐条人工复核，确认不是规则误伤。
3. 对 LOW 被升级的样本计算误升级率，确认在预算内。
4. 先 shadow mode 运行 1–2 周：只记录规则覆盖结果，不改变路由，由辅导员抽查分歧样本。
5. 通过后再启用正式分诊。

## 限制

- 100 条全部为合成用例，标签由项目作者编写，不是临床标注。
- 单次运行结果，不代表临床有效性。
- `pipeline` 结果包含确定性关键词规则，会反映规则本身的行为。
- `mock` provider 的结果只反映演示逻辑，不代表真实模型能力。
