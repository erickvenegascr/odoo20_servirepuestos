import unittest
import uuid
from intercambio import APP,DB,SRC,validate
from pos78 import confirm


def message(box=1, credit=True):
    ref='POS78'+('F' if credit else 'T')+str(box)
    p=dict(action='test.erp.v1',database=DB,source=SRC,company=1,currency='CRC',
           run='ERP78',op='pos78',date='2026-12-20',model='pos.order',order='S0001',native=1,origin=2,id=7,uuid=str(uuid.uuid4()),
           ref=ref,box=box,code='T26OD' if box==1 else 'T261A',seller='044',article=272,quantity=1,
           net=2100,tax=273,total=2373,balance=2373 if credit else 0,days=30 if credit else 0)
    return dict(kind='request',message_id=str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+ref)),lease=str(uuid.uuid4()),payload=p)


class TestPOS(unittest.TestCase):
    def test_scope(self):
        for box in (1,2):
            for credit in (True,False):
                self.assertEqual(validate(message(box,credit)),'pos78')
        for key,value in [('database','wrong'),('source','wrong'),('box',True),('code','T261A'),
                          ('net',2099),('seller','034'),('balance',0),('days',0),('quantity',2),
                          ('ref','POS78T1'),('extra',''),('article',271),('model','account.move')]:
            m=message()
            m['payload'][key]=value
            with self.assertRaises(ValueError):
                validate(m)

    def test_crosscheck(self):
        p=message(2,False)['payload']
        r=dict(native=1,receipt=2,debt=3,kind='TEL',sequence=4)
        s=dict(sales=[dict(Factura=1,Cliente=p['code'],vendida=1,anulada=0,Impresiones=1,
                           PedidoCliente=p['ref'],MontoTotal=2373,MontoCancelado=2373)],
               receipts=[dict(Cobro=2,Cliente=p['code'],impreso=1,MontoTotal=2373)],
               customers=[dict(Cliente=p['code'],MontoDeuda=3)])
        self.assertEqual(confirm(p,r,s)['native'],1)
        for k in s:
            with self.assertRaises(ValueError):
                confirm(p,r,dict(s,**{k:[]}))
        s['sales'][0]['MontoCancelado']=0
        with self.assertRaises(ValueError):
            confirm(p,r,s)

    def test_four_place_sale_and_checkout(self):
        for pre in (True,False):
            m=message(1,False)
            p=m['payload']
            del p['article'],p['quantity']
            p.update(ref='P00000345',series='TEL',box=1,code='OTR',seller='02',net=2740.62,
                     tax=356.28,total=3096.90,items=[[2440,6,507.522,10,'08',13,0,'']])
            if pre:
                del p['native'],p['origin'],p['uuid']
                p.update(id=345,op='so78',model='sale.order')
            else:
                p['origin']=345
            m['message_id']=str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+('SO' if pre else '')+p['ref']))
            self.assertEqual(validate(m),p['op'])
            for key,value in [('total',3096.901),('net',2740.61),('tax',356.27),('balance',1)]:
                with self.assertRaises(ValueError):
                    validate(dict(m,payload=dict(p,**{key:value})))
            for price in [507.52204,507.52]:
                p['items'][0][2]=price
                with self.assertRaises(ValueError):
                    validate(m)

    def test_order_lines(self):
        m=message(2,False)
        p=m['payload']
        for k in ['article','quantity']:
            del p[k]
        p.update(ref='P00000002',code='02475',seller='06',net=4500,tax=0,total=4500,
                 items=[[1749,1,5000,10,'08',0,13,'05']])
        m['message_id']=str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+p['ref']))
        self.assertEqual(validate(m),'pos78')
        for diff in [dict(total=4501),dict(box=4),dict(items=[[1749,1,5000,10,'08',0,0,'']]),
                     dict(items=p['items']*2),dict(origin=3),dict(seller=''),dict(code='')]:
            with self.assertRaises(ValueError):
                validate(dict(m,payload=dict(p,**diff)))
        p.update(items=[[1749,1,5000,2,'08',13,0,'']],tax=637,total=5537,net=4900)
        self.assertEqual(validate(m),'pos78')
        p.update(items=[[1749,1,5000,0,'04',4,0,'']],tax=200,total=5200,net=5000)
        self.assertEqual(validate(m),'pos78')
        p.update(series='FEL')
        self.assertEqual(validate(m),'pos78')
        p.update(series='TEL',days=30,balance=p['total'])
        self.assertEqual(validate(m),'pos78')
        p.update(series='NCE')
        with self.assertRaises(ValueError):
            validate(m)

class TestStagingDay(unittest.TestCase):
    def test_rounding_requires_day(self):
        m=message(1,False)
        p=m['payload']
        del p['article'],p['quantity']
        p.update(ref='P00000002',code='OTR',series='TEL',original=1838123,net=1396.45,
                 tax=181.55,total=1578,items=[[10744,1,1396.50,0,'08',13,0,'']])
        m['message_id']=str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+p['ref']))
        self.assertEqual(validate(m),'pos78')
        for bad in (dict(original=1864133),dict(original=True),dict(tax=181.54,net=1396.46),
                    dict(net=1394.45,total=1576),dict(series='FAC')):
            with self.assertRaises(ValueError):
                validate(dict(m,payload=dict(p,**bad)))
        del p['original']
        with self.assertRaises(ValueError):
            validate(m)

class TestFinance(unittest.TestCase):
    def test_schedule(self):
        from pos78 import FINANCED, schedule
        self.assertEqual(len(FINANCED),5)
        for key,(days,total,charge,first) in FINANCED.items():
            plan=schedule(key)
            self.assertEqual([d for d,*_ in plan],list(range(30,days+1,30)))
            self.assertEqual(round(sum(row[1] for row in plan),2),total)
            self.assertEqual(round(sum(row[3] for row in plan),2),charge)
            self.assertTrue(all(due==round(principal+fee,2) and min(principal,fee)>0
                                for d,due,principal,fee in plan))
