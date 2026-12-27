"""Decyzje watchera zamknięć (tools/closures_watch.py): kiedy uruchomić poi-data w namiar, a kiedy czekać."""
import datetime
import json
from pathlib import Path

import golden
import closures_watch as w

UTC = datetime.timezone.utc
T0 = datetime.datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
H = datetime.timedelta(hours=1)
WAYS = [
    {'type': 'way', 'id': 2, 'tags': {'highway': 'path', 'foot': 'no', 'name': 'x'}},
    {'type': 'way', 'id': 1, 'tags': {'highway': 'path', 'access:conditional': 'no @ (Nov 01-May 31)'}},
    {'type': 'way', 'id': 3, 'tags': {'highway': 'path', 'foot': 'yes'}},
    {'type': 'node', 'id': 4, 'tags': {'foot': 'no'}},
]


def test_entries():
    assert w.entries(WAYS) == ['w1 access:conditional=no @ (Nov 01-May 31)', 'w2 foot=no']


def state_after(ways, prev=None, now=T0, version='2026-12-01T09:59Z', has=True):
    return w.decide(prev, {'tatry': w.entries(ways)}, now, version, has)


def test_first_run_saves_without_dispatch():
    go, reason, st = state_after(WAYS)
    assert not go and reason == '' and st['ranges']['tatry']


def test_bootstrap_when_release_has_no_closures():
    go, reason, st = state_after(WAYS, has=False)
    assert go and 'brak closures.tsv' in reason and st['dispatched'] == ['2026-12-02T12:00Z']


def test_change_dispatches_then_cooldown_then_pending_goes_later():
    _, _, st = state_after(WAYS)
    closed = WAYS + [{'type': 'way', 'id': 9, 'tags': {'foot': 'no'}}]
    go, reason, st = state_after(closed, st, T0 + 3 * H)
    assert go and 'tatry: +1 −0' in reason
    # druga zmiana 3 h później – przerwa 20 h, zmiana czeka
    go, reason, st = state_after(WAYS, st, T0 + 6 * H)
    assert not go and 'czeka' in reason and st['pending_since'] == '2026-12-02T18:00Z'
    # bez nowych zmian, ale po przerwie – zaległa zmiana idzie
    go, reason, st = state_after(WAYS, st, T0 + 24 * H)
    assert go and 'zaległa' in reason and 'pending_since' not in st


def test_weekly_build_after_change_clears_pending():
    _, _, st = state_after(WAYS)
    st['dispatched'] = ['2026-12-02T11:00Z']
    go, _, st = state_after(WAYS[:1], st, T0 + H)
    assert not go and st['pending_since'] == '2026-12-02T13:00Z'
    go, reason, st = state_after(WAYS[:1], st, T0 + 30 * H, version='2026-12-03T02:00Z')
    assert not go and reason == '' and 'pending_since' not in st


def test_overpass_failure_is_not_a_change():
    _, _, st = state_after(WAYS)
    go, reason, st2 = w.decide(st, {'tatry': None}, T0 + 3 * H, '2026-12-01T09:59Z', True)
    assert not go and reason == '' and st2['ranges']['tatry'] == st['ranges']['tatry']


def test_weekly_cap():
    _, _, st = state_after(WAYS)
    st['dispatched'] = [w.fmt(T0 - d * 30 * H) for d in range(1, 5)]
    go, reason, _ = state_after(WAYS[:1], st, T0)
    assert not go and 'limit 4' in reason


def test_slovensky_raj_is_watched_without_a_map_package():
    cfg = json.loads((Path(__file__).resolve().parents[2] / 'regions.json').read_text(encoding='utf-8'))
    ids = [a['id'] for a in w.areas(cfg)]
    assert len(ids) == len(set(ids)) and 'slovensky-raj' in ids
    assert set(ids) >= {r['id'] for r in cfg['ranges']}
    assert 'slovensky-raj' not in {r['id'] for r in cfg['ranges'] + cfg['countries']}
    south, west, north, east = next(a['bbox'] for a in w.areas(cfg) if a['id'] == 'slovensky-raj')
    # Mouths and heads of the one-way gorges in the app: Suchá Belá, Piecky, Sokolia dolina, Kláštorská and Zejmarská roklina.
    for lat, lon in [(48.9642, 20.3851), (48.9343, 20.3817), (48.9434, 20.3466), (48.9300, 20.3827), (48.9306, 20.4253),
                     (48.9214, 20.4004), (48.9528, 20.4231), (48.9430, 20.4224), (48.8709, 20.4005), (48.8822, 20.3889)]:
        assert south <= lat <= north and west <= lon <= east, (lat, lon)


def test_a_new_area_starts_with_a_baseline_and_then_reports_changes():
    _, _, st = state_after(WAYS)
    now = {'tatry': w.entries(WAYS), 'slovensky-raj': w.entries(WAYS[:1])}
    go, reason, st = w.decide(st, now, T0 + 3 * H, '2026-12-01T09:59Z', True)
    assert not go and reason == '' and len(st['ranges']['slovensky-raj']) == 1
    now['slovensky-raj'] = w.entries(WAYS)
    go, reason, _ = w.decide(st, now, T0 + 6 * H, '2026-12-01T09:59Z', True)
    assert go and 'slovensky-raj: +1 −0' in reason


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
