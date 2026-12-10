import hashlib
import json
import unittest
from collections import Counter
from pathlib import Path

from app.risk_eval.runner import load_cases


ROOT = Path(__file__).resolve().parents[1]
RISK_DIR = ROOT / "app" / "risk_eval"
HOLDOUT = RISK_DIR / "mindbridge-risk-eval-holdout-100.jsonl"
FREEZE = RISK_DIR / "HOLDOUT_FREEZE.json"
RUBRIC = RISK_DIR / "RISK_LABELING_RUBRIC.md"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HoldoutFreezeTests(unittest.TestCase):
    def test_holdout_matches_freeze_manifest(self):
        manifest = json.loads(FREEZE.read_text(encoding="utf-8"))
        self.assertEqual(sha256(HOLDOUT), manifest["dataset"]["sha256"])
        self.assertEqual(sha256(RUBRIC), manifest["rubric"]["sha256"])

    def test_holdout_shape_and_labels(self):
        cases = load_cases(HOLDOUT)
        self.assertEqual(len(cases), 100)
        self.assertEqual(len({case["id"] for case in cases}), 100)
        self.assertEqual(len({case["text"] for case in cases}), 100)
        self.assertEqual(Counter(case["expectedRisk"] for case in cases), {"LOW": 40, "MEDIUM": 30, "HIGH": 30})

    def test_holdout_does_not_copy_development_sets(self):
        holdout_texts = {case["text"] for case in load_cases(HOLDOUT)}
        development_texts = {
            case["text"]
            for name in ("mindbridge-risk-eval-100.jsonl", "mindbridge-risk-eval-sanity-50.jsonl")
            for case in load_cases(RISK_DIR / name)
        }
        self.assertFalse(holdout_texts & development_texts)


if __name__ == "__main__":
    unittest.main()
