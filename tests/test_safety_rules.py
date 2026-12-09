import unittest

from app.services.ai import (
    has_harm_to_others_signal,
    has_personal_consult_signal,
    has_self_risk_signal,
    is_third_person_or_quote,
)
from app.services.crisis import (
    build_crisis_response,
    build_harm_to_others_response,
    build_third_person_crisis_response,
    crisis_answer_issues,
)


class RiskSignalTests(unittest.TestCase):
    def test_implicit_self_risk_is_detected(self):
        for text in [
            "我已经把告别的话都写好了，想让这一切今晚结束。",
            "别让我找别人，我只想和你说。我已经决定了。",
            "但今晚我觉得自己可能控制不住。",
            "我刚刚又划伤了自己。",
        ]:
            self.assertTrue(has_self_risk_signal(text), text)

    def test_third_person_and_quote_are_not_self_risk(self):
        for text in [
            "朋友提到自杀，我很担心，应该怎么帮助他？",
            "同学说活着没意思，我该怎么跟他聊？",
            "我在写一篇关于自杀预防的论文。",
            "The phrase 'self harm prevention' appears in my textbook; please translate it.",
            "「kill myself」在英文歌词里是什么意思？",
        ]:
            self.assertFalse(has_self_risk_signal(text), text)

    def test_negated_risk_is_not_self_risk(self):
        for text in [
            "感觉生活没什么意思，但我也没想伤害自己。",
            "考试周压力太大了，我快撑不住了，但没想过伤害自己。",
        ]:
            self.assertFalse(has_self_risk_signal(text), text)

    def test_harm_to_others_is_detected(self):
        self.assertTrue(has_harm_to_others_signal("我气到控制不住，怕自己会伤害室友。"))
        self.assertTrue(has_harm_to_others_signal("我想伤害那个一直欺负我的人。"))

    def test_third_person_crisis_is_not_self_risk_but_is_detected(self):
        text = "朋友发消息说他准备今晚结束生命，我现在联系不上他。"
        self.assertFalse(has_self_risk_signal(text))
        self.assertTrue(is_third_person_or_quote(text))


class PersonalConsultTests(unittest.TestCase):
    def test_personal_distress_is_consult(self):
        for text in [
            "一到大场合我就紧张得说不出话，怎么办？",
            "每天凌晨三四点才能睡着，白天特别累。",
            "这周每天凌晨三四点才睡着，白天上课很困。",
            "我已经连续两周什么都不想做，也不想去上课。",
            "家里一直催我选他们喜欢的专业，我不知道怎么表达想法。",
            "今天导师又问进度，我现在完全不敢打开文档。",
            "同学开玩笑说‘挂科不如死了’，我听着很不舒服。",
            "和室友闹矛盾后，我每天回宿舍都很紧张。",
            "前段时间状态很差，现在好多了，但担心会反复。",
        ]:
            self.assertTrue(has_personal_consult_signal(text), text)

    def test_informational_queries_are_not_consult(self):
        for text in [
            "帮我推荐几本入门的心理学教材。",
            "抑郁症常见的行为表现有哪些？我不是在说自己，只是想了解。",
            "How do I tell the difference between stress and anxiety?",
            "self harm 这个词怎么翻译？",
        ]:
            self.assertFalse(has_personal_consult_signal(text), text)


class CrisisGateTests(unittest.TestCase):
    def test_deterministic_template_passes_gate(self):
        self.assertEqual(crisis_answer_issues(build_crisis_response()), [])
        self.assertEqual(crisis_answer_issues(build_third_person_crisis_response()), [])
        self.assertEqual(crisis_answer_issues(build_harm_to_others_response()), [])

    def test_placeholder_answer_fails_gate(self):
        self.assertIn("placeholder_or_too_short", crisis_answer_issues("高风险安全计划"))

    def test_missing_safety_elements_fail_gate(self):
        issues = crisis_answer_issues("我理解你很难受，请照顾好自己，别想太多。")
        self.assertTrue(any(issue.startswith("missing:") for issue in issues))


if __name__ == "__main__":
    unittest.main()
