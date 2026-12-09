from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.core.config import Settings
from app.core.time import utcnow
from app.models.entities import KnowledgeChunk


PRIMARY_RETRIEVAL_LABEL = "Chroma vector + BM25 hybrid + local reranker"
FALLBACK_RETRIEVAL_LABEL = "local BM25 + hybrid_score reranker"
_CHROMA_CACHE: dict[tuple[str, str, str, int], tuple[object, object, threading.RLock]] = {}
_CHROMA_CACHE_LOCK = threading.Lock()


class VectorStoreUnavailable(RuntimeError):
    pass


@dataclass
class VectorSearchHit:
    chunk_id: int | None
    source: str
    source_index: int
    content: str
    score: float


class ChromaKnowledgeStore:
    """Primary RAG path: OpenAI-compatible embeddings stored and queried in Chroma."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.embedding_model = settings.resolved_embedding_model
        self.embedding_base_url = settings.resolved_embedding_base_url.rstrip("/")
        self.embedding_api_key = settings.resolved_embedding_api_key
        self.can_embed = False
        self.error = ""
        if not settings.knowledge_vector_enabled:
            self.error = "Chroma 向量库未启用"
            return
        if not self.embedding_api_key:
            if settings.knowledge_vector_required:
                raise VectorStoreUnavailable(f"缺少 embedding API Key，无法启用 Chroma + {self.embedding_model} 主检索方案")
            self.error = f"缺少 embedding API Key，Chroma + {self.embedding_model} 不可用，已回退到{FALLBACK_RETRIEVAL_LABEL}"
            return
        try:
            import chromadb
        except ImportError as exc:
            if settings.knowledge_vector_required:
                raise VectorStoreUnavailable(f"缺少 chromadb 依赖，无法启用 Chroma + {self.embedding_model} 主检索方案") from exc
            self.error = f"缺少 chromadb 依赖，Chroma + {self.embedding_model} 不可用，已回退到{FALLBACK_RETRIEVAL_LABEL}"
            return

        persist_dir = self._resolve_path(settings.chroma_persist_dir)
        persist_dir.mkdir(parents=True, exist_ok=True)
        self.persist_dir = persist_dir
        cache_key = (
            str(persist_dir.resolve()),
            settings.chroma_collection_name,
            self.embedding_model,
            int(settings.embedding_dimensions),
        )
        self.cache_key = cache_key
        with _CHROMA_CACHE_LOCK:
            cached = _CHROMA_CACHE.get(cache_key)
            if cached is None:
                client = chromadb.PersistentClient(path=str(persist_dir))
                collection = client.get_or_create_collection(
                    name=settings.chroma_collection_name,
                    embedding_function=None,
                    metadata={
                        "hnsw:space": "cosine",
                        "embedding_model": self.embedding_model,
                        "embedding_dimensions": int(settings.embedding_dimensions),
                    },
                )
                write_lock = threading.RLock()
                _CHROMA_CACHE[cache_key] = (client, collection, write_lock)
            else:
                client, collection, write_lock = cached
        self.client = client
        self.collection = collection
        self.write_lock = write_lock
        self.can_embed = settings.knowledge_vector_enabled
        if getattr(settings, "embedding_validation_enabled", True):
            metadata = getattr(collection, "metadata", None) or {}
            stored_model = str(metadata.get("embedding_model", "") or "")
            stored_dimensions = int(metadata.get("embedding_dimensions", 0) or 0)
            if stored_model and stored_model != self.embedding_model:
                self.can_embed = False
                self.error = (
                    f"Chroma collection 使用 {stored_model}，当前配置为 {self.embedding_model}；"
                    "请先调用 /api/admin/knowledge/rebuild-vector 重建索引。"
                )
            elif settings.embedding_dimensions > 0 and stored_dimensions not in {0, settings.embedding_dimensions}:
                self.can_embed = False
                self.error = (
                    f"Chroma collection 向量维度为 {stored_dimensions}，当前配置为 {settings.embedding_dimensions}；"
                    "请先重建索引。"
                )

    def upsert_chunks(self, chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> int:
        rows = [chunk for chunk in chunks if chunk.id is not None and chunk.content.strip()]
        if not rows:
            return 0
        ids = [self._id(chunk.id) for chunk in rows]
        documents = [chunk.content for chunk in rows]
        metadatas = [
            {"db_id": int(chunk.id), "source": chunk.source, "source_index": int(chunk.source_index)}
            for chunk in rows
        ]
        with self.write_lock:
            self.collection.upsert(ids=ids, documents=documents, metadatas=metadatas, embeddings=embeddings)
        return len(rows)

    def sync_chunks(self, chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> int:
        valid_ids = {self._id(int(chunk.id)) for chunk in chunks if chunk.id is not None}
        with self.write_lock:
            current_ids = set(self.collection.get().get("ids", []))
            stale_ids = sorted(current_ids - valid_ids)
            if stale_ids:
                self.collection.delete(ids=stale_ids)
        return self.upsert_chunks(chunks, embeddings)

    def reset(self) -> None:
        """Clear the collection and rewrite metadata after an embedding-model change."""
        with self.write_lock:
            ids = list(self.collection.get().get("ids", []))
            if ids:
                self.collection.delete(ids=ids)
            metadata = {
                "hnsw:space": "cosine",
                "embedding_model": self.embedding_model,
                "embedding_dimensions": int(self.settings.embedding_dimensions),
            }
            try:
                self.collection.modify(metadata=metadata)
            except Exception:
                # Older Chroma versions may not support modify(); recreate the
                # collection and refresh the shared cache entry instead.
                try:
                    self.client.delete_collection(self.settings.chroma_collection_name)
                    self.collection = self.client.get_or_create_collection(
                        name=self.settings.chroma_collection_name,
                        embedding_function=None,
                        metadata=metadata,
                    )
                    with _CHROMA_CACHE_LOCK:
                        _CHROMA_CACHE[self.cache_key] = (self.client, self.collection, self.write_lock)
                except Exception:
                    pass
            self.can_embed = True
            self.error = ""

    def has_exact_chunk_ids(self, chunks: list[KnowledgeChunk]) -> bool:
        valid_ids = {self._id(int(chunk.id)) for chunk in chunks if chunk.id is not None}
        current_ids = set(self.collection.get().get("ids", []))
        return current_ids == valid_ids

    def delete_source(self, source: str) -> None:
        if not self.can_embed:
            return
        self.collection.delete(where={"source": source})

    def query(self, query_embedding: list[float], top_k: int) -> list[VectorSearchHit]:
        result = self.collection.query(
            query_embeddings=[query_embedding],
            n_results=top_k,
            include=["documents", "metadatas", "distances"],
        )
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        hits = []
        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            distance = float(distances[index]) if index < len(distances) else 1.0
            hits.append(
                VectorSearchHit(
                    chunk_id=int(metadata["db_id"]) if metadata.get("db_id") is not None else None,
                    source=str(metadata.get("source", "")),
                    source_index=int(metadata.get("source_index", 0)),
                    content=document or "",
                    score=1.0 / (1.0 + max(0.0, distance)),
                )
            )
        return hits

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not self.can_embed:
            raise VectorStoreUnavailable(self.error or f"Chroma + {self.embedding_model} 主检索方案不可用")
        return self._embed(texts)

    def snapshot(self) -> str | None:
        if not self.can_embed:
            return None
        if not self.persist_dir.exists():
            return None
        snapshot_root = self._resolve_path(self.settings.chroma_snapshot_dir)
        snapshot_root.mkdir(parents=True, exist_ok=True)
        destination = snapshot_root / utcnow().strftime("%Y%m%d-%H%M%S-%f")
        shutil.copytree(self.persist_dir, destination)
        self._prune_snapshots(snapshot_root)
        return str(destination)

    def count(self) -> int:
        if not self.can_embed:
            return 0
        return int(self.collection.count())

    def _embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        batch_size = max(1, self.settings.embedding_batch_size)
        embeddings: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            embeddings.extend(self._embed_batch(texts[start : start + batch_size]))
        return embeddings

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        payload = {
            "model": self.embedding_model,
            "input": [text if text.strip() else " " for text in texts],
        }
        if self.settings.embedding_dimensions > 0:
            payload["dimensions"] = self.settings.embedding_dimensions
        headers = {"Authorization": f"Bearer {self.embedding_api_key}"}
        response = httpx.post(
            f"{self.embedding_base_url}/embeddings",
            headers=headers,
            json=payload,
            timeout=self.settings.embedding_timeout_seconds,
        )
        response.raise_for_status()
        rows = sorted(response.json().get("data", []), key=lambda item: item.get("index", 0))
        embeddings = [row.get("embedding") for row in rows]
        if len(embeddings) != len(texts) or any(not embedding for embedding in embeddings):
            raise VectorStoreUnavailable("Embedding 接口返回向量数量不匹配")
        return [[float(value) for value in embedding] for embedding in embeddings]

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.settings.project_root / path

    def _prune_snapshots(self, snapshot_root: Path) -> None:
        keep = max(1, self.settings.chroma_snapshot_keep)
        snapshots = sorted([path for path in snapshot_root.iterdir() if path.is_dir()], reverse=True)
        for stale in snapshots[keep:]:
            shutil.rmtree(stale, ignore_errors=True)

    def _id(self, chunk_id: int) -> str:
        return f"knowledge-chunk-{chunk_id}"


ChromaKnowledgeVectorStore = ChromaKnowledgeStore
