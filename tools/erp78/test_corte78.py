import unittest
import uuid
from corte78 import contract,CASES,CASH,record
from intercambio import APP,DB,SRC,validate

class CutTest(unittest.TestCase):
    def test_mariadb_bit_flags_on_return(self):
        row = record(['Servicio', 'Exento', 'Articulo', 'Descripcion'],
                     [b'\x00', b'\x01', 123, 'item'])
        self.assertFalse(row['Servicio'])
        self.assertEqual(row, dict(Servicio=0, Exento=1, Articulo=123, Descripcion='item'))
        self.assertEqual(record(['Servicio', 'Detalle'], [0, None]), dict(Servicio=0, Detalle=None))

    def test_cases(self):
        self.assertEqual(len(CASES),23)
        self.assertEqual(set(CASH),{k for k,v in CASES.items() if not v[4]})
        self.assertEqual(sum(a[5] for a in CASES.values()),178535)
        self.assertEqual(sum(a[4] for a in CASES.values()),848288)

    def test_contract(self):
        key=1837959
        f,num,box,total,before,after=CASES[key]
        mid=str(uuid.uuid5(uuid.UUID(APP),'ERP78/CUT'+str(key)))
        p=dict(action='test.erp.v1',database=DB,source=SRC,company=1,currency='CRC',run='ERP78',
               op='corte78',original=key,invoice=100,native=f,number=num,box=box,total=total,before=before,after=after,receipts=[[733736,5290]],notes=[])
        m=dict(message_id=mid,kind='request',lease=str(uuid.uuid4()),payload=p)
        self.assertEqual(validate(m),'corte78')
        for bad in (dict(native=f+1),dict(database='other'),dict(credit=1),dict(original=1),
                    dict(receipts=[[733736,5291]]),dict(after=1)):
            with self.assertRaises(ValueError):
                validate(dict(m,payload=dict(p,**bad)))
