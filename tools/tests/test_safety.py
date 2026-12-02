"""closures.tsv z zapisu tools/safety.py (encode_rule, encode_coords, relevant) – plik wzorcowy fixtures/closures.tsv,
czytany też przez test ClosureDataset w MudNavProd (ta sama reguła, nazwa i współrzędne 1e-5° przyrostowo)."""
import json
from pathlib import Path
from unittest.mock import patch

import golden
from golden import golden as check

import safety

WAYS = [
    {'tags': {'highway': 'path', 'foot': 'no', 'name': 'Orla Perć – odcinek zamknięty', 'sac_scale': 'alpine_hiking'},
     'geometry': [{'lat': 49.21909, 'lon': 20.01639}, {'lat': 49.21880, 'lon': 20.02100}, {'lat': 49.21832, 'lon': 20.02871}]},
    {'tags': {'highway': 'footway', 'foot:conditional': 'no @ (Nov 01-Jun 15)', 'name': 'Chodník\tTANAP | zima'},
     'geometry': [{'lat': 49.1795, 'lon': 20.0881}, {'lat': 49.1800, 'lon': 20.0890}]},
    {'tags': {'highway': 'track', 'access': 'private'},
     'geometry': [{'lat': 50.0, 'lon': 15.0}, {'lat': 50.00001, 'lon': 14.99999}]},
    {'tags': {'highway': 'path', 'foot': 'yes'}, 'geometry': [{'lat': 49.0, 'lon': 19.0}, {'lat': 49.1, 'lon': 19.1}]},  # nie zamknięty
]


def lines():
    out = []
    for w in WAYS:
        t = w['tags']
        if not safety.relevant(t):
            continue
        out.append(f"{safety.encode_rule(t)}\t{(t.get('name:pl') or t.get('name') or '').replace(chr(9), ' ')}\t{safety.encode_coords(w['geometry'])}")
    return out


def test_relevant():
    assert [safety.relevant(w['tags']) for w in WAYS] == [True, True, True, False]


def test_rule_and_coords():
    ls = lines()
    assert ls[0].split('\t')[0] == 'highway=path|foot=no'
    # „|” w wartości zamieniony na „/” (separator reguły), tabulator w nazwie na spację.
    assert ls[1].split('\t')[0] == 'highway=footway|foot:conditional=no @ (Nov 01-Jun 15)' and ls[1].split('\t')[1] == 'Chodník TANAP | zima'
    assert ls[2].split('\t')[2] == '5000000,1500000,1,-1'
    assert ls[0].split('\t')[2].startswith('4921909,2001639,-29,461,')


def test_golden_closures():
    check('closures.tsv', '\n'.join(lines()) + '\n')


def test_short_title():
    long = 'Od 1 grudnia zimowe godziny zamknięcia szlaków w Tatrzańskim Parku Narodowym Przypominamy, że od jutra, 1 grudnia, do końca lutego na terenie Tatrzańskiego Parku Narodowego obowiązują'
    t = safety.short_title(long)
    assert len(t) <= 141 and t.endswith('…') and t.startswith('Od 1 grudnia zimowe godziny zamknięcia szlaków')
    assert safety.short_title('Zamknięty szlak na Giewont') == 'Zamknięty szlak na Giewont'
    assert safety.heading('<div><h3>Od 1 grudnia zimowe godziny zamknięcia szlaków</h3><p>Przypominamy, że</p></div>') == 'Od 1 grudnia zimowe godziny zamknięcia szlaków'
    assert safety.heading('<span>Nowe</span>') is None


def test_tanap_announcements():
    config = json.loads((Path(golden.TOOLS).parent / 'sources.json').read_text(encoding='utf-8'))
    tanap = next(a for a in config['announcements'] if a['source'] == 'TANAP')
    archive = 'https://www.tanap.sk/category/aktuality/'
    titles = [
        ('/od-1-novembra-sa-v-tatranskom-narodnom-parku-zacina-sezonna-uzavera-9441/',
         'Od 1. novembra sa v Tatranskom národnom parku začína sezónna uzávera'),
        ('/chodnik/', 'Uzavretý chodník v doline'),
        ('/laviny/', 'Zvýšené lavínové nebezpečenstvo vo Vysokých Tatrách'),
    ]
    page = ''.join(f'<h4><a href="{href}">{title}</a></h4>' for href, title in titles)
    page += '<a href="/vystava/">Nový náučný chodník pri múzeu</a>'
    page += '<a href="/kurz/">Lavínový kurz pre návštevníkov</a>'
    with patch.object(safety, 'get', return_value=page) as fetch:
        result = safety.announcements({**config, 'announcements': [tanap]})
    fetch.assert_called_once_with(archive)
    assert result == [
        {'source': 'TANAP', 'title': title, 'url': 'https://www.tanap.sk' + href, 'bbox': tanap['bbox']}
        for href, title in titles
    ]


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
