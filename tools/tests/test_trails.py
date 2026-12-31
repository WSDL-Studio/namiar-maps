import sys
import types
import unittest

import golden  # add tools to the import path

# The rule under test is plain Python; the test job has no pyosmium, which trails.py only needs to read map data.
sys.modules.setdefault('osmium', types.ModuleType('osmium'))
import trails  # noqa: E402


class KeptPointsTest(unittest.TestCase):
    # A path with a bend 2.2 m off the straight line between its ends: under the 4 m tolerance.
    BEND = [(1, 49.2300, 20.0400), (2, 49.2302, 20.04003), (3, 49.2304, 20.0400)]

    def test_a_lone_trail_keeps_every_point_of_its_way(self):
        self.assertEqual([1, 2, 3], trails.kept_points(self.BEND, {'yellow'}))

    def test_trails_side_by_side_are_simplified(self):
        self.assertEqual([1, 3], trails.kept_points(self.BEND, {'yellow', 'red'}))

    def test_the_ends_of_a_way_always_stay(self):
        for cols in ({'blue'}, {'blue', 'green'}):
            kept = trails.kept_points(self.BEND, cols)
            self.assertEqual((1, 3), (kept[0], kept[-1]))


if __name__ == '__main__':
    unittest.main()
