import datetime as dt
import unittest
import uuid

from compras import CASES, D, abc, confirm
from intercambio import DB, SRC, APP, validate


def event(op):
    p=dict(CASES[op], op=op, database=DB, source=SRC, company=1, currency='CRC', run='ERP78',
           id=900, date=dt.date.today().isoformat(), action='test.erp.v1')
    if op=='factura78':
        p['receipt']=1
    if p['model']=='account.payment':
        p['invoice']=840
    return dict(payload=p,message_id=str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+op)),lease=str(uuid.uuid4()),kind='request')


class Tests(unittest.TestCase):
    def test_target_contract(self):
        for op in CASES:
            self.assertEqual(validate(event(op)),op)
            for k,v in [('database','wrong'),('id',True),('code','other'),('amount',-10),('ref','ERP78S'),('field',1)]:
                m=event(op)
                m['payload'][k]=v
                with self.assertRaises(ValueError):
                    validate(m)

    def test_order(self):
        s=dict(db=D, items=[dict(Articulo=272,Clasificacion='A',CantDisponible=93,CantPedida=0)],
               orders=[dict(Pedido=57057,Articulo=272,CantPedida=5,CantRecibida=5,UltCostoCotizado=2000,procesado=1)],
               seq=[dict(Recibo=77)],customers=[],receipts=[],sales=[],bills=[],payments=[])
        for code in 'ABC*':
            p=dict(action='test.erp.v1',database=DB,source=SRC,company=1,currency='CRC',run='ERP78',
                   op='consulta',check='abc78',selection=code)
            self.assertEqual(abc(dict(commercial=s,utc=100),p)['matches'],int(code in 'A*'))
        r=dict(native=77,odoo=900)
        self.assertEqual(confirm(event('recepcion78')['payload'],r,s)['stock'],93)
        s['items'][0]['CantDisponible']=98
        with self.assertRaises(ValueError):
            confirm(event('recepcion78')['payload'],r,s)

    def test_open_vendor_debt_preserved(self):
        s=dict(db=D,bills=[dict(Factura='ERP78S',saldo=7000),dict(Factura='ERP78M',Monto=11300,
               MontoCancelado=11300,MontoPagosPend=0,saldo=0)],payments=[dict(Pago=99,Monto=11300,transferencia=0,aplicado=1)])
        self.assertEqual(confirm(event('pago78')['payload'],dict(odoo=900,native=99),s)['debt'],7000)
        s['payments'][0]['transferencia']=1
        with self.assertRaises(ValueError):
            confirm(event('pago78')['payload'],dict(odoo=900,native=99),s)

    def test_customer_amount(self):
        for op,debt in [('recibo78a',9831),('recibo78b',11794)]:
            p=event(op)['payload']
            s=dict(db=D,sales=[dict(Cliente=p['code'],Factura=p['native'],MontoTotal=2373,
                   MontoCancelado=2373-p['balance'])],customers=[dict(Cliente=p['code'],MontoDeuda=debt)],
                   receipts=[dict(Cliente=p['code'],Cobro=777,MontoTotal=p['amount'],impreso=1)])
            self.assertEqual(confirm(p,dict(odoo=900,native=777),s)['balance'],p['balance'])
            s['customers'][0]['MontoDeuda']+=1
            with self.assertRaises(ValueError):
                confirm(p,dict(odoo=900,native=777),s)
