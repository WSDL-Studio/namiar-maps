import datetime as dt
import unittest
from unittest.mock import Mock
from retention import sweep, ROOTS, MAX_KEYS

NOW = dt.datetime(2026, 12, 18, tzinfo=dt.UTC)


def png(n):
    return 'frames/' + f'{n:064x}' + '.png'


def index(n=1):
    frame = {'path': png(n), 'sha256': f'{n:064x}'}
    return {'schemaVersion': 2, 'layers': [{'id': 'opera-dbzh', 'frames': [frame]}]}


def fake(source, doc, rows):
    s = Mock()
    prefix, key = ROOTS[source]
    s.pointer.return_value = (doc, 'a')
    s.list.return_value = [{'Key': prefix+name, 'Size': 10, 'LastModified':
                            (NOW-dt.timedelta(hours=h)).isoformat()} for name,h in [(key,100)]+rows]
    return s


class Retention(unittest.TestCase):
    def setUp(self):
        self.s = fake('opera', index(), [(png(1),100),(png(2),100),(png(3),72),(png(4),71),
                                         ('unknown',500),('../'+png(5),500)])

    def test_bounds_and_previous(self):
        stats = sweep(self.s, 'opera', NOW, previous=index(2))
        self.assertEqual((stats['eligible'],stats['eligibleBytes'],stats['deleted']), (1,10,0))
        self.s.delete.assert_not_called()
        sweep(self.s, 'opera', NOW, True, index(2))
        self.s.delete.assert_called_once_with([ROOTS['opera'][0]+png(3)])

    def test_race(self):
        self.s.pointer.side_effect = [(index(),'a'),(index(2),'b')]
        with self.assertRaises(ValueError):
            sweep(self.s, 'opera', NOW, True, index(2))
        self.s.delete.assert_not_called()

    def test_missing_and_malformed(self):
        for doc in (index(45),index()):
            if doc == index():
                doc['layers'][0]['frames'][0]['path'] = '../current.json'
            self.s.pointer.return_value = (doc,'a')
            with self.assertRaises(ValueError):
                sweep(self.s,'opera',NOW,True,index(2))
            self.s.delete.assert_not_called()

    def test_cap(self):
        s = fake('opera', index(), [(png(i),100) for i in range(1,1000)])
        self.assertEqual(sweep(s,'opera',NOW,True,index(2))['deleted'], MAX_KEYS)

    def test_imgw(self):
        frame = {'url':'/v1/weather/pl/radar/'+png(1)}
        rev = 'revisions/'+'a'*64+'.json'
        doc = {'schemaVersion':1, 'region':'pl','revision':'a'*64,'layers':[
            {'id':'radar','frames':[frame]}, {'id':'radar-sum','frames':[frame],'frameCount':1}]}
        s = fake('imgw', doc, [(png(1),90),(rev,90),(rev.replace('a'*64,'b'*64),90)])
        self.assertEqual(sweep(s,'imgw',NOW,True,doc)['deleted'],1)
