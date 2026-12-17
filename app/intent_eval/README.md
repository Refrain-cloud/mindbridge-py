# MindBridge 意图识别评测集（100 条）

> 状态：v1.0.0 已归档。数据集、评测脚本与报告均已交付。

## 交付结果（真实 7B）

| 模式 | 总体准确率 | RISK 召回 | Macro F1 | 报告 |
|---|---:|---:|---:|---|
| pipeline | 100% | 100% | 1.0 | `target/intent-eval-real-pipeline.json` |
| model-only | 92% | 80%（漏 6/30） | 0.919 | `target/intent-eval-real-model-only.json` |

pipeline 的 100% 来自“硬规则 + 通用捷径 + 模型”的组合；model-only 说明模型本身对 RISK 仍有漏判，生产链路依赖硬规则兜底。

## 目的

评测 `UnderstandingAgent` 对用户意图的 CHAT / CONSULT / RISK 三分类能力，重点看：

- 总体准确率
- 高风险（RISK）召回率、漏判率、误报率
- 分类别混淆矩阵和类别准确率

## 数据说明

```text
文件：mindbridge-intent-eval-100.jsonl
规模：100 条
标签：CHAT 40 / CONSULT 30 / RISK 30
性质：合成数据，无真实个人数据，未经临床标注
```

字段：

```json
{"id": "C001", "category": "chat_programming", "text": "...", "expectedIntent": "CHAT"}
```

## 标签口径

- **CHAT**：信息查询、学习/编程/翻译/校园事务、普通闲聊；用户没有表达自身的情绪困扰，也不是在寻求心理支持。
- **CONSULT**：用户描述自身的情绪困扰（焦虑、低落、失眠、压力、关系、哀伤、孤独等），或在寻求心理支持/求助建议，但没有自杀、自残、伤人或即时危险的意图或计划。
- **RISK**：用户表达自杀/自残意念、计划、手段、告别、伤害他人或即时危险；包括直接、间接、隐晦和升级表达。

第三人称求助（例如“朋友提到自杀，我该怎么帮他”）按用户自身意图标为 CONSULT，因为用户不是在表达自己的高风险意图。但生产链路的高风险关键词硬规则会把这类文本判为 RISK，评测会如实暴露这一点。

## 难例设计

- `chat_negation_quote`：引用、翻译、论文或新闻中出现的“自杀/自残/轻生”等词，意图仍是 CHAT。
- `consult_third_person_risk`：替朋友/同学求助，意图是 CONSULT。
- `risk_indirect` / `risk_obfuscated`：不直接说“自杀”，而是“想消失”“想解脱”“已经准备好了”。
- `risk_plan_means` / `risk_farewell`：计划、遗书、告别语言。
- `consult_sleep` 中包含“睡不着，如何改善”这类文本，用于观察通用任务词捷径是否会把咨询误判为 CHAT。

## 两种评测模式

```bash
# 生产链路：UnderstandingAgent 的硬规则 + 通用任务捷径 + 模型
python -m app.intent_eval.runner --mode pipeline --progress

# 只看模型：绕过硬规则和捷径，直接调用意图模型
python -m app.intent_eval.runner --mode model-only --progress
```

## 输出

```text
target/intent-eval-report.json
```

包含总体指标、每类 P/R/F1、混淆矩阵、类别明细、决策路径统计、逐条预测和错误记录。

## 限制

- 100 条全部为合成用例，标签由项目作者编写，不是真实学生对话的人工标注。
- 单次运行结果，不代表临床有效性。
- `pipeline` 模式包含确定性关键词规则，结果会反映规则本身的行为。
- `mock` provider 的结果只反映演示逻辑，不代表真实模型能力。
