import datetime as dt
import hashlib
import json
import time
import unittest
import uuid
from unittest.mock import MagicMock, patch
from intercambio import validate, APP, SRC, DB
from movimiento import insert, apply_event, snapshot


def event():
    return dict(kind='request',message_id=str(uuid.uuid5(uuid.UUID(APP),'ERP78/M000012')),
                lease=str(uuid.uuid4()), payload=dict(action='test.erp.v1',database=DB,source=SRC,
                company=1,currency='CRC',run='ERP78',op='entrada78',model='stock.move',
                id=12,article=1749,delta=3,warehouse=1))


class Movements(unittest.TestCase):
    def test_positive_delta_only(self):
        self.assertEqual(validate(event()),'entrada78')
        for key,v in [('id',13),('warehouse',2),('delta',0),('delta',-1),('delta',True),
                      ('delta',0.1),('delta',1000),('model','stock.quant'),('qty',90),('company',True),
                      ('database','production'),('article',0),('id',True)]:
            m=event()
            m['payload'][key]=v
            with self.assertRaises(ValueError):
                validate(m)

    def test_rows(self):
        now=dt.datetime.now(dt.timezone(dt.timedelta(hours=-6)))
        with patch('movimiento.row',side_effect=[(8,),(8,),(4,2,4.5,4.5),(4,),(now,),(7,7,2)]), patch('movimiento.mutate') as sql:
            result=insert(None,event()['payload'])
            self.assertEqual(result,dict(ref='M000012',native=9,article=1749,delta=3,before=4,after=7,held=2))
            self.assertEqual(sql.call_count,4)
            self.assertIn('CantDisponible=CantDisponible+',sql.call_args_list[2].args[1])
            self.assertIn('Cant=Cant+',sql.call_args_list[3].args[1])

    def test_mismatch(self):
        for rows in [[(8,),(9,)],[(8,),(8,),(4,2,4.5,4.5),(3,)]]:
            with patch('movimiento.row',side_effect=rows), patch('movimiento.mutate') as sql:
                with self.assertRaises(ValueError):
                    insert(None,event()['payload'])
                sql.assert_not_called()

    def test_repeat(self):
        m=event()
        obs=dict(utc=time.time(),commercial=dict(db='pruebas_sgadata'),account=dict(db='pruebas_sgacontadata'))
        key=hashlib.sha256(json.dumps(m['payload'],sort_keys=True,separators=(',',':')).encode()).hexdigest()
        db=MagicMock()
        c=db.__enter__.return_value.cursor.return_value.__enter__.return_value
        c.fetchone.return_value=(key,'{"native":9}')
        with patch('movimiento.session',return_value=db),patch('movimiento.scope'),patch('movimiento.insert') as write:
            self.assertEqual(apply_event(m,obs),dict(native=9))
            m['payload']['delta']=2
            with self.assertRaises(ValueError):
                apply_event(m,obs)
            write.assert_not_called()

    def test_price_lookup_is_a_bounded_read(self):
        from canal import inspect_read
        from contextlib import nullcontext
        from types import ModuleType
        fake = ModuleType('tools.stage1_gateway')
        fake.CatalogSource = fake.assert_copy_grants = fake.COMMERCIAL = None
        src = MagicMock()
        src.rows.return_value = [dict(k=13, qty=5, held=2, wh=5)]
        payload = dict(action='test.erp.v1', database=DB, source=SRC, company=1,
                       currency='CRC', run='ERP78', op='consulta', check='price78', keys=[13])
        with patch.dict('sys.modules', {'tools.stage1_gateway': fake}), patch('retorno.reader', return_value=nullcontext(src)):
            reply = inspect_read({'payload':payload}, {})
            self.assertEqual(reply['stock'], src.rows.return_value)
            self.assertTrue(reply['verified'])
            self.assertTrue(src.rows.call_args.args[0].startswith('SELECT '))
            self.assertEqual(src.rows.call_args.args[1], ((13,),))
            for bad in [dict(keys=[True]), dict(keys=[]), dict(keys=[13,13]), dict(sql='x')]:
                with self.assertRaises(ValueError):
                    inspect_read({'payload':dict(payload, **bad)}, {})
            src.rows.assert_called_once()

    def test_input_read(self):
        for values in [[True],[],[2,2],[2,1],list(range(1,102))]:
            with self.assertRaises(ValueError):
                snapshot({},dict(action='',database=DB,source=SRC,company=1,currency='CRC',
                                 run='ERP78',op='consulta',check='stock78',keys=values))
