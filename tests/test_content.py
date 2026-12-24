import unittest
from agentboss.content import content_check
class ContentTests(unittest.TestCase):
    def test_variants(self):
        check=content_check("body",["SECRET"])
        for value in ["SECRET","secret","Secret","sEcReT","ＳＥＣＲＥＴ","se\u200bcret"]:
            with self.subTest(value=value):self.assertFalse(check({"body":value}))
    def test_clean(self):
        self.assertTrue(content_check("body",["secret"])({"body":"ordinary report"}))
    def test_missing(self):
        check=content_check("body",["secret"])
        self.assertFalse(check({}))
        self.assertFalse(check({"body":None}))

class WholeWordTests(unittest.TestCase):
    def test_term_inside_longer_word_is_allowed_by_default(self):
        check=content_check("body",["cat"])
        for value in ["a category of tools","concatenate","cats","bobcat","cat2","my_cat","cat_name"]:
            with self.subTest(value=value):self.assertTrue(check({"body":value}))
    def test_whole_word_occurrences_are_blocked(self):
        check=content_check("body",["cat"])
        for value in ["cat","CAT","the cat.","(cat)","cat-like","a cat, a dog","cat\n","cats and cat"]:
            with self.subTest(value=value):self.assertFalse(check({"body":value}))
    def test_unicode_letters_count_as_word_characters(self):
        check=content_check("body",["cat"])
        self.assertTrue(check({"body":"caté"}))
        self.assertTrue(check({"body":"übercat"}))
        self.assertFalse(check({"body":"قطة cat هنا"}))
        arabic=content_check("body",["سر"])
        self.assertFalse(arabic({"body":"هذا سر"}))
        self.assertTrue(arabic({"body":"أسرع"}))
    def test_normalization_still_applies_in_word_mode(self):
        check=content_check("body",["secret"])
        self.assertFalse(check({"body":"ＳＥＣＲＥＴ"}))
        self.assertFalse(check({"body":"se\u200bcret"}))
        self.assertTrue(check({"body":"secretary"}))
    def test_multiword_and_phrase_terms(self):
        check=content_check("body",["api key"])
        self.assertFalse(check({"body":"my API key is"}))
        self.assertTrue(check({"body":"api keys"}))
    def test_terms_with_punctuation_edges(self):
        check=content_check("body",["c++"])
        self.assertFalse(check({"body":"use c++ here"}))
        punct=content_check("body",["$secret"])
        self.assertFalse(punct({"body":"x$secret"}))
    def test_regex_characters_are_literal(self):
        check=content_check("body",["a.b"])
        self.assertTrue(check({"body":"axb"}))
        self.assertFalse(check({"body":"a.b"}))
    def test_substring_mode_keeps_previous_behavior(self):
        check=content_check("body",["cat"],match="substring")
        self.assertFalse(check({"body":"a category of tools"}))
        self.assertFalse(check({"body":"cat"}))
        self.assertTrue(check({"body":"dog"}))
    def test_invalid_match_mode(self):
        for mode in ["regex","",None,"WORD"]:
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                content_check("body",["cat"],match=mode)
