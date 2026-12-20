"""One positive stock.move = one Movimientos varios line on test warehouse 1."""
import datetime as dt
import hashlib
import json
import time
import uuid
from decimal import Decimal

from intercambio import APP, check, validate
from documentos import row, mutate
from pos78 import D, R, scope, session


def snapshot(cfg, p):
    from retorno import reader
    keys = p['keys']
    check(set(p) == set('action database source company currency run op check keys'.split())
          and type(keys) is list and 1 <= len(keys) <= 100
          and all(type(k) is int and 0 < k < 2**31 for k in keys)
          and keys == sorted(set(keys)), 'keys')
    if p['check']=='price78':
        with reader(cfg) as src:
            rows = src.rows("""SELECT a.Articulo k,
                a.CantDisponible*a.NumeroUnidades+a.CantDisponibleDet qty,
                a.CantFacturada*a.NumeroUnidades+a.CantFacturadaDet held,
                b.Cant*a.NumeroUnidades+b.CantDet wh
                FROM artsservs a JOIN articulosbodegas b ON b.Articulo=a.Articulo AND b.Bodega=1
                WHERE a.Articulo IN %s AND a.Retenido=0 AND b.Deshabilitado=0 AND a.Servicio=0
                AND a.Combo=0 AND a.PorLote=0 AND a.NumeroUnidades IN (1,100)
                AND a.CantDisponibleDet BETWEEN 0 AND a.NumeroUnidades-1
                AND a.CantFacturadaDet BETWEEN 0 AND a.NumeroUnidades-1
                AND b.CantDet BETWEEN 0 AND a.NumeroUnidades-1 ORDER BY a.Articulo""", (tuple(keys),))
        return dict(detail='Disponibilidad de bodega 1',verified=True,stock=rows,captured=int(time.time()))
    with reader(cfg) as src:
        rows = src.rows("""SELECT a.Articulo k,a.CantDisponible qty,a.CantFacturada held,b.Cant wh
            FROM artsservs a JOIN articulosbodegas b ON b.Articulo=a.Articulo AND b.Bodega=1
            WHERE a.Articulo IN %s AND a.Retenido=0 AND b.Deshabilitado=0 AND a.Servicio=0
            AND a.Combo=0 AND a.PorLote=0 AND a.NumeroUnidades=1 AND a.CantDisponibleDet=0
            AND b.CantDet=0 ORDER BY a.Articulo""", (tuple(keys),))
    return dict(detail='Disponibilidad de bodega 1 · %d artículos' % len(rows),
                verified=True, stock=rows, captured=int(time.time()))


def contract(mid, p):
    check(set(p) == set('action database source company currency run op model id article delta warehouse'.split())
          and p['model']=='stock.move' and all(type(p[k]) is int for k in ('id','article','delta','warehouse','company'))
          and 0 < p['id'] <= 999999 and 0 < p['article'] < 2**31 and 1 <= p['delta'] <= 999
          and p['warehouse']==1 and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/M%06d' % p['id'])), 'movement')


def insert(c, p):
    k, q, ref = p['article'], p['delta'], 'M%06d' % p['id']
    prev, = row(c, 'SELECT Ajuste FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(prev > 0 and row(c,'SELECT MAX(Consec) FROM articulosfisicoaju')==(prev,), 'sequence')
    old, held, cost, detail = row(c, """SELECT CantDisponible,CantFacturada,CostoUnit,CostoUnitDet
        FROM artsservs WHERE Articulo=%s AND Retenido=0 AND Servicio=0 AND Combo=0 AND PorLote=0
        AND NumeroUnidades=1 AND CantDisponibleDet=0 FOR UPDATE""", k)
    check(old >= held >= 0 and cost > 0 and row(c,"""SELECT Cant FROM articulosbodegas
        WHERE Articulo=%s AND Bodega=1 AND Deshabilitado=0 AND CantDet=0 FOR UPDATE""", k)==(old,), 'warehouse')
    now, = row(c,'SELECT NOW()')
    check(now.date()==dt.datetime.now(dt.timezone(dt.timedelta(hours=-6))).date(),'clock')
    n = prev+1
    mutate(c,'UPDATE pgconsecutivos SET Ajuste=Ajuste+1 WHERE Llave=0 AND Ajuste=%s',prev)
    mutate(c,"""INSERT INTO articulosfisicoaju
        (Articulo,Bodega,Fecha,Consec,Referencia,Ajuste,Consumo,CantAjuste,CantAjusteDet,Costo,
         CostoDet,VariacionCosto,SegContable,Descripcion,Usuario,Estacion,FechaActualizacion)
         VALUES (%s,1,%s,%s,%s,1,0,%s,0,%s,%s,%s,0,%s,'ERP78',1,%s)""",
         k,now.date(),n,ref,q,cost,detail,Decimal(str(cost))*q,
         '(Ant.: %d.00, Digit.: %d.00) ODOO PRUEBAS %s +%d' % (old,old+q,ref,q),now)
    mutate(c,'UPDATE artsservs SET CantDisponible=CantDisponible+%s WHERE Articulo=%s AND CantDisponible=%s',q,k,old)
    mutate(c,'UPDATE articulosbodegas SET Cant=Cant+%s WHERE Articulo=%s AND Bodega=1 AND Cant=%s',q,k,old)
    check(row(c,"""SELECT a.CantDisponible,b.Cant,a.CantFacturada FROM artsservs a
        JOIN articulosbodegas b USING(Articulo) WHERE a.Articulo=%s AND b.Bodega=1""",k)==(old+q,old+q,held),'after')
    return dict(ref=ref, native=n, article=k, delta=q, before=old, after=old+q, held=held)


def apply_event(m, observed):
    check(validate(m)=='entrada78' and observed['commercial']['db']==D and
          observed['account']['db']=='pruebas_sgacontadata' and abs(time.time()-observed['utc'])<60,'scope')
    p,mid=m['payload'],m['message_id']
    key=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    with session() as db:
        with db.cursor() as c:
            scope(c)
            check(c.erp78_movements,'privileges')
            c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
            saved=c.fetchone()
            if saved:
                check(saved[0]==key,'changed replay')
                db.rollback()
                return json.loads(saved[1])
            result=insert(c,p)
            mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,result['ref'],key,json.dumps(result))
        db.commit()
    return result


def confirm(p, r, s):
    check(s['db']==D and r['after']==r['before']+p['delta'] and r['article']==p['article']
          and r['ref']=='M%06d' % p['id'],'receipt')
    with session() as db, db.cursor() as c:
        scope(c)
        check(row(c,"""SELECT Consec,CantAjuste FROM articulosfisicoaju
             WHERE Articulo=%s AND Bodega=1 AND Consec=%s AND Referencia=%s AND Usuario='ERP78'
             AND Ajuste=1 AND Consumo=0 AND CantAjusteDet=0 AND ABS(VariacionCosto-Costo*CantAjuste)<0.0001""",
             p['article'],r['native'],r['ref'])==(r['native'],p['delta']),'confirmation')
    return dict(entrada78=r,native=r['native'],
                detail='Movimiento %(native)s · art. %(article)s · +%(delta)s · %(before)s → %(after)s' % r)
