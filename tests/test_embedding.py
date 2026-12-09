import unittest
from types import SimpleNamespace

from app.core.config import Settings
from app.services.vector_store import ChromaKnowledgeStore


class EmbeddingConfigTests(unittest.TestCase):
    def test_dashscope_key_is_used_for_dashscope_base_url(self):
        settings = Settings(
            _env_file=None,
            embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            dashscope_api_key="dash-key",
            openai_api_key="openai-key",
        )

        self.assertEqual(settings.resolved_embedding_api_key, "dash-key")

    def test_openai_key_is_used_for_openai_base_url(self):
        settings = Settings(
            _env_file=None,
            embedding_base_url="https://api.openai.com/v1",
            openai_api_key="openai-key",
            dashscope_api_key="dash-key",
        )

        self.assertEqual(settings.resolved_embedding_api_key, "openai-key")

    def test_explicit_embedding_key_wins(self):
        settings = Settings(
            _env_file=None,
            embedding_api_key="explicit-key",
            dashscope_api_key="dash-key",
            openai_api_key="openai-key",
        )

        self.assertEqual(settings.resolved_embedding_api_key, "explicit-key")

    def test_embedding_model_falls_back_to_openai_setting(self):
        settings = Settings(
            _env_file=None,
            embedding_model="",
            openai_embedding_model="fallback-model",
        )

        self.assertEqual(settings.resolved_embedding_model, "fallback-model")


class EmbeddingBatchTests(unittest.TestCase):
    def test_embed_splits_requests_by_batch_size(self):
        store = ChromaKnowledgeStore.__new__(ChromaKnowledgeStore)
        store.settings = SimpleNamespace(embedding_batch_size=10)
        calls = []

        def fake_embed_batch(texts):
            calls.append(len(texts))
            return [[0.0] for _ in texts]

        store._embed_batch = fake_embed_batch

        result = store._embed(["x"] * 25)

        self.assertEqual(calls, [10, 10, 5])
        self.assertEqual(len(result), 25)


if __name__ == "__main__":
    unittest.main()
