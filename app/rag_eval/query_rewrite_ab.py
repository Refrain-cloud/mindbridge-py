from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.agents.autonomous import ContextAgent
from app.core.bootstrap import create_schema, seed_data
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.evaluation.judge import sign_test_p_value
from app.rag_eval.runner import is_relevant, ndcg
from app.services.agent_models import AgentModelRegistry
from app.services.knowledge import KnowledgeService


DEFAULT_OUTPUT = Path("target/rag-eval-query-rewrite-ab.json")


class _PrivateMemoryStub:
    def load(self, agent_name: str, session_public_id: str) -> list:
        return []


class _RuntimeStub:
    """Minimal services surface used by ContextAgent._rewrite_query."""

    def __init__(self, settings):
        self.settings = settings
        self.model_registry = AgentModelRegistry(settings)
        self.private_memory = _PrivateMemoryStub()
        self.session = SimpleNamespace(public_id="rag-query-rewrite-ab")


def evaluate_results(results, case: dict, top_k: int) -> dict:
    expected_sources = {source.lower() for source in case.get("expectedSources", [])}
    expected_terms = [term.lower() for term in case.get("expectedTerms", [])]
    items = []
    first_rank = 0
    relevant_count = 0
    for index, item in enumerate(results, start=1):
        relevant = is_relevant(item.source, item.content, expected_sources, expected_terms)
        if relevant:
            relevant_count += 1
            if first_rank == 0:
                first_rank = index
        items.append(
            {
                "rank": index,
                "source": item.source,
                "score": item.score,
                "relevant": relevant,
            }
        )
    hit = first_rank > 0
    return {
        "hit": hit,
        "firstRelevantRank": first_rank,
        "recallAtK": 1.0 if hit else 0.0,
        "precisionAtK": relevant_count / top_k if top_k else 0.0,
        "reciprocalRank": 1.0 / first_rank if hit else 0.0,
        "ndcgAtK": ndcg(items),
        "retrieved": items,
    }


def _mean(values: list[float]) -> float:
    return round(statistics.mean(values), 6) if values else 0.0


def _bootstrap_ci(values: list[float], samples: int, seed: int = 42) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    rng = random.Random(seed)
    n = len(values)
    means = []
    for _ in range(samples):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)
    means.sort()
    low = means[int(0.025 * samples)]
    high = means[int(0.975 * samples) - 1]
    return round(low, 6), round(high, 6)


def _language(question: str) -> str:
    return "en" if re.search(r"[A-Za-z]", question) else "zh"


def _summarize(predictions: list[dict], metric: str) -> dict:
    raw = [item["raw"][metric] for item in predictions]
    rewritten = [item["rewrite"][metric] for item in predictions]
    deltas = [item["delta"][metric] for item in predictions]
    wins = sum(1 for delta in deltas if delta > 1e-9)
    losses = sum(1 for delta in deltas if delta < -1e-9)
    ties = len(deltas) - wins - losses
    return {
        "rawMean": _mean(raw),
        "rewriteMean": _mean(rewritten),
        "deltaMean": _mean(deltas),
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "signTestPValue": sign_test_p_value(wins, losses),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline paired A/B: raw query vs rewritten query for RAG.")
    parser.add_argument("--dataset", default=None, help="Defaults to RAG_EVAL_DATASET.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--limit", type=int, default=0, help="Evaluate only the first N cases.")
    parser.add_argument("--top-k", type=int, default=0, help="Defaults to KNOWLEDGE_TOP_K.")
    parser.add_argument("--bootstrap-samples", type=int, default=2000)
    parser.add_argument("--temperature", type=float, default=0.0, help="Rewrite model temperature for reproducibility.")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args(argv)

    settings = get_settings()
    settings.ai_temperature = args.temperature
    dataset_path = Path(args.dataset or settings.rag_eval_dataset)
    output_path = Path(args.output)
    top_k = args.top_k or settings.knowledge_top_k
    cases = json.loads(dataset_path.read_text(encoding="utf-8"))
    if args.limit > 0:
        cases = cases[: args.limit]

    create_schema()
    db = SessionLocal()
    try:
        seed_data(db)
        service = KnowledgeService(db, settings)
        status = service.status()
        rewrite_agent = ContextAgent(_RuntimeStub(settings))

        predictions = []
        started = time.perf_counter()
        for index, case in enumerate(cases, start=1):
            question = case["question"]
            rewrite_started = time.perf_counter()
            rewritten = rewrite_agent._rewrite_query("无相关历史记忆。", question)
            rewrite_ms = (time.perf_counter() - rewrite_started) * 1000

            raw_started = time.perf_counter()
            raw_results = service.retrieve(question, top_k)
            raw_ms = (time.perf_counter() - raw_started) * 1000

            rewrite_retrieval_started = time.perf_counter()
            rewritten_results = service.retrieve(rewritten, top_k)
            rewrite_retrieval_ms = (time.perf_counter() - rewrite_retrieval_started) * 1000

            raw = evaluate_results(raw_results, case, top_k)
            rewrite = evaluate_results(rewritten_results, case, top_k)
            delta = {
                key: round(rewrite[key] - raw[key], 6)
                for key in ("hit", "recallAtK", "precisionAtK", "reciprocalRank", "ndcgAtK", "firstRelevantRank")
            }
            predictions.append(
                {
                    "id": case["id"],
                    "question": question,
                    "language": _language(question),
                    "rawQuery": question,
                    "rewriteQuery": rewritten,
                    "rewriteIdentical": rewritten == question[:60],
                    "rewriteMs": round(rewrite_ms, 3),
                    "rawRetrievalMs": round(raw_ms, 3),
                    "rewriteRetrievalMs": round(rewrite_retrieval_ms, 3),
                    "raw": {key: value for key, value in raw.items() if key != "retrieved"},
                    "rewrite": {key: value for key, value in rewrite.items() if key != "retrieved"},
                    "delta": delta,
                    "rawRetrieved": raw["retrieved"],
                    "rewriteRetrieved": rewrite["retrieved"],
                }
            )
            if args.progress and (index % 10 == 0 or index == len(cases)):
                print(f"progress {index}/{len(cases)}", flush=True)

        summary = {
            metric: _summarize(predictions, metric)
            for metric in ("hit", "recallAtK", "precisionAtK", "reciprocalRank", "ndcgAtK", "firstRelevantRank")
        }
        ndcg_deltas = [item["delta"]["ndcgAtK"] for item in predictions]
        mrr_deltas = [item["delta"]["reciprocalRank"] for item in predictions]
        precision_deltas = [item["delta"]["precisionAtK"] for item in predictions]
        bootstrap = {
            "ndcgAtK": _bootstrap_ci(ndcg_deltas, args.bootstrap_samples),
            "reciprocalRank": _bootstrap_ci(mrr_deltas, args.bootstrap_samples),
            "precisionAtK": _bootstrap_ci(precision_deltas, args.bootstrap_samples),
        }
        by_language = {}
        for language in sorted({item["language"] for item in predictions}):
            group = [item for item in predictions if item["language"] == language]
            by_language[language] = {
                "cases": len(group),
                "rawNdcgAtK": _mean([item["raw"]["ndcgAtK"] for item in group]),
                "rewriteNdcgAtK": _mean([item["rewrite"]["ndcgAtK"] for item in group]),
                "rawMrr": _mean([item["raw"]["reciprocalRank"] for item in group]),
                "rewriteMrr": _mean([item["rewrite"]["reciprocalRank"] for item in group]),
                "rawHitRate": _mean([item["raw"]["hit"] for item in group]),
                "rewriteHitRate": _mean([item["rewrite"]["hit"] for item in group]),
            }

        profile = AgentModelRegistry(settings).profile_for("ContextAgent")
        report = {
            "schemaVersion": 1,
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "evaluationType": "offline-paired-ab-query-rewrite",
            "dataset": {
                "path": str(dataset_path),
                "cases": len(cases),
                "topK": top_k,
            },
            "rewriteModel": {
                "provider": profile.provider,
                "model": profile.model,
                "temperature": settings.ai_temperature,
            },
            "retrieval": {
                "embeddingModel": status.get("embeddingModel"),
                "vectorEnabled": status.get("vectorEnabled"),
                "vectorAvailable": status.get("vectorAvailable"),
                "vectorChunks": status.get("vectorChunks"),
                "databaseChunks": status.get("databaseChunks"),
                "vectorError": status.get("vectorError"),
            },
            "summary": summary,
            "bootstrap95CI": bootstrap,
            "byLanguage": by_language,
            "latency": {
                "rewriteMeanMs": _mean([item["rewriteMs"] for item in predictions]),
                "rawRetrievalMeanMs": _mean([item["rawRetrievalMs"] for item in predictions]),
                "rewriteRetrievalMeanMs": _mean([item["rewriteRetrievalMs"] for item in predictions]),
                "rewriteIdenticalCount": sum(1 for item in predictions if item["rewriteIdentical"]),
                "rawQueryMeanChars": _mean([len(item["rawQuery"]) for item in predictions]),
                "rewriteQueryMeanChars": _mean([len(item["rewriteQuery"]) for item in predictions]),
            },
            "durationMs": round((time.perf_counter() - started) * 1000, 3),
            "results": predictions,
            "limitations": [
                "60 synthetic RAG cases with binary relevance proxy, not exhaustive qrels.",
                "Single run; rewrite is LLM-generated and can vary.",
                "Recall@K follows the project's binary hit definition and equals HitRate.",
            ],
        }

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Offline A/B: raw query vs rewritten query")
        print(f"Report: {output_path}")
        print(f"Cases: {len(cases)} | Top-K: {top_k}")
        print(f"Rewrite model: {profile.provider} / {profile.model}")
        print(f"Vector: enabled={status.get('vectorEnabled')} available={status.get('vectorAvailable')} chunks={status.get('vectorChunks')}")
        for metric in ("hit", "recallAtK", "precisionAtK", "reciprocalRank", "ndcgAtK", "firstRelevantRank"):
            item = summary[metric]
            print(
                f"{metric:18s} raw={item['rawMean']:.4f} rewrite={item['rewriteMean']:.4f} "
                f"delta={item['deltaMean']:+.4f} W/L/T={item['wins']}/{item['losses']}/{item['ties']} "
                f"p={item['signTestPValue']:.4f}"
            )
        print("Bootstrap 95% CI:", bootstrap)
        print("By language:", json.dumps(by_language, ensure_ascii=False))
        print("Latency:", json.dumps(report["latency"], ensure_ascii=False))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
