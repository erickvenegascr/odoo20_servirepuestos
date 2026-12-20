import unittest
from unittest.mock import MagicMock

from cajas import BASELINE, audit, display, summarize


class TillAudit(unittest.TestCase):
    def test_duplicate_and_hole_do_not_cancel_out(self):
        rows = [dict(n=i,doc=i,station=1,fits=1) for i in range(94205,94255)]
        rows.append(dict(n=94256,doc=94254,station=2,fits=None))
        rows.append(dict(n=94256,doc=90000,station=1,fits=1))
        result = summarize('FEL',94256,123016,rows)
        self.assertEqual(result['duplicates'],1)
        self.assertEqual(result['missing'],1)
        self.assertEqual(result['invalid_key'],1)
        self.assertEqual(result['repeated_docs'],1)
        self.assertEqual((result['one'],result['two']),(1,1))

    def test_series_never_allocated_and_station_must_match(self):
        src=MagicMock()
        cfg=[dict(station=i,owner=4,terminal=1,fel=-1,tel=-1) for i in (1,2)]
        cfg.append(dict(station=4,terminal=1,fel=94254,tel=591316,owner=None))
        series={k:[n,n+200000,1,0] for k,n in BASELINE.items()}
        rows=[[dict(n=i,doc=i,station=13,fits=1) for i in range(n-49,n+1)]
              for n in BASELINE.values()]
        src.rows.side_effect=[cfg,*rows,cfg]
        result=audit(src,series)
        self.assertEqual([x['missing'] for x in result],[0,0])
        self.assertIn('01=0, 02=0',display(result))
        self.assertTrue(all(c.args[0].startswith('SELECT ') for c in src.rows.call_args_list))
        cfg[1]['owner']=1
        with self.assertRaises(ValueError):
            audit(src,series)

    def test_bounds(self):
        for count in [94253,94455,True]:
            with self.assertRaises(ValueError):
                summarize('FEL',count,123016,[])
