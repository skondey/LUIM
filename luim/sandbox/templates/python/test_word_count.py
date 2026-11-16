import unittest

from word_count import word_count


class WordCountTest(unittest.TestCase):
    def test_empty_text(self):
        self.assertEqual(word_count(""), {})

    def test_counts_words(self):
        self.assertEqual(word_count("the cat and the hat"), {"the": 2, "cat": 1, "and": 1, "hat": 1})

    def test_ignores_case_and_punctuation(self):
        self.assertEqual(word_count("Hi, hi! HI?"), {"hi": 3})


if __name__ == "__main__":
    unittest.main()
