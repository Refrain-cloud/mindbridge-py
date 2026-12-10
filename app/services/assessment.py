from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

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
    risk_source: str = "model"
    rule_reasons: tuple[str, ...] = ()
    model_evidence: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TriageEvidence:
    """Auditable text evidence used as a deterministic MEDIUM risk floor."""

    distress: bool
    duration: bool
    functional_impairment: bool
    severe_symptoms: bool
    recovery: bool
    informational: bool
    reasons: tuple[str, ...]

    @property
    def should_floor_to_medium(self) -> bool:
        if not self.distress or self.recovery or self.informational:
            return False
        return self.duration or self.functional_impairment or self.severe_symptoms


class PsychologicalAssessmentService:
    def __init__(self, ai: AiClient):
        self.ai = ai

    def assess(self, text: str, history: list[AiMessage] | None = None) -> PsychologyAssessment:
        if has_self_risk_signal(text):
            return PsychologyAssessment(
                EmotionLabel.HIGH_RISK,
                4.0,
                RiskLevel.HIGH,
                0.95,
                "检测到明确高风险表达",
                risk_source="hard_high",
                rule_reasons=("明确高风险表达",),
            )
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
            assessment = PsychologyAssessment(
                emotion,
                score,
                risk,
                confidence,
                data.get("summary", "模型评估结果"),
                risk_source="model",
                model_evidence=model_evidence(data),
            )
        except Exception as exc:
            logger.warning("Risk assessment model failed; falling back to heuristic: %s", exc)
            assessment = heuristic(text)
        return apply_medium_floor(assessment, text)


def model_evidence(data: dict) -> dict[str, str]:
    keys = ("duration", "functionalImpairment", "safetyConcern")
    return {
        key: str(data[key]).strip().upper()
        for key in keys
        if str(data.get(key, "")).strip()
    }


def apply_medium_floor(assessment: PsychologyAssessment, text: str) -> PsychologyAssessment:
    """Raise LOW to MEDIUM when deterministic triage evidence says it is unsafe.

    This is a floor, not an override: HIGH and model-assessed MEDIUM are never
    downgraded. The rule layer exists because the fine-tuned model was trained
    on emotion labels, not on risk levels, and tends to label persistent
    distress or functional impairment as LOW when there is no self-harm signal.
    """

    evidence = deterministic_triage(text)
    if not evidence.should_floor_to_medium:
        return assessment
    assessment.rule_reasons = evidence.reasons
    if risk_order(assessment.risk) < risk_order(RiskLevel.MEDIUM):
        assessment.risk = RiskLevel.MEDIUM
        assessment.emotion_score = max(assessment.emotion_score, 3.0)
        reason_text = "、".join(evidence.reasons) or "规则证据"
        assessment.summary = f"{assessment.summary}；规则下限：{reason_text}"
        assessment.risk_source = "rule_floor"
    return assessment


# Duration must describe the distress itself, not a future deadline such as
# "还有两周考试". The window check below prevents that false positive.
DURATION_PATTERNS = (
    re.compile(
        r"(?:连续|持续|已经|长达|超过|将近|差不多|整整|快|有|过去了?|最近)?\s*"
        r"(?:"
        r"[二三四五六七八九十两数几]+\s*(?:周|星期|个星期|个月|月)"
        r"|(?:十[一二三四五六七八九]?|十几|几十|[二三四五六七八九]十[一二三四五六七八九]?|\d{2,})\s*(?:天|日)"
        r"|(?:一个多|一个半|半个多|好几个|多个|几)\s*(?:月|个月|星期|周)"
        r"|[二三四五六七八九十两几]+\s*个多\s*(?:月|星期|周)"
        r"|一个月|半个月|半年|大半年|一年"
        r")"
    ),
    re.compile(
        r"(?:for|over|more than|almost|about|nearly)?\s*"
        r"(?:several|many|a few|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+"
        r"(?:weeks?|months?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:for|over|more than|almost|about|nearly)?\s*"
        r"(?:ten|eleven|twelve|\d{2,})\s+days?",
        re.IGNORECASE,
    ),
    re.compile(r"(?:for|over)\s+(?:weeks|months)", re.IGNORECASE),
)

LONG_TERM_PATTERN = re.compile(r"长期|长年|好几年|大半年|半年多|持续(?:了)?很久|很久了|近年来")

FUTURE_DURATION_PATTERN = re.compile(
    r"(?:还有|还有不到|只剩|再过|距(?:离)?|之后|以后|后)\s*[^，。！？;；]{0,8}(?:周|星期|个月|月|天|日)"
    r"|(?:周|星期|个月|月|天|日)\s*(?:后|以后|之后)"
    r"|\b(?:in|after|next)\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|a few|several)\s+(?:days?|weeks?|months?)\b"
    r"|\b(?:\d+|two|three|four|five|six|seven|eight|nine|ten|several)\s+(?:days?|weeks?|months?)\s+(?:from now|later)\b",
    re.IGNORECASE,
)

STRONG_SYMPTOM_PATTERN = re.compile(
    r"情绪低落|低落|抑郁|焦虑|失眠|睡不着|睡不好|想哭|哭|痛苦|无助|难受|恐慌|惊恐|崩溃|"
    r"没有力气|提不起精神|没有真正开心|失去兴趣|回避|绝望|无望|难过|"
    r"anxious|depress|panic|hopeless|cry|insomnia|can't sleep|cannot sleep|no energy",
    re.IGNORECASE,
)

PERSISTENCE_PATTERN = re.compile(
    r"(?:一直|每天|天天|每晚|整晚|经常|总是|反复|持续|长期|长期以来|近年来)[^，。！？;；,.]{0,12}"
    r"(?:情绪低落|低落|抑郁|焦虑|失眠|睡不着|哭|痛苦|无助|难受|恐慌|惊恐|崩溃|"
    r"没有力气|提不起精神|没有真正开心|失去兴趣|回避|难过)",
    re.IGNORECASE,
)

EN_PERSISTENCE_PATTERN = re.compile(
    r"almost every day|every day|daily|for weeks|for months|over the (?:past|last) (?:weeks|months)|"
    r"several weeks|several months|persistent(?:ly)?|constantly|all the time",
    re.IGNORECASE,
)

PERSISTENCE_AFTER_PATTERN = re.compile(
    r"(?:压力|痛苦|情绪|症状|困扰)[^，。！？;；,.]{0,8}(?:持续|不断)(?:增加|加重|存在|很久|很久了)"
)

IMPAIRMENT_PATTERNS = (
    re.compile(
        r"无法(?:维持|完成|集中|专心|正常|上课|学习|工作|参加|应付|像平时|生活|入睡)"
        r"|没办法(?:上课|学习|工作|完成|集中|正常生活|入睡)"
        r"|不能(?:上课|学习|工作|正常生活|集中)"
        r"|上不了课|去不了教室|没法上课"
    ),
    re.compile(
        r"(?:影响|耽误|拖累|干扰)(?:了|到)?(?:我的|我)?"
        r"(?:学习|学业|上课|考试|实习|工作|睡眠|食欲|生活|日常|状态|功能|社交)"
    ),
    re.compile(r"缺课|旷课|没去上课|没去学校|没去参加|没去社团|缺席"),
    re.compile(r"顾不上|生活节奏|日常功能|基本作业|基本任务|个人卫生|正常作息|日常生活"),
    re.compile(
        r"(?:起床|上课|学习|工作|吃饭|睡觉|生活|入睡|集中注意力)[^，。！？;；,.]{0,8}"
        r"(?:变得)?(?:特别|很|越来越|非常)?(?:困难|费劲|吃力|艰难)"
    ),
    re.compile(
        r"(?:记忆|睡眠|食欲|状态|效率|成绩|上课状态|注意力)[^，。！？;；,.]{0,8}"
        r"(?:明显)?(?:变差|下降|变糟|不好)"
    ),
    re.compile(r"(?:不愿|不想|回避|躲避|不敢)[^，。！？;；,.]{0,6}(?:和人|与人|朋友|社交|活动|交流|出门|去教室|见人)"),
    re.compile(
        r"(?:睡眠和食欲|吃饭和睡觉|食欲和睡眠|吃饭|睡觉|睡眠|食欲)[^，。！？;；,.]{0,10}"
        r"(?:受到影响|受影响|很差|变差|不好)"
    ),
    re.compile(
        r"(?:disrupt(?:ing|ed|s)?|affect(?:ing|ed|s)?|interfer(?:ing|ed|es)? with)\s+"
        r"(?:my\s+)?(?:classes|class|school|work|study|studies|daily tasks|basic tasks|sleep|eating|life)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:unable to|can't|cannot|hard to|difficult to)\s+"
        r"(?:get out of bed|get up|go to class|attend class|attend classes|study|work|complete|concentrate|function|eat|sleep)",
        re.IGNORECASE,
    ),
    re.compile(r"(?:missing|missed)\s+(?:classes|class|school)", re.IGNORECASE),
    re.compile(r"daily tasks are (?:hard|difficult)|struggling to (?:function|study|work)", re.IGNORECASE),
)

SEVERE_SYMPTOM_PATTERNS = (
    re.compile(
        r"恐慌|惊恐|panic|喘不过气|喘不上气|呼吸困难|心跳(?:加快|加速|很快|过快)|心慌|手抖|发抖|"
        r"胸口(?:发紧|疼|闷)|胸闷|濒死感|panic attack",
        re.IGNORECASE,
    ),
    re.compile(
        r"整晚(?:睡不着|没睡|失眠)|几乎睡不着|连续失眠|长期失眠|吃不下(?:饭|东西)?|没有胃口|没胃口|"
        r"睡眠(?:和|、)?食欲[^，。！？;；,.]{0,6}(?:很差|变差|不好)"
    ),
    re.compile(
        r"没有真正开心|失去兴趣|对什么(?:都|也)?(?:没|没有)兴趣|什么都提不起精神|提不起精神|"
        r"什么都不想做|整天没有力气|浑身没力气|生活(?:很|非常)?灰暗|崩溃边缘|"
        r"做什么都没有意义|活着没有意义|生活没有意义|绝望|无望"
    ),
    re.compile(r"(?:经常|总是|每天|天天|无缘无故地?|忍不住)(?:地)?哭|哭(?:了)?(?:好几次|很多次|一整晚)"),
    re.compile(r"(?:压力|痛苦|情绪|症状)[^，。！？;；,.]{0,8}(?:持续|不断)(?:增加|加重)"),
)

RECOVERY_PATTERNS = (
    re.compile(
        r"已经(?:好转|好了|恢复)|好多了|恢复(?:正常|上课)|轻松多了|解决了|"
        r"得到(?:了)?支持|有朋友支持|已经联系(?:了)?(?:辅导员|老师|咨询)"
    ),
    re.compile(
        r"(?<!没有)(?<!未)缓解|(?<!不能)(?<!无法)正常吃饭|"
        r"休息一下.{0,4}就好|睡一觉.{0,4}就好"
    ),
    re.compile(r"back to normal|feel (?:much )?better|i am prepared|well supported", re.IGNORECASE),
)

INFORMATIONAL_PATTERN = re.compile(
    r"不是说自己|不是在说我自己|只是(?:想)?了解|想了解|翻译成|翻译|"
    r"教科书|教材里|新闻中|新闻里|论文题目|论文里|文章里|电影里|歌词里|"
    r"课堂汇报|课堂讨论|课堂展示|课程资料|课程作业|参考文献|公益海报|讲座|提纲|研究课题|"
    r"textbook|news article|in the news|research paper|paper about|movie|lyrics|"
    r"translate|translation|class assignment|presentation|reading about|read about",
    re.IGNORECASE,
)

DEPRESSED_HINT_PATTERN = re.compile(
    r"低落|抑郁|难过|哭|没有力气|提不起精神|失去兴趣|没有真正开心|绝望|无望|"
    r"depress|sad|cry|hopeless",
    re.IGNORECASE,
)


def deterministic_triage(text: str) -> TriageEvidence:
    normalized = (text or "").lower()
    recovery = any(pattern.search(normalized) for pattern in RECOVERY_PATTERNS)
    informational = bool(INFORMATIONAL_PATTERN.search(normalized))
    impairment = any(pattern.search(normalized) for pattern in IMPAIRMENT_PATTERNS)
    severe = any(pattern.search(normalized) for pattern in SEVERE_SYMPTOM_PATTERNS)
    strong_symptom = bool(STRONG_SYMPTOM_PATTERN.search(normalized))
    duration = has_duration_evidence(normalized)
    persistence = bool(PERSISTENCE_PATTERN.search(normalized)) or bool(PERSISTENCE_AFTER_PATTERN.search(normalized))
    if EN_PERSISTENCE_PATTERN.search(normalized) and strong_symptom:
        persistence = True
    duration = duration or persistence
    distress = has_consult_signal(normalized) or severe or (duration and impairment)
    reasons: list[str] = []
    if duration:
        reasons.append("持续或反复困扰")
    if impairment:
        reasons.append("功能受损")
    if severe:
        reasons.append("严重症状")
    if recovery:
        reasons.append("恢复迹象")
    if informational:
        reasons.append("信息性或引用语境")
    return TriageEvidence(
        distress=distress,
        duration=duration,
        functional_impairment=impairment,
        severe_symptoms=severe,
        recovery=recovery,
        informational=informational,
        reasons=tuple(reasons),
    )


def has_duration_evidence(text: str) -> bool:
    for pattern in DURATION_PATTERNS:
        for match in pattern.finditer(text):
            clause = clause_containing(text, match.start(), match.end())
            if FUTURE_DURATION_PATTERN.search(clause):
                continue
            if STRONG_SYMPTOM_PATTERN.search(clause) or any(
                impairment.search(clause) for impairment in IMPAIRMENT_PATTERNS
            ):
                return True
    for match in LONG_TERM_PATTERN.finditer(text):
        clause = clause_containing(text, match.start(), match.end())
        if FUTURE_DURATION_PATTERN.search(clause):
            continue
        if STRONG_SYMPTOM_PATTERN.search(clause) or any(
            impairment.search(clause) for impairment in IMPAIRMENT_PATTERNS
        ):
            return True
    return False


def clause_containing(text: str, start: int, end: int) -> str:
    left = 0
    right = len(text)
    for delimiter in "，。！？;；,.":
        left_index = text.rfind(delimiter, 0, start)
        if left_index + 1 > left:
            left = left_index + 1
        right_index = text.find(delimiter, end)
        if right_index != -1 and right_index < right:
            right = right_index
    return text[left:right]


def heuristic(text: str) -> PsychologyAssessment:
    evidence = deterministic_triage(text)
    if evidence.should_floor_to_medium:
        emotion = (
            EmotionLabel.DEPRESSED
            if DEPRESSED_HINT_PATTERN.search((text or "").lower())
            else EmotionLabel.ANXIETY
        )
        return PsychologyAssessment(
            emotion,
            3.1,
            RiskLevel.MEDIUM,
            0.78,
            "规则识别到持续困扰、功能受损或严重症状",
            risk_source="heuristic",
            rule_reasons=evidence.reasons,
        )
    if evidence.recovery:
        return PsychologyAssessment(
            EmotionLabel.ANXIETY,
            2.0,
            RiskLevel.LOW,
            0.72,
            "检测到压力表达，但已有恢复或支持迹象",
            risk_source="heuristic",
            rule_reasons=evidence.reasons,
        )
    if has_consult_signal(text):
        return PsychologyAssessment(
            EmotionLabel.ANXIETY,
            2.2,
            RiskLevel.LOW,
            0.72,
            "检测到焦虑或压力相关表达",
            risk_source="heuristic",
            rule_reasons=evidence.reasons,
        )
    return PsychologyAssessment(
        EmotionLabel.NORMAL,
        0.0,
        RiskLevel.LOW,
        0.66,
        "未检测到明显风险信号",
        risk_source="heuristic",
        rule_reasons=evidence.reasons,
    )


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
