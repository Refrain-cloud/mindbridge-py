from __future__ import annotations

import logging
import math
import re
import threading
from dataclasses import dataclass
from typing import Hashable

from pypdf import PdfReader
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import KnowledgeChunk
from app.services.vector_store import FALLBACK_RETRIEVAL_LABEL, PRIMARY_RETRIEVAL_LABEL, ChromaKnowledgeStore


logger = logging.getLogger(__name__)

_BM25_CACHE: dict[tuple[int, int, int], "BM25Index"] = {}
_BM25_CACHE_LOCK = threading.Lock()
_BM25_GENERATION = 0
_VECTOR_SIGNATURES: dict[tuple[str, str, str], tuple[int, int]] = {}
_VECTOR_SIGNATURE_LOCK = threading.Lock()


@dataclass
class SearchResult:
    chunk_id: int | None
    source: str
    content: str
    score: float


@dataclass
class RetrievalCandidate:
    result: SearchResult
    vector_score: float = 0.0
    bm25_score: float = 0.0


@dataclass
class BM25Index:
    documents: dict[int, tuple[dict[str, int], int]]
    document_frequency: dict[str, int]
    total_documents: int
    average_length: float
    k1: float = 1.5
    b: float = 0.75

    def scores(self, query: str) -> dict[int, float]:
        query_terms = counts(tokenize(query))
        if not query_terms or not self.total_documents:
            return {}
        scores: dict[int, float] = {}
        for chunk_id, (token_counts, doc_length) in self.documents.items():
            score = 0.0
            length_norm = self.k1 * (1.0 - self.b + self.b * doc_length / self.average_length)
            for term, query_frequency in query_terms.items():
                term_frequency = token_counts.get(term, 0)
                if term_frequency == 0:
                    continue
                doc_frequency = self.document_frequency.get(term, 0)
                idf = math.log(1.0 + (self.total_documents - doc_frequency + 0.5) / (doc_frequency + 0.5))
                query_boost = 1.0 + math.log(query_frequency)
                score += idf * query_boost * (term_frequency * (self.k1 + 1.0)) / (term_frequency + length_norm)
            if score > 0:
                scores[chunk_id] = score
        return scores


class KnowledgeService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings
        self.vector_store = ChromaKnowledgeStore(settings)

    def count(self) -> int:
        return self.db.query(KnowledgeChunk).count()

    def ensure_source(self, source: str, content: str) -> int:
        chunks = chunk_text(content, self.settings.knowledge_chunk_size, self.settings.knowledge_chunk_overlap)
        existing = [
            chunk.content
            for chunk in self.db.query(KnowledgeChunk)
            .filter(KnowledgeChunk.source == source)
            .order_by(KnowledgeChunk.source_index.asc())
            .all()
        ]
        if existing == chunks:
            return len(existing)
        return self.ingest(source, content)

    def status(self) -> dict:
        vector_chunks = None
        vector_error = getattr(self.vector_store, "error", "")
        if self.vector_store.can_embed:
            try:
                vector_chunks = self.vector_store.count()
            except Exception as exc:
                vector_error = f"{type(exc).__name__}: {exc}"
        return {
            "retrievalOrder": [
                PRIMARY_RETRIEVAL_LABEL,
                f"{FALLBACK_RETRIEVAL_LABEL} when embedding API key/chromadb/vector call is unavailable",
            ],
            "primaryRetrieval": PRIMARY_RETRIEVAL_LABEL,
            "fallbackRetrieval": FALLBACK_RETRIEVAL_LABEL,
            "databaseChunks": self.count(),
            "vectorEnabled": self.settings.knowledge_vector_enabled,
            "vectorAvailable": self.vector_store.can_embed,
            "vectorRequired": self.settings.knowledge_vector_required,
            "embeddingModel": self.settings.resolved_embedding_model,
            "vectorChunks": vector_chunks,
            "chromaPersistDir": self.settings.chroma_persist_dir,
            "chromaCollectionName": self.settings.chroma_collection_name,
            "chromaSnapshotDir": self.settings.chroma_snapshot_dir,
            "candidateK": self.settings.knowledge_candidate_k,
            "hybridVectorWeight": self.settings.knowledge_hybrid_vector_weight,
            "hybridBm25Weight": self.settings.knowledge_hybrid_bm25_weight,
            "rerankEnabled": self.settings.knowledge_rerank_enabled,
            "vectorError": vector_error,
        }

    def rebuild_vector_index(self) -> int:
        if not self.vector_store.can_embed and not getattr(self.vector_store, "collection", None):
            raise RuntimeError(getattr(self.vector_store, "error", "") or "Chroma 向量库不可用")
        rows = self.db.query(KnowledgeChunk).order_by(KnowledgeChunk.source.asc(), KnowledgeChunk.source_index.asc()).all()
        if getattr(self.vector_store, "collection", None) is not None:
            self.vector_store.reset()
        if not self._sync_vector_chunks(rows):
            raise RuntimeError(getattr(self.vector_store, "error", "") or "Chroma 向量库重建失败")
        self.db.commit()
        return len(rows)

    def backup_vector_index(self) -> str:
        if not self.vector_store.can_embed:
            raise RuntimeError(getattr(self.vector_store, "error", "") or "Chroma 向量库不可用")
        snapshot = self.vector_store.snapshot()
        if snapshot is None:
            raise RuntimeError("Chroma 持久化目录不存在，无法生成快照")
        return snapshot

    def ingest(self, source: str, content: str) -> int:
        if len(source or "") > 256:
            raise ValueError("知识库来源名称过长")
        if len(content or "") > int(getattr(self.settings, "knowledge_content_max_chars", 200000)):
            raise ValueError("知识库内容超过长度上限")
        chunks = chunk_text(content, self.settings.knowledge_chunk_size, self.settings.knowledge_chunk_overlap)
        self._delete_vector_source(source)
        self.db.query(KnowledgeChunk).filter(KnowledgeChunk.source == source).delete()
        rows = []
        for index, chunk in enumerate(chunks):
            row = KnowledgeChunk(source=source, source_index=index, content=chunk)
            self.db.add(row)
            rows.append(row)
        self.db.flush()
        if self._index_vector_chunks(rows):
            self._remember_vector_signature(rows)
            self._invalidate_bm25_cache()
        self.db.commit()
        return len(chunks)

    def ingest_file(self, filename: str, data: bytes) -> int:
        max_bytes = int(getattr(self.settings, "upload_max_bytes", 10 * 1024 * 1024))
        if len(data) > max_bytes:
            raise ValueError(f"文件超过大小限制（{max_bytes} bytes）")
        lower = filename.lower()
        if lower.endswith(".pdf"):
            text = extract_pdf(data, int(getattr(self.settings, "pdf_max_pages", 200)))
        elif lower.endswith((".txt", ".md", ".markdown")):
            text = data.decode("utf-8", errors="ignore")
        else:
            raise ValueError("仅支持上传 .pdf / .txt / .md 文件")
        if len(text) > int(getattr(self.settings, "knowledge_content_max_chars", 200000)):
            raise ValueError("文件解析后的文本超过知识库内容上限")
        return self.ingest(filename, text)

    def retrieve(self, query: str, top_k: int | None = None) -> list[SearchResult]:
        top_k = top_k or self.settings.knowledge_top_k
        candidate_k = self._candidate_k(top_k)
        chunks = self.db.query(KnowledgeChunk).all()
        # Primary retrieval now uses hybrid recall: semantic vector candidates
        # plus BM25 keyword candidates, followed by deterministic local rerank.
        vector_results = self._retrieve_vector(query, candidate_k)
        bm25_results = self._retrieve_bm25(query, candidate_k, chunks)
        ranked = self._fuse_and_rerank(query, vector_results, bm25_results, top_k)
        if ranked:
            return self._expand_best(ranked, top_k)
        return []

    def _retrieve_bm25(self, query: str, top_k: int, chunks: list[KnowledgeChunk] | None = None) -> list[SearchResult]:
        chunks = chunks if chunks is not None else self.db.query(KnowledgeChunk).all()
        index = self._bm25_index(chunks)
        scores = index.scores(query)
        ranked = [
            SearchResult(chunk.id, chunk.source, chunk.content, scores.get(chunk.id, 0.0))
            for chunk in chunks
            if chunk.id is not None and scores.get(chunk.id, 0.0) > 0
        ]
        ranked.sort(key=lambda item: item.score, reverse=True)
        return ranked[:top_k]

    def _bm25_index(self, chunks: list[KnowledgeChunk]) -> BM25Index:
        ids = [chunk.id for chunk in chunks if chunk.id is not None]
        key = (len(ids), max(ids) if ids else 0, _BM25_GENERATION)
        with _BM25_CACHE_LOCK:
            cached = _BM25_CACHE.get(key)
        if cached is not None:
            return cached
        index = build_bm25_index(chunks)
        with _BM25_CACHE_LOCK:
            _BM25_CACHE.clear()
            _BM25_CACHE[key] = index
        return index

    def _invalidate_bm25_cache(self) -> None:
        global _BM25_GENERATION
        with _BM25_CACHE_LOCK:
            _BM25_GENERATION += 1
            _BM25_CACHE.clear()

    def _fuse_and_rerank(
        self,
        query: str,
        vector_results: list[SearchResult],
        bm25_results: list[SearchResult],
        top_k: int,
    ) -> list[SearchResult]:
        candidates: dict[Hashable, RetrievalCandidate] = {}
        vector_scores = {result_key(item): item.score for item in vector_results if item.score > 0}
        bm25_scores_by_key = {result_key(item): item.score for item in bm25_results if item.score > 0}
        normalized_vector = normalize_scores(vector_scores)
        normalized_bm25 = normalize_scores(bm25_scores_by_key)

        for item in [*vector_results, *bm25_results]:
            key = result_key(item)
            candidate = candidates.get(key)
            if candidate is None:
                candidate = RetrievalCandidate(result=item)
                candidates[key] = candidate
            candidate.vector_score = max(candidate.vector_score, normalized_vector.get(key, 0.0))
            candidate.bm25_score = max(candidate.bm25_score, normalized_bm25.get(key, 0.0))

        if not candidates:
            return []

        vector_weight = max(0.0, self.settings.knowledge_hybrid_vector_weight) if vector_results else 0.0
        bm25_weight = max(0.0, self.settings.knowledge_hybrid_bm25_weight)
        if vector_weight == 0.0 and bm25_weight == 0.0:
            bm25_weight = 1.0
        total_weight = vector_weight + bm25_weight

        fused = []
        for candidate in candidates.values():
            score = (
                candidate.vector_score * vector_weight
                + candidate.bm25_score * bm25_weight
            ) / total_weight
            fused.append(replace_score(candidate.result, score))

        fused.sort(key=lambda item: item.score, reverse=True)
        fused = fused[:self._candidate_k(top_k)]
        return self._rerank(query, fused, top_k)

    def _rerank(self, query: str, candidates: list[SearchResult], top_k: int) -> list[SearchResult]:
        if not self.settings.knowledge_rerank_enabled:
            return candidates[:top_k]
        reranked = [
            replace_score(item, rerank_score(query, item.content, item.score))
            for item in candidates
        ]
        reranked.sort(key=lambda item: item.score, reverse=True)
        return reranked[:top_k]

    def _candidate_k(self, top_k: int) -> int:
        return max(top_k, self.settings.knowledge_candidate_k)

    def _retrieve_vector(self, query: str, top_k: int) -> list[SearchResult]:
        if not self.vector_store.can_embed:
            if self.settings.knowledge_vector_required:
                raise RuntimeError(getattr(self.vector_store, "error", "") or "Chroma 向量库不可用")
            return []
        try:
            self._ensure_vector_index()
            query_embedding = self.vector_store.embed_texts([query])[0]
            hits = self.vector_store.query(query_embedding, top_k)
        except Exception as exc:
            self._handle_vector_error("retrieve", exc)
            return []
        results = []
        for hit in hits:
            chunk = self.db.get(KnowledgeChunk, hit.chunk_id) if hit.chunk_id is not None else None
            results.append(
                SearchResult(
                    chunk.id if chunk is not None else hit.chunk_id,
                    chunk.source if chunk is not None else hit.source,
                    chunk.content if chunk is not None else hit.content,
                    hit.score,
                )
            )
        return results

    def _ensure_vector_index(self) -> None:
        rows = self.db.query(KnowledgeChunk).order_by(KnowledgeChunk.source.asc(), KnowledgeChunk.source_index.asc()).all()
        if not rows:
            return
        key = self._vector_signature_key()
        if _VECTOR_SIGNATURES.get(key) == _chunk_signature(rows) and self.vector_store.count() == len(rows):
            return
        if self._sync_vector_chunks(rows):
            self.db.commit()

    def _vector_signature_key(self) -> tuple[str, str, str]:
        return (
            str(getattr(self.vector_store, "persist_dir", "")),
            getattr(self.settings, "chroma_collection_name", ""),
            getattr(self.vector_store, "embedding_model", ""),
        )

    def _remember_vector_signature(self, chunks: list[KnowledgeChunk]) -> None:
        with _VECTOR_SIGNATURE_LOCK:
            _VECTOR_SIGNATURES[self._vector_signature_key()] = _chunk_signature(chunks)

    def _delete_vector_source(self, source: str) -> None:
        if not self.vector_store.can_embed:
            return
        try:
            self.vector_store.delete_source(source)
            with _VECTOR_SIGNATURE_LOCK:
                _VECTOR_SIGNATURES.pop(self._vector_signature_key(), None)
        except Exception as exc:
            self._handle_vector_error("delete_source", exc)

    def _index_vector_chunks(self, chunks: list[KnowledgeChunk]) -> bool:
        if not chunks or not self.vector_store.can_embed:
            return False
        try:
            embeddings = self.vector_store.embed_texts([chunk.content for chunk in chunks])
            self.vector_store.upsert_chunks(chunks, embeddings)
            return True
        except Exception as exc:
            self._handle_vector_error("index", exc)
            return False

    def _sync_vector_chunks(self, chunks: list[KnowledgeChunk]) -> bool:
        if not chunks or not self.vector_store.can_embed:
            return False
        try:
            embeddings = self.vector_store.embed_texts([chunk.content for chunk in chunks])
            self.vector_store.sync_chunks(chunks, embeddings)
            self._remember_vector_signature(chunks)
            return True
        except Exception as exc:
            self._handle_vector_error("sync", exc)
            return False

    def _handle_vector_error(self, action: str, exc: Exception) -> None:
        if self.settings.knowledge_vector_required:
            raise exc
        logger.warning(
            "%s %s failed; falling back to %s: %s",
            PRIMARY_RETRIEVAL_LABEL,
            action,
            FALLBACK_RETRIEVAL_LABEL,
            exc,
        )

    def _expand_best(self, ranked: list[SearchResult], top_k: int) -> list[SearchResult]:
        if not ranked:
            return []
        best = ranked[0]
        expanded = self._expand(best)
        results = [expanded]
        for item in ranked[1:]:
            if item.chunk_id != expanded.chunk_id and len(results) < top_k:
                results.append(item)
        return results

    def _expand(self, result: SearchResult) -> SearchResult:
        if result.chunk_id is None:
            return result
        chunk = self.db.get(KnowledgeChunk, result.chunk_id)
        if chunk is None:
            return result
        neighbors = (
            self.db.query(KnowledgeChunk)
            .filter(KnowledgeChunk.source == chunk.source)
            .filter(KnowledgeChunk.source_index >= max(0, chunk.source_index - 1))
            .filter(KnowledgeChunk.source_index <= chunk.source_index + 1)
            .order_by(KnowledgeChunk.source_index.asc())
            .all()
        )
        return SearchResult(chunk.id, chunk.source, "\n\n".join(item.content for item in neighbors), result.score)


def _chunk_signature(chunks: list[KnowledgeChunk]) -> tuple[int, int]:
    ids = [chunk.id for chunk in chunks if chunk.id is not None]
    return (len(ids), max(ids) if ids else 0)


def build_bm25_index(chunks: list[KnowledgeChunk]) -> BM25Index:
    documents: dict[int, tuple[dict[str, int], int]] = {}
    document_frequency: dict[str, int] = {}
    for chunk in chunks:
        if chunk.id is None:
            continue
        token_counts = counts(tokenize(chunk.content))
        documents[chunk.id] = (token_counts, sum(token_counts.values()))
        for term in token_counts:
            document_frequency[term] = document_frequency.get(term, 0) + 1
    total_documents = len(documents)
    average_length = sum(length for _, length in documents.values()) / total_documents if total_documents else 1.0
    return BM25Index(
        documents=documents,
        document_frequency=document_frequency,
        total_documents=total_documents,
        average_length=average_length or 1.0,
    )


def chunk_text(content: str, size: int, overlap: int) -> list[str]:
    """Paragraph-aware chunking that preserves markdown structure and headings."""
    size = max(50, int(size))
    overlap = max(0, min(int(overlap), size // 2))
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    paragraphs = [" ".join(block.split()) for block in re.split(r"\n\s*\n", text) if block.strip()]
    chunks: list[str] = []
    buffer = ""

    def emit(value: str) -> None:
        normalized = value.strip()
        if normalized:
            chunks.append(normalized)

    for paragraph in paragraphs:
        if len(paragraph) > size:
            emit(buffer)
            buffer = ""
            step = max(1, size - overlap)
            start = 0
            while start < len(paragraph):
                emit(paragraph[start:start + size])
                start += step
            continue

        candidate = f"{buffer}\n\n{paragraph}".strip() if buffer else paragraph
        if len(candidate) <= size:
            buffer = candidate
            continue
        emit(buffer)
        buffer = paragraph
        if overlap and chunks:
            tail = chunks[-1][-overlap:]
            if len(tail) + 1 + len(paragraph) <= size:
                buffer = f"{tail}\n{paragraph}"

    emit(buffer)
    return chunks


def hybrid_score(query: str, content: str) -> float:
    return token_cosine(query, content) * 0.75 + keyword_score(query, content) * 0.25


def bm25_scores(query: str, chunks: list[KnowledgeChunk]) -> dict[int, float]:
    query_terms = counts(tokenize(query))
    if not query_terms or not chunks:
        return {}

    documents = []
    doc_freqs: dict[str, int] = {}
    for chunk in chunks:
        if chunk.id is None:
            continue
        token_counts = counts(tokenize(chunk.content))
        documents.append((chunk.id, token_counts, sum(token_counts.values())))
        for term in token_counts:
            doc_freqs[term] = doc_freqs.get(term, 0) + 1

    total_docs = len(documents)
    if total_docs == 0:
        return {}
    average_length = sum(length for _, _, length in documents) / total_docs or 1.0
    k1 = 1.5
    b = 0.75
    scores: dict[int, float] = {}

    for chunk_id, token_counts, doc_length in documents:
        score = 0.0
        length_norm = k1 * (1.0 - b + b * doc_length / average_length)
        for term, query_frequency in query_terms.items():
            term_frequency = token_counts.get(term, 0)
            if term_frequency == 0:
                continue
            doc_frequency = doc_freqs.get(term, 0)
            idf = math.log(1.0 + (total_docs - doc_frequency + 0.5) / (doc_frequency + 0.5))
            query_boost = 1.0 + math.log(query_frequency)
            score += idf * query_boost * (term_frequency * (k1 + 1.0)) / (term_frequency + length_norm)
        if score > 0:
            scores[chunk_id] = score
    return scores


def rerank_score(query: str, content: str, base_score: float) -> float:
    lexical = hybrid_score(query, content)
    coverage = query_token_coverage(query, content)
    phrase = phrase_score(query, content)
    return base_score * 0.55 + lexical * 0.25 + coverage * 0.15 + phrase * 0.05


def query_token_coverage(query: str, content: str) -> float:
    query_tokens = set(tokenize(query))
    if not query_tokens:
        return 0.0
    content_tokens = set(tokenize(content))
    return len(query_tokens & content_tokens) / len(query_tokens)


def phrase_score(query: str, content: str) -> float:
    normalized_query = compact_text(query)
    if not normalized_query:
        return 0.0
    normalized_content = compact_text(content)
    if normalized_query in normalized_content:
        return 1.0
    return keyword_score(query, content)


def compact_text(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


def normalize_scores(scores: dict[Hashable, float]) -> dict[Hashable, float]:
    positives = [score for score in scores.values() if score > 0]
    if not positives:
        return {key: 0.0 for key in scores}
    lowest = min(positives)
    highest = max(positives)
    if math.isclose(lowest, highest):
        return {key: 1.0 if score > 0 else 0.0 for key, score in scores.items()}
    return {
        key: (score - lowest) / (highest - lowest) if score > 0 else 0.0
        for key, score in scores.items()
    }


def result_key(result: SearchResult) -> Hashable:
    return result.chunk_id if result.chunk_id is not None else (result.source, result.content)


def replace_score(result: SearchResult, score: float) -> SearchResult:
    return SearchResult(result.chunk_id, result.source, result.content, score)


def parse_embedding(raw: str | None) -> list[float] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list) or not data:
        return None
    if not all(isinstance(item, (int, float)) for item in data):
        return None
    return [float(item) for item in data]


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]", text.lower())
    grams = words[:]
    compact = "".join(ch for ch in text.lower() if "\u4e00" <= ch <= "\u9fff")
    grams.extend(compact[i:i + 2] for i in range(max(0, len(compact) - 1)))
    return [item for item in grams if item.strip()]


def token_cosine(left: str, right: str) -> float:
    left_counts = counts(tokenize(left))
    right_counts = counts(tokenize(right))
    if not left_counts or not right_counts:
        return 0.0
    dot = sum(value * right_counts.get(key, 0) for key, value in left_counts.items())
    left_norm = math.sqrt(sum(value * value for value in left_counts.values()))
    right_norm = math.sqrt(sum(value * value for value in right_counts.values()))
    return 0.0 if left_norm == 0 or right_norm == 0 else dot / (left_norm * right_norm)


def keyword_score(query: str, content: str) -> float:
    terms = [term for term in re.split(r"[\s，。！？、；：,.!?;:]+", query.lower()) if len(term) >= 2]
    if not terms:
        return 0.0
    lower = content.lower()
    matched = sum(1 for term in terms if term in lower)
    return min(1.0, matched / len(terms))


def counts(values: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for value in values:
        result[value] = result.get(value, 0) + 1
    return result


def extract_pdf(data: bytes, max_pages: int = 200) -> str:
    from io import BytesIO

    reader = PdfReader(BytesIO(data))
    pages = list(reader.pages)[: max(1, int(max_pages))]
    return "\n".join(page.extract_text() or "" for page in pages)
