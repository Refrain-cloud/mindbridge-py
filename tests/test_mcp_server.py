import unittest
from unittest import mock

from app.mcp_tools import server


class McpSchemaBootstrapTests(unittest.TestCase):
    def setUp(self):
        server._schema_ready = False

    def tearDown(self):
        server._schema_ready = False

    def test_ensure_schema_initializes_once_without_recursing(self):
        with mock.patch.object(server, "create_schema") as create_schema:
            server._ensure_schema()
            server._ensure_schema()

        create_schema.assert_called_once_with()
        self.assertTrue(server._schema_ready)


if __name__ == "__main__":
    unittest.main()
