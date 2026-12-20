import unittest
from unittest.mock import MagicMock

from cajas import BASELINE, audit, display, summarize


class TillAudit(unittest.TestCase):
    def test_duplicate_and_hole_do_not_cancel_out(self):
        rows = [dict(n=i,doc=i,station=1,fits=1) for i in range(94205,94255)]
        rows.append(dict(n=94256,doc=94254,station=2,fits=None))
        rows.append(dict(n=94256,doc=90000,station=1,fits=1))
        result = summarize('FEL',94256,123016,rows)
        self.assertEqual(result['duplicates'],1)
        self.assertEqual(result['missing'],1)
        self.assertEqual(result['invalid_key'],1)
        self.assertEqual(result['repeated_docs'],1)
        self.assertEqual((result['one'],result['two']),(1,1))

    def test_series_never_allocated_and_station_must_match(self):
        src=MagicMock()
        cfg=[dict(station=i,owner=4,terminal=1,fel=-1,tel=-1) for i in (1,2)]
        cfg.append(dict(station=4,terminal=1,fel=94254,tel=591316,owner=None))
        series={k:[n,n+200000,1,0] for k,n in BASELINE.items()}
        rows=[[dict(n=i,doc=i,station=13,fits=1) for i in range(n-49,n+1)]
              for n in BASELINE.values()]
        src.rows.side_effect=[cfg,*rows,cfg]
        result=audit(src,series)
        self.assertEqual([x['missing'] for x in result],[0,0])
        self.assertIn('01=0, 02=0',display(result))
        self.assertTrue(all(c.args[0].startswith('SELECT ') for c in src.rows.call_args_list))
        cfg[1]['owner']=1
        with self.assertRaises(ValueError):
            audit(src,series)

    def test_bounds(self):
        for count in [94253,94455,True]:
            with self.assertRaises(ValueError):
                summarize('FEL',count,123016,[])


class TestCases(unittest.TestCase):
    def setUp(self):
        self.doc=dict(number=1864116,origin=0,customer='T26OD',ref='ERP78RT',total=2373,paid=0,due=2373,
                      copies=1,sold=1,voided=0,approved=1,activity=1,late=0.36,has_number=1,outbound=0)
        self.printed=dict(number=1864116,kind='TEL',n=591317,station=1,serie=0,terminal=1,
                          voided=0,key_ok=1,amount_ok=1)
        self.data=dict(sales=[dict(Factura=1864116,Cliente='T26OD',PedidoCliente='ERP78RT',
                       MontoTotal=2373,MontoCancelado=0,Impresiones=1,vendida=1,anulada=0)])

    def describe(self,*rows):
        from cajas import describe_case
        return describe_case(self.doc,rows,{'TEL':[591317]},self.data)

    def test_only_a_unique_matching_active_print_confirms_the_link(self):
        msg=self.describe(self.printed,dict(self.printed,voided=1))
        self.assertIn('cabecera e importe coinciden',msg)
        self.assertIn('saldo ₡2,373.00',msg)
        self.assertIn('VARIOS',self.describe(self.printed,self.printed))
        self.assertIn('sin enlace verificable',self.describe())
        for changes in [dict(station=15),dict(key_ok=None),dict(amount_ok=0),dict(terminal=2),
                        dict(serie=1),dict(n=591318),dict(n=591316)]:
            self.assertIn('revisar enlace',self.describe(dict(self.printed,**changes)))
        self.assertIn('fuera de FEL/TEL',self.describe(dict(self.printed,kind='FAC')))

    def test_wrong_till_even_if_the_number_is_valid(self):
        msg=self.describe(dict(self.printed,station=2))
        self.assertIn('estación inesperada',msg)
        self.assertIn('estación en cabecera 0',msg)
        self.assertNotIn('cabecera e importe coinciden',msg)
        self.data['sales'][0]['MontoTotal']=100
        self.assertNotIn('cabecera e importe coinciden',self.describe(self.printed))

    def test_no_debt_for_draft_and_no_silent_conflict(self):
        self.doc.update(sold=0,copies=0,has_number=0)
        msg=self.describe()
        self.assertNotIn('saldo',msg)
        self.assertIn('lecturas distintas',msg)
        self.doc.update(outbound=1)
        self.assertIn('PARAR',self.describe())
        self.doc.update(customer='UNKNOWN')
        with self.assertRaises(ValueError):
            self.describe(self.printed)

    def test_unknown_records_never_leak(self):
        from cajas import case_report
        src=MagicMock()
        src.rows.return_value=[dict(self.doc,ref='OUTSIDE_TEST')]
        msg=case_report(src,{},self.data)
        self.assertNotIn('OUTSIDE_TEST',msg)
        self.assertIn('identidad distinta',msg)
        self.assertEqual(src.rows.call_count,1)


class AccountReport(unittest.TestCase):
    def setUp(self):
        self.rows = [
            dict(Cliente='T26OD', Factura=1864115, PedidoCliente='ERP78V', MontoTotal=2373,
                 MontoCancelado=373, Impresiones=1, vendida=1, anulada=0, notes=0, debt=2000)]
        self.rows.extend([dict(self.rows[0], Factura=1864116, PedidoCliente='ERP78RT',
                               MontoCancelado=0, Impresiones=0, vendida=0),
                          dict(self.rows[0], Factura=1864117, PedidoCliente='SGA78RT',
                               MontoTotal=2398, MontoCancelado=0, Cliente='T261A', debt=0, anulada=1)])

    def verify(self, debt=2000, sales=None):
        from cajas import account_report
        src = MagicMock()
        src.rows.return_value = self.rows
        data = dict(customers=[dict(Cliente=k,MontoDeuda=v)
                               for k,v in [('T26OD',debt),('T261A',0),('T261B',0)]],
                    sales=self.rows if sales is None else sales)
        result = account_report(src,data)
        self.assertEqual(src.rows.call_count,1)
        self.assertTrue(src.rows.call_args.args[0].startswith('SELECT '))
        return result

    def test_exclude_drafts_and_voids(self):
        msg = self.verify()
        self.assertIn('T26OD · aplicadas 1 · deuda ₡2,000.00', msg)
        self.assertIn('T261A · aplicadas 0 · deuda ₡0.00', msg)

    def test_second_sale_preserves_individual_balance_and_includes_signed_notes(self):
        self.rows[1].update(vendida=1, Impresiones=2)
        for notes in (0,-100,150):
            debt = 4373 + notes
            self.rows[1].update(notes=notes, debt=debt)
            self.rows[0].update(debt=debt)
            msg = self.verify(debt)
            self.assertIn('1864115 saldo ₡2,000.00', msg)
            self.assertIn(f'T26OD · aplicadas 2 · deuda ₡{debt:,.2f}', msg)

    def test_reject_partial_inconsistent_or_duplicate_rows(self):
        with self.assertRaisesRegex(ValueError,'observation'):
            self.verify(sales=[dict(r,MontoCancelado=1) for r in self.rows])
        self.rows[1].update(vendida=1)
        with self.assertRaisesRegex(ValueError,'partial'):
            self.verify()
        self.rows[1].update(Impresiones=1)
        with self.assertRaisesRegex(ValueError,'reconciliation'):
            self.verify()
        self.rows.append(self.rows[0])
        with self.assertRaisesRegex(ValueError,'observation'):
            self.verify()
