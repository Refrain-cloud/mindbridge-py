import unittest
from types import SimpleNamespace

from app.agents.autonomous import ContextAgent
from app.core.config import Settings


class FakeClient:
    def __init__(self, result: str = "改写后的查询", error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class FakeModelRegistry:
    def __init__(self, client: FakeClient):
        self.client = client

    def client_for(self, agent_name: str):
        return self.client


class PrivateMemoryStub:
    def load(self, agent_name: str, session_public_id: str):
        return []


class ServicesStub:
    def __init__(self, settings: Settings, client: FakeClient):
        self.settings = settings
        self.model_registry = FakeModelRegistry(client)
        self.private_memory = PrivateMemoryStub()
        self.session = SimpleNamespace(public_id="query-rewrite-test")


class QueryRewriteTests(unittest.TestCase):
    def test_disabled_returns_original_without_model_call(self):
        client = FakeClient()
        settings = Settings(_env_file=None, knowledge_query_rewrite_enabled=False)
        agent = ContextAgent(ServicesStub(settings, client))

        result = agent._rewrite_query("无相关历史记忆。", "考生最近睡不着，如何改善睡眠？")

        self.assertEqual(result, "考生最近睡不着，如何改善睡眠？")
        self.assertEqual(client.calls, 0)

    def test_enabled_uses_model_and_truncates(self):
        client = FakeClient(result="改写后的查询")
        settings = Settings(_env_file=None, knowledge_query_rewrite_enabled=True)
        agent = ContextAgent(ServicesStub(settings, client))

        result = agent._rewrite_query("无相关历史记忆。", "原始问题")

        self.assertEqual(result, "改写后的查询")
        self.assertEqual(client.calls, 1)

        long_result = ContextAgent(ServicesStub(settings, FakeClient(result="x" * 100)))._rewrite_query("记忆", "原始问题")
        self.assertEqual(len(long_result), 60)

    def test_enabled_falls_back_on_model_error(self):
        client = FakeClient(error=RuntimeError("model down"))
        settings = Settings(_env_file=None, knowledge_query_rewrite_enabled=True)
        agent = ContextAgent(ServicesStub(settings, client))

        result = agent._rewrite_query("记忆", "原始问题")

        self.assertEqual(result, "原始问题")
        self.assertEqual(client.calls, 1)


if __name__ == "__main__":
    unittest.main()
