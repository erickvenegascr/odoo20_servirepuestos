"""Four POS fixtures. Never allocate outside the isolated test ledger."""
import datetime as dt
import hashlib
import json
import time
import uuid

import pymysql
from intercambio import APP, check, validate
from documentos import row, mutate, grants
from provisionar_pos import D, R, FILE, USER, ADD, EDIT, ONLY

BOX = {1: ('T26OD', 'ERP78 CLIENTE ODOO'), 2: ('T261A', 'E2E261219 CLIENTE A')}
SERIES = {0: ('TEL', 'UltNumTiqueteElec', '0010000104'), 30: ('FEL', 'UltNumFacturaElec', '0010000101')}


def contract(mid, p):
    pre = p['op']=='so78'
    extra = set() if pre else {'uuid','origin','native'}
    check(set(p) == set('action database source company currency run op date model id order ref box code seller article quantity net tax total balance days'.split()) | extra, 'fields')
    check(isinstance(p['order'],str) and 0<len(p['order'])<=30 and p['order'].isprintable(), 'order')
    if not pre:
        check(str(uuid.UUID(p['uuid']))==p['uuid'] and type(p['native']) is int
              and type(p['origin']) is int and min(p['native'],p['origin'])>0, 'link')
    for k in 'company id box article quantity net tax total balance days'.split():
        check(type(p[k]) is int, 'integer')
    b, days = p['box'], p['days']
    check(b in BOX and days in SERIES and p['model']==('sale.order' if pre else 'pos.order') and p['id']>0
          and p['code']==BOX[b][0]
          and p['ref']=='POS78'+SERIES[days][0][0]+str(b)
          and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+('SO' if pre else '')+p['ref'])), 'POS scope')
    check((p['seller'],p['article'],p['quantity'],p['net'],p['tax'],p['total'],p['balance'])
          == ('044',272,1,2100,273,2373,2373 if days else 0),'amounts')


def session():
    return pymysql.connect(host='127.0.0.1',user=USER,password=FILE.read_text(),database=D,
        charset='utf8',read_timeout=8,write_timeout=5,connect_timeout=3,autocommit=False)


def scope(c):
    check(row(c,'SELECT DATABASE(),CURRENT_USER()')==(D,USER+'@127.0.0.1'),'writer')
    c.execute('SHOW GRANTS FOR CURRENT_USER()')
    grants(c.fetchall(), ONLY, ADD, EDIT)
    c.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION'")
    c.execute('SET SESSION innodb_lock_wait_timeout=3')


def debt(c, code):
    return row(c, """SELECT SUM(MontoTotal-MontoCancelado+MontoNotas) FROM facturas
                WHERE Cliente=%s AND Anulada=0 AND Impresiones>0""",code)[0]


def allocate(c, p, seq):
    box, days = p['box'], p['days']
    kind, col, prefix = SERIES[days]
    f, r = row(c,'SELECT Factura,Cobro FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check((f,r)==(seq['Factura'],seq['Cobro']) and row(c,'SELECT MAX(Factura) FROM facturas')==(f,),
          'internal counters')
    check(row(c, """SELECT EstacFactura,EstacFacturaCont,Terminal FROM pgestaciones
          WHERE Estacion=%s FOR UPDATE""",box)==(4,4,1),'station')
    prev, = row(c,'SELECT '+col+''' FROM pgestaciones WHERE Estacion=4 AND Terminal=1
                AND EstacFactura IS NULL AND EstacFacturaCont IS NULL FOR UPDATE''')
    check(0<prev<9999999999, 'range')
    c.execute("""SELECT Preimpreso FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
          WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1 AND Preimpreso BETWEEN %s AND %s
          ORDER BY Preimpreso LIMIT 2 FOR UPDATE""",(kind,prev,prev+1))
    check(list(c.fetchall())==[(prev,)], 'series drift')
    if not days:
        check(row(c,'SELECT MAX(Cobro) FROM cobros')==(r,), 'receipt counter')
    if not days:
        mutate(c,'UPDATE pgconsecutivos SET Cobro=Cobro+1 WHERE Llave=0')
    mutate(c,'UPDATE pgestaciones SET '+col+'=%s WHERE Estacion=4 AND '+col+'=%s',prev+1,prev)
    return dict(odoo=p['id'], uuid=p['uuid'], box=box, ref=p['ref'], code=p['code'], kind=kind,
                total=p['total'], balance=p['balance'], sequence=prev+1, number=prefix+str(prev+1).zfill(10),
                native=p["native"],receipt=0 if days else r+1)


def add(c, table, *args):
    check(len(args)==len(ADD[table].split(',')),'columns '+table)
    mutate(c,'INSERT INTO '+table+' ('+ADD[table]+') VALUES ('+','.join(['%s']*len(args))+')',*args)


def reserve(c,p,s):
    code, box, days = p['code'], p['box'], p['days']
    seq=s['seq'][0]
    prev, = row(c,'SELECT Factura FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(prev==seq['Factura'] and row(c,'SELECT MAX(Factura) FROM facturas')==(prev,), 'internal')
    name,credit,limit,before = row(c,"""SELECT ClienteNomb,TipoCredito,LimiteCredito,MontoDeuda
        FROM clientes WHERE Cliente=%s FOR UPDATE""",code)
    check(name==BOX[box][1] and credit==30 and before+p['balance']<=limit and before==debt(c,code)
          and row(c,'SELECT Vendedor FROM clientesvendedores WHERE Cliente=%s',code)==('044',)
          and row(c,'SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s',code,p['ref'])==(0,),
          'customer')
    item,cost,iva,qty,reserved = row(c,"""SELECT ArticuloNomb,CostoUnit,IVA,CantDisponible,CantFacturada
        FROM artsservs WHERE Articulo=272 AND Retenido=0 FOR UPDATE""")
    check(iva==0.13 and qty-reserved>=1 and row(c,"""SELECT Cant FROM articulosbodegas
        WHERE Articulo=272 AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""")== (qty,), 'stock')
    f=prev+1
    now,=row(c,'SELECT NOW()')
    check(now.date()==dt.date.fromisoformat(p['date']), 'order day')
    audit=('ERP78',box,now)
    mutate(c,'UPDATE pgconsecutivos SET Factura=%s WHERE Llave=0 AND Factura=%s',f,prev)
    add(c,'facturas',f,0,code,name,'044',now,p['ref'],days,iva,p['order'],2100,273,2373,*audit,
        None,0,1,None,0,0.36 if days else 0,'504003',None)
    add(c,'facturasdet',f,1,272,1,1,item,iva,cost,2100,'08')
    add(c,'facturasformapago',f,days or 1,1,1,*audit,0,0,0)
    mutate(c,'UPDATE artsservs SET CantFacturada=CantFacturada+1 WHERE Articulo=272')
    check(row(c,'SELECT FechaVenta,Impresiones,Preimpresos,DigitalConsec FROM facturas WHERE Factura=%s',f)
          ==(None,0,None,0),'pre')
    return dict(odoo=p['id'],order=p['order'],native=f,code=code,ref=p['ref'],total=2373,
                status='prefactura',debt=int(before))


def create(c, p, s):
    code, box, days = p['code'], p['box'], p['days']
    ref, paid = p['ref'], p['total']-p['balance']
    check(row(c,'SELECT CURRENT_DATE()')[0]==dt.date.fromisoformat(p['date']), 'day')
    saved, = row(c,'SELECT receipt FROM '+R+' WHERE op=%s FOR UPDATE','SO'+ref)
    so=json.loads(saved)
    check((so['native'],so['odoo'],so['order'],so['code'],so['ref'],so['status'])==
          (p['native'],p['origin'],p['order'],code,ref,'prefactura'), 'origin')
    result = allocate(c,p,s['seq'][0])
    f, r = result['native'], result['receipt']
    name,credit,limit,before = row(c,"""SELECT ClienteNomb,TipoCredito,LimiteCredito,MontoDeuda
        FROM clientes WHERE Cliente=%s FOR UPDATE""",code)
    check(name==BOX[box][1] and credit==30 and before+p['balance']<=limit and before==debt(c,code)
          and row(c,'SELECT Vendedor FROM clientesvendedores WHERE Cliente=%s',code)==('044',)
          and row(c,'SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s',code,ref)==(1,),
          'customer')
    item,cost,iva,qty,reserved = row(c,"""SELECT ArticuloNomb,CostoUnit,IVA,CantDisponible,CantFacturada
        FROM artsservs WHERE Articulo=272 AND Retenido=0 FOR UPDATE""")
    check(iva==0.13 and qty>=reserved>=1 and row(c,"""SELECT Cant FROM articulosbodegas
        WHERE Articulo=272 AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""")== (qty,), 'stock')
    now, = row(c,'SELECT NOW()')
    audit = ('ERP78',box,now)
    check(row(c,"""SELECT Cliente,PedidoCliente,Observaciones,Estacion,TipoCredito FROM facturas
        WHERE Factura=%s AND Usuario='ERP78' AND Anulada=0 AND FechaVenta IS NULL AND Impresiones=0
        AND Vendedor='044' AND Preimpresos IS NULL AND MontoTotal=2373 AND MontoCancelado=0
        AND MontoImptoVenta=273 AND SubtotalGravable=2100 AND MontoNotas=0 AND EnUso=0 AND DigitalConsec=0
        AND DigitalClave IS NULL AND DigitalEnviaCliente=0 FOR UPDATE""",f)==(code,ref,p['order'],box,days),'pending')
    check(row(c,'SELECT Articulo,CantVendida,PrecioUnit,TipoIVA FROM facturasdet WHERE Factura=%s FOR UPDATE',f)
          ==(272,1,2100,'08'), 'pending line')
    check(row(c,"""SELECT COUNT(*) FROM pgdocumentospreimp FORCE INDEX(PRIMARY)
          WHERE TipoDocumento IN ('FAC','FEL','TEL') AND Documento=%s""",f)==(0,), 'existing preprint')
    mutate(c,"""UPDATE facturas SET FechaVenta=NOW(),Impresiones=1,Preimpresos=%s,
          MontoCancelado=%s,FechaCancelado=%s,FechaActualizacion=NOW()
          WHERE Factura=%s AND Impresiones=0 AND FechaVenta IS NULL""",result['number'],paid,None if days else now,f)
    mutate(c,"""UPDATE facturasformapago SET MontoCuota=2373,MontoPrincipal=2373,MontoCancelado=%s
          WHERE Factura=%s AND Cuota=1 AND Dias=%s AND MontoCuota=0 AND MontoPrincipal=0 AND MontoCancelado=0""",
          paid,f,days or 1)
    add(c,'pgdocumentospreimp',result['kind'],f,result['sequence'],0,1,result['number'],now,2373,2100,*audit)
    if r:
        add(c,'cobros',r,code,now,now,1,paid,ref,*audit)
        add(c,'cobrosdocumentos',r,'E','EFEC','Efectivo',1,paid)
        add(c,'cobrosfacturas',r,f,paid)
    mutate(c,'UPDATE articulosbodegas SET Cant=Cant-1,FechaUltVenta=NOW() WHERE Articulo=272 AND Bodega=1')
    mutate(c,'UPDATE artsservs SET CantDisponible=CantDisponible-1,CantFacturada=CantFacturada-1,FechaUltVenta=NOW() WHERE Articulo=272')
    after = debt(c,code)
    check(after==before+p['balance'], 'balance')
    mutate(c,"""UPDATE clientes SET MontoDeuda=%s,FechaUltVenta=NOW(),
                FechaUltPago=IF(%s,NOW(),FechaUltPago) WHERE Cliente=%s AND MontoDeuda=%s""",
           after, int(bool(r)),code,before)
    check(row(c,"""SELECT MontoTotal,MontoCancelado,DigitalConsec,DigitalEnviaCliente+0,
          DigitalClave IS NULL,DigitalEmail IS NULL,Preimpresos FROM facturas WHERE Factura=%s""",f)
          ==(2373,paid,0,0,1,1,result['number']),'neutrality')
    check(row(c,"""SELECT Documento,Clave FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
          WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1 AND Preimpreso=%s""",
          result['kind'],result['sequence'])==(f,result['number']), 'uniqueness')
    result.update(debt=int(after),stock=int(qty)-1)
    return result


def apply_event(m,observed):
    check(validate(m) in ('pos78','so78') and observed['commercial']['db']==D and
          observed['account']['db']=='pruebas_sgacontadata' and abs(time.time()-observed['utc'])<60,'scope')
    p,mid=m['payload'],m['message_id']
    key=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    start=time.monotonic()
    with session() as db:
        with db.cursor() as c:
            scope(c)
            c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
            saved=c.fetchone()
            if saved:
                check(saved[0]==key,'changed replay')
                db.rollback()
                return json.loads(saved[1])
            pre = p['op']=='so78'
            result=(reserve if pre else create)(c,p,observed['commercial'])
            mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,('SO' if pre else '')+p['ref'],key,json.dumps(result))
        db.commit()
        print('POS SQL commit ms',p['ref'],round((time.monotonic()-start)*1000),flush=True)
        return result


def confirm(p,r,s):
    sale = [x for x in s['sales'] if x['Factura']==r['native']]
    if p.get('op')=='so78':
        check(len(sale)==1 and not sale[0]['vendida'] and not sale[0]['Impresiones']
              and not sale[0]['anulada'] and sale[0]['Cliente']==p['code'] and sale[0]['PedidoCliente']==p['ref']
              and sale[0]['MontoTotal']==p['total'] and not sale[0]['MontoCancelado'], 'odbc pending')
        return dict(so78=r, native=r['native'], detail=f"{p['order']} · prefactura {r['native']}")
    check(len(sale)==1 and sale[0]['vendida'] and not sale[0]['anulada'] and sale[0]['Impresiones']==1
          and sale[0]['Cliente']==p['code'] and sale[0]['PedidoCliente']==p['ref']
          and sale[0]['MontoTotal']==p['total'] and sale[0]['MontoCancelado']==p['total']-p['balance'], 'odbc sale')
    if r['receipt']:
        check(any(x['Cliente']==p['code'] and x['Cobro']==r['receipt'] and x['impreso']
                  and x['MontoTotal']==p['total'] for x in s['receipts']), 'odbc receipt')
    check(any(x['Cliente']==p['code'] and x['MontoDeuda']==r['debt'] for x in s['customers']), 'odbc debt')
    return dict(pos78=r, native=r['native'], detail=f"{p['ref']} · {r['kind']} {r['sequence']} · saldo {p['balance']}")

