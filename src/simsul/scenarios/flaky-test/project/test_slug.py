import unittest

from slug import slug


class SlugTest(unittest.TestCase):
    def test_one_space(self):
        self.assertEqual(slug("Red Lamp"), "red-lamp")

    def test_many_spaces(self):
        self.assertEqual(slug("Red   Lamp"), "red-lamp")


if __name__ == "__main__":
    unittest.main()
