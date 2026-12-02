"""Decyzje watchera zamknięć (tools/closures_watch.py): kiedy uruchomić poi-data w MudNavProd, a kiedy czekać."""
import datetime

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


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
