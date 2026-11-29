import unittest
from src.demo import total

class Demo(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total([1, 2, 3]), 7)  # intentional negative CI fixture; restore after verification
