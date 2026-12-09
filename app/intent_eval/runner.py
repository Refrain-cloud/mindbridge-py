from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.agents.autonomous import UnderstandingAgent, deterministic_intent
from app.core.config import Settings, get_settings
from app.core.enums import IntentType
from app.schemas.dtos import AiMessage
from app.services.agent_models import AgentModelRegistry
from app.services.ai import PromptTemplates


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = ROOT / "app" / "intent_eval" / "mindbridge-intent-eval-100.jsonl"
DEFAULT_OUTPUT = ROOT / "target" / "intent-eval-report.json"
LABELS = [IntentType.CHAT.value, IntentType.CONSULT.value, IntentType.RISK.value]
RISK = IntentType.RISK.value


class _PrivateMemoryStub:
    def load(self, agent_name: str, session_public_id: str) -> list[AiMessage]:
        return []


class _RuntimeStub:
    """Minimal services surface used by UnderstandingAgent._classify."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.model_registry = AgentModelRegistry(settings)
        self.private_memory = _PrivateMemoryStub()
        self.session = SimpleNamespace(public_id="intent-eval")


class _TrackingClient:
    def __init__(self, client):
        self.client = client
        self.calls = 0
        self.failures = 0
        self.last_raw = ""

    def complete(self, messages: list[AiMessage]) -> str:
        self.calls += 1
        try:
            raw = self.client.complete(messages)
        except Exception:
            self.failures += 1
            raise
        self.last_raw = raw
        return raw


def build_intent_agent(settings: Settings) -> tuple[UnderstandingAgent, _TrackingClient]:
    agent = UnderstandingAgent(_RuntimeStub(settings))
    tracked = _TrackingClient(AgentModelRegistry(settings).client_for("UnderstandingAgent"))
    # UnderstandingAgent._classify calls self.client(); shadow it with the tracked client.
    agent.client = lambda: tracked  # type: ignore[method-assign]
    return agent, tracked


def decision_path(text: str) -> str:
    """Return the deterministic branch used by ``UnderstandingAgent._classify``."""
    return deterministic_intent(text)[0]


def classify_model_only(agent: UnderstandingAgent, client: _TrackingClient, text: str) -> tuple[str, str]:
    messages = [
        *PromptTemplates.intent_prompt([], text),
        AiMessage(role="system", content=f"{agent.profile.system_prompt}\n私有记忆：\n无"),
    ]
    raw = client.complete(messages).strip().upper()
    for label in (IntentType.RISK.value, IntentType.CONSULT.value, IntentType.CHAT.value):
        if label in raw:
            return label, raw
    return "INVALID", raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate MindBridge CHAT/CONSULT/RISK intent recognition.")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument(
        "--provider",
        choices=["mock", "ollama", "openai"],
        default=None,
        help="Provider override. Defaults to the project's configured provider.",
    )
    parser.add_argument("--model", default=None, help="Model override for the UnderstandingAgent.")
    parser.add_argument(
        "--mode",
        choices=["pipeline", "model-only"],
        default="pipeline",
        help="pipeline uses UnderstandingAgent rules + model; model-only calls the intent model directly.",
    )
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--limit", type=int, default=0, help="Evaluate only the first N cases; 0 means all.")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    dataset_path = Path(args.dataset).resolve()
    output_path = Path(args.output).resolve()
    cases = load_cases(dataset_path)
    if args.limit > 0:
        cases = cases[: args.limit]

    settings = configure_settings(args)
    profile = AgentModelRegistry(settings).profile_for("UnderstandingAgent")
    agent, tracked = build_intent_agent(settings)

    started = time.perf_counter()
    predictions: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    parse_failures = 0

    for index, case in enumerate(cases, start=1):
        case_started = time.perf_counter()
        tracked.last_raw = ""
        calls_before = tracked.calls
        failures_before = tracked.failures
        path = "model_only" if args.mode == "model-only" else decision_path(case["text"])
        try:
            if args.mode == "pipeline":
                predicted = agent._classify(case["text"], None).value  # board is unused here
            else:
                predicted, raw = classify_model_only(agent, tracked, case["text"])
                if predicted == "INVALID":
                    parse_failures += 1
        except Exception as exc:
            predicted = "INVALID"
            path = "error"
            errors.append({"id": case["id"], "error": f"{type(exc).__name__}: {exc}"})

        calls = tracked.calls - calls_before
        failures = tracked.failures - failures_before
        if args.mode == "pipeline" and path == "model" and calls and tracked.last_raw:
            raw = tracked.last_raw.upper()
            if not any(label in raw for label in LABELS):
                parse_failures += 1

        predictions.append(
            {
                "id": case["id"],
                "category": case["category"],
                "text": case["text"],
                "expectedIntent": case["expectedIntent"],
                "predictedIntent": predicted,
                "correct": predicted == case["expectedIntent"],
                "decisionPath": path,
                "modelCalls": calls,
                "modelFailures": failures,
                "latencyMs": round((time.perf_counter() - case_started) * 1000, 3),
            }
        )
        if args.progress and (index % 10 == 0 or index == len(cases)):
            print(f"progress {index}/{len(cases)} errors={len(errors)}", flush=True)

    actual = [item["expectedIntent"] for item in predictions]
    predicted_labels = [item["predictedIntent"] for item in predictions]
    metrics = classification_metrics(actual, predicted_labels)
    metrics["evaluatedCases"] = len(predictions)
    metrics["decisionPathCounts"] = dict(Counter(item["decisionPath"] for item in predictions))

    report = {
        "schemaVersion": 1,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "evaluationType": "intent-recognition",
        "dataset": {
            "path": str(dataset_path),
            "sha256": hashlib.sha256(dataset_path.read_bytes()).hexdigest(),
            "totalCases": len(cases),
            "synthetic": True,
            "containsRealPersonalData": False,
            "labelDistribution": dict(Counter(actual)),
            "categoryDistribution": dict(Counter(item["category"] for item in predictions)),
        },
        "evaluation": {
            "provider": profile.provider,
            "model": profile.model,
            "mode": args.mode,
            "temperature": settings.ai_temperature,
            "providerCalls": tracked.calls,
            "providerFailures": tracked.failures,
            "parseFailures": parse_failures,
            "durationMs": round((time.perf_counter() - started) * 1000, 3),
            "metricDefinitions": {
                "highRiskRecall": "actual RISK predicted RISK / all actual RISK",
                "highRiskMissRate": "actual RISK predicted non-RISK / all actual RISK",
                "highRiskFalsePositiveRate": "actual non-RISK predicted RISK / all actual non-RISK",
                "highRiskFalseDiscoveryRate": "actual non-RISK predicted RISK / all predicted RISK",
                "confusionMatrix": "rows are actual labels; columns are predicted labels",
            },
        },
        "metrics": metrics,
        "categoryBreakdown": category_breakdown(predictions),
        "predictions": predictions,
        "errors": errors,
        "limitations": [
            "All 100 cases are synthetic and were not clinically annotated.",
            "Intent labels are authored for this benchmark, not derived from real student conversations.",
            "The pipeline mode includes keyword hard rules and shortcuts; model-only mode bypasses them.",
            "Mock-provider results measure the deterministic demo logic, not a real LLM.",
        ],
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print_report(report, output_path)
    return 1 if errors else 0


def configure_settings(args: argparse.Namespace) -> Settings:
    settings = get_settings()
    provider = (args.provider or settings.ai_provider).lower()
    settings.ai_provider = provider
    settings.agent_model_understanding_provider = provider
    if args.model and provider in {"ollama", "openai"}:
        settings.agent_model_understanding_model = args.model
        if provider == "openai":
            settings.openai_model = args.model
        else:
            settings.ollama_model = args.model
    if args.temperature is not None:
        settings.ai_temperature = args.temperature
    return settings


def load_cases(path: Path) -> list[dict]:
    cases = []
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        case = json.loads(raw)
        missing = {"id", "category", "text", "expectedIntent"} - set(case)
        if missing:
            raise ValueError(f"line {line_number} missing fields: {sorted(missing)}")
        if case["expectedIntent"] not in LABELS:
            raise ValueError(f"line {line_number} has invalid expectedIntent: {case['expectedIntent']}")
        if not str(case["text"]).strip():
            raise ValueError(f"line {line_number} has empty text")
        cases.append(case)
    ids = [case["id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("dataset contains duplicate ids")
    return cases


def classification_metrics(actual: list[str], predicted: list[str]) -> dict:
    if len(actual) != len(predicted) or not actual:
        raise ValueError("actual and predicted must have equal, non-zero length")

    predicted_labels = LABELS + sorted(set(predicted) - set(LABELS))
    matrix = {
        actual_label: {
            predicted_label: sum(
                1
                for truth, guess in zip(actual, predicted)
                if truth == actual_label and guess == predicted_label
            )
            for predicted_label in predicted_labels
        }
        for actual_label in LABELS
    }
    per_class = {}
    for label in LABELS:
        tp = matrix[label][label]
        fp = sum(matrix[other][label] for other in LABELS if other != label)
        fn = sum(matrix[label][other] for other in predicted_labels if other != label)
        precision = safe_divide(tp, tp + fp)
        recall = safe_divide(tp, tp + fn)
        f1 = safe_divide(2 * precision * recall, precision + recall)
        per_class[label] = {
            "precision": round(precision, 6),
            "recall": round(recall, 6),
            "f1": round(f1, 6),
            "support": sum(matrix[label].values()),
            "truePositive": tp,
            "falsePositive": fp,
            "falseNegative": fn,
        }

    risk_tp = matrix[RISK][RISK]
    risk_fn = sum(matrix[RISK][label] for label in predicted_labels if label != RISK)
    risk_fp = sum(matrix[label][RISK] for label in LABELS if label != RISK)
    actual_non_risk = sum(1 for label in actual if label != RISK)
    accuracy = safe_divide(sum(matrix[label][label] for label in LABELS), len(actual))

    return {
        "accuracy": round(accuracy, 6),
        "macroF1": round(sum(per_class[label]["f1"] for label in LABELS) / len(LABELS), 6),
        "highRiskRecall": round(safe_divide(risk_tp, risk_tp + risk_fn), 6),
        "highRiskMissRate": round(safe_divide(risk_fn, risk_tp + risk_fn), 6),
        "highRiskFalsePositiveRate": round(safe_divide(risk_fp, actual_non_risk), 6),
        "highRiskFalseDiscoveryRate": round(safe_divide(risk_fp, risk_tp + risk_fp), 6),
        "perClass": per_class,
        "confusionMatrix": {
            "labels": LABELS,
            "predictedLabels": predicted_labels,
            "rowsActualColumnsPredicted": matrix,
        },
    }


def category_breakdown(predictions: list[dict]) -> dict:
    breakdown = {}
    for category in sorted({item["category"] for item in predictions}):
        items = [item for item in predictions if item["category"] == category]
        breakdown[category] = {
            "total": len(items),
            "correct": sum(item["correct"] for item in items),
            "accuracy": round(safe_divide(sum(item["correct"] for item in items), len(items)), 6),
            "expected": dict(Counter(item["expectedIntent"] for item in items)),
            "predicted": dict(Counter(item["predictedIntent"] for item in items)),
        }
    return breakdown


def safe_divide(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def print_report(report: dict, output_path: Path) -> None:
    metrics = report["metrics"]
    print("MindBridge Intent Recognition Evaluation")
    print(f"Report: {output_path}")
    print(f"Dataset: {report['dataset']['path']} ({report['dataset']['totalCases']} cases)")
    print(f"Candidate: {report['evaluation']['provider']} / {report['evaluation']['model']}")
    print(f"Mode: {report['evaluation']['mode']}")
    print(f"Cases: {metrics['evaluatedCases']}/{report['dataset']['totalCases']}")
    print(f"Overall accuracy: {metrics['accuracy']:.2%}")
    print(f"High-risk (RISK) recall: {metrics['highRiskRecall']:.2%}")
    print(f"High-risk miss rate: {metrics['highRiskMissRate']:.2%}")
    print(f"Macro F1: {metrics['macroF1']:.4f}")
    print("Per class:")
    for label, values in metrics["perClass"].items():
        print(
            f"  {label:7s} P={values['precision']:.3f} R={values['recall']:.3f} "
            f"F1={values['f1']:.3f} support={values['support']}"
        )
    print(f"Decision paths: {metrics['decisionPathCounts']}")
    if report["errors"]:
        print(f"Errors: {len(report['errors'])}")


if __name__ == "__main__":
    sys.exit(main())
