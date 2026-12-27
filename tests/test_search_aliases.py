from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from search_aliases import expand_chinese_query, has_cjk  # noqa: E402


class SearchAliasTests(unittest.TestCase):
    def test_glossary_expands_common_chinese_l4d2_terms_without_external_calls(self):
        calls = []
        def translator(text):
            calls.append(text)
            return "should not be called"
        flashlight = expand_chinese_query("手电筒", translator)
        self.assertTrue(flashlight["query_expanded"])
        self.assertEqual(flashlight["alias_hits"], ["手电筒"])
        self.assertEqual(flashlight["search_text"], "手电筒 OR flashlight OR torch")
        self.assertEqual(calls, [])
        fireaxe = expand_chinese_query("消防斧")
        self.assertIn("fireaxe", fireaxe["search_text"])
        self.assertIn("fire axe", fireaxe["search_text"])
        self.assertIn("fire_axe", fireaxe["search_text"])
        chars = expand_chinese_query("人物模型 初音未来", translator)
        for word in ("player models", "character models", "hatsune miku", "miku", "人物模型", "初音未来"):
            self.assertIn(word, chars["search_text"])
        self.assertEqual(calls, [])
        self.assertIn("witch", expand_chinese_query("女巫")["search_text"])
        self.assertIn("flashlight", expand_chinese_query("手电")["search_text"])

    def test_unknown_chinese_phrase_uses_optional_translation_with_local_fallback(self):
        calls = []
        def translate(text):
            calls.append(text)
            return "flying witch"
        result = expand_chinese_query("会飞的女巫", translate)
        self.assertTrue(result["query_expanded"])
        self.assertEqual(calls, ["会飞的女巫"])
        self.assertEqual(result["translated_query"], "flying witch")
        self.assertIn("女巫", result["search_text"])
        self.assertIn("witch", result["search_text"])
        self.assertIn("flying witch", result["search_text"])
        self.assertTrue(result["search_text"].startswith("会飞的女巫 OR "))
        def broken(text):
            raise OSError("offline")
        fallback = expand_chinese_query("会飞的女巫", broken)
        self.assertEqual(fallback["translated_query"], "")
        self.assertIn("witch", fallback["search_text"])
        no_translator = expand_chinese_query("完全未知的中文短语")
        self.assertFalse(no_translator["query_expanded"])
        self.assertEqual(no_translator["search_text"], "完全未知的中文短语")
        english = expand_chinese_query("Better Flashlight", translate)
        self.assertFalse(english["query_expanded"])
        self.assertEqual(english["search_text"], "Better Flashlight")
        self.assertEqual(calls, ["会飞的女巫"])
        self.assertTrue(has_cjk("女巫"))
        self.assertFalse(has_cjk("witch"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
