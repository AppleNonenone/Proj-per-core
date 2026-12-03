import unittest

from wakeword import contains_wake_word


class WakeWordTests(unittest.TestCase):
    def test_detects_wheatley_case_insensitively(self):
        self.assertTrue(contains_wake_word("Hey, WHEATLEY!"))

    def test_accepts_common_split_recognition(self):
        self.assertTrue(contains_wake_word("wheat lee"))

    def test_supports_a_persona_specific_wake_word(self):
        self.assertTrue(contains_wake_word("hey atlas", "Atlas"))

    def test_ignores_unrelated_words(self):
        self.assertFalse(contains_wake_word("weekly weather report"))


if __name__ == "__main__":
    unittest.main()
