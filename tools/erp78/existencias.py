"""Only read quantities from the pinned test copy; publish keys, never writes."""
import json
import time
import uuid

from intercambio import APP, DB, SRC, check
from jornada import BASE

PAGE = 240
COLUMNS = """SELECT a.Articulo k, a.CantDisponible q,a.CantFacturada h,b.Cant w,
 a.CantDisponibleDet qd,a.CantFacturadaDet hd,b.CantDet wd,a.NumeroUnidades u,
 a.Retenido+0 blocked,a.Servicio+0 s,a.Combo+0 b,a.PorLote+0 l,b.Deshabilitado+0 off_wh,
 a.Trabajado+0 active,TRIM(a.ArticuloNomb) n,a.TipoIVA t,ROUND(a.IVA,5) i,a.Exento+0 e,
 a.PrecioCotiz price,a.CostoUnit cost FROM artsservs a LEFT JOIN articulosbodegas b
 ON b.Articulo=a.Articulo AND b.Bodega=1 WHERE """


def stock_page(cfg, p):
    from retorno import reader
    if set(p) == BASE | {'batch','cursor'}:
        cursor = p['cursor']
        check(type(cursor) is int and 0 <= cursor < 2**31
              and str(uuid.UUID(p['batch'])) == p['batch'], 'stock cursor')
        query, params = 'a.Articulo>%s ORDER BY a.Articulo LIMIT 241', (cursor,)
    else:
        check(set(p) == BASE | {'keys'}, 'stock contract')
        keys = p['keys']
        check(type(keys) is list and 1 <= len(keys) <= PAGE and
              all(type(k) is int and 0 < k < 2**31 for k in keys)
              and keys == sorted(set(keys)), 'stock keys')
        query, params = 'a.Articulo IN %s ORDER BY a.Articulo', (tuple(keys),)
    with reader(cfg) as src:
        items = src.rows(COLUMNS + query, params)
    data = json.dumps(items[:PAGE], default=float, allow_nan=False)
    check(len(data.encode()) < 245000, 'mirror size')
    return dict(verified=True, more=len(items)>PAGE, rows=json.loads(data),
                captured=int(time.time()), detail='SGA · existencias de pruebas')


def publish_changes(client, ids):
    """Only committed, still-unconfirmed events. Retry uses the same durable ids."""
    from cola78 import connect
    with connect() as (_, c):
        c.execute("SELECT id, entity FROM erp78_outbox WHERE id IN %s AND done=0 AND topic='qty78' ORDER BY id",
                  (tuple(ids),))
        changes = list(c.fetchall())
    for start in range(0, len(changes), PAGE):
        group = changes[start:start+PAGE]
        keys = sorted({k for _, k in group})
        payload = dict(application=APP, database=DB, source=SRC, keys=keys,
                       events=[n for n,_ in group], utc=int(time.time()))
        reply = client.session.post('https://'+DB+'.dev.odoo.com/sga_gateway/api/v1/erp78/inventory',
            headers={'Authorization':'Bearer '+client.token, 'X-Odoo-Database':DB},
            json=payload, timeout=(5,12), allow_redirects=False)
        check(reply.status_code==200 and reply.json()==dict(application=APP, events=payload['events']),
              'stock invalidation')
        print('stock invalidation confirmed',len(group),len(keys),flush=True)
    return len(changes)
