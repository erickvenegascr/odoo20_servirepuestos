"""Commercial boundaries using synthetic fixtures only."""
import hashlib
import json
import unittest
import uuid
from unittest.mock import patch

import comercial
from intercambio import APP, validate
from test_erp78 import event, snapshot


def payment():
    msg = event()
    p = msg['payload']
    p.update(source_event=msg['message_id'], op='aplicar_pago', pdf_id=4, pdf_sha256='a'*64,
             native=28358, total=p.pop('before'))
    msg['message_id'] = str(uuid.uuid5(uuid.UUID(APP), 'ERP78/aplicar_pago'))
    return msg


class Commercial(unittest.TestCase):
    def test_financial_scope_before_connect(self):
        msg = payment()
        self.assertEqual(validate(msg), 'aplicar_pago')
        with patch.object(comercial, 'session') as sql:
            for k, value in dict(pdf_id=True,pdf_sha256='a'*63,source_event=msg['message_id'],
                                 ref='another',id=12,invoice=840,native=1,code='ZQ2',
                                 amount=-4300,balance=0,total=11301,op='aplicar_venta').items():
                with self.subTest(field=k), self.assertRaises(ValueError):
                    comercial.apply_event(dict(msg,payload=dict(msg['payload'],**{k:value})),snapshot())
            sql.assert_not_called()

    def test_receipt_recovery(self):
        msg = payment()
        payload = json.dumps(msg['payload'],sort_keys=True,separators=(',',':')).encode()
        receipt = dict(native=28358,balance=7000)
        with patch.object(comercial,'session') as connect, patch.object(comercial,'scoped'), \
                patch.object(comercial,'settle_supplier') as post:
            db = connect.return_value.__enter__.return_value
            cur = db.cursor.return_value.__enter__.return_value
            cur.fetchone.side_effect = [(hashlib.sha256(payload).hexdigest(),json.dumps(receipt)),('other','{}')]
            self.assertEqual(comercial.apply_event(msg,snapshot()),receipt)
            with self.assertRaisesRegex(ValueError,'changed event'):
                comercial.apply_event(msg,snapshot())
            post.assert_not_called()
            db.commit.assert_not_called()

    def test_supplier_must_be_applied_once_without_transfer(self):
        p = payment()['payload']
        r = dict(native=28358,balance=7000)
        x = dict(Pago=r['native'],Monto=4300,aplicado=1,transferencia=0)
        bill = dict(Factura='ERP78S',Monto=11300,MontoCancelado=4300,MontoPagosPend=0,saldo=7000)
        s = dict(db='pruebas_sgadata',payments=[x],bills=[bill])
        self.assertEqual(comercial.confirm(p,r,s)['balance'],7000)
        for changes in [dict(db='other'),dict(payments=[x,x]),dict(payments=[dict(x,transferencia=1)]),
                        dict(payments=[dict(x,aplicado=0)]),dict(bills=[dict(bill,MontoPagosPend=4300)])]:
            with self.assertRaises(ValueError):
                comercial.confirm(p,r,dict(s,**changes))

    def test_collection_requires_open_debt_stock_and_unique_receipt(self):
        p = dict(op='abono',balance=2000,native=1864115,code='T26OD')
        r = dict(native=737361,balance=2000)
        x = dict(Cobro=737361,Cliente='T26OD',MontoTotal=373,impreso=1)
        sale = dict(Factura=1864115,Cliente='T26OD',PedidoCliente='ERP78V',vendida=1,Impresiones=1,
                    anulada=0,MontoTotal=2373,MontoCancelado=373)
        s = dict(db='pruebas_sgadata',sales=[sale],seq=[dict(Cobro=737361)],receipts=[x],
                 customers=[dict(Cliente='T26OD',MontoDeuda=2000)],
                 items=[dict(Articulo=272,CantDisponible=96,CantFacturada=2)])
        self.assertEqual(comercial.confirm(p,r,s)['balance'],2000)
        for changes in [dict(receipts=[x,x]),dict(receipts=[]),dict(sales=[dict(sale,anulada=1)]),
                        dict(items=[]),dict(customers=[]),dict(seq=[dict(Cobro=737360)])]:
            with self.assertRaises(ValueError):
                comercial.confirm(p,r,dict(s,**changes))
