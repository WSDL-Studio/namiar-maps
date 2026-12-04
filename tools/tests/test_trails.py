"""Linie szlaków do map offline: pętla nie może być zamkniętą drogą (zapis mapy zrobiłby z niej obszar – kratka)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

try:
    import trails
except ImportError:  # brak osmium w środowisku testów
    trails = None


@unittest.skipIf(trails is None, 'brak biblioteki osmium')
class OpenLinesTest(unittest.TestCase):
    def test_loop_is_split_into_two_open_lines(self):
        loop = [1, 2, 3, 4, 5, 6, 1]
        parts = trails.open_lines(loop)
        self.assertEqual([[1, 2, 3, 4], [4, 5, 6, 1]], parts)
        for p in parts:
            self.assertNotEqual(p[0], p[-1])

    def test_open_line_stays_whole(self):
        self.assertEqual([[1, 2, 3, 4]], trails.open_lines([1, 2, 3, 4]))

    def test_long_line_is_chunked_and_chunks_share_end_nodes(self):
        nodes = list(range(1, 4003))
        parts = trails.open_lines(nodes)
        self.assertEqual([1901, 1901, 202], [len(p) for p in parts])
        self.assertEqual(parts[0][-1], parts[1][0])
        self.assertEqual(nodes, parts[0] + parts[1][1:] + parts[2][1:])

    def test_out_and_back_is_not_a_loop(self):
        # Trzy punkty tam i z powrotem – to nie obszar, zostaje jak jest.
        self.assertEqual([[1, 2, 1]], trails.open_lines([1, 2, 1]))


if __name__ == '__main__':
    unittest.main()
