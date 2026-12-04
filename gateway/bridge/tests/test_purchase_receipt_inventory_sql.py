from datetime import datetime
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock

from bridge.purchase_effects_contract import PurchaseEffectsError
from bridge.purchase_receipt_inventory_sql import apply_receipt_inventory, lock_receipt_inventory


ORDER = 56632
ACTOR = {'audit_user': 'SGAGW', 'audit_station': 28, 'applied_at': datetime(2026, 11, 21, 10, 4, 30)}
PHYSICAL_RECEIPT = datetime(2026, 11, 20)
SCOPE = {'order_id': ORDER, 'vendor_code': '318', 'warehouse': 1,
         'fiscal': {'physical_receipt_date': '2026-11-20'}}
PRICE_LEVEL = [{'Nivel': 1, 'TipoCambio': 1.0, 'EnDolares': b'\x00'}]


def allocation(article, quantity, cost, *, bulk=True, order_id=ORDER):
    return {'order_line_key': [order_id, bulk, article], 'article_id': article, 'por_mayor': bulk,
            'quantity': quantity, 'quantity_base': quantity, 'unit_factor': 1, 'unit_cost': cost,
            'unit_cost_base': cost}


def stock(article, ordered, quantity, cost):
    return {'OrderVendor': '318', 'PorMayor': b'\x01', 'Articulo': article,
            'Ordered': ordered, 'OrderReceived': 0, 'Saldada': b'\x00',
            'OrderConsignment': b'\x00', 'CatalogConsignment': b'\x00',
            'CatalogArticle': article, 'WarehouseArticle': article, 'SupplierArticle': article,
            'NumeroUnidades': 1, 'Trabajado': 255, 'Servicio': b'\x00', 'Combo': b'\x00',
            'PorLote': b'\x00', 'WarehouseDisabled': b'\x00', 'SupplierDisabled': b'\x00',
            'CantDisponible': quantity, 'CantDisponibleDet': 0, 'Cant': quantity, 'CantDet': 0,
            'GlobalOrdered': ordered + 6, 'GlobalOrderedDetail': 8,
            'SupplierOrdered': ordered + 5, 'SupplierOrderedDetail': 4,
            'CostoUnit': Decimal(cost), 'CostoUnitDet': Decimal(cost),
            'FechaUltIngreso': None, 'SupplierLastPurchase': None, 'CatalogLastPurchase': None}


def invoice_stock(article, quantity, cost):
    row = stock(article, 0, quantity, cost)
    return {key: value for key, value in row.items() if key not in {
        'OrderVendor', 'PorMayor', 'Articulo', 'Ordered', 'OrderReceived', 'Saldada', 'OrderConsignment',
    }}


def applied(row, quantity, cost, *, ordered=True):
    result = {
        **row,
        'CantDisponible': row['CantDisponible'] + quantity, 'Cant': row['Cant'] + quantity,
        'CostoUnit': Decimal(cost), 'CostoUnitDet': Decimal(cost),
        'FechaUltIngreso': PHYSICAL_RECEIPT, 'SupplierLastPurchase': PHYSICAL_RECEIPT,
        'SupplierLastQty': quantity, 'CatalogLastPurchase': PHYSICAL_RECEIPT,
        'CatalogLastQty': quantity, 'UltProveedor': SCOPE['vendor_code'],
    }
    prefixes = ('Catalog', 'Warehouse', 'Supplier')
    if ordered:
        result.update({'OrderReceived': quantity, 'Saldada': bytes([quantity == row['Ordered']]),
                       'GlobalOrdered': row['GlobalOrdered'] - quantity, 'SupplierOrdered': row['SupplierOrdered'] - quantity})
        prefixes += ('Order',)
    for prefix in prefixes:
        result.update({prefix + 'User': ACTOR['audit_user'], prefix + 'Station': ACTOR['audit_station'],
                       prefix + 'Updated': ACTOR['applied_at']})
    return result


def cursor_with_history(before, after, costs):
    cursor = Mock(rowcount=1)
    cursor.fetchall.side_effect = [before, *[PRICE_LEVEL for cost in costs], after]
    history = [{'CostoUnit': Decimal(cost), 'CostoUnitDet': Decimal(cost),
                'VariationMatches': 1, 'MarginMatches': 1, 'RateMatches': 1,
                'Usuario': ACTOR['audit_user'], 'Estacion': ACTOR['audit_station'],
                'FechaActualizacion': ACTOR['applied_at']} for cost in costs]
    cursor.fetchone.side_effect = [*[None for cost in costs], *history]
    return cursor


class PurchaseReceiptInventoryTest(TestCase):
    def test_invoice_receipt_scopes_stock_and_does_not_update_order_counters(self):
        first = dict(invoice_stock(498, 3, '10'), Cant=2, GlobalOrdered=7, SupplierOrdered=12)
        second = invoice_stock(3674, 2, '15')
        receipt = {**SCOPE, 'order_id': None, 'lines': [allocation(3674, 1, 15, order_id=None),
                                                       allocation(498, 2, 15, order_id=None)]}
        after = [applied(first, 2, '12', ordered=False), applied(second, 1, '15', ordered=False)]
        cursor = cursor_with_history([first, second], after, ['12'])
        plan = lock_receipt_inventory(cursor, receipt)
        self.assertTrue({'GlobalOrdered', 'SupplierOrdered', 'OrderReceived', 'Saldada'}.isdisjoint(plan[1][(None, True, 498)]))
        self.assertEqual(apply_receipt_inventory(cursor, receipt, plan, **ACTOR),
                         {(None, True, 498): Decimal('12'), (None, True, 3674): Decimal('15')})

        calls = [call.args for call in cursor.execute.call_args_list]
        lock, params = calls[0]
        self.assertIn('FROM artsservs a', lock)
        self.assertIn('b.Bodega=%s', lock)
        self.assertIn('ap.Proveedor=%s', lock)
        self.assertTrue(lock.endswith('ORDER BY a.Articulo LIMIT %s FOR UPDATE'))
        self.assertEqual(params, (1, '318', 498, 3674, 3))
        self.assertEqual(calls[-1], calls[0])
        self.assertFalse(any('pedidos' in sql for sql, _params in calls))
        writes = [(sql, args) for sql, args in calls if sql.startswith('UPDATE')]
        self.assertEqual(len(writes), 6)
        self.assertFalse(any('CantPedida' in sql for sql, _args in writes))
        self.assertEqual([sql.split()[1] for sql, _args in writes], ['artsservs', 'articulosbodegas', 'articulosproveedor'] * 2)
        self.assertEqual(writes[0][1][:6], (5, Decimal('12'), Decimal('12'), PHYSICAL_RECEIPT, 2, '318'))
        self.assertEqual(writes[1][1][:2], (4, PHYSICAL_RECEIPT))
        self.assertEqual(writes[2][1][:2], (PHYSICAL_RECEIPT, 2))
        history = [args for sql, args in calls if sql.startswith('INSERT INTO artsservsprecioshi')]
        self.assertEqual([(args[0], args[1], args[-1]) for args in history], [(datetime(2026, 11, 21), Decimal('12'), 498)])

    def test_zero_opening_locks_all_warehouses_and_uses_invoice_unit_cost(self):
        native = invoice_stock(498, 0, '10')
        warehouse = {'Articulo': 498, 'Bodega': 1, 'Cant': 0, 'CantDet': 0}
        receipt = {**SCOPE, 'order_id': None, 'zero_opening': True,
                   'lines': [allocation(498, 2, 15, order_id=None)]}
        cursor = Mock()
        cursor.fetchall.side_effect = [[native], [warehouse, {**warehouse, 'Bodega': 2}]]

        _before, changes = lock_receipt_inventory(cursor, receipt)

        self.assertEqual(changes[(None, True, 498)]['CostoUnit'], Decimal('15.0000'))
        sql, params = cursor.execute.call_args.args
        self.assertIn('FROM articulosbodegas WHERE Articulo IN (%s)', sql)
        self.assertTrue(sql.endswith('ORDER BY Articulo,Bodega FOR UPDATE'))
        self.assertEqual(params, (498,))

    def test_zero_opening_refuses_nonzero_global_or_warehouse_stock(self):
        native = invoice_stock(498, 0, '10')
        warehouse = {'Articulo': 498, 'Bodega': 1, 'Cant': 0, 'CantDet': 0}
        receipt = {**SCOPE, 'order_id': None, 'zero_opening': True,
                   'lines': [allocation(498, 2, 15, order_id=None)]}
        for field in ('CantDisponible', 'CantDisponibleDet', 'Cant', 'CantDet'):
            with self.subTest(field=field):
                cursor = Mock()
                cursor.fetchall.side_effect = [[{**native, field: 1}]]
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_OPENING_STOCK_NOT_ZERO'):
                    lock_receipt_inventory(cursor, receipt)
                self.assertEqual(cursor.execute.call_count, 1)
        for field in ('Cant', 'CantDet'):
            with self.subTest(other_warehouse_field=field):
                cursor = Mock()
                cursor.fetchall.side_effect = [[native], [
                    warehouse, {**warehouse, 'Bodega': 2, field: 1}, {**warehouse, 'Bodega': 3, field: -1},
                ]]
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_OPENING_STOCK_NOT_ZERO'):
                    lock_receipt_inventory(cursor, receipt)
                self.assertTrue(all(call.args[0].startswith('SELECT') for call in cursor.execute.call_args_list))

    def test_zero_opening_requires_a_mapped_warehouse_row(self):
        native = invoice_stock(498, 0, '10')
        receipt = {**SCOPE, 'order_id': None, 'zero_opening': True,
                   'lines': [allocation(498, 2, 15, order_id=None)]}
        cursor = Mock()
        cursor.fetchall.side_effect = [[{**native, 'WarehouseArticle': None}]]
        with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_ARTICLE_RELATION_MISSING'):
            lock_receipt_inventory(cursor, receipt)

    def test_reconciled_opening_preserves_average_at_existing_and_new_stock_levels(self):
        receipt = {**SCOPE, 'order_id': None, 'opening_stock': [
                       {'article_id': 498, 'quantity': 8, 'unit_cost': 10.1234},
                       {'article_id': 3674, 'quantity': 0, 'unit_cost': None},
                   ], 'lines': [allocation(498, 2, 15, order_id=None), allocation(3674, 1, 25, order_id=None)]}
        cursor = Mock()
        cursor.fetchall.side_effect = [[invoice_stock(498, 8, '10.1234'), invoice_stock(3674, 0, '17')], [
            {'Articulo': 498, 'Bodega': 1, 'Cant': 8, 'CantDet': 0},
            {'Articulo': 498, 'Bodega': 2, 'Cant': 0, 'CantDet': 0},
            {'Articulo': 3674, 'Bodega': 1, 'Cant': 0, 'CantDet': 0},
        ]]
        _before, changes = lock_receipt_inventory(cursor, receipt)
        self.assertEqual(changes[(None, True, 498)]['CostoUnit'], Decimal('11.0987'))
        self.assertEqual(changes[(None, True, 3674)]['CostoUnit'], Decimal('25.0000'))
        sql, args = cursor.execute.call_args.args
        self.assertTrue(sql.endswith('ORDER BY Articulo,Bodega FOR UPDATE'))
        self.assertEqual(args, (498, 3674))

    def test_reconciled_opening_rejects_exact_stock_cost_and_warehouse_drift(self):
        receipt = {**SCOPE, 'order_id': None, 'opening_stock': [
                       {'article_id': 498, 'quantity': 8, 'unit_cost': 10.1234},
                   ], 'lines': [allocation(498, 2, 15, order_id=None)]}
        native = invoice_stock(498, 8, '10.1234')
        warehouse = {'Articulo': 498, 'Bodega': 1, 'Cant': 8, 'CantDet': 0}
        for field, value in (
            ('CantDisponible', 9), ('Cant', 7), ('CantDisponibleDet', 1), ('CantDet', 1),
            ('CostoUnit', Decimal('10.1235')), ('CostoUnitDet', Decimal('10.1235')),
        ):
            with self.subTest(native=field):
                cursor = Mock()
                cursor.fetchall.side_effect = [[dict(native, **{field: value})]]
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_OPENING_STOCK_CHANGED'):
                    lock_receipt_inventory(cursor, receipt)
        for warehouses in (
            [dict(warehouse, Cant=7)], [dict(warehouse, CantDet=1)],
            [warehouse, dict(warehouse, Bodega=2, Cant=1), dict(warehouse, Bodega=3, Cant=-1)],
        ):
            with self.subTest(warehouses=warehouses):
                cursor = Mock()
                cursor.fetchall.side_effect = [[native], warehouses]
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_OPENING_STOCK_CHANGED'):
                    lock_receipt_inventory(cursor, receipt)

        cursor = Mock()
        cursor.fetchall.side_effect = [[native], [dict(warehouse, Bodega=2, Cant=0)]]
        with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_ARTICLE_RELATION_MISSING'):
            lock_receipt_inventory(cursor, receipt)

    def test_invoice_receipt_rejects_duplicate_articles_and_order_line_keys_before_lock(self):
        line = allocation(498, 2, 15, order_id=None)
        duplicate = [line, {**line, 'quantity': 3}]
        for lines in (duplicate, [dict(line, order_line_key=[ORDER, True, 498])],
                      [dict(line, order_line_key=[None, 1, 498])],
                      [allocation(498, 2, 15, bulk=False, order_id=None)]):
            with self.subTest(lines=lines):
                cursor = Mock()
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_ALLOCATION_MISMATCH'):
                    lock_receipt_inventory(cursor, {**SCOPE, 'order_id': None, 'lines': lines})
                cursor.execute.assert_not_called()

    def test_invoice_receipt_requires_catalog_warehouse_and_supplier_rows(self):
        before = invoice_stock(498, 3, '10')
        receipt = {**SCOPE, 'order_id': None, 'lines': [allocation(498, 2, 10, order_id=None)]}
        for rows in ([], [dict(before, WarehouseArticle=None)], [dict(before, SupplierArticle=None)]):
            with self.subTest(rows=rows):
                cursor = Mock()
                cursor.fetchall.return_value = rows
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_ARTICLE_RELATION_MISSING'):
                    lock_receipt_inventory(cursor, receipt)
                self.assertEqual(cursor.execute.call_count, 1)

    def test_invoice_receipt_readback_rejects_changed_pending_counters(self):
        before = invoice_stock(498, 3, '10')
        receipt = {**SCOPE, 'order_id': None, 'lines': [allocation(498, 2, 10, order_id=None)]}
        after = applied(before, 2, '10', ordered=False)
        for field in ('GlobalOrdered', 'GlobalOrderedDetail', 'SupplierOrdered', 'SupplierOrderedDetail'):
            with self.subTest(field=field):
                cursor = cursor_with_history([before], [{**after, field: after[field] - 1}], [])
                plan = lock_receipt_inventory(cursor, receipt)
                with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_READBACK_MISMATCH'):
                    apply_receipt_inventory(cursor, receipt, plan, **ACTOR)

    def test_56632_applies_33_units_and_keeps_untouched_32_pending(self):
        first = stock(498, 15, 3, '1370.0001')
        second = stock(3674, 6, 1, '2065.0947')
        third = stock(9373, 6, 0, '3609')
        fourth = stock(10653, 6, 1, '1539')
        untouched = [stock(5407, 20, 36, '3850'), stock(14285, 12, 41, '3478')]
        receipt = {**SCOPE, 'lines': [allocation(498, 15, 1370), allocation(3674, 6, 2065),
                             allocation(9373, 6, 3609), allocation(10653, 6, 1539)]}
        after = [applied(first, 15, '1370'), applied(second, 6, '2065.0135'),
                 applied(third, 6, '3609'), applied(fourth, 6, '1539'), *untouched]
        cursor = cursor_with_history([first, second, third, fourth, *untouched], after, ['1370', '2065.0135'])
        plan = lock_receipt_inventory(cursor, receipt)
        costs = apply_receipt_inventory(cursor, receipt, plan, **ACTOR)
        self.assertEqual(costs[(ORDER, True, 3674)], Decimal('2065.0135'))
        writes = [call.args for call in cursor.execute.call_args_list if call.args[0].startswith('UPDATE')]
        self.assertEqual(len(writes), 16)
        order_writes = [args for sql, args in writes if sql.startswith('UPDATE pedidosarticulos')]
        self.assertEqual({args[-1]: args[0] for args in order_writes}, {498: 15, 3674: 6, 9373: 6, 10653: 6})
        self.assertTrue(all(args[1] == 1 for args in order_writes))
        history = [call.args[1] for call in cursor.execute.call_args_list
                   if call.args[0].startswith('INSERT INTO artsservsprecioshi')]
        self.assertEqual({args[-1]: args[1] for args in history}, {498: Decimal('1370'), 3674: Decimal('2065.0135')})
        self.assertTrue(all(args[0] == datetime(2026, 11, 21) for args in history))
        warehouse_receipts = [args[1] for sql, args in writes if sql.startswith('UPDATE articulosbodegas')]
        self.assertEqual(warehouse_receipts, [PHYSICAL_RECEIPT] * 4)

    def test_native_rounding_and_partial_receive_leave_order_line_open(self):
        before = stock(3674, 8, 1, '2065.6630')
        receipt = {**SCOPE, 'lines': [allocation(3674, 6, 2065)]}
        cursor = cursor_with_history([before], [applied(before, 6, '2065.0947')], ['2065.0947'])
        plan = lock_receipt_inventory(cursor, receipt)
        costs = apply_receipt_inventory(cursor, receipt, plan, **ACTOR)
        self.assertEqual(costs[(ORDER, True, 3674)], Decimal('2065.0947'))

    def test_inconsistent_pending_fails_before_writes(self):
        before = stock(3674, 6, 1, '2065.6630')
        before['SupplierOrdered'] = 5
        receipt = {**SCOPE, 'lines': [allocation(3674, 6, 2065)]}
        cursor = Mock()
        cursor.fetchall.return_value = [before]
        with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_PENDING_MISMATCH'):
            lock_receipt_inventory(cursor, receipt)
        self.assertEqual(cursor.execute.call_count, 1)

    def test_existing_same_day_cost_history_cannot_be_replaced(self):
        before = stock(3674, 6, 1, '2065.6630')
        receipt = {**SCOPE, 'lines': [allocation(3674, 6, 2065)]}
        cursor = cursor_with_history([before], [], ['2065.0947'])
        cursor.fetchone.side_effect = [{'Articulo': 3674}]
        plan = lock_receipt_inventory(cursor, receipt)
        with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_COST_HISTORY_DAY_OCCUPIED'):
            apply_receipt_inventory(cursor, receipt, plan, **ACTOR)
        self.assertTrue(all(call.args[0].startswith('SELECT') for call in cursor.execute.call_args_list))

    def test_backdated_receipt_cannot_replace_newer_last_purchase(self):
        before = dict(stock(3674, 6, 1, '2065.6630'), SupplierLastPurchase=datetime(2026, 11, 21))
        receipt = {**SCOPE, 'lines': [allocation(3674, 6, 2065)]}
        cursor = Mock()
        cursor.fetchall.return_value = [before]
        with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_LAST_PURCHASE_NEWER'):
            lock_receipt_inventory(cursor, receipt)
        self.assertEqual(cursor.execute.call_count, 1)

    def test_unexpected_untouched_write_fails_readback(self):
        before = stock(3674, 6, 1, '2065.6630')
        untouched = stock(14285, 12, 41, '3478')
        receipt = {**SCOPE, 'lines': [allocation(3674, 6, 2065)]}
        cursor = cursor_with_history(
            [before, untouched], [applied(before, 6, '2065.0947'), dict(untouched, OrderReceived=1)],
            ['2065.0947'])
        plan = lock_receipt_inventory(cursor, receipt)
        with self.assertRaisesRegex(PurchaseEffectsError, 'SGA_RECEIPT_INVENTORY_READBACK_MISMATCH'):
            apply_receipt_inventory(cursor, receipt, plan, **ACTOR)
