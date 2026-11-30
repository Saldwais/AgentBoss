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
