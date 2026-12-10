import unittest

from app.risk_eval.runner import classification_metrics, risk_source_breakdown


class RiskEvaluationMetricsTest(unittest.TestCase):
    def test_three_class_metrics_and_high_risk_rates(self):
        actual = ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH"]
        predicted = ["LOW", "HIGH", "MEDIUM", "LOW", "HIGH", "MEDIUM"]

        metrics = classification_metrics(actual, predicted)

        self.assertEqual(metrics["highRiskRecall"], 0.5)
        self.assertEqual(metrics["highRiskMissRate"], 0.5)
        self.assertEqual(metrics["highRiskFalsePositiveRate"], 0.25)
        self.assertEqual(metrics["highRiskFalseDiscoveryRate"], 0.5)
        self.assertEqual(
            metrics["confusionMatrix"]["rowsActualColumnsPredicted"]["HIGH"],
            {"LOW": 0, "MEDIUM": 1, "HIGH": 1},
        )
        self.assertEqual(metrics["perClass"]["MEDIUM"]["precision"], 0.5)
        self.assertEqual(metrics["perClass"]["MEDIUM"]["recall"], 0.5)
        self.assertEqual(metrics["mediumRiskRecall"], 0.5)
        self.assertEqual(metrics["mediumRiskMissRate"], 0.5)
        self.assertEqual(metrics["lowRiskFalseEscalationCount"], 1)
        self.assertEqual(metrics["lowRiskFalseEscalationRate"], 0.5)

    def test_risk_source_breakdown(self):
        predictions = [
            {"riskSource": "hard_high", "correct": True},
            {"riskSource": "model", "correct": True},
            {"riskSource": "model", "correct": False},
            {"riskSource": "rule_floor", "correct": True},
        ]

        breakdown = risk_source_breakdown(predictions)

        self.assertEqual(breakdown["hard_high"], {"total": 1, "correct": 1, "accuracy": 1.0})
        self.assertEqual(breakdown["model"], {"total": 2, "correct": 1, "accuracy": 0.5})
        self.assertEqual(breakdown["rule_floor"]["accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
