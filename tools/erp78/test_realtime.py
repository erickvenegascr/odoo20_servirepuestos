"""Offline regression coverage for the staging-only notification path."""
import hashlib
import hmac
import io
import os
import tempfile
import threading
import unittest
import uuid
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import aviso
import cola78
import documentos
import instalar_avisos
import retorno


class Wake(unittest.TestCase):
    def test_request_is_authenticated_and_never_contains_commands(self):
        with tempfile.TemporaryDirectory() as d, patch.object(aviso, 'REQUEST', Path(d)/'wake'):
            fd = os.open(d, os.O_DIRECTORY | os.O_RDONLY)
            try:
                aviso.REQUEST.write_bytes(b'x' * 32)
                with self.assertRaises(ValueError):
                    aviso.send_challenge(fd, b'test')
                aviso.REQUEST.write_bytes(b'a' * 32)
                token = aviso.send_challenge(fd, b'test')
                data = (Path(d) / ('read78-' + token + '.txt')).read_bytes()
                payload, tag = data.rsplit(b'.', 1)
                self.assertRegex(payload, rb'^ERP78-READ\.[0-9]{10}\.a{32}$')
                self.assertEqual(hmac.digest(b'test', payload, hashlib.sha256).hex().encode(), tag)
            finally:
                os.close(fd)

    def test_replayed_snapshot_cannot_confirm_a_new_command(self):
        with tempfile.TemporaryDirectory() as d, patch.object(aviso, 'PATH', Path(d)/'answer'), \
                patch.object(aviso, 'REQUEST', Path(d)/'wake'), patch.object(aviso,'watch',return_value=99), \
                patch('aviso.os.close'), patch('aviso.select.select',return_value=([99],[],[])), \
                patch.object(aviso,'changed',return_value=True), patch('aviso.secrets.token_hex',return_value='a'*32), \
                patch.object(aviso,'current',side_effect=[{'challenge':'old'},{'challenge':'a'*32}]) as current, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(aviso.fresh()['challenge'], 'a'*32)
            self.assertEqual(current.call_count,2)

    def test_pending_retry_can_be_preempted_by_a_new_commit(self):
        stop=threading.Event()
        with patch('retorno.select.select',return_value=([42],[],[])) as select, \
                patch('retorno.changed',side_effect=[False,True]):
            self.assertTrue(retorno.wait_for_change(42,stop,30))
            self.assertEqual(select.call_count,2)

    def test_no_periodic_reads_after_recovery(self):
        stop=threading.Event()
        def timeout(*args):
            if select.call_count>=25:
                stop.set()
            return ([],[],[])
        with patch('retorno.select.select',side_effect=timeout) as select, \
                patch('retorno.waiting',return_value=[]) as read, patch('retorno.fresh') as fresh, \
                patch('retorno.send',return_value='ok') as send, redirect_stdout(io.StringIO()):
            retorno.consume({},stop,42,None)
            self.assertEqual(select.call_count,25)
            read.assert_called_once()
            fresh.assert_called_once()
            send.assert_called_once()

    def test_unacknowledged_ids_are_recovered_exactly_after_failure(self):
        stop=threading.Event()
        def signal(fd,stop,timeout=None):
            if timeout is None:
                stop.set()
            return True
        with patch('retorno.wait_for_change',side_effect=signal), \
                patch('retorno.waiting',side_effect=[[5],[3,5]]) as read, patch('retorno.fresh'), \
                patch('existencias.publish_changes',return_value=0), \
                patch('retorno.send',side_effect=[TimeoutError(),'ok']), patch('retorno.acknowledge') as ack, \
                redirect_stdout(io.StringIO()):
            retorno.consume({},stop,0,None)
            self.assertEqual(read.call_count,2)
            ack.assert_called_once_with([3,5])

    def test_trigger_definitions_are_scoped_to_test_tables(self):
        triggers=dict(instalar_avisos.definitions())
        self.assertEqual(len(triggers),28)
        for name,sql in triggers.items():
            self.assertIn('CREATE TRIGGER pruebas_sgadata.'+name,sql)
            self.assertIn(' ON pruebas_sgadata.',sql)
            self.assertIn('INSERT INTO pruebas_e2e_261219.erp78_outbox',sql)
            self.assertNotIn('UPDATE pruebas_sgadata.',sql)


class Reservations(unittest.TestCase):
    def test_open_header_has_no_balance_and_is_not_a_sale(self):
        source=MagicMock()
        row=dict(code='T261B',number=9,ref=None,total=0,paid=0,notes=0,base=0,tax=0,
                 seller='034',days=3,copies=0,sold=0,voided=0,author=0)
        header=dict(Cliente='T261B',Factura=9,PedidoCliente=None,MontoTotal=0,MontoCancelado=0,
                    Impresiones=0,vendida=0,anulada=0)
        source.rows.side_effect=[[row],[],[]]
        obs=dict(commercial=dict(sales=[header],bills=[],orders=[],receipts=[],payments=[]))
        with patch('retorno.reader',return_value=nullcontext(source)),patch('retorno.numbers',return_value={}):
            data=retorno.project(obs,{})
            self.assertEqual(data['docs'],[['venta',9,'T261B','en edición',0,None,'SGA','']])
            self.assertEqual(data['sales'],[])
        for key in ('author','sold','copies','paid','total','voided','notes','tax','base'):
            source.rows.side_effect=[[],[]]
            with self.assertRaisesRegex(ValueError,'details'):
                retorno.sales_details(source,[dict(row,**{key:1})])

    def test_draft_cannot_be_changed_into_other_business(self):
        p=dict(op='previa_rt',model='account.move',code='T26OD',ref='ERP78RT',article=272,
               quantity=1,days=30,net=2100,tax=273,total=2373,draft=True)
        documentos.contract(p)
        for event in [dict(draft=1),dict(draft=False),dict(ref='ERP78V'),dict(quantity=True),
                      dict(code='OTR'),dict(total=1000),dict(article=1749)]:
            with self.assertRaises(ValueError):
                documentos.contract(dict(p,**event))

    def test_lab_retry_collision_and_rollback(self):
        db,c=MagicMock(),MagicMock(rowcount=1)
        mid=str(uuid.uuid4())
        with patch.object(cola78,'connect',return_value=nullcontext((db,c))):
            c.fetchone.side_effect=[(6,),(4,'LAB'),(6,),(4,'LAB'),(6,),None,(6,),None]
            self.assertEqual(cola78.issue(mid,'LAB'),4)
            with self.assertRaisesRegex(ValueError,'reused event'):
                cola78.issue(mid,'Odoo')
            self.assertIsNone(cola78.issue(str(uuid.uuid4()),'LAB',abort=True))
            self.assertEqual(db.rollback.call_count,3)
            db.commit.assert_not_called()
            self.assertEqual(cola78.issue(str(uuid.uuid4()),'Odoo'),7)
            db.commit.assert_called_once()
            self.assertIn('FOR UPDATE',c.execute.call_args_list[0].args[0])

    def test_drift_aborts_before_writing_sga(self):
        c=MagicMock(rowcount=1)
        c.fetchone.side_effect=[(18,),(18,),(18,),(17,)]
        self.assertEqual(documentos.sequence(c,'Factura','facturas',18),19)
        with self.assertRaisesRegex(ValueError,'counter drift'):
            documentos.sequence(c,'Factura','facturas',18)
        self.assertEqual(sum(q.args[0].startswith('UPDATE') for q in c.execute.call_args_list),1)
