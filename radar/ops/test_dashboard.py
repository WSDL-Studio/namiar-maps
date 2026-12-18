import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dashboard as d
import observe as o


class Monitor(unittest.TestCase):
    def test_times(self):
        for status,age,fresh,expected in [(200,600,True,'fresh'),(200,601,True,'stale'),
                                           (503,650,False,'stale'),(503,4,False,'error'),
                                           (200,-1,True,'error'),(429,720,False,'error')]:
            data = {'observedAt':o.iso(10000-age),'fresh':fresh}
            with patch.object(o,'read',return_value=(status,data)), patch('time.time',return_value=10000):
                self.assertEqual(o.probe('imgw')['state'], expected)

    def test_gaps(self):
        def row(a,b):
            return {'imgw':{'state':a,'http':503,'ms':70},'opera':{'state':b}}
        rows = {0:row('stale','fresh'),1:row('stale','error'),3:row('error','stale')}
        a = d.series(rows,4,'either')
        self.assertEqual((a['missed'],a['longest'],a['fresh']), (1,1,1))
        self.assertEqual(d.series(rows,4,'imgw')['p95'], 70)

    def test_static_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            d.render(p,{'name':'</script><img>'},{},{'start':0,'end':172800},999999)
            self.assertNotIn('</script><img>',(p/'index.html').read_text(encoding='utf8'))
            doc = json.loads((p/'summary.json').read_bytes())
            self.assertEqual(doc['metrics']['either']['missed'],2880)

    def test_actions_state(self):
        old={'rows':{'21':{'status':'success','name':'build'}}}
        with patch.object(d,'fetch',return_value={'workflow_runs':[
                dict(workflow_id=21,id=4,status='in_progress',conclusion=None,created_at='2026-03-02'),
                dict(workflow_id=21,id=3,status='completed',conclusion='success',created_at='2026-03-01')]}):
            updated=d.actions('namiar-maps',old=old)
            self.assertEqual(updated['rows']['21']['status'],'in_progress')
