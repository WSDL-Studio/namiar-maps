"""closures.tsv z zapisu tools/safety.py (encode_rule, encode_coords, relevant) – plik wzorcowy fixtures/closures.tsv,
czytany też przez test ClosureDataset w MudNavProd (ta sama reguła, nazwa i współrzędne 1e-5° przyrostowo)."""
import datetime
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
        result = safety.announcements({**config, 'announcements': [tanap]}, today=TODAY)
    fetch.assert_called_once_with(archive)
    assert result == [
        {'source': 'TANAP', 'title': title, 'url': 'https://www.tanap.sk' + href, 'bbox': tanap['bbox']}
        for href, title in titles
    ]


TODAY = datetime.date(2026, 12, 3)


def run(pages, today=TODAY):
    """pages: [(url, rodzaj, html, opcje)] jednego źródła → tytuły i adresy."""
    src = {'announcements': [{'source': 'Park', 'bbox': [0, 0, 1, 1],
                              'pages': [{'url': u, 'kind': k, **o} for u, k, _, o in pages]}]}
    html_of = {u: h for u, _, h, _ in pages}
    with patch.object(safety, 'get', side_effect=lambda u, **kw: html_of[u]):
        return [(a['title'], a['url']) for a in safety.announcements(src, today=today)]


def card(slug, title, body):
    return (f'<div class="information__item" id="{slug}"><div class="information__statement"><svg><title></title></svg>'
            f'<h4 class="information__text">{title}</h4></div><div class="information__content block__text">{body}</div></div>')


def test_cards_gov_pl():
    """Karty „komunikat turystyczny” parków PL: tytuł z h4, „Informacja o warunkach” po treści, obiekty i otwarcia – nie."""
    url = 'https://bgpn.gov.pl/komunikat-turystyczny'
    page = (card('zamkniecie-szlaku-zoltego', 'Zamknięcie szlaku żółtego', 'Szlak żółty został zamknięty.')
            + card('informacja-o-warunkach-25-11-2026', 'Informacja o warunkach - 25.11.2026', 'Miejscami ślisko!')
            + card('informacja-o-warunkach-16-11-2026', 'Informacja o warunkach - 16.11.2026', 'Może być ślisko.')
            + card('wystawa', 'Wystawa stała nieczynna w poniedziałki', 'Zamknięta.')
            + card('pomost', 'Zakończono prace remontowe pomostu – szlak ponownie dostępny', 'Zamknięcie odwołane.')
            + card('szlak-wodny', 'Szlak wodny zamknięty. Do końca marca zakaz spływów.', '')
            + card('stan-2025', 'Informacja na temat zamkniętych szlaków (stan 1 października 2025r.)', 'Szlak niebieski.')
            + card('niedzwiedzie', 'Niedźwiedzie - zasady bezpieczeństwa', 'Szlaki bywają zamknięte.'))
    assert run([(url, 'cards', page, {})]) == [
        ('Zamknięcie szlaku żółtego', url + '#zamkniecie-szlaku-zoltego'),
        ('Informacja o warunkach - 25.11.2026', url + '#informacja-o-warunkach-25-11-2026'),  # starsza – ten sam tytuł
    ]


def test_links_dates_and_navigation():
    """Archiwum: data przed linkiem; stary wpis i powrót do strony źródła odpadają; Šumava – każde ostrzeżenie (any)."""
    url = 'https://www.npmalafatra.sk/tag/uzavera-chodnikov/'
    page = ('<span>25. februára 2020</span><a href="/jarna-uzavera/">Jarná uzávera turistických chodníkov</a>'
            '<span>29. novembra 2026</span><a href="/uzavera-suchej-belej/">Uzávera Suchej Belej a časti Prielomu</a>'
            '<a href="/navstevnici/uzavery-turistickych-chodnikov/">Uzávery turistických chodníkov</a>'
            '<a href="https://www.npmalafatra.sk/tag/uzavera-chodnikov/">Uzávera chodníkov – archív</a>')
    assert run([(url, 'links', page, {'dated': True})]) == [
        ('Uzávera Suchej Belej a časti Prielomu', 'https://www.npmalafatra.sk/uzavera-suchej-belej/')]
    sumava = 'https://www.npsumava.cz/vystrahy-a-uzavirky/'
    page = ('<a href="/vystraha/oprava-lavky-dobra/">Oprava lávky Dobrá</a>'
            '<a href="/vystraha/uzavreni-rozhledny/">Uzavření rozhledny na Soumarském rašeliništi</a>'
            '<a href="/vystraha/zastaveni-splouvani/">Zastavení splouvání Teplé Vltavy</a>'
            '<a href="/aktuality/vanoce/">Vánoční trhy v Kvildě a okolí</a>')
    assert run([(sumava, 'links', page, {'href': '/vystraha/', 'any': True})]) == [
        ('Oprava lávky Dobrá', 'https://www.npsumava.cz/vystraha/oprava-lavky-dobra/')]


def test_rows_table_and_divs():
    """KRNAP: wiersz tabeli z okresem (minione odpadają, „8.–31. 10.” też); wąwozy: tabela z div, „Otvorené” – nie."""
    krnap = 'https://www.krnap.cz/navstevnici/info-na-cesty/omezeni-na-cestach/'
    page = ('<table><tr><td>Název cesty</td><td>Termín</td><td>Popis události</td></tr>'
            '<tr><td>LC Biskupák</td><td>5. 6. – 31. 12. 2026</td><td>Cesta zcela neprůchozí!</td><td>mapa</td></tr>'
            '<tr><td>Přes Vidlici</td><td>27. 10. – 30. 11. 2026</td><td>Omezený průchod</td></tr>'
            '<tr><td>Vídeňská cesta</td><td>8.–31. 10. 2026</td><td>Omezený průchod</td></tr></table>'
            '<table><tr><td>Klidové území</td><td>Zákaz vstupu</td></tr></table>')
    assert run([(krnap, 'rows', page, {'table': 0, 'dated': True})]) == [
        ('LC Biskupák – 5. 6. – 31. 12. 2026 – Cesta zcela neprůchozí!', krnap + '#:~:text=LC%20Bisk' + 'up%C3%A1k')]
    raj = 'https://slovenskyraj.kcorp.sk/sk'
    row = lambda name, state, note: (f'<div class="flex-table-tr"><div class="flex-table-td"><span>{name}</span></div>'
                                     f'<div class="flex-table-td"><span>{state}</span></div><div class="flex-table-td">{note}</div></div>')
    page = (row('Roklina', 'Stav', 'Poznámky') + row('Suchá Belá', 'Uzavreté', 'navážanie materiálu')
            + row('Piecky', 'Otvorené', 'riziko pádu stromov') + row('Ferrata HZS Kyseľ', 'Uzavreté', 'sezónna uzávera 1.11.2026 - 14.6.2027'))
    assert [t for t, _ in run([(raj, 'rows', page, {})])] == [
        'Suchá Belá – Uzavreté – navážanie materiálu', 'Ferrata HZS Kyseľ – Uzavreté – sezónna uzávera 1.11.2026 - 14.6.2027']


def test_headings_and_rss():
    """AOPK: nagłówki h3 (pytanie i fajerwerki – nie); RSS: data publikacji decyduje o świeżości."""
    url = 'https://beskydy.aopk.gov.cz/aktualni-omezeni'
    page = ('<h3>Výstup na vrchol Kněhyně není povolen!</h3><p>Vrchol je v NPR.</p>'
            '<h3>Uzavřený Travný?</h3><p>Ne, jen část.</p><h3>Zákaz zábavní pyrotechniky</h3><p>…</p>')
    assert [t for t, _ in run([(url, 'headings', page, {})])] == ['Výstup na vrchol Kněhyně není povolen!']
    feed = 'https://pienap.sk/feed/'
    item = lambda t, link, d: f'<item><title><![CDATA[{t}]]></title><link>{link}</link><pubDate>{d}</pubDate></item>'
    page = ('<rss><channel>' + item('Uzávera Pieninskej cesty', 'https://pienap.sk/uzavera/', 'Mon, 30 Nov 2026 12:24:10 +0000')
            + item('Uzávera Pieninskej cesty 2024', 'https://pienap.sk/stara/', 'Mon, 02 Sep 2024 08:00:00 +0000')
            + item('Rozprávková trasa v Pieninách', 'https://pienap.sk/trasa/', 'Mon, 30 Nov 2026 12:24:10 +0000') + '</channel></rss>')
    assert run([(feed, 'rss', page, {})]) == [('Uzávera Pieninskej cesty', 'https://pienap.sk/uzavera/')]


def test_silent_source_keeps_previous():
    src = {'announcements': [{'source': 'NP Šumava', 'bbox': [0, 0, 1, 1], 'pages': [{'url': 'https://x/', 'kind': 'links'}]},
                             {'source': 'KRNAP', 'bbox': [0, 0, 1, 1], 'pages': [{'url': 'https://y/', 'kind': 'links'}]}]}
    old = [{'source': 'NP Šumava', 'title': 'Uzavření trasy Stožec – Nové Údolí', 'url': 'https://x/a', 'bbox': [0, 0, 1, 1]},
           {'source': 'KRNAP', 'title': 'Stary wpis', 'url': 'https://y/b', 'bbox': [0, 0, 1, 1]}]
    def get(u, **kw):
        if u == 'https://x/':
            raise OSError('timed out')
        return '<p>brak komunikatów</p>'
    with patch.object(safety, 'get', side_effect=get):
        out = safety.announcements(src, today=TODAY, previous=old)
    assert out == old[:1]  # KRNAP odpowiedział bez komunikatów – stary wpis znika


def test_dates():
    assert safety.dates('Informacja o warunkach - 25.11.2026') == ([datetime.date(2026, 11, 25)], [])
    assert safety.dates('29. novembra 2026 i 2 grudnia 2026')[0] == [datetime.date(2026, 11, 29), datetime.date(2026, 12, 2)]
    assert safety.dates('16. 9. – 30. 10. 2026')[1] == [datetime.date(2026, 10, 30)]
    assert safety.dates('8.–31. 10. 2026')[1] == [datetime.date(2026, 10, 31)]
    assert safety.current({'ctx': 'Od 1 grudnia do 15 maja zamknięte'}, TODAY)  # bez roku – reguła sezonowa, zostaje
    assert not safety.current({'ctx': 'bez daty'}, TODAY, dated=True)


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
