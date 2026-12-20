"""No database or network connections."""
from contextlib import nullcontext
import unittest
import uuid
from unittest.mock import MagicMock, patch

from avisos_stock import changes
from existencias import PAGE, stock_page, publish_changes
from intercambio import APP, DB, SRC


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.base = dict(action="test.erp.v1",run="ERP78",op="consulta",database=DB,source=SRC,
                         company=1,currency="CRC",check="mirror78")

    def test_triggers_limited_to_test(self):
        statements = dict(changes())
        self.assertEqual(len(statements),6)
        for k, stmt in statements.items():
            self.assertIn("TRIGGER pruebas_sgadata."+k+" AFTER",stmt)
            self.assertIn(" ON pruebas_sgadata.",stmt)
            self.assertIn("INSERT INTO pruebas_e2e_261219.erp78_outbox",stmt)
            self.assertNotIn("UPDATE pruebas_sgadata.",stmt)
            if k.endswith("_u"):
                self.assertIn("OLD.Articulo",stmt)
                self.assertIn("NEW.Articulo",stmt)
                self.assertIn("<=>",stmt)

    def test_bounded_requests(self):
        for invalid in [dict(keys=[]),dict(keys=[1,1]),dict(keys=[2,1]),dict(keys=[True]),
                        dict(keys=[0]),dict(keys=[1],quantity=10),dict(keys=list(range(1,PAGE+2))),
                        dict(batch=str(uuid.uuid4()),cursor=-1)]:
            with self.assertRaises(ValueError):
                stock_page({},dict(self.base,**invalid))

    def test_cursor_uses_lookahead_and_bound_parameter(self):
        src=MagicMock()
        src.rows.return_value=[dict(k=k+2) for k in range(PAGE+1)]
        with patch('retorno.reader',return_value=nullcontext(src)):
            r=stock_page({},dict(self.base,cursor=1,batch=str(uuid.uuid4())))
        self.assertTrue(r['more'])
        self.assertEqual(len(r['rows']),PAGE)
        self.assertEqual(src.rows.call_args.args[1],(1,))
        self.assertTrue(src.rows.call_args.args[0].startswith("SELECT "))

    def test_event_carries_identifiers_only(self):
        cursor=MagicMock()
        cursor.fetchall.return_value=[(8,36582),(9,36582)]
        client=MagicMock()
        response=client.session.post.return_value
        response.status_code=200
        response.json.return_value=dict(application=APP,events=[8,9])
        with patch('cola78.connect',return_value=nullcontext((None,cursor))):
            self.assertEqual(publish_changes(client,[7,8,9]),2)
            args=client.session.post.call_args
            self.assertTrue(args.args[0].startswith("https://"+DB+".dev.odoo.com/"))
            self.assertFalse(args.kwargs['allow_redirects'])
            data=args.kwargs['json']
            self.assertEqual(data['keys'],[36582])
            self.assertEqual(set(data),set('source database events keys application utc'.split()))
            response.json.return_value=dict(application=APP,events=[8])
            with self.assertRaises(ValueError):
                publish_changes(client,[8,9])
