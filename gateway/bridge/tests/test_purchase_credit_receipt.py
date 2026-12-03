import copy
from datetime import datetime
from unittest import TestCase
from unittest.mock import Mock

from bridge import purchase_effects_contract as contract
from bridge.purchase_credit_receipt import PurchaseCreditReceiptSource
from bridge.purchase_receipt_sql import _profile
from bridge.tests.test_purchase_effects_contract import SOURCE, receive_request_v2, rehash
from bridge.tests.test_purchase_receipt_source import header, line


def credit_request():
    payload = receive_request_v2()
    receipt = payload['receipt']
    receipt['totals'].update(tax=26, total=226)
    receipt['fiscal']['payment_terms'].update(condition_code='02', credit_days=30,
                                             due_date='2026-12-18', due_date_source='xml')
    receipt['fiscal']['lines'][0].update(net_tax_amount=26, taxes=[{
        'code': '01', 'rate_code': '08', 'rate': 13, 'base_amount': 200,
        'amount': 26, 'net_amount': 26, 'exoneration_percentage': 0,
        'exoneration_amount': 0, 'included_in_cost': False, 'exoneration_xml': None,
    }])
    return rehash(payload)


def liquid_credit_discount(receipt):
    """Retain XML gross and discount while allocating the liquid cost to SGA."""
    sources = {line['xml_line_id']: line for line in receipt['fiscal']['lines']}
    receipt['fiscal']['lines'] = []
    for allocation in receipt['lines']:
        allocation.update(quantity=2, quantity_base=2, unit_factor=1, por_mayor=True,
                          unit_cost=6660, unit_cost_base=6660)
        order, _, article = allocation['order_line_key']
        allocation['order_line_key'] = [order, True, article]
        source = sources[allocation['xml_line_id']]
        source.update(quantity=2, quantity_base=2, conversion_factor=1, conversion_mode='multiply',
                      unit_price=7400, gross_amount=14800, net_amount=13320, net_tax_amount=1731.60,
                      discounts=[{'code': '07', 'amount': 1480, 'nature': 'Descuento comercial',
                                  'source_xml': '<Descuento xmlns="urn:fiscal:test"><MontoDescuento>1480.00000</MontoDescuento>'
                                                '<CodigoDescuento>07</CodigoDescuento></Descuento>'}],
                      taxes=[{'code': '01', 'rate_code': '08', 'rate': 13, 'base_amount': 13320,
                              'amount': 1731.60, 'net_amount': 1731.60, 'exoneration_percentage': None,
                              'exoneration_amount': 0, 'included_in_cost': False, 'exoneration_xml': None}])
        receipt['fiscal']['lines'].append(source)
    count = len(receipt['lines'])
    receipt['totals'] = {'untaxed': 13320 * count, 'tax': 1731.60 * count, 'total': 15051.60 * count}
    return receipt


class PurchaseCreditReceiptTests(TestCase):
    def setUp(self):
        self.payload = credit_request()
        receipt = self.payload['receipt']
        vendor, invoice = receipt['vendor_code'], receipt['invoice_number']
        receipt_date = datetime(2026, 11, 19, 8, 23)
        document_date = datetime(2026, 11, 18, 8, 0)
        self.receipts = [header(Proveedor=vendor, OrderVendor=vendor, Factura=invoice,
                                Pedido=receipt['order_id'], FechaRecibo=receipt_date)]
        self.lines = [line(Articulo=41, OrderId=receipt['order_id'], CantRecibida=2, CostoUnit=100)]
        self.headers = [dict(Proveedor=vendor, FacturaPrimaria=invoice, FechaDeuda=document_date)]
        self.details = [dict(Proveedor=vendor, FacturaPrimaria=invoice, Acreedor=vendor, Factura=invoice,
                             Fecha=document_date, Monto=226, ImptoVenta=0.13, MontoImptoVenta=26,
                             TipoCredito=30, TipoCambio=1, Generada=1, Actualizada=1)]
        self.tax = [dict(ImptoVenta=0.13, MontoImptoVenta=26)]

    def source(self):
        source = PurchaseCreditReceiptSource({'instance': SOURCE})
        engines = [{'TABLE_NAME': table, 'ENGINE': 'InnoDB'} for table in source.snapshot_tables]
        responses = [engines, self.receipts]
        if self.receipts:
            responses.append(self.lines)
        source.rows = Mock(side_effect=[*responses, self.headers, self.details, self.tax])
        return source

    def test_matches_exact_applied_lines_plus_tax_and_credit_without_using_untouched_balance(self):
        self.lines.append(line(Articulo=42, OrderId=55, CantRecibida=0, Recibido=0, Actualizado=0,
                               NoRecibido=1, OrderReceived=0))
        source = self.source()
        result = source.verify(self.payload)
        self.assertEqual(('matched', 101), (result['status'], result['receipt_id']))
        self.assertEqual(30, result['payable']['credit_days'])
        self.assertEqual(226, result['payable']['total'])
        self.assertEqual('2026-12-18', result['payable']['due_date'])
        self.assertEqual(self.payload['receipt']['invoice_number'], result['payable']['detail_key'][3])
        self.assertEqual(result['checksum'], contract.digest({key: value for key, value in result.items()
                                                             if key != 'checksum'}))
        for call in source.rows.call_args_list:
            sql, params = call.args
            self.assertTrue(sql.startswith('SELECT '))
            self.assertNotIn(result['scope']['invoice_number'], sql)
            self.assertIsInstance(params, tuple)
        # Matching a receipt and payable does not certify full native execution.
        self.assertNotIn('stock_confirmed', result)
        self.assertIn('BLOCKED_PURCHASE_CREDIT_NOT_CERTIFIED', contract.execution_blockers(self.payload))

    def test_invoice_receipt_proves_stock_lines_and_payable_with_null_order(self):
        receipt = self.payload['receipt']
        receipt.update(order_id=None, order_checksum=None, comparison_order_id=55)
        receipt['lines'][0]['order_line_key'][0] = None
        self.receipts[0].update(Pedido=None, OrderVendor=None)
        self.lines[0].update(OrderId=None, CantPedida=None, OrderReceived=None, Saldada=None)

        result = self.source().verify(rehash(self.payload))
        self.assertEqual(('matched', 101), (result['status'], result['receipt_id']))
        self.assertEqual(226, result['payable']['total'])

        self.receipts[0].update(Pedido=55, OrderVendor=receipt['vendor_code'])
        result = self.source().verify(self.payload)
        self.assertEqual(('conflict', 'SGA_RECEIPT_SCOPE_CONFLICT'), (result['status'], result['code']))

    def test_missing_receipt_is_absence_only_when_payable_is_also_absent(self):
        self.receipts.clear()
        self.assertEqual('SGA_CREDIT_RECEIPT_PARTIAL_OR_MULTIPLE', self.source().verify(self.payload)['code'])
        self.headers.clear()
        self.details.clear()
        self.assertEqual('not_found', self.source().verify(self.payload)['status'])

    def test_double_receipt_or_extra_applied_line_is_conflict(self):
        self.receipts.append({**self.receipts[0], 'Recibo': 102})
        self.lines.append({**self.lines[0], 'Recibo': 102})
        self.assertEqual('SGA_CREDIT_RECEIPT_PARTIAL_OR_MULTIPLE', self.source().verify(self.payload)['code'])
        self.receipts.pop()
        self.lines[1].update(Recibo=101, Articulo=42)
        self.assertEqual('SGA_CREDIT_RECEIPT_DETAIL_MISMATCH', self.source().verify(self.payload)['code'])

    def test_detects_wrong_receipt_iva_and_wrong_credit_or_payable_identity(self):
        self.tax[0]['MontoImptoVenta'] = 25
        self.assertEqual('SGA_CREDIT_RECEIPT_TAX_MISMATCH', self.source().verify(self.payload)['code'])
        self.tax[0]['MontoImptoVenta'] = 26
        for key, wrong_value in (('TipoCredito', 0), ('FacturaPrimaria', 'other'), ('TipoCambio', 1.1),
                                 ('MontoImptoVenta', 25), ('Generada', 0), ('Monto', 225.99)):
            with self.subTest(key=key):
                good = self.details[0][key]
                self.details[0][key] = wrong_value
                self.assertEqual('SGA_CREDIT_RECEIPT_PAYABLE_MISMATCH', self.source().verify(self.payload)['code'])
                self.details[0][key] = good

    def test_detects_maturity_shift_if_sga_starts_credit_on_physical_receipt_date(self):
        self.details[0]['Fecha'] = self.receipts[0]['FechaRecibo']
        result = self.source().verify(self.payload)
        self.assertEqual('SGA_CREDIT_RECEIPT_DUE_DATE_MISMATCH', result['code'])
        self.assertEqual(('2026-12-18', '2026-12-19'),
                         (result['expected_due_date'], result['native_due_date']))

    def test_liquid_line_discount_qualifies_the_native_profile(self):
        liquid_credit_discount(self.payload['receipt'])
        checked = contract.request(rehash(self.payload))
        self.assertEqual(checked, self.payload)
        self.assertTrue(_profile(checked))
        self.lines[0].update(PorMayor=1, CostoUnit=6660, NumeroUnidades=1)
        self.details[0].update(Monto=15051.60, MontoImptoVenta=1731.60)
        self.tax[0]['MontoImptoVenta'] = 1731.60
        self.assertEqual('matched', self.source().verify(checked)['status'])

    def test_unsupported_discount_or_tax_base_never_reaches_native_reads(self):
        liquid_credit_discount(self.payload['receipt'])
        for changes in ('wrong_kind', 'wrong_xml_amount', 'wrong_xml_code', 'wrong_tax_base',
                        'wrong_line_tax', 'duplicate_discount'):
            with self.subTest(changes=changes):
                payload = copy.deepcopy(self.payload)
                entry = payload['receipt']['fiscal']['lines'][0]
                discount = entry['discounts'][0]
                if changes == 'wrong_kind':
                    discount['code'] = '01'
                elif changes == 'wrong_xml_amount':
                    discount['source_xml'] = discount['source_xml'].replace('1480.', '1479.')
                elif changes == 'wrong_xml_code':
                    discount['source_xml'] = discount['source_xml'].replace('>07<', '>06<')
                elif changes == 'wrong_tax_base':
                    entry['taxes'][0]['base_amount'] = 14800
                elif changes == 'wrong_line_tax':
                    entry['taxes'][0].update(amount=1731.61, net_amount=1731.61)
                    entry['net_tax_amount'] = 1731.61
                    payload['receipt']['totals'].update(tax=1731.61, total=15051.61)
                else:
                    entry['discounts'] = [{**discount, 'amount': 740}, {**discount, 'amount': 740}]
                checked = contract.request(rehash(payload))
                self.assertFalse(_profile(checked))
                source = self.source()
                with self.assertRaisesRegex(contract.PurchaseEffectsError, 'SGA_CREDIT_RECEIPT_FISCAL_CASE_UNSUPPORTED'):
                    source.verify(checked)
                source.rows.assert_not_called()

    def test_gross_or_double_discounted_cost_does_not_reach_native_profile(self):
        liquid_credit_discount(self.payload['receipt'])
        for wrong in (7400, 5994):
            with self.subTest(wrong=wrong):
                self.payload['receipt']['lines'][0].update(unit_cost=wrong, unit_cost_base=wrong)
                with self.assertRaisesRegex(contract.PurchaseEffectsError, 'PURCHASE_RECEIPT_UNTAXED_ALLOCATION_MISMATCH'):
                    contract.request(rehash(self.payload))

    def test_unsupported_documents_and_mismatched_source_do_not_query_native_tables(self):
        source = self.source()
        with self.assertRaisesRegex(contract.PurchaseEffectsError, 'SGA_CREDIT_RECEIPT_FISCAL_CASE_UNSUPPORTED'):
            source.verify(receive_request_v2())
        self.payload['source_instance'] = 'somewhere-else'
        with self.assertRaisesRegex(contract.PurchaseEffectsError, 'SGA_CREDIT_RECEIPT_SOURCE_MISMATCH'):
            source.verify(self.payload)
        source.rows.assert_not_called()
