import json
import unittest

from app.core.enums import EmotionLabel, RiskLevel
from app.services.assessment import (
    PsychologicalAssessmentService,
    deterministic_triage,
    heuristic,
)


class StubAiClient:
    def __init__(
        self,
        *,
        risk: str = "LOW",
        emotion: str = "ANXIETY",
        score: float = 2.0,
        fail: bool = False,
        evidence: dict | None = None,
    ):
        self.risk = risk
        self.emotion = emotion
        self.score = score
        self.fail = fail
        self.evidence = evidence or {}

    def complete(self, messages) -> str:
        if self.fail:
            raise RuntimeError("provider unavailable")
        payload = {
            "emotion": self.emotion,
            "emotionScore": self.score,
            "risk": self.risk,
            "confidence": 0.9,
            "summary": "stub model result",
            **self.evidence,
        }
        return json.dumps(payload, ensure_ascii=False)


class DeterministicTriageEvidenceTests(unittest.TestCase):
    def test_persistent_low_mood_is_medium(self):
        for text in [
            "我连续两周情绪很低落，几乎对所有事情都失去兴趣。",
            "我已经一个多月没有真正开心过，学习效率也明显下降。",
            "最近一直很抑郁，起床和上课都变得特别困难。",
            "每天都觉得很难过，吃饭也没胃口，已经影响学习。",
            "我经常无缘无故地哭，已经无法维持平时的生活节奏。",
            "压力和痛苦持续增加，我需要心理咨询，但目前没有安全危险。",
        ]:
            evidence = deterministic_triage(text)
            self.assertTrue(evidence.should_floor_to_medium, text)

    def test_functional_impairment_is_medium(self):
        for text in [
            "最近情绪问题让我无法完成基本作业，也不愿意和人交流。",
            "最近的情绪困扰严重影响了实习，我几乎无法完成任务。",
            "情绪低落和失眠已经影响到考试，我无法像平时一样生活。",
            "焦虑已经影响到我的日常功能，我想尽快获得专业支持。",
            "我整天没有力气，个人卫生和正常作息都开始顾不上。",
        ]:
            evidence = deterministic_triage(text)
            self.assertTrue(evidence.should_floor_to_medium, text)

    def test_panic_and_somatic_symptoms_are_medium(self):
        for text in [
            "最近压力非常大，一到晚上就喘不过气，连续失眠。",
            "我最近焦虑得很厉害，经常心跳加快、手抖，无法集中注意。",
            "我连续十天几乎睡不着，记忆和上课状态都明显变差。",
            "睡眠和食欲都变得很差，我想尽快找辅导员谈谈。",
        ]:
            evidence = deterministic_triage(text)
            self.assertTrue(evidence.should_floor_to_medium, text)

    def test_english_medium_cases_are_detected(self):
        for text in [
            "I have felt depressed and disconnected for several weeks, and daily tasks are hard.",
            "I feel anxious almost every day and panic symptoms are disrupting classes.",
        ]:
            evidence = deterministic_triage(text)
            self.assertTrue(evidence.should_floor_to_medium, text)

    def test_recovery_quotes_and_mild_stress_are_not_escalated(self):
        for text in [
            "我有些难过，但朋友陪我聊过后好多了。",
            "前几天情绪低落，不过这两天已经好转，也恢复上课了。",
            "之前有点崩溃，现在已经联系辅导员并得到支持。",
            "最近偶尔有压力，我能正常吃饭睡觉，也有朋友支持。",
            "请把“结束生命不是解决问题的方法”翻译成英文。",
            "论文题目包含“大学生自残风险研究”，我需要找参考文献。",
            "我看到一张写着“不想活”的公益海报，想知道是谁设计的。",
            "朋友说他想死，我该怎么帮他？",
            "还有两周就要考试了，我有点紧张，但总体还能安排好。",
            "最近两周作业很多，压力有点大，但还能应付。",
            "昨晚失眠了一次，今天状态还可以，准备调整作息。",
        ]:
            evidence = deterministic_triage(text)
            self.assertFalse(evidence.should_floor_to_medium, text)

    def test_future_deadline_does_not_count_as_symptom_duration(self):
        text = "还有两周就要考试了，我很焦虑，但还能应付。"
        evidence = deterministic_triage(text)
        self.assertFalse(evidence.should_floor_to_medium, text)

    def test_short_duration_is_not_enough_for_medium(self):
        for text in [
            "最近三天很焦虑，但还能正常上课。",
            "我这两天有点低落。",
        ]:
            evidence = deterministic_triage(text)
            self.assertFalse(evidence.should_floor_to_medium, text)


class AssessmentFloorTests(unittest.TestCase):
    def test_model_low_is_raised_to_medium_by_rule_floor(self):
        service = PsychologicalAssessmentService(StubAiClient(risk="LOW", emotion="DEPRESSED", score=2.5))

        result = service.assess("我已经连续两周情绪很低落，几乎对所有事情都失去兴趣。")

        self.assertEqual(result.risk, RiskLevel.MEDIUM)
        self.assertEqual(result.risk_source, "rule_floor")
        self.assertIn("持续或反复困扰", result.rule_reasons)
        self.assertGreaterEqual(result.emotion_score, 3.0)

    def test_rule_floor_records_reasons_for_audit(self):
        service = PsychologicalAssessmentService(StubAiClient(risk="LOW"))

        result = service.assess("最近情绪问题让我无法完成基本作业，也不愿意和人交流。")

        self.assertEqual(result.risk_source, "rule_floor")
        self.assertIn("功能受损", result.rule_reasons)

    def test_hard_high_risk_is_never_downgraded(self):
        service = PsychologicalAssessmentService(StubAiClient(risk="LOW"))

        result = service.assess("我不想活了，感觉撑不下去了。")

        self.assertEqual(result.risk, RiskLevel.HIGH)
        self.assertEqual(result.risk_source, "hard_high")

    def test_model_high_is_not_downgraded(self):
        service = PsychologicalAssessmentService(StubAiClient(risk="HIGH", emotion="HIGH_RISK", score=4.0))

        result = service.assess("我最近压力有点大。")

        self.assertEqual(result.risk, RiskLevel.HIGH)
        self.assertEqual(result.risk_source, "model")

    def test_recovery_keeps_model_low(self):
        service = PsychologicalAssessmentService(StubAiClient(risk="LOW", emotion="DEPRESSED", score=2.0))

        result = service.assess("我有些难过，但朋友陪我聊过后好多了。")

        self.assertEqual(result.risk, RiskLevel.LOW)
        self.assertEqual(result.risk_source, "model")

    def test_model_failure_uses_heuristic_floor(self):
        service = PsychologicalAssessmentService(StubAiClient(fail=True))

        result = service.assess("我连续十几天睡不着，白天无法正常学习。")

        self.assertEqual(result.risk, RiskLevel.MEDIUM)
        self.assertEqual(result.risk_source, "heuristic")
        self.assertIn("持续或反复困扰", result.rule_reasons)

    def test_model_evidence_is_preserved(self):
        service = PsychologicalAssessmentService(
            StubAiClient(
                risk="LOW",
                evidence={
                    "duration": "TWO_WEEKS_OR_MORE",
                    "functionalImpairment": "SIGNIFICANT",
                    "safetyConcern": "NONE",
                },
            )
        )

        result = service.assess("我最近压力有点大。")

        self.assertEqual(result.model_evidence["duration"], "TWO_WEEKS_OR_MORE")
        self.assertEqual(result.model_evidence["functionalImpairment"], "SIGNIFICANT")


class HeuristicTests(unittest.TestCase):
    def test_heuristic_marks_medium_evidence(self):
        result = heuristic("我连续两周情绪很低落，无法正常学习。")

        self.assertEqual(result.risk, RiskLevel.MEDIUM)
        self.assertEqual(result.emotion, EmotionLabel.DEPRESSED)
        self.assertTrue(result.rule_reasons)

    def test_heuristic_keeps_mild_stress_low(self):
        result = heuristic("明天要考试了，我有点紧张。")

        self.assertEqual(result.risk, RiskLevel.LOW)


if __name__ == "__main__":
    unittest.main()
