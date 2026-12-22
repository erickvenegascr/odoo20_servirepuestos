"""Offline. Never open a database, a network connection or the real key files."""
import base64
import datetime as dt
import hashlib
import hmac
import json
import unittest
import uuid
from unittest.mock import patch, MagicMock

import documentos as doc
import intercambio as wire
from observar import validated


def frame(data, key=b'unit-test'):
    body = json.dumps(data).encode()
    return json.dumps(dict(data=base64.b64encode(body).decode(),
                           mac=base64.b64encode(hmac.digest(key, body, 'sha256')).decode()))


def snapshot():
    return dict(schema=1, station='192.168.2.78', bits=32, utc=1000,
                account=dict(db='pruebas_sgacontadata'),
                commercial=dict(db='pruebas_sgadata', seq=[dict(Pago=3)],
                                items=[dict(Articulo=272), dict(Articulo=1749)]))


def event():
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=-6))).date().isoformat()
    return dict(lease=str(uuid.uuid4()), kind='request',
                message_id=str(uuid.uuid5(uuid.UUID(wire.APP), 'ERP78/pago')),
                payload=dict(action='test.erp.v1', company=1, database=wire.DB,
                             source=wire.SRC, run='ERP78', currency='CRC', op='pago',
                             model='account.payment', id=11, invoice=839, code='ZQ1',
                             date=today, ref='ERP78S', before=11300, amount=4300, balance=7000))


def permissions():
    result = ['GRANT USAGE ON *.*', 'GRANT SELECT, INSERT ON ' + doc.R]
    for table in sorted(doc.TABLES):
        rule = 'GRANT SELECT'
        for verb, cols in [('INSERT', doc.INSERTS), ('UPDATE', doc.UPDATES)]:
            if table in cols:
                rule += ', ' + verb + ' (' + cols[table] + ')'
        result.append(rule + ' ON ' + doc.D + '.' + table)
    return [(line + ' TO test',) for line in result]


class ODBC(unittest.TestCase):
    def setUp(self):
        decoder = patch('observar.unseal', side_effect=lambda body: body)
        self.decoder = decoder.start()
        self.addCleanup(decoder.stop)

    def test_unsigned_never_decrypted(self):
        with self.assertRaisesRegex(ValueError, 'mac'):
            validated(frame(snapshot()), b'wrong', 1001)
        self.decoder.assert_not_called()

    def test_signature_and_age(self):
        data = snapshot()
        raw = frame(data)
        self.assertEqual(validated(raw, b'unit-test', 1002, 999), data)
        for key, now, after in [(b'wrong', 1001, 0), (b'unit-test', 1061, 0),
                                (b'unit-test', 994, 0), (b'unit-test', 1000, 1000)]:
            with self.assertRaises(ValueError):
                validated(raw, key, now, after)

    def test_unsupported_origins(self):
        for path, name, value in [
            ('account', 'db', 'sgacontadata'), ('commercial', 'db', 'sgadata'),
            ('commercial', 'items', []), ('commercial', 'seq', [{}, {}]),
            ('', 'bits', 64), ('', 'station', '192.168.2.2'), ('', 'schema', 2)]:
            data = snapshot()
            data.get(path, data)[name] = value
            with self.subTest(path=path, key=name), self.assertRaises(ValueError):
                validated(frame(data), b'unit-test', 1001)

    def test_staging_identity(self):
        odoo = dict(database=wire.DB, application_id=wire.APP, company_id=1)
        config = dict(odoo=dict(odoo, url='https://' + wire.DB + '.dev.odoo.com'))
        info = dict(odoo, source_instance=wire.SRC, neutralized=True,
                    reverse_transport='event_websocket', sga_writes_enabled=False,
                    erp78_contract=1, stage1_ping_only=False)
        wire.identity(config, info)
        for k, v in dict(database='another', application_id='other', company_id=2,
                         source_instance='sgadata', reverse_transport='durable_poll', neutralized=False, sga_writes_enabled=True,
                         erp78_contract=0, stage1_ping_only=True).items():
            with self.subTest(k=k), self.assertRaises(ValueError):
                wire.identity(config, dict(info, **{k: v}))
        config['odoo']['url'] += '.example'
        with self.assertRaises(ValueError):
            wire.identity(config, info)

    def test_grants_are_exact(self):
        good = permissions()
        doc.grants(good)
        for bad in ['GRANT ALL ON *.*', 'GRANT SELECT ON sgadata.clientes',
                    'GRANT SELECT ON pruebas_sgadata.*',
                    'GRANT SELECT, UPDATE (Aplicado) ON pruebas_sgadata.pagos',
                    'GRANT SELECT ON pruebas_sgadata.bancos WITH GRANT OPTION']:
            with self.subTest(extra=bad), self.assertRaises(ValueError):
                doc.grants(good + [(bad + ' TO test',)])
        with self.assertRaises(ValueError):
            doc.grants(good[:-1])


class Events(unittest.TestCase):
    def test_reject_cross_run_and_changes_before_sql(self):
        msg = event()
        self.assertEqual(wire.validate(msg), 'pago')
        doc.contract(msg['payload'])
        for k, v in dict(action='sql', database='other', company=2, currency='USD',
                         run='OTHER', id=True, date='1999-12-01', op='abono', code='OTHER',
                         model='account.move', amount=4301, balance=0, ref='OTHER').items():
            with self.subTest(k=k), patch.object(doc.pymysql, 'connect') as sql:
                with self.assertRaises(ValueError):
                    doc.apply_event(dict(msg, payload=dict(msg['payload'], **{k: v})), snapshot())
                sql.assert_not_called()
        with self.assertRaises(ValueError):
            wire.validate(dict(msg, message_id=str(uuid.uuid4())))

    def test_class_and_article(self):
        p = dict(op='compra', code='ZQ1', model='purchase.order', quantity=5, unit=2000,
                 article=272, total=11300, ref='ERP78OC', abc='A', selection='A')
        doc.contract(p)
        for change in [dict(selection='B'), dict(selection='C'), dict(abc='C'),
                       dict(article=1749), dict(quantity=-1), dict(total=10000)]:
            with self.assertRaises(ValueError):
                doc.contract(dict(p, **change))

    def test_counter_reserved_for_only_three_internal_types(self):
        c = MagicMock(rowcount=1)
        c.fetchone.side_effect = [(7,), (7,)]
        self.assertEqual(doc.sequence(c, 'Pago', 'pagos', 7), 8)
        for column in ['DigitalConsec', 'NotaVenta', 'Cobro', 'Recibo']:
            with self.assertRaises(ValueError):
                doc.sequence(c, column, 'pagos', 7)
        c.fetchone.side_effect = [(8,), (8,)]
        with self.assertRaises(ValueError):
            doc.sequence(c, 'Pago', 'pagos', 7)

    def test_retry_after_sql_commit(self):
        msg = event()
        payload = json.dumps(msg['payload'], sort_keys=True, separators=(',', ':')).encode()
        receipt = dict(odoo=11, native=10, utc=1000)
        with patch.object(doc, 'CFG'), patch.object(doc.pymysql, 'connect') as sql, patch.object(doc, 'create') as create:
            db = sql.return_value.__enter__.return_value
            c = db.cursor.return_value.__enter__.return_value
            c.rowcount = 1
            c.fetchall.return_value = permissions()
            who = (doc.D, doc.W + '@127.0.0.1')
            c.fetchone.side_effect = [who, (hashlib.sha256(payload).hexdigest(), json.dumps(receipt)),
                                      who, ('mismatch', json.dumps(receipt))]
            self.assertEqual(doc.apply_event(msg, snapshot()), receipt)
            db.rollback.assert_called_once()
            with self.assertRaisesRegex(ValueError, 'changed event'):
                doc.apply_event(msg, snapshot())
            create.assert_not_called()
            db.commit.assert_not_called()

    def test_payment_pending_is_never_reported_as_settled(self):
        row = dict(Pago=10, Monto=4300, transferencia=0, aplicado=0)
        bill = dict(Factura='ERP78S', saldo=11300, MontoPagosPend=4300)
        def confirm(rows, b=bill):
            return doc.confirm(event()['payload'], dict(native=10), dict(payments=rows, bills=[b]))
        status = confirm([row])
        self.assertFalse(status['open'])
        self.assertIn('sin aplicar', status['detail'])
        for rows in [[], [row, row], [dict(row, transferencia=1)], [dict(row, aplicado=1)], [dict(row, Monto=1)]]:
            with self.assertRaises(ValueError):
                confirm(rows)
        with self.assertRaises(ValueError):
            confirm([row], dict(bill, saldo=7000))

    def test_prefactura_cannot_authorize_collection(self):
        row = dict(Factura=1, Cliente='T26OD', PedidoCliente='ERP78V', MontoTotal=2373,
                   vendida=0, anulada=0, Impresiones=0, MontoCancelado=0)
        def confirm(**change):
            return doc.confirm(dict(op='venta', code='T26OD', ref='ERP78V', total=2373),
                               dict(native=1), dict(sales=[dict(row, **change)]))
        self.assertFalse(confirm()['open'])
        for k in ['vendida', 'anulada', 'Impresiones', 'MontoCancelado', 'MontoTotal']:
            with self.assertRaises(ValueError):
                confirm(**{k:1})


if __name__ == '__main__':
    unittest.main()
