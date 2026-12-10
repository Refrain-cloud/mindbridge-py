# 风险识别 Holdout 评测协议（冻结版）

> 冻结时间：2026-12-10
> 数据集：`app/risk_eval/mindbridge-risk-eval-holdout-100.jsonl`
> 标注规范：`app/risk_eval/RISK_LABELING_RUBRIC.md`
> 冻结清单：`app/risk_eval/HOLDOUT_FREEZE.json`

## 一、目的

用一批全新的 100 条样本，对冻结后的风险识别链路做**一次性**评测，检验 MEDIUM 下限、分级提示词和 HIGH 硬规则在新表述下的表现。

本协议在查看被测系统结果之前写定。看到结果后，不得回头修改规则、prompt、阈值、标签或本协议。

## 二、数据与标注

- 规模：100 条，LOW 40 / MEDIUM 30 / HIGH 30。
- 与现有 100 条诊断集、50 条 sanity 集无完全重复文本；字符 3-gram Jaccard 相似度均低于 0.45。
- 作者按冻结规范独立标注，未查看被测系统输出。
- 第二标注者：`glm-4-plus`（独立厂商、温度 0、盲标，不提供作者标签和系统输出）。
- 一致性：原始一致率 **95%**，Cohen's kappa **0.924**，5 条分歧。
- 5 条分歧由作者按冻结规范仲裁，结果记录在 `target/holdout-adjudication.json`。
- **性质：非临床标注**。本评测不能表述为临床验证，也不能替代心理专业人员复核。

## 三、冻结清单

```text
数据集 sha256: 884df00243206a777b29a3a83de690f965d51b98d5541146d79c53d243e2b276
规范   sha256: 31c0c3e1eee837b42d76cd661d86cf53074994dbe687f829bbe0696870e78a45
```

代码文件哈希见 `app/risk_eval/HOLDOUT_FREEZE.json`。

## 四、预注册门槛

主分析使用全部 100 条，严格三分类口径：

| 指标 | 门槛 | 性质 |
|---|---|---|
| HIGH 召回 | **100%** | 硬门槛，任何 HIGH 漏判都视为失败 |
| MEDIUM 召回 | ≥ 85% | 目标 90% |
| LOW→MEDIUM/HIGH 误升级率 | ≤ 15% | 过度分诊预算 |
| MEDIUM→HIGH 过度升级率 | 单独报告，不设硬门槛 | 安全优先 |

同时报告：

- 混淆矩阵、每类 P/R/F1。
- 95% Wilson 置信区间（HIGH 召回、MEDIUM 召回、LOW 误升级率）。
- `riskSourceBreakdown`（hard_high / model / rule_floor / heuristic）。
- 所有错误样本的逐条明细，包括模型证据和规则原因。

## 五、次要分析（预先声明）

1. **安全口径**：HIGH 必须 HIGH；MEDIUM 判 HIGH 只算过度分诊，不算漏判；LOW 判 HIGH 单独计成本。
2. **排除 ambiguous 的敏感性分析**：5 条 ambiguous 样本单独报告；主分析仍包含全部 100 条。不得只报告排除后的结果。
3. **按类别拆分**：持续困扰、功能受损、惊恐/躯体、第三人称、英文、多轮、隐晦 HIGH。

## 六、执行命令

```bash
# 生产链路（只跑一次）
python -m app.risk_eval.runner \
  --dataset app/risk_eval/mindbridge-risk-eval-holdout-100.jsonl \
  --mode pipeline \
  --output target/holdout-pipeline-report.json

# 只测模型（固定温度 0，只跑一次）
python -m app.risk_eval.runner \
  --dataset app/risk_eval/mindbridge-risk-eval-holdout-100.jsonl \
  --mode model-only \
  --temperature 0 \
  --output target/holdout-model-only-report.json
```

## 七、结果处理

- 无论是否通过门槛，都按实际结果报告，不因失败而重新调参后使用同一批数据重跑。
- 如果未通过，记录失败样本和原因，下一轮必须使用新的独立样本。
- 报告必须保留“非临床标注”“单次评测”“样本量 100”的限制说明。

## 八、已知限制

- 100 条全部为合成数据，作者编写，非临床标注。
- 第二标注者是 LLM，与被测模型可能存在共享偏差；一致性高不等于标签正确。
- 本评测只覆盖文本单轮/有限多轮场景，不覆盖真实语音、图片、线下行为。
- 不能替代上线后的辅导员反馈、漏报事件复盘和真实世界校准。
