import datetime
import unittest
from unittest.mock import Mock, patch

import despacho
from pos78 import apply_event
from test_pos78 import message


class TestDelivery(unittest.TestCase):
    def setUp(self):
        self.c=Mock(erp78_dispatch=True)
        self.when=datetime.datetime(2026,12,20,10,15,0)
        self.p=message()['payload']
        self.r=dict(native=1,number='test',ref=self.p['ref'])
        self.rows=([(1,self.when,self.when,'ERP78',1,0)],[(272,1,1,1,1)])
        self.c.rowcount=1
        self.c.fetchone.return_value=(self.when,1,self.p['ref'],'test')
        self.c.fetchall.return_value=((272,1,1,1,0,None),)

    def test_no_inventory_or_second_sale(self):
        with patch('despacho.documents',side_effect=[([],[]),self.rows]):
            despacho.attach(self.c,self.p,self.r)
        self.assertEqual(self.r['dispatch'],dict(warehouse=1,lines=1,units=1))
        writes=[call.args[0].split()[2] for call in self.c.execute.call_args_list
                if not call.args[0].startswith('SELECT')]
        self.assertEqual(writes,['facturasbodegas','facturasbodegasdet'])

    def test_refuse_partial_duplicate_or_mismatched_line(self):
        for rows in [(self.rows[0],[]),([],self.rows[1]),(self.rows[0],[(272,1,1,1,2)])]:
            with patch('despacho.documents',return_value=rows), self.assertRaises(ValueError):
                despacho.record(self.c,self.p,self.r,repair=True)
        with patch('despacho.documents',return_value=self.rows):
            self.assertFalse(despacho.record(self.c,self.p,self.r,repair=True))
            with self.assertRaises(ValueError):
                despacho.attach(self.c,self.p,self.r)
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in self.c.execute.call_args_list))

    def test_reject_wrong_origin_or_unconfirmed(self):
        for override in [dict(op='so78'),dict(box=2),dict(native=3),dict(quantity=2),dict(article=3)]:
            with self.assertRaises(ValueError):
                despacho.record(self.c,dict(self.p,**override),self.r,repair=True)
        self.c.erp78_dispatch=False
        with self.assertRaises(ValueError):
            despacho.record(self.c,self.p,self.r)
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in self.c.execute.call_args_list))

    def test_pos_failure_never_commits_receipt(self):
        import time
        from unittest.mock import MagicMock
        db=MagicMock()
        c=db.__enter__.return_value.cursor.return_value.__enter__.return_value
        c.fetchone.return_value=None
        snap=dict(commercial=dict(db='pruebas_sgadata'), account=dict(db='pruebas_sgacontadata'),utc=time.time())
        with patch('pos78.session',return_value=db), patch('pos78.scope'), patch('pos78.create',return_value=self.r), \
                patch('despacho.attach', side_effect=ValueError('partial')) as attach:
            with self.assertRaisesRegex(ValueError,'partial'):
                apply_event(message(),snap)
            attach.assert_called_once()
            db.__enter__.return_value.commit.assert_not_called()
            self.assertFalse(any(call.args[0].startswith('INSERT') for call in c.execute.call_args_list))
