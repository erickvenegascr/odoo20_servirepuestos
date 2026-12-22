"""Pinned ERP78 POS batch. Only inserts missing warehouse pairs. Never replay invoices."""
import hashlib
import json
from collections import Counter

from aviso import fresh
from despacho import attach, record
from documentos import row
from intercambio import check
from pos78 import D, R, session, scope

FIRST, LAST = 1864133, 1864455
# SHA-256 of all completed Odoo WH/Stock -> customer lines in sessions 10 and 11.
ODOO = '1298ec4d4273b11f01817d69a92a411a327dbd72e54e4a9ec9a8e415629366a4'


def digest(rows):
    return hashlib.sha256(json.dumps(rows, default=str, separators=(',', ':')).encode()).hexdigest()


def query(c, sql, *params):
    c.execute(sql, params)
    return list(c.fetchall())


def controls(c, keys):
    stock = query(c, """SELECT a.Articulo,a.CantDisponible,a.CantFacturada,b.Cant,
        a.CantDisponibleDet,a.CantFacturadaDet,b.CantDet,a.NumeroUnidades
        FROM artsservs a JOIN articulosbodegas b USING(Articulo)
        WHERE b.Bodega=1 AND a.Articulo IN %s ORDER BY a.Articulo""", keys)
    check(len(stock)==527 and all(r[4:]==(0,0,0,1) for r in stock), 'stock scope')
    documents = query(c, """SELECT Factura,Estacion,FechaVenta,MontoTotal,MontoCancelado,
          MontoNotas,MontoImptoVenta,Preimpresos,Impresiones,DigitalConsec,PGTS
          FROM facturas WHERE Factura BETWEEN %s AND %s ORDER BY Factura""", FIRST, LAST)
    col = query(c, """SELECT Cobro,Factura,MontoCancelado FROM cobrosfacturas
          WHERE Factura BETWEEN %s AND %s ORDER BY Cobro,Factura""", FIRST, LAST)
    seq = [row(c,'SELECT Factura,Cobro,Ajuste,NotaVenta FROM pgconsecutivos WHERE Llave=0'),
           row(c,'SELECT UltNumFacturaElec,UltNumTiqueteElec,UltNumNotaCredElec FROM pgestaciones WHERE Estacion=4')]
    return dict(inventory=digest(stock), physical=digest([[k,q] for k,q,*_ in stock]),
                invoices=digest(documents), collections=digest(col), sequences=digest(seq),
                qty=sum(r[1] for r in stock), held=sum(r[2] for r in stock),
                warehouse=sum(r[3] for r in stock))


def prepare(c):
    rows = query(c, """SELECT f.Factura,f.Estacion,f.Observaciones,f.PedidoCliente,
                  f.Preimpresos,f.MontoTotal,r.receipt,s.receipt
           FROM facturas f JOIN """+R+""" r ON r.op=f.PedidoCliente
           JOIN """+R+""" s ON s.op=CONCAT('SO',f.PedidoCliente)
           WHERE f.Factura BETWEEN %s AND %s AND f.Usuario='ERP78'
           ORDER BY f.Factura FOR UPDATE""",FIRST,LAST)
    check([i[0] for i in rows]==list(range(FIRST,LAST+1)) and
          Counter(i[1] for i in rows)=={1:162,2:161} and sum(i[5] for i in rows)==5169002, 'batch')
    jobs, lines, sources = [], [], set()
    for f,box,tag,ref,number,total,r,s in rows:
        invoice, order = json.loads(r), json.loads(s)
        orig=invoice['original']
        check(1837313<=orig<=1838347 and orig not in sources and tag=='D261002-'+str(orig)
              and invoice['number']==number and order['status']=='prefactura'
              and all((v['native'],v['original'],v['ref'],v['box'],v['total'])==(f,orig,ref,box,total)
                      for v in [invoice,order]), 'receipt')
        sources.add(orig)
        payload=dict(op='pos78',box=box,native=f,ref=ref,items=order['items'])
        lines.extend((number,i[0],i[1]) for i in payload['items'])
        jobs.append((payload, invoice))
    check(len(lines)==619 and sum(i[2] for i in lines)==808 and digest(sorted(lines))==ODOO, 'delivery fingerprint')
    keys=tuple(sorted({i[1] for i in lines}))
    check(len(keys)==527, 'articles')
    return jobs, keys


def check_all(c, jobs):
    for p,r in jobs:
        record(c,p,r,verify=True)
    exact = query(c, """SELECT f.Preimpresos,b.Articulo,b.Cant FROM facturasbodegasdet b
        JOIN facturas f ON f.Factura=b.Factura WHERE b.Factura BETWEEN %s AND %s ORDER BY
        f.Preimpresos,b.Articulo,b.Cant""", FIRST,LAST)
    check(digest(exact)==ODOO, 'warehouse fingerprint')
    return digest(exact)


def run(mode):
    check(mode in ('probe','commit','verify') and D=='pruebas_sgadata'
          and R=='pruebas_e2e_261219.erp78_receipt', 'scope')
    o=fresh()
    check(o['commercial']['db']==D and o['account']['db']=='pruebas_sgacontadata', 'ODBC')
    with session() as db, db.cursor() as c:
        scope(c)
        check(c.erp78_dispatch, 'permissions')
        try:
            jobs, keys=prepare(c)
            before=controls(c,keys)
            print('BEFORE',json.dumps(before,sort_keys=True))
            created=0
            for p, r in jobs:
                if mode=='probe':
                    # Actual automatic POS function on the complete set, always rolled back.
                    attach(c,p,r)
                    created+=1
                elif mode=='commit':
                    created+=int(record(c,p,r,repair=True))
            proof=check_all(c,jobs)
            check(controls(c,keys)==before, 'stock or money changed')
            if mode=='commit':
                db.commit()
            else:
                db.rollback()
        except Exception:
            db.rollback()
            raise
    with session() as db, db.cursor() as c:
        scope(c)
        check(controls(c,keys)==before, 'external comparison')
        if mode=='probe':
            for table in ('facturasbodegas','facturasbodegasdet'):
                check(row(c,'SELECT COUNT(*) FROM '+table+' WHERE Factura BETWEEN %s AND %s',
                          FIRST,LAST)==(0,), 'rollback')
        else:
            check(check_all(c,jobs)==proof,'durability')
        db.rollback()
    print('VERIFIED',mode,'inserted',created,'unchanged',before['inventory'],'warehouse',proof)
