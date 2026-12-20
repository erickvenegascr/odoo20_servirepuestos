"""Allowlisted, deterministic ERP78 test events. A receipt commits in the SAME transaction."""
import hashlib
import json
import re
import time
import pymysql
from intercambio import check, validate
from preparar import CFG, D, W, R, INSERTS, UPDATES, TABLES


def grants(rows, tables=TABLES, inserts=INSERTS, updates=UPDATES):
    seen=set()
    for (line,) in rows:
        check('GRANT OPTION' not in line and ' TO ' in line,'grant')
        head=line.split(' TO ')[0].replace(chr(96),'')
        if head=='GRANT USAGE ON *.*':
            continue
        if head=='GRANT SELECT, INSERT ON '+R:
            seen.add(R)
            continue
        perms,scope=head.split(' ON ')
        schema,t=scope.split('.')
        check(schema==D and t in tables and perms.startswith('GRANT SELECT'),'table')
        seen.add(t)
        rest=perms[len('GRANT SELECT'):]
        for verb,allowed in [('INSERT',inserts),('UPDATE',updates)]:
            if t in allowed:
                m=re.match(', '+verb+r' \(([A-Za-z0-9_, ]+)\)',rest)
                check(m and set(m[1].replace(' ','').split(','))==set(allowed[t].split(',')),'columns')
                rest=rest[m.end():]
        check(not rest,'extra privilege')
    check(seen==tables|{R},'missing privileges')


def row(c,q,*args):
    c.execute(q,args)
    check(c.rowcount==1,'one row')
    return c.fetchone()


def mutate(c,q,*args):
    c.execute(q,args)
    check(c.rowcount==1,'affected rows')


def insert(c,t,*args):
    cols=INSERTS[t]
    audit=cols.endswith('Usuario,Estacion,FechaActualizacion')
    check(len(args)+3*int(audit)==len(cols.split(',')),'field count')
    sql='INSERT INTO '+t+' ('+cols+') VALUES ('+','.join(['%s']*len(args))
    mutate(c,sql+(",'ERP78',0,NOW()" if audit else '')+')',*args)


def sequence(c,column,table,previous):
    check((column,table) in [('Pedido','pedidos'),('Factura','facturas'),('Pago','pagos')],'counter')
    n,=row(c,'SELECT '+column+' FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(n==previous and row(c,'SELECT MAX('+column+') FROM '+table)==(n,),'counter drift')
    mutate(c,'UPDATE pgconsecutivos SET '+column+'=%s WHERE Llave=0 AND '+column+'=%s',n+1,n)
    return n+1


def contract(p):
    op=p['op']
    expected={
        'cliente':('res.partner','T26OD',dict(name='ERP78 CLIENTE ODOO',seller='044',days=30)),
        'compra':('purchase.order','ZQ1',dict(ref='ERP78OC',article=272,quantity=5,unit=2000,total=11300,abc='A')),
        'previa_rt':('account.move','T26OD',dict(ref='ERP78RT',article=272,quantity=1,days=30,net=2100,tax=273,total=2373)),
        'venta':('account.move','T26OD',dict(ref='ERP78V',article=272,quantity=1,days=30,net=2100,tax=273,total=2373,balance=2373)),
        'servicio':('account.move','ZQ1',dict(ref='ERP78S',article=None,quantity=1,days=30,net=10000,tax=1300,total=11300,balance=11300)),
        'pago':('account.payment','ZQ1',dict(ref='ERP78S',before=11300,amount=4300,balance=7000)),
    }
    check(op in expected,'op')
    model,code,values=expected[op]
    check(p['model']==model and p['code']==code and all(p[k]==v and type(p[k]) is not bool for k,v in values.items()),'data')
    if op=='compra':
        check(p['selection'] in ('*','A'),'ABC')
    if op=='previa_rt':
        check(p.get('draft') is True,'draft')
    if op in ('venta','previa_rt','servicio'):
        check(p['net']*13==p['tax']*100 and p['net']+p['tax']==p['total'],'tax')


def create(c,p,seq):
    op=p['op']
    code=p['code']
    if code=='ZQ1':
        vendor,debt=row(c,"SELECT ProveedorNomb,MontoDeuda FROM proveedores WHERE Proveedor='ZQ1' FOR UPDATE")
        check(vendor=='E2E261219 PROVEEDOR','vendor')
    if op=='cliente':
        check(row(c,"SELECT Activo+0 FROM vendedores WHERE Vendedor='044'")== (1,),'seller')
        insert(c,'clientes',code,p['name'],p['days'],'D',20000,p['date'])
        insert(c,'clientesformapago',code,p['days'],1,1)
        insert(c,'clientesvendedores',code,p['seller'],1)
        check(row(c,"SELECT ClienteNomb,MontoDeuda,Vendedor,Dias FROM clientes JOIN clientesvendedores USING(Cliente) JOIN clientesformapago USING(Cliente) WHERE Cliente=%s",code)==(p['name'],0,p['seller'],30),'customer')
        return code
    if op=='compra':
        n=sequence(c,'Pedido','pedidos',seq['Pedido'])
        item=p['article']
        q=p['quantity']
        abc,before=row(c,"SELECT Clasificacion,CantPedida FROM artsservs WHERE Articulo=%s AND Retenido=0 AND Trabajado<>0 AND Servicio=0 FOR UPDATE",item)
        check(abc==p['abc'] and before==0,'order precondition')
        priority,=row(c,"SELECT MAX(Prioridad) FROM articulosproveedor WHERE Articulo=%s",item)
        check(priority==1,'priority')
        insert(c,'articulosproveedor',item,code,priority+1)
        insert(c,'pedidos',n,code,p['date'],3,p['ref'])
        insert(c,'pedidosarticulos',n,1,item,q,p['unit'])
        mutate(c,"UPDATE artsservs SET CantPedida=CantPedida+%s WHERE Articulo=%s",q,item)
        mutate(c,"UPDATE articulosproveedor SET CantPedida=CantPedida+%s WHERE Articulo=%s AND Proveedor=%s AND Deshabilitado=0",q,item,code)
        check(row(c,"SELECT a.CantPedida,v.CantPedida,d.CantPedida,d.UltCostoCotizado FROM pedidos p JOIN pedidosarticulos d USING(Pedido) JOIN artsservs a USING(Articulo) JOIN articulosproveedor v USING(Articulo,Proveedor) WHERE p.Pedido=%s",n)==(before+q,q,q,p['unit']),'order')
        return n
    if op=='servicio':
        check(debt==0 and row(c,"SELECT COUNT(*) FROM cuentaspagardet WHERE Acreedor=%s",code)==(0,),'vendor changed')
        ref,total=p['ref'],p['total']
        insert(c,'cuentaspagar',code,ref,p['date'],2,total,total,'ERP78 SERVICIO DE PRUEBA')
        insert(c,'cuentaspagardet',code,ref,code,ref,p['date'],total,p['tax'],p['days'],1,0.13,1,1)
        mutate(c,"UPDATE proveedores SET MontoDeuda=MontoDeuda+%s WHERE Proveedor=%s AND MontoDeuda=0",total,code)
        check(row(c,"SELECT h.MontoDeudaReal,d.Monto-d.MontoCancelado+d.MontoNotas-d.Retencion,d.MontoImptoVenta,v.MontoDeuda FROM cuentaspagardet d JOIN cuentaspagar h USING(Proveedor,FacturaPrimaria) JOIN proveedores v USING(Proveedor) WHERE d.Acreedor=%s AND d.Factura=%s AND d.Actualizada=1",code,ref)==(total,total,p['tax'],total),'debt')
        return ref
    if op=='pago':
        ref,value=p['ref'],p['amount']
        prev=json.loads(row(c,"SELECT receipt FROM "+R+" WHERE op='servicio' FOR UPDATE")[0])
        check(prev['odoo']==p['invoice'] and prev['native']==ref and debt==p['before'],'original')
        check(row(c,"SELECT Monto-MontoCancelado+MontoNotas-Retencion,MontoPagosPend FROM cuentaspagardet WHERE Acreedor=%s AND Factura=%s FOR UPDATE",code,ref)==(debt,0),'payable changed')
        check(row(c,"SELECT Banco FROM bancos WHERE Banco='EFEC'")==('EFEC',),'cash')
        n=sequence(c,'Pago','pagos',seq['Pago'])
        insert(c,'pagos',n,code,'EFEC',p['date'],1,value,ref)
        insert(c,'pagosfacturas',n,ref,value)
        mutate(c,"UPDATE cuentaspagardet SET MontoPagosPend=MontoPagosPend+%s WHERE Acreedor=%s AND Factura=%s AND MontoPagosPend=0",value,code,ref)
        check(row(c,"SELECT a.Monto,b.Monto,a.Aplicado+0,a.Transfer+0 FROM pagos a JOIN pagosfacturas b USING(Pago) WHERE a.Pago=%s AND b.Factura=%s",n,ref)==(value,value,0,0),'allocation')
        return n
    if op in ('venta','previa_rt'):
        n=sequence(c,'Factura','facturas',seq['Factura'])
        customer,seller,credit,debt=row(c,"SELECT ClienteNomb,Vendedor,TipoCredito,MontoDeuda FROM clientes JOIN clientesvendedores USING(Cliente) WHERE Cliente=%s FOR UPDATE",code)
        expected_debt=2000 if op=='previa_rt' else 0
        check((customer,seller,credit,debt)==('ERP78 CLIENTE ODOO','044',30,expected_debt),'customer')
        if op=='previa_rt':
            check(row(c,"SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s",code,p['ref'])==(0,),'duplicate')
            check(row(c,"SELECT MontoTotal,MontoCancelado FROM facturas WHERE Cliente=%s AND Factura=1864115 AND Anulada=0",code)==(2373,373),'original debt')
        item=p['article']
        name,cost,rate,stock,reserved=row(c,"SELECT ArticuloNomb,CostoUnit,IVA,CantDisponible,CantFacturada FROM artsservs WHERE Articulo=%s AND Retenido=0 FOR UPDATE",item)
        check(rate==0.13 and stock-reserved>=1 and row(c,"SELECT Cant FROM articulosbodegas WHERE Articulo=%s AND Bodega=1",item)[0]>=1,'stock')
        insert(c,'facturas',n,0,code,customer,seller,p['date'],p['ref'],credit,rate,p['ref'],p['net'],p['tax'],p['total'])
        insert(c,'facturasdet',n,1,item,1,p['quantity'],name,rate,cost,p['net'])
        insert(c,'facturasformapago',n,credit,1,1)
        mutate(c,"UPDATE artsservs SET CantFacturada=CantFacturada+%s WHERE Articulo=%s",p['quantity'],item)
        check(row(c,"SELECT f.MontoTotal,f.FechaVenta,f.Impresiones,f.DigitalEnviaCliente+0,f.DigitalConsec,d.PrecioUnit,d.CantVendida FROM facturas f JOIN facturasdet d USING(Factura) WHERE f.Factura=%s",n)==(p['total'],None,0,0,0,p['net'],1),'prefactura')
        check(row(c,"SELECT CantDisponible,CantFacturada FROM artsservs WHERE Articulo=%s",item)==(stock,reserved+1),'reservation')
        return n
    raise ValueError('unsupported')


def apply_event(m,observed):
    op=validate(m)
    p=m['payload']
    contract(p)
    mid=m['message_id']
    fingerprint=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    with pymysql.connect(user=W,password=CFG.read_text(),host='127.0.0.1',database=D,charset='utf8',
                         read_timeout=10,write_timeout=5,autocommit=False) as db:
        with db.cursor() as c:
            check(row(c,'SELECT DATABASE(),CURRENT_USER()')==(D,W+'@127.0.0.1'),'writer')
            c.execute('SHOW GRANTS FOR CURRENT_USER()')
            grants(c.fetchall())
            c.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION'")
            c.execute('SET SESSION innodb_lock_wait_timeout=3')
            c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
            saved=c.fetchone()
            if saved:
                check(saved[0]==fingerprint,'changed event')
                db.rollback()
                return json.loads(saved[1])
            check(abs(time.time()-observed['utc'])<60,'snapshot')
            native=create(c,p,observed['commercial']['seq'][0])
            receipt=dict(odoo=p['id'],native=native,utc=int(time.time()))
            mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,op,fingerprint,json.dumps(receipt))
        db.commit()
        return receipt


def confirm(p,receipt,s):
    op=p['op']
    n=receipt['native']
    def find(table,key,val):
        rows=[x for x in s[table] if x[key]==val]
        check(len(rows)==1,'missing or duplicate')
        return rows[0]
    opened=False
    if op=='cliente':
        x=find('customers','Cliente',n)
        check(x['TipoCredito']==30 and x['MontoDeuda']==0,'customer readback')
        text='Cliente '+n+' confirmado por ODBC'
    elif op=='compra':
        x=find('orders','Pedido',n)
        check((x['Articulo'],x['CantPedida'],x['CantRecibida'],x['UltCostoCotizado'])==(272,5,0,2000),'order readback')
        text=f'Pedido {n} · clase A · 5 unidades · sin recepción'
    elif op=='servicio':
        x=find('bills','Factura',n)
        check(x['Monto']==x['saldo']==p['balance'] and x['MontoPagosPend']==0,'balance')
        opened=True
        text='Servicio ERP78S · deuda confirmada ₡11.300'
    elif op=='pago':
        x=find('payments','Pago',n)
        d=find('bills','Factura',p['ref'])
        check(x['Monto']==p['amount']==d['MontoPagosPend'] and not x['transferencia'] and not x['aplicado']
              and d['saldo']==p['before'] and d['saldo']-d['MontoPagosPend']==p['balance'],'payment readback')
        text=f'Pago {n} · ₡4.300 sin aplicar · saldo SGA ₡11.300 · Odoo ₡7.000'
    else:
        check(op in ('venta','previa_rt'),'unexpected')
        x=find('sales','Factura',n)
        check(x['Cliente']==p['code'] and x['PedidoCliente']==p['ref'] and x['MontoTotal']==p['total']
              and not any(x[k] for k in ['vendida','anulada','Impresiones','MontoCancelado']),'sale readback')
        text=f'Prefactura {n} · ₡2.373 · sin aplicar · abono bloqueado'
    return dict(detail=text,open=opened,native=n)
