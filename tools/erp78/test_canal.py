"""Only in-memory scheduling, protocol validation and read-only projection fixtures."""
from concurrent.futures import Future
from contextlib import redirect_stdout, nullcontext
import io
import unittest
import uuid
from unittest.mock import MagicMock, patch

from canal import Dispatch, LIMIT
from intercambio import APP, DB, destination
from retorno import numbers, project, sales_details


def event(n, *resources):
    return dict(sequence=n, message_id=str(uuid.UUID(int=n)), resources=list(resources))


class Pool:
    def __init__(self):
        self.submitted = []

    def submit(self, handler, message):
        self.submitted.append(message['sequence'])
        return Future()


class Queue(unittest.TestCase):
    def setUp(self):
        self.pool = Pool()
        self.queue = Dispatch(self.pool, lambda e: None)
        quiet = redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_conflicting_work_waits_including_transitive_dependencies(self):
        q = self.queue
        q.add([event(4, 'read-cuenta'), event(2, 'customer', 'stock'),
               event(3, 'stock'), event(1, 'customer')])
        q.advance()
        self.assertEqual(self.pool.submitted, [1, 4])
        q.active[1].set_result(None)
        q.advance()
        self.assertEqual(self.pool.submitted, [1, 4, 2])
        q.active[2].set_result(None)
        q.advance()
        self.assertEqual(self.pool.submitted, [1, 4, 2, 3])

    @patch('canal.time.monotonic', return_value=100)
    def test_failure_and_duplicate_do_not_allow_overtaking(self, clock):
        q = self.queue
        batch = [event(2, 'customer'), event(1, 'customer')]
        q.add(batch)
        q.advance()
        q.add(batch)
        q.active[1].set_exception(TimeoutError())
        q.add([event(3, 'vendor')])
        q.advance()
        self.assertEqual(self.pool.submitted, [1, 3])
        clock.return_value += 8
        q.advance()
        self.assertEqual(self.pool.submitted, [1, 3, 1])
        q.active[1].set_result(30)
        q.advance()
        self.assertNotIn(2, q.active)
        clock.return_value += 30
        q.advance()
        q.active[1].set_result(None)
        q.advance()
        self.assertEqual(self.pool.submitted[-2:], [1, 2])

    def test_three_hundred_ordered_operations(self):
        q = self.queue
        lanes = ['customer', 'vendor', 'stock', 'internal']
        batch = [event(i, lanes[i % 4]) for i in range(300, 0, -1)]
        q.add(batch[:200])
        q.add(batch[200:])
        high = 0
        for _ in range(301):
            q.advance()
            if not q.jobs:
                break
            high = max(high, len(q.active))
            self.assertEqual(len({i % 4 for i in q.active}), len(q.active))
            for f in reversed(list(q.active.values())):
                f.set_result(None)
        self.assertEqual(high, LIMIT)
        self.assertFalse(q.jobs)
        self.assertEqual(len(self.pool.submitted), 300)
        for k in range(4):
            self.assertEqual([i for i in self.pool.submitted if i % 4 == k],
                             [i for i in range(1,301) if i % 4 == k])

    def test_reject_untrusted_fields_origin_and_overflow(self):
        q = self.queue
        q.add([event(1, 'customer')])
        for bad in [event(1, 'vendor'), event(2, 'unknown'), event(2),
                    dict(event(3, 'customer'), sql='unexpected'), event(0,'ping')]:
            with self.assertRaises(ValueError):
                q.add([bad])
        for i in (1, 257):
            q.add([event(n,'customer') for n in range(i,i+256)])
        with self.assertRaisesRegex(ValueError,'capacity'):
            q.add([event(513,'customer')])
        cfg = dict(url='https://'+DB+'.dev.odoo.com', database=DB, company_id=1, application_id=APP)
        destination(dict(odoo=cfg))
        for k, val in [('url',cfg['url']+'.example'),('application_id','other'),('company_id',2),('database','other')]:
            with self.assertRaises(ValueError):
                destination(dict(odoo=dict(cfg, **{k:val})))


class Mirror(unittest.TestCase):
    def test_history_is_not_an_allocator(self):
        src = MagicMock()
        src.rows.side_effect = [[dict(FEL=23)], [dict(num=1000)], [dict(n=23,qty=1),dict(n=24,qty=1)]]
        self.assertEqual(numbers(src), {'FEL':[23,1000,1,1]})
        self.assertTrue(all(c.args[0].startswith('SELECT ') for c in src.rows.call_args_list))
        src.rows.side_effect = [[]]
        with self.assertRaisesRegex(ValueError,'station ownership'):
            numbers(src)

    def test_active_print_must_be_unique(self):
        src = MagicMock()
        printed = dict(number=10,kind='FEL',serie=0,terminal=1,num=3)
        line = dict(number=10,code=272,qty=1,price=2100)
        sales = [dict(number=10,seller='044',days=30,base=2100,tax=273,paid=373,notes=0)]
        src.rows.side_effect = [[line],[printed], [line],[printed,printed]]
        item = sales_details(src,sales)[0]
        self.assertEqual(item['print'],['FEL',0,1,3])
        self.assertEqual(item['lines'],[[272,1,2100]])
        with self.assertRaisesRegex(ValueError,'ambiguous print'):
            sales_details(src,sales)

    @patch('retorno.sales_details',return_value=[{'number':1864114}])
    def test_native_sale_and_prefactura(self, details):
        src = MagicMock()
        sale = dict(Cliente='T261A',Factura=1864114,PedidoCliente='ODOO821',MontoTotal=2398,
                    MontoCancelado=0,Impresiones=0,vendida=0,anulada=0)
        row = dict(code='T261A',number=1864114,ref='ODOO821',total=2398,paid=0,due=2398,
                   copies=0,sold=0,voided=0)
        src.rows.return_value = [row]
        obs = dict(commercial=dict(sales=[sale],bills=[],payments=[],orders=[],receipts=[]))
        with patch('retorno.reader',return_value=nullcontext(src)), patch('retorno.numbers',return_value={}):
            self.assertEqual(project(obs,{})['docs'][0],['venta',1864114,'T261A','prefactura',2398,None,'SGA','ODOO821'])
            row.update(copies=1,sold=1,paid=398,due=2000)
            with self.assertRaisesRegex(ValueError,'inconsistent reads'):
                project(obs,{})
            sale.update(Impresiones=1,vendida=1,MontoCancelado=398)
            self.assertEqual(project(obs,{})['docs'][0][3:7],['parcial',2398,2000,'SGA'])
