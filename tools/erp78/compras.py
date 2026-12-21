"""Only the existing test order and named receivables. No general RPC or fiscal operation."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import time
import uuid

import pymysql

from documentos import grants, insert, mutate, row
from intercambio import APP, check, report, validate
from preparar import D, R, INSERTS as ORIGINAL

USER = 'erp78oc'
KEY = Path('/etc/sga-gateway-pruebas/erp78oc.key')
INS = {k: ORIGINAL[k] for k in ('cuentaspagar','cuentaspagardet','pagos','pagosfacturas')}
INS.update(
    recibos='Recibo,Proveedor,Bodega,Pedido,DocReferencia,FechaRecibo,ImptoVenta,MontoImptoVenta,RecibidoCompleto,Comentario,Usuario,Estacion,FechaActualizacion',
    recibosart='Recibo,PorMayor,Articulo,Sec,CantRecibida,CostoUnit,CostoUnitCIF,TipoIVA,IVA,Recibido,Actualizado,NoRecibido,Usuario,Estacion,FechaActualizacion',
    cobros='Cobro,Cliente,FechaPago,FechaImpresion,TipoCambio,MontoTotal,Observaciones,Usuario,Estacion,FechaActualizacion',
    cobrosdocumentos='Cobro,Modo,Banco,Cheque,TipoCambio,Monto',
    cobrosfacturas='Cobro,Factura,MontoCancelado')
EDIT = dict(pgconsecutivos='Recibo,Pago,Cobro', pedidos='Procesado', pedidosarticulos='CantRecibida,Saldada',
    artsservs='CantDisponible,CantPedida,FechaUltCompra,UltCantComprada,UltProveedor',
    articulosbodegas='Cant', articulosproveedor='CantPedida,FechaUltCompra,UltCantComprada',
    recibos='Factura',cuentaspagar='MontoDeudaReal,Cerrada',cuentaspagardet='MontoCancelado,FechaCancelado',
    proveedores='MontoDeuda,FechaUltPago', pagos='Aplicado', clientes='MontoDeuda,FechaUltPago',
    facturas='MontoCancelado,FechaCancelado',facturasformapago='MontoCancelado,FechaCancel')
TABLES = set(INS) | set(EDIT) | {'bancos'}
PURCHASE = dict(code='ZQ1',order=57057,article=272,quantity=5,unit=2000,ref='ERP78M')
CASES = {
    'recepcion78': dict(PURCHASE, model='stock.picking',before=88,stock=93),
    'factura78': dict(PURCHASE, model='account.move',net=10000,tax=1300,total=11300,balance=11300,days=30),
    'pago78': dict(model='account.payment',code='ZQ1',ref='ERP78M',native='ERP78M',before=11300,amount=11300,balance=0),
    'recibo78a': dict(model='account.payment',code='T26OD',ref='ERP78V',native=1864115,before=2000,amount=2000,balance=0),
    'recibo78b': dict(model='account.payment',code='T261A',ref='POS78F2',native=1864120,before=2373,amount=1000,balance=1373)}
BASE = set('op run database source action company currency id date'.split())


def contract(mid,p):
    op=p['op']
    check(op in CASES and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+op)), 'operation')
    expected=CASES[op]
    ids={'id'}
    if op=='factura78':
        ids.add('receipt')
    if expected['model']=='account.payment':
        ids.add('invoice')
    check(set(p)==BASE|set(expected)|ids and all(type(p[k]) is int and 0<p[k]<2**31 for k in ids)
          and all(p[k]==v and type(p[k]) is not bool for k,v in expected.items())
          and type(p['company']) is int and dt.date.fromisoformat(p['date']).isoformat()==p['date'], 'fixture')


def one(s,t,key,value):
    rows=[x for x in s[t] if x[key]==value]
    check(len(rows)==1, 'odbc '+t)
    return rows[0]


def abc(d,p):
    s=d['commercial']
    choice=p['selection']
    check(set(p)==set('action database source company currency run op check selection'.split())
          and choice in ('A','B','C','*') and s['db']==D, 'abc filter')
    order=one(s,'orders','Pedido',57057)
    item=one(s,'items','Articulo',272)
    check(order['Articulo']==272 and order['CantPedida']==5 and order['UltCostoCotizado']==2000
          and item['Clasificacion']=='A','abc source')
    count=int(choice in ('*',item['Clasificacion']))
    return dict(report(d), selection=choice, matches=count,
                detail=f"Pedido 57057 · filtro {choice} · {count} líneas · {5*count} unidades · clase SGA A")


def counter(c,key,seq):
    t={'Recibo':'recibos','Pago':'pagos','Cobro':'cobros'}[key]
    n,=row(c,'SELECT '+key+' FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(n==seq[key] and row(c,'SELECT MAX('+key+') FROM '+t)==(n,), 'stale counter')
    mutate(c,'UPDATE pgconsecutivos SET '+key+'=%s WHERE Llave=0 AND '+key+'=%s',n+1,n)
    return n+1


def previous(c,op):
    return json.loads(row(c,'SELECT receipt FROM '+R+' WHERE op=%s FOR UPDATE',op)[0])


def receive(c,seq):
    check(previous(c,'compra')['native']==57057,'order event')
    n=counter(c,'Recibo',seq)
    check(row(c,"""SELECT p.Procesado+0,d.Articulo,d.CantPedida,d.CantRecibida,d.UltCostoCotizado
              FROM pedidos p JOIN pedidosarticulos d USING(Pedido) WHERE p.Pedido=57057 AND p.Proveedor='ZQ1'
              AND p.Comentario='ERP78OC' AND p.Usuario='ERP78' AND d.PorMayor=1 AND d.Saldada=0 FOR UPDATE""")
              ==(0,272,5,0,2000),'order changed')
    check(row(c,"SELECT COUNT(*) FROM recibos WHERE Pedido=57057 OR (Proveedor='ZQ1' AND Factura='ERP78M')")==(0,), 'duplicate')
    mutate(c,"""INSERT INTO recibos ("""+INS['recibos']+""")
        VALUES (%s,'ZQ1',1,57057,'ERP78OC',NOW(),0.13,1300,1,'ERP78 P00013','ERP78',0,NOW())""",n)
    mutate(c,"""INSERT INTO recibosart ("""+INS['recibosart']+""")
        VALUES (%s,1,272,1,5,2000,2000,'08',0.13,1,1,0,'ERP78',0,NOW())""",n)
    mutate(c,"UPDATE pedidosarticulos SET CantRecibida=5,Saldada=1 WHERE Pedido=57057 AND Articulo=272 AND CantRecibida=0")
    mutate(c,"UPDATE pedidos SET Procesado=1 WHERE Pedido=57057 AND Procesado=0")
    # Keep the receipt cost. Do not infer a repricing/revaluation algorithm from the order.
    mutate(c,"""UPDATE artsservs SET CantDisponible=CantDisponible+5,CantPedida=0,FechaUltCompra=NOW(),
        UltCantComprada=5,UltProveedor='ZQ1' WHERE Articulo=272 AND Clasificacion='A' AND CantPedida=5
        AND CantDisponible=88 AND NumeroUnidades=1 AND Servicio=0 AND Retenido=0 AND PorLote=0""")
    mutate(c,"UPDATE articulosbodegas SET Cant=Cant+5 WHERE Bodega=1 AND Articulo=272 AND Cant=88 AND Deshabilitado=0")
    mutate(c,"""UPDATE articulosproveedor SET CantPedida=0,FechaUltCompra=NOW(),UltCantComprada=5
        WHERE Articulo=272 AND Proveedor='ZQ1' AND CantPedida=5 AND Deshabilitado=0""")
    check(row(c,"SELECT Cant FROM articulosbodegas WHERE Bodega=1 AND Articulo=272")== (93,), 'warehouse')
    return n


def payable(c,balance,debt):
    check(row(c,"""SELECT h.MontoDeudaReal,d.Monto-d.MontoCancelado+d.MontoNotas-d.Retencion,
        d.MontoPagosPend,d.MontoImptoVenta,h.Cerrada+0 FROM cuentaspagar h JOIN cuentaspagardet d
        USING(Proveedor,FacturaPrimaria) WHERE h.Proveedor='ZQ1' AND d.Acreedor='ZQ1'
        AND h.FacturaPrimaria='ERP78M' AND d.Factura='ERP78M' AND d.Actualizada=1 FOR UPDATE""")
          ==(balance,balance,0,1300,int(not balance)),'payable')
    check(row(c,"SELECT MontoDeuda FROM proveedores WHERE Proveedor='ZQ1' FOR UPDATE")==
          row(c,"SELECT SUM(MontoDeudaReal) FROM cuentaspagar WHERE Proveedor='ZQ1'")==
          row(c,"SELECT SUM(Monto-MontoCancelado+MontoNotas-Retencion) FROM cuentaspagardet WHERE Acreedor='ZQ1' AND Actualizada=1")
          ==(debt,), 'supplier total')


def bill(c,p):
    n=previous(c,'recepcion78')['native']
    check(n==p['receipt'] and row(c,"""SELECT a.CantRecibida*a.CostoUnit,h.MontoImptoVenta
        FROM recibos h JOIN recibosart a USING(Recibo) WHERE h.Recibo=%s AND h.Pedido=57057 AND h.Proveedor='ZQ1'
        AND h.Usuario='ERP78' AND h.Bodega=1 AND a.Articulo=272 AND a.Actualizado=1 FOR UPDATE""",n)==(10000,1300),'link')
    mutate(c,"UPDATE recibos SET Factura='ERP78M' WHERE Recibo=%s AND (Factura IS NULL OR Factura='')",n)
    insert(c,'cuentaspagar','ZQ1','ERP78M',p['date'],2,11300,11300,'ERP78 P00013')
    insert(c,'cuentaspagardet','ZQ1','ERP78M','ZQ1','ERP78M',p['date'],11300,1300,30,1,0.13,1,1)
    mutate(c,"UPDATE proveedores SET MontoDeuda=MontoDeuda+11300 WHERE Proveedor='ZQ1' AND MontoDeuda=7000")
    payable(c,11300,18300)
    return 'ERP78M'


def payment(c,p,seq):
    check(previous(c,'factura78')['odoo']==p['invoice'],'vendor invoice')
    n=counter(c,'Pago',seq)
    payable(c,11300,18300)
    insert(c,'pagos',n,'ZQ1','EFEC',p['date'],1,11300,'ERP78M')
    insert(c,'pagosfacturas',n,'ERP78M',11300)
    mutate(c,"UPDATE pagos SET Aplicado=1 WHERE Pago=%s AND Transfer=0 AND Aplicado=0",n)
    mutate(c,"""UPDATE cuentaspagardet SET MontoCancelado=11300,FechaCancelado=%s
        WHERE Acreedor='ZQ1' AND Factura='ERP78M' AND MontoCancelado=0""",p['date'])
    mutate(c,"UPDATE cuentaspagar SET MontoDeudaReal=0,Cerrada=1 WHERE Proveedor='ZQ1' AND FacturaPrimaria='ERP78M' AND Cerrada=0")
    mutate(c,"UPDATE proveedores SET MontoDeuda=MontoDeuda-11300,FechaUltPago=%s WHERE Proveedor='ZQ1' AND MontoDeuda=18300",p['date'])
    payable(c,0,7000)
    check(row(c,"SELECT Monto FROM pagosfacturas WHERE Pago=%s AND Factura='ERP78M'",n)==(11300,),'allocation')
    return n


def collect(c,p,seq):
    n=counter(c,'Cobro',seq)
    code,f,amount=p['code'],p['native'],p['amount']
    debt={'T26OD':11831,'T261A':12794}[code]
    check(row(c,"SELECT MontoDeuda FROM clientes WHERE Cliente=%s FOR UPDATE",code)==(debt,), 'customer debt')
    paid=2373-p['before']
    check(row(c,"""SELECT f.MontoCancelado,d.MontoCancelado FROM facturas f JOIN facturasformapago d USING(Factura)
        WHERE f.Factura=%s AND f.Cliente=%s AND f.PedidoCliente=%s AND f.Usuario='ERP78' AND f.Anulada=0 AND f.EnUso=0
        AND f.FechaVenta IS NOT NULL AND f.Impresiones=1 AND f.MontoTotal=2373 AND f.MontoNotas=0 AND f.MontoCobrosPend=0
        AND f.TipoCredito=30 AND d.Cuota=1 AND d.MontoCuota=2373 FOR UPDATE""",f,code,p['ref'])==(paid,paid),'credit')
    mutate(c,"INSERT INTO cobros ("+INS['cobros']+") VALUES (%s,%s,NOW(),NOW(),1,%s,%s,'ERP78',0,NOW())",
           n,code,amount,'ODOO '+p['ref'])
    mutate(c,"INSERT INTO cobrosdocumentos ("+INS['cobrosdocumentos']+") VALUES (%s,'E','EFEC','Efectivo',1,%s)",n,amount)
    mutate(c,"INSERT INTO cobrosfacturas ("+INS['cobrosfacturas']+") VALUES (%s,%s,%s)",n,f,amount)
    check(row(c,"""SELECT SUM(d.MontoCancelado) FROM cobros h JOIN cobrosfacturas d USING(Cobro)
        WHERE d.Factura=%s AND h.Cliente=%s AND h.PreimpresoAnulado=0 AND h.FechaImpresion IS NOT NULL""",f,code)
          ==(paid+amount,), 'receipt allocation')
    day=None if p['balance'] else p['date']
    mutate(c,"UPDATE facturas SET MontoCancelado=MontoCancelado+%s,FechaCancelado=%s WHERE Factura=%s AND MontoCancelado=%s",amount,day,f,paid)
    mutate(c,"UPDATE facturasformapago SET MontoCancelado=MontoCancelado+%s,FechaCancel=%s WHERE Factura=%s AND Cuota=1 AND MontoCancelado=%s",amount,day,f,paid)
    mutate(c,"UPDATE clientes SET MontoDeuda=MontoDeuda-%s,FechaUltPago=%s WHERE Cliente=%s AND MontoDeuda=%s",amount,p['date'],code,debt)
    check(row(c,"""SELECT SUM(MontoTotal-MontoCancelado+MontoNotas) FROM facturas WHERE Cliente=%s
        AND Anulada=0 AND Impresiones>0 AND FechaVenta IS NOT NULL""",code)==(debt-amount,),'debt ledger')
    return n


def session():
    return pymysql.connect(user=USER,password=KEY.read_text(),database=D,host='127.0.0.1',
                           autocommit=False,read_timeout=10,write_timeout=5)


def scope(c):
    check(row(c,'SELECT DATABASE(),CURRENT_USER()')==('pruebas_sgadata',USER+'@127.0.0.1'), 'writer')
    c.execute('SHOW GRANTS FOR CURRENT_USER()')
    grants(c.fetchall(),TABLES,INS,EDIT)
    c.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION'")
    c.execute("SET SESSION innodb_lock_wait_timeout=3")


def process(c,m,observed):
    op=validate(m)
    p,mid,s=m['payload'],m['message_id'],observed['commercial']
    check(s['db']==D and op in CASES,'copy')
    digest=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
    saved=c.fetchone()
    if saved:
        check(saved[0]==digest,'changed event')
        return json.loads(saved[1])
    check(abs(time.time()-observed['utc'])<60 and row(c,'SELECT CURDATE()')[0].isoformat()==p['date'],'stale')
    seq=s['seq'][0]
    if op=='recepcion78':
        native=receive(c,seq)
    elif op=='factura78':
        native=bill(c,p)
    else:
        check(row(c,"SELECT Banco FROM bancos WHERE Banco='EFEC'")==('EFEC',),'cash')
        native=payment(c,p,seq) if op=='pago78' else collect(c,p,seq)
    data=dict(odoo=p['id'],native=native,utc=int(time.time()))
    mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,op,digest,json.dumps(data))
    return data


def apply_event(m,observed):
    with session() as db,db.cursor() as c:
        scope(c)
        result=process(c,m,observed)
        db.commit()
        return result


def confirm(p,r,s):
    op,n=p['op'],r['native']
    check(s['db']==D and p['id']==r['odoo'],'receipt')
    out=dict(native=n)
    if op=='recepcion78':
        item=one(s,'items','Articulo',272)
        order=one(s,'orders','Pedido',57057)
        check(s['seq'][0]['Recibo']>=n and item['CantDisponible']==p['stock'] and item['CantPedida']==0
              and order['procesado'] and order['CantRecibida']==order['CantPedida']==5,'receipt stock')
        return dict(out,stock=93,detail=f'Ingreso {n} · 57057 recibido · 000272 · 88 + 5 = 93')
    if op in ('factura78','pago78'):
        bill=one(s,'bills','Factura','ERP78M')
        check(bill['Monto']==11300 and bill['saldo']==p['balance'] and bill['MontoPagosPend']==0
              and bill['MontoCancelado']==11300-p['balance'] and one(s,'bills','Factura','ERP78S')['saldo']==7000,'vendor')
        if op=='pago78':
            pay=one(s,'payments','Pago',n)
            check(pay['aplicado'] and not pay['transferencia'] and pay['Monto']==p['amount'],'supplier payment')
        debt=sum(x['saldo'] for x in s['bills'])
        label=f"ZQ1 · {n} · ERP78M ₡11.300"
    else:
        sale=one(s,'sales','Factura',p['native'])
        rec=one(s,'receipts','Cobro',n)
        debt=one(s,'customers','Cliente',p['code'])['MontoDeuda']
        check(rec['Cliente']==sale['Cliente']==p['code'] and rec['impreso'] and rec['MontoTotal']==p['amount']
              and sale['MontoTotal']-sale['MontoCancelado']==p['balance']
              and debt=={'T26OD':9831,'T261A':11794}[p['code']], 'customer')
        label=f"{p['code']} · cobro {n} · factura {p['native']} · ₡{p['amount']:,.2f}"
    return dict(out,balance=p['balance'],debt=debt,
                detail=label+f" · saldo ₡{p['balance']:,.2f} · deuda ₡{debt:,.2f}")
