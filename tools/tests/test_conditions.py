"""conditions.json z budowniczego komunikatów (tools/conditions.py: bulletin, entry, from_manual) na stałych danych –
plik wzorcowy fixtures/conditions.json, czytany też przez test AvalancheZones w namiar."""
import json

import golden
from golden import golden as check

import conditions as c

# Granice jak z avalanche-regions.json (jeden prostokąt wystarczy – liczy się bbox w komunikacie).
REG = {'PL-12': {'rings': [[[49.15, 19.75], [49.15, 20.25], [49.32, 20.25], [49.32, 19.75], [49.15, 19.75]]],
                 'bbox': [49.15, 19.75, 49.32, 20.25]},
       'SK-01': {'rings': [[[49.0, 19.9], [49.0, 20.3], [49.3, 20.3], [49.3, 19.9], [49.0, 19.9]]],
                 'bbox': [49.0, 19.9, 49.3, 20.3]}}

# Biuletyn w zapisie CAAML v6 w odmianie TOPR: czas bez strefy, „treeline” jako granica wysokości.
CAAML = {
    'publicationTime': '2026-11-27T18:30:00000',
    'validTime': {'startTime': '2026-11-27T18:30:00000', 'endTime': '2026-11-28T20:00:00000'},
    'tendency': [{'tendencyType': 'steady'}],
    'dangerRatings': [
        {'mainValue': 'considerable', 'elevation': {'lowerBound': 'treeline'}},
        {'mainValue': 'moderate', 'elevation': {'upperBound': 'treeline'}},
    ],
    'avalancheProblems': [
        {'problemType': 'wind_slab', 'elevation': {'lowerBound': 'treeline'}, 'aspects': ['N', 'NE', 'E', 'SE']},
        {'problemType': 'persistent_weak_layers', 'elevation': {'lowerBound': 1800}, 'aspects': 'all'},
    ],
}
MANUAL = {'publishedAt': '2026-11-27T07:00:00+01:00', 'validUntil': '2026-11-27T20:00:00+01:00',
          'levels': [{'level': 2, 'minM': 1600}, {'level': 1, 'maxM': 1600}],
          'problems': [{'type': 'wet_snow', 'maxM': 'treeline', 'aspects': ['S', 'SW', 'W']}],
          'url': 'https://www.laviny.sk/'}


def build():
    b = c.bulletin(CAAML, c.TREELINE['PL-12'])
    found = [c.entry('PL-12', 'TOPR', 'TOPR', 'https://lawiny.topr.pl/', c.NAMES['PL-12'], ['PL-12'], REG, b)]
    found += c.from_manual(MANUAL, 'SK-01', REG)
    return {'version': 1, 'generatedAt': '2026-11-27T18:45:00+00:00', 'avalanche': found,
            'sources': {'regions:PL-12': 'ok', 'topr': 'ok', 'slovakia': "error: URLError(TimeoutError('timed out'))"}}


def test_bulletin_fields():
    b = c.bulletin(CAAML, 1500)
    assert b['levels'] == [{'level': 3, 'minM': 1500, 'maxM': None}, {'level': 2, 'minM': None, 'maxM': 1500}]
    assert b['publishedAt'] == '2026-11-27T18:30:00+01:00' and b['validUntil'] == '2026-11-28T20:00:00+01:00'
    assert b['tendency'] == 'steady'
    assert b['problems'][0]['aspects'] == ['N', 'NE', 'E', 'SE'] and b['problems'][1]['aspects'] == c.ASPECTS
    assert b['problems'][0]['name'] == 'Deski śnieżne utworzone przez wiatr'


def test_entry_bbox_from_regions():
    out = build()['avalanche']
    assert out[0]['bbox'] == [49.15, 19.75, 49.32, 20.25] and out[0]['treelineM'] == 1500 and out[0]['regions'] == ['PL-12']
    assert out[1]['publisher'] == 'HZS' and out[1]['levels'][0] == {'level': 2, 'minM': 1600}
    assert out[1]['problems'][0]['maxM'] == 1500  # „treeline” dla SK-01 = domyślne 1500 m


def test_levels_shared():
    assert c.LEVELS['very_high'] == 5 and len(c.LEVELS) == 5


def test_golden_conditions():
    check('conditions.json', json.dumps(build(), ensure_ascii=False, indent=1) + '\n')


def test_czechia_eaws_archive():
    """HS ČR z archiwum EAWS: dziś 404 → wczoraj; „nehodnoceno” (brak mainValue) to brak wpisu, nie stopień 1."""
    import datetime
    from unittest.mock import patch
    rated = {'bulletins': [
        {'regions': [{'regionID': 'CZ-04', 'name': 'Krkonoše'}], 'publicationTime': '2026-02-15T07:31:00+01:00',
         'validTime': {'startTime': '2026-02-15T07:31:00+01:00', 'endTime': '2026-02-16T07:31:00+01:00'},
         'dangerRatings': [{'mainValue': 'low'}]},
        {'regions': [{'regionID': 'CZ-06', 'name': 'Jeseníky'}], 'publicationTime': '2026-02-15T08:44:02+01:00',
         'dangerRatings': [{}]}]}
    def http(url):
        if '2026-02-16' in url:
            raise OSError('HTTP Error 404: Not Found')
        assert url.endswith('/2026-02-15/2026-02-15-CZ.json')
        return json.dumps(rated).encode()
    with patch.object(c, 'http', side_effect=http):
        out = c.czechia({}, datetime.date(2026, 2, 16))
    assert [(e['region'], e['publisher'], e['country'], e['levels'][0]['level']) for e in out] == [('CZ-04', 'HSCR', 'CZ', 1)]
    assert out[0]['url'].endswith('/krkonose') and out[0]['validUntil'] == '2026-02-16T07:31:00+01:00'
    with patch.object(c, 'http', side_effect=OSError('offline')):
        try:
            c.czechia({}, datetime.date(2026, 2, 16)); assert False
        except RuntimeError:
            pass


def test_time_windows_and_archive():
    now = c.dt.datetime.fromisoformat('2026-12-18T19:00:00+00:00')
    row = dict(region='SK-01', regions=['SK-01'], publisher='HZS',
               validFrom='2026-12-17T23:00:00Z', validUntil='2026-12-19T00:00:00+01:00')
    future = dict(row, validFrom=row['validUntil'], validUntil='2026-12-20T00:00:00+01:00')
    old = [dict(row, publisher='GOPR', region=code, regions=[], validFrom='2024-11-13T14:41:06+01:00',
                validUntil='2024-11-14T20:42:00+01:00') for code in ('RSSN','RPLS','RPPN')]
    bad = [dict(row, validUntil=x) for x in ('bad', None, '2026-12-19T20:00:00')]
    assert c.select_bulletins([future, *old], [row, future, *bad], now) == ([row], [future], 6)
    midnight = now + c.dt.timedelta(hours=4)
    assert c.select_bulletins([], [row, future], midnight) == ([future], [], 1)
    fresh = dict(row, publisher='GOPR', region='RPLS', regions=[])
    assert c.select_bulletins([*old, fresh], [], now) == ([fresh], [], 3)


def test_tatry_geometry_and_split():
    from unittest.mock import patch
    reg = {'PL-12-01': {'bbox': [49.17, 19.99, 49.30, 20.13]},
           'PL-12-02': {'bbox': [49.19, 19.75, 49.29, 20.04]}}
    areas = [{'regionId': k} for k in c.TATRY]
    both = dict(CAAML, regions=areas)
    with patch.object(c, 'http', return_value=json.dumps([both]).encode()):
        row, = c.topr(reg)
    assert row['region'] == 'PL-12' and row['regions'] == sorted(reg)
    assert row['bbox'] == [49.17, 19.75, 49.30, 20.13]
    assert c.region_ids_of('PL-12', list(reg) + ['PL-01']) == list(reg)
    assert c.tatry_shapes(REG, ['CAAML_PLTAT01']) == []
    assert c.tatry_shapes(REG, ['PL-12']) == ['PL-12']
    now = c.dt.datetime.fromisoformat('2026-11-27T20:00:00+01:00')
    legacy = dict(row, regions=['PL-12'], bbox=None)
    assert c.select_bulletins([], [legacy], now, reg)[0] == [row]
    split = [dict(CAAML, regions=[area]) for area in areas]
    with patch.object(c, 'http', return_value=json.dumps(split).encode()):
        assert [x['region'] for x in c.topr(reg)] == list(reg)


def test_hzs_eaws_evening_fallback():
    from unittest.mock import patch
    now = c.dt.datetime.fromisoformat('2026-12-18T19:00:00+00:00')
    def day(d):
        return dict(CAAML, regions=[{'regionID':'SK-01'}], publicationTime=f'2026-12-{d}T16:00:00Z',
                    validTime=dict(startTime=f'2026-12-{d}T23:00:00Z', endTime=f'2026-12-{d+1}T23:00:00Z'))
    def http(url):
        if url == c.SK_LATEST:
            return json.dumps(day(18)).encode()
        assert url.endswith('2026-12-18-SK.json')
        return json.dumps(day(17)).encode()
    with patch.object(c, 'http', side_effect=http):
        active, future, dropped = c.select_bulletins(c.slovakia(REG, now), [], now, REG)
    assert dropped == 0 and len(active) == len(future) == 1
    assert active[0]['source'] == 'HZS (EAWS)' and future[0]['source'] == 'HZS (laviny.sk)'
    partial = dict(active[0], regions=['SK-01','SK-02'], region='SK-01+SK-02')
    newer = dict(active[0], publishedAt=now.isoformat())
    reg = dict(REG, **{'SK-02': {'bbox':[48, 19, 49, 20]}})
    result, _, _ = c.select_bulletins([newer], [partial], now, reg)
    assert result[1]['regions'] == ['SK-02'] and result[1]['bbox'] == reg['SK-02']['bbox']


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
