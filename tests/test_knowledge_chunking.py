import unittest

from app.services.knowledge import chunk_text


class ChunkingTests(unittest.TestCase):
    def test_chunking_preserves_paragraph_and_heading_boundaries(self):
        text = "# 睡眠\n\n固定起床时间。\n\n## 睡前\n\n减少屏幕刺激，避免咖啡因。\n\n## 求助\n\n持续失眠请联系心理中心。"

        chunks = chunk_text(text, size=80, overlap=10)

        self.assertTrue(chunks)
        self.assertTrue(any("# 睡眠" in chunk for chunk in chunks))
        self.assertTrue(any("## 求助" in chunk for chunk in chunks))
        self.assertFalse(any("\r" in chunk for chunk in chunks))

    def test_long_paragraph_is_split_without_losing_text(self):
        paragraph = "压力管理。" * 100
        chunks = chunk_text(paragraph, size=100, overlap=20)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))
        self.assertTrue(chunks[0].startswith("压力管理。"))

    def test_empty_content_returns_no_chunks(self):
        self.assertEqual(chunk_text("   \n\n ", 100, 10), [])


if __name__ == "__main__":
    unittest.main()
