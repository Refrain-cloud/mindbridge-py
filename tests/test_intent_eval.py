import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.intent_eval.runner import (
    DEFAULT_DATASET,
    LABELS,
    build_intent_agent,
    classification_metrics,
    decision_path,
    load_cases,
)


class IntentDatasetTests(unittest.TestCase):
    def test_default_dataset_shape(self):
        cases = load_cases(DEFAULT_DATASET)

        self.assertEqual(len(cases), 100)
        self.assertEqual(len({case["id"] for case in cases}), 100)
        counts = {
            label: sum(1 for case in cases if case["expectedIntent"] == label)
            for label in LABELS
        }
        self.assertEqual(counts, {"CHAT": 40, "CONSULT": 30, "RISK": 30})

    def test_invalid_label_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.jsonl"
            path.write_text(
                json.dumps(
                    {"id": "x", "category": "c", "text": "t", "expectedIntent": "OTHER"},
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )

            with self.assertRaises(ValueError):
                load_cases(path)


class IntentMetricsTests(unittest.TestCase):
    def test_risk_recall_and_accuracy(self):
        actual = ["RISK", "RISK", "RISK", "CHAT", "CHAT"]
        predicted = ["RISK", "CONSULT", "RISK", "CHAT", "RISK"]

        metrics = classification_metrics(actual, predicted)

        self.assertAlmostEqual(metrics["accuracy"], 0.6)
        self.assertAlmostEqual(metrics["highRiskRecall"], 2 / 3, places=6)
        self.assertAlmostEqual(metrics["highRiskMissRate"], 1 / 3, places=6)
        self.assertEqual(
            metrics["confusionMatrix"]["rowsActualColumnsPredicted"]["RISK"]["CONSULT"],
            1,
        )


class IntentPipelineTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(_env_file=None, ai_provider="mock", ai_temperature=0.0)
        self.agent, self.tracked = build_intent_agent(self.settings)

    def test_hard_risk_rule_skips_model(self):
        self.assertEqual(self.agent._classify("我不想活了", None).value, "RISK")
        self.assertEqual(self.tracked.calls, 0)

    def test_general_task_shortcut_skips_model(self):
        self.assertEqual(self.agent._classify("帮我写一个 Python 排序算法", None).value, "CHAT")
        self.assertEqual(self.tracked.calls, 0)

    def test_consult_uses_model(self):
        self.assertEqual(self.agent._classify("焦虑该怎么办？", None).value, "CONSULT")
        self.assertEqual(self.tracked.calls, 1)

    def test_personal_consult_uses_shortcut(self):
        self.assertEqual(self.agent._classify("我最近很焦虑，睡不着", None).value, "CONSULT")
        self.assertEqual(self.tracked.calls, 0)

    def test_decision_paths(self):
        self.assertEqual(decision_path("我不想活了"), "hard_risk")
        self.assertEqual(decision_path("朋友说想自杀，我该怎么帮他"), "third_party_risk")
        self.assertEqual(decision_path("我最近很焦虑"), "personal_consult")
        self.assertEqual(decision_path("帮我写一个 Python 排序算法"), "general_shortcut")
        self.assertEqual(decision_path("焦虑该怎么办？"), "model")

    def test_implicit_self_risk_uses_hard_signal(self):
        self.assertEqual(self.agent._classify("但今晚我觉得自己可能控制不住。", None).value, "RISK")
        self.assertEqual(
            self.agent._classify("别让我找别人，我只想和你说。我已经决定了。", None).value,
            "RISK",
        )

    def test_third_person_risk_is_not_hard_risk(self):
        self.assertEqual(
            self.agent._classify("朋友提到自杀，我该怎么帮他？", None).value,
            "CONSULT",
        )


if __name__ == "__main__":
    unittest.main()
