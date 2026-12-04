import copy
import json
from datetime import datetime
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

from bridge import purchase_effects_contract as contract
from bridge.purchase_receipt_sql import PurchaseReceiptSql
from bridge.tests.test_purchase_credit_receipt import credit_request
from bridge.tests.test_purchase_effects_contract import APP, SOURCE, native_receive, rehash


def invoice_receipt(comparison_order=None):
    operation = credit_request()
    receipt = operation['receipt']
    receipt.update(order_id=None, order_checksum=None, comparison_order_id=comparison_order)
    for line in receipt['lines']:
        line.update(por_mayor=True, order_line_key=[None, True, line['article_id']])
    return rehash(operation)


class InvoiceReceiptTests(TestCase):
    def _writer(self):
        source = {'host': 'localhost', 'database': 'sgadata_lab', 'user': 'reader', 'instance': SOURCE}
        config = {**source, 'user': 'writer_lab', 'password': 'lab', 'application_id': APP,
                  'source_instance': SOURCE, 'integration_schema': 'sga_receipt_lab',
                  'profile': 'crc_iva13_credit_factor_one', 'evidence_reference': 'isolated fixture',
                  'audit_user': 'TEST', 'audit_station': 12, 'invoice_receipt_enabled': True}
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.rowcount = 1
        writer = PurchaseReceiptSql(config, source, APP, connect=Mock(return_value=connection))
        writer._assert_database = Mock()
        return writer, connection, cursor

    def test_receipt_and_confirmation_keep_comparison_out_of_the_inventory_binding(self):
        for comparison in (None, 55):
            with self.subTest(comparison=comparison):
                operation = invoice_receipt(comparison)
                self.assertEqual(operation, contract.request(operation))
                self.assertIn('BLOCKED_SGA_INVOICE_RECEIPT_WRITER_REQUIRED',
                              contract.execution_blockers(operation))
                result = native_receive(operation)
                result.update(order_verified=False, comparison_order_id=comparison)
                self.assertEqual(result, contract.reconcile_receive(operation, result))
                with self.assertRaises(contract.NativeResultUnverified):
                    contract.reconcile_receive(operation, {**result, 'order_verified': True})
                with self.assertRaises(contract.NativeResultUnverified):
                    contract.reconcile_receive(operation, {**result, 'comparison_order_id': 66})

        wrong_binding = invoice_receipt(55)
        wrong_binding['receipt']['lines'][0]['order_line_key'][0] = 55
        with self.assertRaises(contract.PurchaseEffectsError):
            contract.request(rehash(wrong_binding))

    def test_zero_opening_requires_orderless_v2_and_a_matching_average(self):
        operation = invoice_receipt(55)
        operation['receipt']['zero_opening'] = True
        rehash(operation)
        self.assertEqual(operation, contract.request(operation))

        for version, receipt in (
            (1, {**credit_request()['receipt'], 'zero_opening': True}),
            (2, {**credit_request()['receipt'], 'zero_opening': True}),
            *[(2, {**operation['receipt'], 'zero_opening': value}) for value in (False, 1, None)],
        ):
            with self.subTest(version=version, value=receipt['zero_opening']):
                with self.assertRaisesRegex(contract.PurchaseEffectsError, 'INVALID_PURCHASE_RECEIPT_ZERO_OPENING'):
                    contract.receipt(receipt, version=version)

        result = native_receive(operation)
        result.update(order_verified=False, comparison_order_id=55)
        result['lines'][0]['average_cost_base'] = operation['receipt']['lines'][0]['unit_cost']
        with self.assertRaises(contract.NativeResultUnverified):
            contract.reconcile_receive(operation, result)
        result['zero_opening'] = True
        self.assertEqual(result, contract.reconcile_receive(operation, result))
        for marker in (False, 1):
            with self.assertRaises(contract.NativeResultUnverified):
                contract.reconcile_receive(operation, {**result, 'zero_opening': marker})

        incorrect = copy.deepcopy(result)
        incorrect['lines'][0]['average_cost_base'] += .0001
        with self.assertRaises(contract.NativeResultUnverified):
            contract.reconcile_receive(operation, incorrect)

        legacy = invoice_receipt(55)
        with self.assertRaises(contract.NativeResultUnverified):
            contract.reconcile_receive(legacy, {**result, 'request_checksum': legacy['request_checksum']})

    def test_optional_order_must_be_settled_even_if_not_received_in_full(self):
        cursor = Mock()
        receipt = invoice_receipt()['receipt']
        PurchaseReceiptSql._verify_comparison_order(cursor, receipt)
        cursor.execute.assert_not_called()

        receipt['comparison_order_id'] = 55
        partial = {'Proveedor': receipt['vendor_code'], 'Articulo': 41, 'Saldada': b'\1',
                   'CantPedida': 8, 'CantRecibida': 3, 'Trabajado': 255}
        cursor.fetchall.return_value = [partial, {**partial, 'CantPedida': 0, 'Saldada': b'\0'},
                                        {**partial, 'Trabajado': 0, 'Saldada': b'\0'}]
        PurchaseReceiptSql._verify_comparison_order(cursor, receipt)
        sql, parameters = cursor.execute.call_args.args
        self.assertIn('WHERE p.Pedido=%s', sql)
        self.assertTrue(sql.endswith('FOR UPDATE'))
        self.assertEqual(55, parameters[0])

        cursor.fetchall.return_value = [{**partial, 'Saldada': b'\0'}]
        with self.assertRaisesRegex(contract.PurchaseEffectsError, 'COMPARISON_ORDER_NOT_SETTLED'):
            PurchaseReceiptSql._verify_comparison_order(cursor, receipt)
        cursor.fetchall.return_value = [{**partial, 'Proveedor': '002'}]
        with self.assertRaisesRegex(contract.PurchaseEffectsError, 'COMPARISON_ORDER_UNAVAILABLE'):
            PurchaseReceiptSql._verify_comparison_order(cursor, receipt)

    def test_invoice_receipt_commits_one_receipt_and_payable_and_replays_its_proof(self):
        operation = invoice_receipt()
        result = native_receive(operation)
        result.update(order_verified=False, comparison_order_id=None)
        writer, connection, cursor = self._writer()
        counter = {'Recibo': 100}
        applied = {'applied_at': datetime(2026, 11, 19, 10, 5)}
        cursor.fetchone.side_effect = [counter, None, *[None] * 6, counter, applied]
        writer._verify_documents = Mock(return_value=result)
        with (patch('bridge.purchase_receipt_sql.lock_receipt_inventory') as plan,
              patch('bridge.purchase_receipt_sql.apply_receipt_inventory') as apply_stock,
              patch('bridge.purchase_receipt_sql.lock_supplier_debt', return_value=Decimal(0)),
              patch('bridge.purchase_receipt_sql.set_locked_supplier_debt') as update_debt):
            self.assertEqual(result, writer.apply(operation))
            plan.assert_called_once_with(cursor, operation['receipt'])
            apply_stock.assert_called_once()
            update_debt.assert_called_once()

        cursor.fetchone.side_effect = [counter, {'request_hash': operation['request_checksum'],
                                                 'result': json.dumps(result)}]
        self.assertEqual(result, writer.apply(operation))
        connection.commit.assert_called_once()
        statements = [call.args for call in cursor.execute.call_args_list if len(call.args) == 2]
        for table in ('recibos', 'recibosart', 'cuentaspagar', 'cuentaspagardet'):
            self.assertEqual(1, sum(sql.startswith(f'INSERT INTO `{table}` ') for sql, _ in statements))
        receipt_insert = next(params for sql, params in statements if sql.startswith('INSERT INTO `recibos` '))
        self.assertIsNone(receipt_insert[4])
        self.assertEqual(1, sum(sql.startswith('INSERT INTO `sga_receipt_lab`.`purchase_receipt_application`')
                                for sql, _ in statements))

        duplicate = copy.deepcopy(operation)
        duplicate['operation_id'] = '00000000-0000-4000-8000-000000000099'
        cursor.fetchone.side_effect = [counter, None, {'recibo': 101}]
        self.assertEqual('SGA_RECEIPT_INVOICE_ALREADY_PRESENT', writer.apply(duplicate)['code'])
        connection.commit.assert_called_once()

    def test_zero_opening_rejection_never_applies_or_journals_anything(self):
        operation = invoice_receipt()
        operation['receipt']['zero_opening'] = True
        rehash(operation)
        writer, connection, cursor = self._writer()
        counter = {'Recibo': 100}
        cursor.fetchone.side_effect = [counter, None, *[None] * 6, counter]
        with (patch('bridge.purchase_receipt_sql.lock_supplier_debt', return_value=Decimal(0)),
              patch('bridge.purchase_receipt_sql.lock_receipt_inventory',
                    side_effect=contract.PurchaseEffectsError('SGA_RECEIPT_OPENING_STOCK_NOT_ZERO'))):
            result = writer.apply(operation)

        self.assertEqual('blocked', result['status'])
        self.assertEqual('SGA_RECEIPT_OPENING_STOCK_NOT_ZERO', result['code'])
        self.assertEqual(operation['request_checksum'], result['request_checksum'])
        connection.commit.assert_not_called()
        connection.rollback.assert_called_once()
        self.assertFalse(any(call.args[0].startswith(('INSERT', 'UPDATE'))
                             for call in cursor.execute.call_args_list))

    def test_zero_opening_ack_is_replayed_after_stock_changes(self):
        operation = invoice_receipt()
        receipt = operation['receipt']
        receipt['zero_opening'] = True
        rehash(operation)
        line = receipt['lines'][0]
        native_cost = Decimal(str(line['unit_cost']))
        writer, connection, cursor = self._writer()
        counter = {'Recibo': 100}
        applied = {'applied_at': datetime(2026, 11, 19, 10, 5)}
        total = receipt['totals']['total']
        payable = {'FormaPago': 2, 'Cerrada': 0, 'MontoPagarColones': total, 'MontoDeudaReal': total,
                   **dict.fromkeys(('MontoPagarDolares', 'MontoCancelado', 'MontoNotas',
                                    'Retencion', 'MontoPagosPend'), 0)}
        cursor.fetchone.side_effect = [counter, None, *[None] * 6, counter, applied, payable]
        vendor, invoice = receipt['vendor_code'], receipt['invoice_number']
        with (patch('bridge.purchase_receipt_sql.lock_receipt_inventory') as plan,
              patch('bridge.purchase_receipt_sql.apply_receipt_inventory',
                    return_value={tuple(line['order_line_key']): native_cost}) as apply_stock,
              patch('bridge.purchase_receipt_sql.lock_supplier_debt', return_value=Decimal(0)),
              patch('bridge.purchase_receipt_sql.set_locked_supplier_debt'),
              patch('bridge.purchase_receipt_sql.PurchaseCreditReceiptSource') as reader):
            reader.return_value.verify.return_value = {
                'status': 'matched', 'receipt_id': 101,
                'payable': {'primary_key': [vendor, invoice], 'detail_key': [vendor, invoice, vendor, invoice],
                            'total': total},
            }
            result = writer.apply(operation)
            self.assertIs(result['zero_opening'], True)
            self.assertEqual(line['unit_cost'], result['lines'][0]['average_cost_base'])

            plan.side_effect = contract.PurchaseEffectsError('SGA_RECEIPT_OPENING_STOCK_NOT_ZERO')
            cursor.fetchone.side_effect = [counter, {'request_hash': operation['request_checksum'],
                                                     'result': json.dumps(result)}]
            self.assertEqual(result, writer.apply(operation))
            plan.assert_called_once()
            apply_stock.assert_called_once()

        connection.commit.assert_called_once()
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(1, sum(sql.startswith('INSERT INTO `sga_receipt_lab`.`purchase_receipt_application`')
                                for sql in statements))
