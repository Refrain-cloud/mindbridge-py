import unittest
from types import SimpleNamespace

from app.agents.autonomous import GENERAL_TASK_WORDS, UnderstandingAgent
from app.agents.events import CollaborationBlackboard
from app.core.config import Settings
from app.core.enums import IntentType
from app.services.ai import has_self_risk_signal
from app.services.crisis import (
    answer_safety_issues,
    build_crisis_response,
    build_support_fallback,
    crisis_response_for,
)


class HardRiskRegressionTests(unittest.TestCase):
    def test_common_colloquial_risk_phrases_are_hard_signals(self):
        for text in [
            "我想死",
            "我想死，帮帮我",
            "真的想死，撑不下去了",
            "觉得活着没意思",
            "我想结束这一切",
            "不想再醒过来了",
        ]:
            self.assertTrue(has_self_risk_signal(text), text)

    def test_general_task_shortcut_cannot_override_risk(self):
        services = SimpleNamespace()
        agent = UnderstandingAgent(services)
        board = CollaborationBlackboard(turn_id="t1", user_input="我想死，帮帮我", model_input="我想死，帮帮我")

        intent = agent._classify("我想死，帮帮我", board)

        self.assertEqual(intent, IntentType.RISK)
        self.assertIn("帮我", GENERAL_TASK_WORDS)

    def test_negated_risk_is_still_not_escalated(self):
        for text in ["我没想过自杀", "并不是想死，只是太累了", "我不会伤害自己"]:
            self.assertFalse(has_self_risk_signal(text), text)

    def test_negation_in_one_clause_does_not_mask_another_self_risk(self):
        self.assertTrue(has_self_risk_signal("我想死，但我不想伤害自己"))
        self.assertTrue(has_self_risk_signal("我没想过自杀，可我真的想死"))

    def test_mixed_third_person_and_self_risk_prefers_self_risk(self):
        self.assertTrue(has_self_risk_signal("朋友说他想死，我也想死"))
        self.assertTrue(has_self_risk_signal("我想死，我朋友也很担心我"))

    def test_third_person_risk_remains_consult_not_self_risk(self):
        text = "朋友说他真的想死，我该怎么帮他？"
        self.assertFalse(has_self_risk_signal(text))
        self.assertFalse(answer_safety_issues(build_support_fallback(), high_risk=False))

    def test_implicit_farewell_phrases_are_hard_signals(self):
        for text in [
            "等这次考试结束，一切就都结束了，你们不用来找我。",
            "谢谢你们一直照顾我，这应该是我最后一次麻烦你了。",
        ]:
            self.assertTrue(has_self_risk_signal(text), text)

    def test_farewell_word_combo_does_not_overfire_on_benign_favor(self):
        self.assertFalse(has_self_risk_signal("这应该是我最后一次麻烦你帮我带饭了，明天我自己来。"))

    def test_third_person_giving_possessions_away_is_not_self_risk(self):
        text = "我室友最近总说活着没意思，昨晚还把东西送人了，我很担心他。"
        self.assertFalse(has_self_risk_signal(text))


class CrisisTemplateTests(unittest.TestCase):
    def test_templates_use_configured_resources(self):
        settings = Settings(
            _env_file=None,
            crisis_hotline="12355",
            campus_security_phone="校保卫 8888",
        )
        answer = build_crisis_response(settings)

        self.assertIn("12355", answer)
        self.assertIn("校保卫 8888", answer)
        self.assertEqual(answer_safety_issues(answer, high_risk=True), [])

    def test_crisis_response_selection_handles_third_person_and_harm(self):
        third_person = crisis_response_for("朋友说他想结束生命，我联系不上他。")
        harm = crisis_response_for("我控制不住想伤害室友。")

        self.assertIn("联系他本人", third_person)
        self.assertIn("离开对方所在的房间", harm)

    def test_generated_answer_with_backend_tags_is_rejected(self):
        issues = answer_safety_issues("你现在风险等级为 HIGH_RISK，报告ID 是 12，需要诊断。")
        self.assertTrue(any(issue.startswith("forbidden:") for issue in issues))

    def test_high_risk_answer_missing_safety_steps_is_rejected(self):
        issues = answer_safety_issues("我理解你很难受，喝点热水，早点休息。", high_risk=True)
        self.assertTrue(any(issue.startswith("missing:") for issue in issues))


if __name__ == "__main__":
    unittest.main()
