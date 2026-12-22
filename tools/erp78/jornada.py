"""Bounded, read-only replay, independent of receipt and numbering writers."""
from datetime import date, timedelta
import json
from intercambio import check

PAGE = 650
SAMPLES = (1750376, 1766058, 1793700, 1863389)
BASE = set("action database source company currency run op check".split())


def roster(src, kind, cursor):
    if kind == 'clientes':
        check(isinstance(cursor, str) and len(cursor) <= 5, 'client cursor')
        rows = src.rows("""SELECT Cliente k,TRIM(ClienteNomb) n,TipoCredito days,ROUND(Exento,5) ex
            FROM clientes WHERE Cliente>%s ORDER BY Cliente LIMIT 650""", (cursor,))
    else:
        check(kind == 'articulos' and type(cursor) is int and cursor >= 0, 'item cursor')
        rows = src.rows("""SELECT Articulo k,TRIM(ArticuloNomb) n,TipoIVA t,ROUND(IVA,5) i,
            Exento+0 e,Retenido+0 h,PorLote+0 l,Combo+0 b,Servicio+0 s
            FROM artsservs WHERE Articulo>%s ORDER BY Articulo LIMIT 650""", (cursor,))
    return dict(rows=rows, more=len(rows)==PAGE, detail=f'{kind} · {len(rows)}')


def snapshot(src, day):
    start = date.fromisoformat(day)
    check(date(2026,1,1) <= start < date(2026,12,19) and str(start)==day, 'history')
    with src.connection.cursor() as c:
        c.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
    docs = src.rows("""SELECT f.Factura f,f.Preimpresos num,f.Cliente cli,f.Vendedor vend,
        f.Estacion caja,f.TipoCredito days,f.Anulada+0 voided,f.TipoCambio fx,
        f.SubtotalGravable+f.SubtotalExento-f.DesctoGravable-f.DesctoExento base,
        f.MontoImptoVenta tax,f.Interes interest_crc,f.MontoTotal total,
        f.MontoCancelado paid,f.MontoNotas notes,ROUND(f.PorcExento,5) ex,
        IF(f.PorcExento>0,c.TipoExonera,NULL) auth,
        IF(f.PorcExento>0 AND LENGTH(TRIM(c.NumExonera))>0 AND LENGTH(TRIM(c.InstitExonera))>0
           AND c.FechaExonera IS NOT NULL,1,0) has_auth
        FROM facturas f LEFT JOIN clientes c ON c.Cliente=f.Cliente
        WHERE f.FechaVenta>=%s AND f.FechaVenta<%s ORDER BY f.Factura LIMIT 801""",
        (start, start+timedelta(days=1)))
    check(0<len(docs)<=800, 'day size')
    index = {r['f']:r for r in docs}
    ids = tuple(index)
    for r in docs:
        r.update(lines=[], receipts=[], adjustments=[])
    for r in src.rows("""SELECT Factura f,Articulo k,CantVendida q,PrecioUnit u,ROUND(DesctoAplicado,6) d,
            TipoIVA t,ROUND(IVA,6) i,ROUND(Exonera,6) x,Exento+0 e
            FROM facturasdet WHERE Factura IN %s ORDER BY Factura,Articulo,Consec LIMIT 5001""",(ids,)):
        index[r.pop('f')]['lines'].append(list(r.values()))
    for r in src.rows("""SELECT Factura f,Cobro k,MontoCancelado v FROM cobrosfacturas
                  WHERE Factura IN %s ORDER BY Factura,Cobro LIMIT 5001""",(ids,)):
        index[r['f']]['receipts'].append([r['k'],r['v']])
    for r in src.rows("""SELECT Factura f,NotaVenta k,TipoNota t,MontoTotal v,MontoImptoVenta iva
                  FROM notasventa WHERE Factura IN %s AND Anulada=0 ORDER BY Factura,NotaVenta LIMIT 5001""",(ids,)):
        index[r['f']]['adjustments'].append([r['k'],r['t'],r['v'],r['iva']])
    for key in ('lines','receipts','adjustments'):
        check(sum(len(r[key]) for r in docs)<=5000, 'too many records')
    for r in docs:
        check(r['num'] is None or (len(r['num'])==20 and r['num'].isdigit()), 'number')
    tests=src.rows("""SELECT d.Factura f, f.Anulada+0 voided,d.TipoIVA t,ROUND(d.IVA,5) i,
              d.PrecioUnit u,d.CantVendida q,ROUND(d.DesctoAplicado,6) d,f.MontoImptoVenta tax
              FROM facturasdet d JOIN facturas f USING(Factura)
              WHERE d.Factura IN %s ORDER BY d.Factura,d.Articulo""",(SAMPLES,))
    return dict(day=day,docs=docs,tests=tests,detail=f'{day} · {len(docs)} documentos')


def read_batch(cfg, p):
    from retorno import reader
    with reader(cfg) as src:
        if p['check']=='ventas_dia':
            check(set(p)==BASE|{'day'},'day contract')
            result=snapshot(src,p['day'])
        else:
            check(set(p)==BASE|{'cursor','batch'},'directory contract')
            result=roster(src,p['check'],p['cursor'])
    # Decimal columns are monetary, never turn them into text or round to whole CRC.
    result=json.loads(json.dumps(result,default=float,allow_nan=False))
    check(len(json.dumps(result).encode())<250000,'result size')
    return dict(result,verified=True)
