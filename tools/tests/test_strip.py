"""planetiler/strip.py: the polygon neighbours' extracts are cut to."""
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'planetiler'))

try:
    from shapely.geometry import Point, shape  # noqa: E402

    import strip  # noqa: E402
except ImportError:  # the plain test job has no geometry libraries; the map workflows install them
    strip = None

POLY = 'none\n1\n  19.0 49.0\n  20.0 49.0\n  20.0 50.0\n  19.0 50.0\n  19.0 49.0\nEND\nEND\n'
OTHER = 'none\n1\n  20.0 49.0\n  21.0 49.0\n  21.0 50.0\n  20.0 50.0\n  20.0 49.0\nEND\nEND\n'


@unittest.skipIf(strip is None, 'shapely is not installed')
class StripTest(unittest.TestCase):
    def build(self, km, *polys):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for i, text in enumerate(polys):
                paths.append(os.path.join(d, f'{i}.poly'))
                with open(paths[-1], 'w', encoding='utf-8') as f:
                    f.write(text)
            out = os.path.join(d, 'strip.geojson')
            strip.main(['strip.py', str(km), out, *paths])
            with open(out, encoding='utf-8') as f:
                return shape(json.load(f)['features'][0]['geometry'])

    def test_the_strip_is_as_wide_on_the_ground_to_the_east_as_to_the_north(self):
        area = self.build(10, POLY)
        deg_lat = 10_000 / (math.radians(1) * strip.EARTH_M)
        deg_lon = deg_lat / math.cos(math.radians(49.5))
        # 9 km past the border is inside, 11 km is outside - in both directions, though a degree of longitude is shorter.
        self.assertTrue(area.contains(Point(19.5, 50 + 0.9 * deg_lat)))
        self.assertFalse(area.contains(Point(19.5, 50 + 1.1 * deg_lat)))
        self.assertTrue(area.contains(Point(20 + 0.9 * deg_lon, 49.5)))
        self.assertFalse(area.contains(Point(20 + 1.1 * deg_lon, 49.5)))

    def test_the_built_countries_are_inside_and_joined(self):
        area = self.build(5, POLY, OTHER)
        self.assertEqual('Polygon', area.geom_type, 'two neighbours give one area, no seam between them')
        self.assertTrue(area.contains(Point(20.0, 49.5)))
        self.assertTrue(area.contains(Point(19.01, 49.01)))

    def test_a_width_that_makes_no_sense_is_refused(self):
        for km in (0, -5, 500):
            with self.assertRaises(SystemExit):
                self.build(km, POLY)


if __name__ == '__main__':
    unittest.main()
