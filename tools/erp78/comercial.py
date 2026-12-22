"""Isolated ERP78 commercial postings. No tax, authorization or banking fields."""
import hashlib
import json
import re
import time
import uuid

import pymysql

from documentos import grants, mutate, row
from habilitar import FILE, USER, ADD, EDIT, ONLY
from intercambio import APP, check, validate
from preparar import D, R


def contract(p):
    spec = {
        'aplicar_pago': ('pago', 'account.payment', 11, 'ZQ1', 839, 'ERP78S', 28358, 4300, 7000),
        'aplicar_venta': ('venta', 'account.move', 840, 'T26OD', 840, 'ERP78V', 1864115, 2373, 2373),
        'abono': ('aplicar_venta', 'account.payment', None, 'T26OD', 840, 'ERP78V', 1864115, 373, 2000),
    }
    check(p['op'] in spec, 'unknown')
    prior, model, oid, code, inv, ref, native, amount, balance = spec[p['op']]
    check(p['source_event'] == str(uuid.uuid5(uuid.UUID(APP), 'ERP78/' + prior)), 'source')
    check(type(p['pdf_id']) is int and p['pdf_id'] > 0 and
          re.fullmatch('[0-9a-f]{64}', p['pdf_sha256']), 'pdf')
    check(p['model'] == model and (p['id'] == oid if oid else p['id'] > 11)
          and p['code'] == code and p['ref'] == ref and p['invoice'] == inv
          and p['native'] == native and p['amount'] == amount and p['balance'] == balance, 'document')
    check(p['before' if p['op'] == 'abono' else 'total'] == (11300 if code == 'ZQ1' else 2373), 'total')
    return prior


def settle_supplier(c, p):
    # One synthetic cash transaction, one existing allocation, no cheque or transfer.
    n, ref = p['native'], p['ref']
    vendor = row(c, """SELECT ProveedorNomb,MontoDeuda,FechaUltPago FROM proveedores
        WHERE Proveedor='ZQ1' FOR UPDATE""")
    check(vendor == ('E2E261219 PROVEEDOR',11300,None), 'vendor')
    check(row(c, "SELECT COUNT(*) FROM cuentaspagardet WHERE Acreedor='ZQ1'") == (1,), 'vendor documents')
    check(row(c, """SELECT Monto,DATE_FORMAT(FechaPago,'%%Y-%%m-%%d'),Motivo FROM pagos
        WHERE Pago=%s AND Acreedor='ZQ1' AND Banco='EFEC' AND Aplicado=0 AND Transfer=0
        AND Cuenta IS NULL AND Cheque IS NULL AND Nota IS NULL AND Adelanto=0
        AND Comprob IS NULL AND Usuario='ERP78' AND TipoCambio=1 FOR UPDATE""",n)
          == (p['amount'],'2026-12-19',ref), 'existing cash payment')
    check(row(c, 'SELECT Factura,Monto FROM pagosfacturas WHERE Pago=%s FOR UPDATE',n)
          == (ref,p['amount']), 'allocation')
    check(row(c, """SELECT Monto,MontoCancelado,MontoPagosPend,MontoNotas,Retencion,MontoImptoVenta
        FROM cuentaspagardet WHERE Proveedor='ZQ1' AND Acreedor='ZQ1' AND Factura=%s
        AND FacturaPrimaria=%s AND FechaCancelado IS NULL AND Actualizada=1 AND TipoCambio=1
        AND Usuario='ERP78' FOR UPDATE""",ref,ref) == (11300,0,4300,0,0,1300),'open bill')
    mutate(c, """UPDATE pagos SET Aplicado=1 WHERE Pago=%s AND Aplicado=0 AND Transfer=0
        AND Acreedor='ZQ1' AND Monto=%s""", n, p['amount'])
    paid, pending, day = row(c, """SELECT SUM(IF(a.Aplicado=1,b.Monto,0)),
        SUM(IF(a.Aplicado=0,b.Monto,0)),MAX(IF(a.Aplicado=1,a.FechaPago,NULL))
        FROM pagos a JOIN pagosfacturas b USING(Pago) WHERE a.Acreedor='ZQ1' AND b.Factura=%s""",ref)
    check((paid,pending) == (p['amount'],0) and day, 'aggregate')
    mutate(c, """UPDATE cuentaspagardet SET MontoCancelado=%s,MontoPagosPend=%s
        WHERE Acreedor='ZQ1' AND Factura=%s AND MontoCancelado=0 AND MontoPagosPend=%s""",
        paid,pending,ref,paid)
    debt, = row(c, """SELECT SUM(Monto-Retencion-MontoCancelado+MontoNotas) FROM cuentaspagardet
        WHERE Acreedor='ZQ1' AND Actualizada=1""")
    check(debt == p['balance'], 'balance')
    mutate(c, """UPDATE cuentaspagar SET MontoDeudaReal=%s WHERE Proveedor='ZQ1' AND FacturaPrimaria=%s
        AND Cerrada=0 AND MontoDeudaReal=%s AND MontoPagarColones=%s""", debt,ref,p['total'],p['total'])
    mutate(c, """UPDATE proveedores SET MontoDeuda=%s,FechaUltPago=%s
        WHERE Proveedor='ZQ1' AND MontoDeuda=%s""",debt,day,p['total'])
    return n


def customer(c, expected):
    check(row(c, """SELECT ClienteNomb,MontoDeuda,TipoCredito FROM clientes
        WHERE Cliente='T26OD' FOR UPDATE""") == ('ERP78 CLIENTE ODOO',expected,30), 'customer')
    check(row(c,"SELECT COUNT(*) FROM facturas WHERE Cliente='T26OD'") == (1,), 'customer documents')
    check(row(c,"SELECT COUNT(*) FROM cobros WHERE Cliente='T26OD'") == (0,), 'other collections')
    check(row(c,"SELECT COUNT(*) FROM cobrosfacturas WHERE Factura=1864115") == (0,), 'other allocations')
    # No electronic, preprinted, externally approved or routed document can enter this path.
    check(row(c,"SELECT COUNT(*) FROM pgdocumentospreimp WHERE Documento=1864115 AND TipoDocumento IN ('FAC','FEL','TEL')") == (0,), 'preprinted')
    return row(c, """SELECT Impresiones,FechaVenta,MontoTotal FROM facturas
        WHERE Factura=1864115 AND Cliente='T26OD' AND PedidoCliente='ERP78V' AND Usuario='ERP78'
        AND Anulada=0 AND TipoFactura=0 AND Vendedor='044' AND GuiaRuta IS NULL AND Cierre IS NULL
        AND DigitalClave IS NULL AND DigitalConsec=0 AND DigitalEmail IS NULL AND Preimpresos IS NULL
        AND DigitalRecibido=0 AND DigitalAceptado=0 AND DigitalEnviaCliente=0
        AND TipoCredito=30 AND Cuotas=1 AND SubtotalGravable=2100 AND MontoImptoVenta=273
        AND MontoCancelado=0 AND MontoNotas=0 AND MontoCobrosPend=0 AND MontoTotal=2373
        AND FechaCancelado IS NULL AND EnUso=0 FOR UPDATE""")


def customer_balance(c, p, date_field, before):
    check(date_field in ('FechaUltVenta','FechaUltPago'), 'field')
    debt, = row(c, """SELECT SUM(MontoTotal-MontoCancelado+MontoNotas) FROM facturas
        WHERE Cliente='T26OD' AND Anulada=0 AND Impresiones>0""")
    check(debt == p['balance'], 'customer balance')
    mutate(c, "UPDATE clientes SET MontoDeuda=%s,"+date_field+"=NOW() WHERE Cliente='T26OD' AND MontoDeuda=%s",
           debt,before)


def post_sale(c, p):
    check(customer(c,0) == (0,None,p['amount']), 'prefactura')
    check(row(c,"""SELECT Articulo,CantVendida,PrecioUnit,PorMayor+0,Servicio+0 FROM facturasdet
                   WHERE Factura=1864115 FOR UPDATE""") == (272,1,2100,1,0), 'sale line')
    check(row(c, """SELECT CantDisponible,CantFacturada FROM artsservs
                   WHERE Articulo=272 AND Retenido=0 FOR UPDATE""") == (97,3), 'availability')
    check(row(c, """SELECT Cant,CantFacturada FROM articulosbodegas
                   WHERE Articulo=272 AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""") == (97,0), 'warehouse')
    # Odoo actually rendered the proof before enqueuing. Count one internal PDF only.
    mutate(c, """UPDATE facturas SET FechaVenta=NOW(), Impresiones=Impresiones+1
                 WHERE Factura=1864115 AND Cliente='T26OD' AND Impresiones=0 AND FechaVenta IS NULL""")
    mutate(c, """UPDATE facturasformapago SET MontoCuota=%s,MontoPrincipal=%s
                 WHERE Factura=1864115 AND Cuota=1 AND Dias=30 AND Porc=1 AND MontoCuota=0
                 AND MontoPrincipal=0 AND MontoCancelado=0""",p['total'],p['total'])
    mutate(c, """UPDATE articulosbodegas SET Cant=Cant-1,FechaUltVenta=NOW()
                 WHERE Articulo=272 AND Bodega=1 AND Cant=97""")
    mutate(c, """UPDATE artsservs SET CantDisponible=CantDisponible-1,CantFacturada=CantFacturada-1,
                 FechaUltVenta=NOW() WHERE Articulo=272 AND CantDisponible=97 AND CantFacturada=3""")
    customer_balance(c,p,'FechaUltVenta',0)
    return p['native']


def collect(c,p,seq):
    prints,day,amount = customer(c,p['before'])
    check(prints == 1 and day and amount == p['before'], 'debt')
    counter, = row(c, 'SELECT Cobro FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(counter == seq['Cobro'] == 737360 and row(c,'SELECT MAX(Cobro) FROM cobros') == (737359,),
          'counter drift')
    # 737360 was already reserved before this trial. Never fill an old gap.
    n = counter+1
    mutate(c,'UPDATE pgconsecutivos SET Cobro=%s WHERE Llave=0 AND Cobro=%s',n,counter)
    mutate(c, """INSERT INTO cobros (Cobro,Cliente,FechaPago,FechaImpresion,TipoCambio,MontoTotal,
        Observaciones,Usuario,Estacion,FechaActualizacion)
        VALUES (%s,'T26OD',NOW(),NOW(),1,%s,'ERP78V PDF ODOO PRUEBAS','ERP78',0,NOW())""",n,p['amount'])
    mutate(c, """INSERT INTO cobrosdocumentos (Cobro,Modo,Banco,Cheque,TipoCambio,Monto)
        VALUES (%s,'E','EFEC','Efectivo',1,%s)""",n,p['amount'])
    mutate(c, """INSERT INTO cobrosfacturas (Cobro,Factura,MontoCancelado)
        VALUES (%s,1864115,%s)""",n,p['amount'])
    paid, = row(c, """SELECT SUM(d.MontoCancelado) FROM cobros c JOIN cobrosfacturas d USING(Cobro)
        WHERE d.Factura=1864115 AND c.Cliente='T26OD' AND c.FechaImpresion IS NOT NULL
        AND c.PreimpresoAnulado=0 AND c.Depositado=0""")
    check(paid == p['amount'], 'collected')
    mutate(c, """UPDATE facturas SET MontoCancelado=%s WHERE Factura=1864115 AND Cliente='T26OD'
        AND Impresiones=1 AND MontoCancelado=0""",paid)
    mutate(c, """UPDATE facturasformapago SET MontoCancelado=%s WHERE Factura=1864115
        AND Cuota=1 AND MontoCuota=2373 AND MontoCancelado=0""",paid)
    customer_balance(c,p,'FechaUltPago',amount)
    return n


def session():
    return pymysql.connect(user=USER,password=FILE.read_text(),host='127.0.0.1',database=D,charset='utf8',
                           read_timeout=10,write_timeout=5,autocommit=False)


def scoped(c):
    check(row(c,'SELECT DATABASE(),CURRENT_USER()') == (D, USER+'@127.0.0.1'), 'writer')
    c.execute('SHOW GRANTS FOR CURRENT_USER()')
    grants(c.fetchall(),ONLY,ADD,EDIT)
    c.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION'")
    c.execute('SET SESSION innodb_lock_wait_timeout=3')


def apply_event(m,observed):
    op=validate(m)
    p=m['payload']
    prior=contract(p)
    mid=m['message_id']
    fingerprint=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    with session() as db:
        with db.cursor() as c:
            scoped(c)
            c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
            saved=c.fetchone()
            if saved:
                check(saved[0]==fingerprint,'changed event')
                db.rollback()
                return json.loads(saved[1])
            check(abs(time.time()-observed['utc'])<60 and observed['commercial']['db']==D,'snapshot')
            source=json.loads(row(c,'SELECT receipt FROM '+R+' WHERE mid=%s AND op=%s FOR UPDATE',
                                  p['source_event'],prior)[0])
            expected=p['invoice'] if op=='abono' else p['id']
            check((source['odoo'],source['native'])==(expected,p['native']), 'source receipt')
            if op=='aplicar_pago':
                native=settle_supplier(c,p)
            elif op=='aplicar_venta':
                native=post_sale(c,p)
            else:
                check(op=='abono' and source['balance']==p['before'],'before')
                native=collect(c,p,observed['commercial']['seq'][0])
            receipt=dict(odoo=p['id'],native=native,utc=int(time.time()),balance=p['balance'],
                         pdf_id=p['pdf_id'],pdf_sha256=p['pdf_sha256'])
            mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,op,fingerprint,json.dumps(receipt))
        db.commit()
        return receipt


def confirm(p,receipt,s):
    def single(table,key,val):
        rows=[x for x in s[table] if x[key]==val]
        check(len(rows)==1,'missing or duplicate')
        return rows[0]
    op,n=p['op'],receipt['native']
    check(s['db']==D and receipt['balance']==p['balance'],'scope')
    if op=='aplicar_pago':
        x=single('payments','Pago',n)
        d=single('bills','Factura',p['ref'])
        check((x['Monto'],x['aplicado'],x['transferencia'])==(4300,1,0) and
              (d['Monto'],d['MontoCancelado'],d['MontoPagosPend'],d['saldo'])==
              (11300,4300,0,p['balance']), 'payment readback')
        label=f'Pago {n} aplicado · ERP78S'
    else:
        check(op in ('aplicar_venta','abono'),'operation')
        paid=373 if op=='abono' else 0
        x=single('sales','Factura',p['native'])
        item=single('items','Articulo',272)
        check((x['Cliente'],x['PedidoCliente'],x['vendida'],x['Impresiones'],x['anulada'],
               x['MontoTotal'],x['MontoCancelado'])==('T26OD','ERP78V',1,1,0,2373,paid)
              and single('customers','Cliente',p['code'])['MontoDeuda']==2373-paid==p['balance']
              and (item['CantDisponible'],item['CantFacturada'])==(96,2),'sale readback')
        label='Venta comercial 1864115 · PDF carta'
        if op=='abono':
            r=single('receipts','Cobro',n)
            check((r['Cliente'],r['MontoTotal'],r['impreso'])==(p['code'],paid,1)
                  and s['seq'][0]['Cobro']==n, 'collection readback')
            label=f'Cobro {n} · venta 1864115'
    return dict(detail=label+' · saldo SGA y Odoo ₡'+'{:,.2f}'.format(p['balance']), open=op=='aplicar_venta',
                native=n,balance=p['balance'])
