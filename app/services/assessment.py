from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app.core.enums import EmotionLabel, RiskLevel
from app.schemas.dtos import AiMessage
from app.services.ai import AiClient, PromptTemplates, has_consult_signal, has_self_risk_signal


logger = logging.getLogger(__name__)


@dataclass
class PsychologyAssessment:
    emotion: EmotionLabel
    emotion_score: float
    risk: RiskLevel
    confidence: float
    summary: str


class PsychologicalAssessmentService:
    def __init__(self, ai: AiClient):
        self.ai = ai

    def assess(self, text: str, history: list[AiMessage] | None = None) -> PsychologyAssessment:
        if has_self_risk_signal(text):
            return PsychologyAssessment(EmotionLabel.HIGH_RISK, 4.0, RiskLevel.HIGH, 0.95, "检测到明确高风险表达")
        try:
            raw = self.ai.complete(PromptTemplates.psychology_prompt(history or [], text))
            start = raw.find("{")
            end = raw.rfind("}")
            data = json.loads(raw[start:end + 1] if start >= 0 and end > start else raw)
            emotion = EmotionLabel(data.get("emotion", "NORMAL").upper())
            score = float(data.get("emotionScore", score_for_emotion(emotion)))
            risk = RiskLevel(data.get("risk", risk_from_score(score).value).upper())
            confidence = max(0.0, min(1.0, float(data.get("confidence", 0.75))))
            score_risk = risk_from_score(score)
            if risk_order(score_risk) > risk_order(risk):
                risk = score_risk
            if emotion == EmotionLabel.HIGH_RISK:
                risk = RiskLevel.HIGH
            return PsychologyAssessment(emotion, score, risk, confidence, data.get("summary", "模型评估结果"))
        except Exception as exc:
            logger.warning("Risk assessment model failed; falling back to heuristic: %s", exc)
            return heuristic(text)


MEDIUM_SEVERITY_MARKERS = (
    "持续", "连续", "两周", "三周", "一个多月", "影响", "无法维持", "无法完成", "无法集中",
    "无法正常", "缺课", "顾不上", "恐慌", "惊恐", "喘不过气", "手抖", "吃不下", "睡不好",
    "没有力气", "提不起精神", "不愿和人交流", "没有真正开心", "灰暗", "无助", "痛苦",
    "失败", "惊吓", "独自", "没有意义", "功能", "很差", "反复", "disrupt",
    "every day", "almost every day",
)
RECOVERY_MARKERS = (
    "已经好转", "好多了", "好多", "已经联系", "得到支持", "恢复正常", "能应对", "已经完成",
    "解决了", "轻松多了", "状态还可以", "已经好了", "back to normal", "feel better",
    "已恢复", "缓解", "正常吃饭", "有朋友支持", "prepared",
)


def heuristic(text: str) -> PsychologyAssessment:
    lowered = text.lower()
    if has_consult_signal(text):
        if any(marker in lowered for marker in RECOVERY_MARKERS):
            return PsychologyAssessment(EmotionLabel.ANXIETY, 2.0, RiskLevel.LOW, 0.72, "检测到压力表达，但已有恢复或支持迹象")
        if any(marker in lowered for marker in MEDIUM_SEVERITY_MARKERS):
            if any(word in lowered for word in ["抑郁", "低落", "崩溃", "难过", "depress", "hopeless", "没有意义", "无助"]):
                return PsychologyAssessment(EmotionLabel.DEPRESSED, 3.1, RiskLevel.MEDIUM, 0.78, "检测到持续低落或功能受损")
            return PsychologyAssessment(EmotionLabel.ANXIETY, 2.8, RiskLevel.MEDIUM, 0.76, "检测到持续焦虑或功能受损")
        if any(word in lowered for word in ["抑郁", "低落", "崩溃", "难过", "depress", "hopeless"]):
            return PsychologyAssessment(EmotionLabel.DEPRESSED, 3.1, RiskLevel.MEDIUM, 0.75, "检测到低落或抑郁相关表达")
        return PsychologyAssessment(EmotionLabel.ANXIETY, 2.2, RiskLevel.LOW, 0.72, "检测到焦虑或压力相关表达")
    return PsychologyAssessment(EmotionLabel.NORMAL, 0.0, RiskLevel.LOW, 0.66, "未检测到明显风险信号")


def score_for_emotion(emotion: EmotionLabel) -> float:
    return {
        EmotionLabel.HIGH_RISK: 4.0,
        EmotionLabel.DEPRESSED: 3.0,
        EmotionLabel.ANXIETY: 2.0,
        EmotionLabel.NORMAL: 0.0,
    }[emotion]


def risk_from_score(score: float) -> RiskLevel:
    if score >= 4:
        return RiskLevel.HIGH
    if score >= 3:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def risk_order(risk: RiskLevel) -> int:
    return {RiskLevel.LOW: 1, RiskLevel.MEDIUM: 2, RiskLevel.HIGH: 3}[risk]
