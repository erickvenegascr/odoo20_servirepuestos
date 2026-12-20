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
    check(set(p) == set('action database source company currency run op date model id uuid ref box code seller article quantity net tax total balance days'.split()), 'fields')
    for k in 'company id box article quantity net tax total balance days'.split():
        check(type(p[k]) is int, 'integer')
    b, days = p['box'], p['days']
    check(b in BOX and days in SERIES and p['model']=='pos.order' and p['id']>0
          and str(uuid.UUID(p['uuid']))==p['uuid'] and p['code']==BOX[b][0]
          and p['ref']=='POS78'+SERIES[days][0][0]+str(b)
          and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+p['ref'])), 'POS scope')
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
    mutate(c,'UPDATE pgconsecutivos SET Factura=Factura+1,Cobro=Cobro+%s WHERE Llave=0',int(not days))
    mutate(c,'UPDATE pgestaciones SET '+col+'=%s WHERE Estacion=4 AND '+col+'=%s',prev+1,prev)
    return dict(odoo=p['id'], uuid=p['uuid'], box=box, ref=p['ref'], code=p['code'], kind=kind,
                total=p['total'], balance=p['balance'], sequence=prev+1, number=prefix+str(prev+1).zfill(10),
                native=f+1,receipt=0 if days else r+1)


def create(c, p, s):
    code, box, days = p['code'], p['box'], p['days']
    ref, paid = p['ref'], p['total']-p['balance']
    check(row(c,'SELECT CURRENT_DATE()')[0]==dt.date.fromisoformat(p['date']), 'day')
    result = allocate(c,p,s['seq'][0])
    f, r = result['native'], result['receipt']
    name,credit,limit,before = row(c,"""SELECT ClienteNomb,TipoCredito,LimiteCredito,MontoDeuda
        FROM clientes WHERE Cliente=%s FOR UPDATE""",code)
    check(name==BOX[box][1] and credit==30 and before+p['balance']<=limit and before==debt(c,code)
          and row(c,'SELECT Vendedor FROM clientesvendedores WHERE Cliente=%s',code)==('044',)
          and row(c,'SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s',code,ref)==(0,),
          'customer')
    item,cost,iva,qty,reserved = row(c,"""SELECT ArticuloNomb,CostoUnit,IVA,CantDisponible,CantFacturada
        FROM artsservs WHERE Articulo=272 AND Retenido=0 FOR UPDATE""")
    check(iva==0.13 and qty-reserved>=1 and row(c,"""SELECT Cant FROM articulosbodegas
        WHERE Articulo=272 AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""")== (qty,), 'stock')
    now, = row(c,'SELECT NOW()')
    def add(table, *args):
        check(len(args)==len(ADD[table].split(',')),'columns '+table)
        mutate(c,'INSERT INTO '+table+' ('+ADD[table]+') VALUES ('+','.join(['%s']*len(args))+')',*args)
    audit = ('ERP78',box,now)
    # One internal issue in the test ledger. Never populate the electronic submission fields.
    add('facturas',f,0,code,name,'044',now,ref,days,iva,ref,2100,273,2373,*audit,
        now,1,1,result['number'],paid,0.36 if days else 0,'504003',None if days else now)
    add('facturasdet',f,1,272,1,1,item,iva,cost,2100,'08')
    add('facturasformapago',f,days or 1,1,1,*audit,2373,2373,paid)
    add('pgdocumentospreimp',result['kind'],f,result['sequence'],0,1,result['number'],now,2373,2100,*audit)
    if r:
        add('cobros',r,code,now,now,1,paid,ref,*audit)
        add('cobrosdocumentos',r,'E','EFEC','Efectivo',1,paid)
        add('cobrosfacturas',r,f,paid)
    mutate(c,'UPDATE articulosbodegas SET Cant=Cant-1,FechaUltVenta=NOW() WHERE Articulo=272 AND Bodega=1')
    mutate(c,'UPDATE artsservs SET CantDisponible=CantDisponible-1,FechaUltVenta=NOW() WHERE Articulo=272')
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
    check(validate(m)=='pos78' and observed['commercial']['db']==D and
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
            result=create(c,p,observed['commercial'])
            mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,p['ref'],key,json.dumps(result))
        db.commit()
        print('POS SQL commit ms',p['ref'],round((time.monotonic()-start)*1000),flush=True)
        return result


def confirm(p,r,s):
    sale = [x for x in s['sales'] if x['Factura']==r['native']]
    check(len(sale)==1 and sale[0]['vendida'] and not sale[0]['anulada'] and sale[0]['Impresiones']==1
          and sale[0]['Cliente']==p['code'] and sale[0]['PedidoCliente']==p['ref']
          and sale[0]['MontoTotal']==p['total'] and sale[0]['MontoCancelado']==p['total']-p['balance'], 'odbc sale')
    if r['receipt']:
        check(any(x['Cliente']==p['code'] and x['Cobro']==r['receipt'] and x['impreso']
                  and x['MontoTotal']==p['total'] for x in s['receipts']), 'odbc receipt')
    check(any(x['Cliente']==p['code'] and x['MontoDeuda']==r['debt'] for x in s['customers']), 'odbc debt')
    return dict(pos78=r, native=r['native'], detail=f"{p['ref']} · {r['kind']} {r['sequence']} · saldo {p['balance']}")

