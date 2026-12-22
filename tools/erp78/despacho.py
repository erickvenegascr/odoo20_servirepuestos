"""Counter sales in ERP78: warehouse detail only, never a second stock issue."""
from documentos import row, mutate
from intercambio import check
from preparar import D

INSERT = {
    'facturasbodegas': 'Factura,Bodega,FechaDespacho,FechaEntregado,Usuario,Estacion,FechaActualizacion',
    'facturasbodegasdet': 'Factura,PorMayor,Articulo,Consec,Bodega,Cant',
}


def expected_lines(p):
    items = ([(i[0], i[1]) for i in p['items']] if 'items' in p
             else [(p['article'], p['quantity'])])
    check(p['op'] == 'pos78' and p['box'] in (1, 2) and 1 <= len(items) <= 20 and
          all(type(k) is int and type(q) is int and k > 0 and q > 0 for k, q in items)
          and len({k for k, _ in items}) == len(items), 'dispatch lines')
    return sorted(items)


def documents(c, f):
    c.execute("""SELECT Bodega,FechaDespacho,FechaEntregado,Usuario,Estacion,Anulado+0
                 FROM facturasbodegas WHERE Factura=%s ORDER BY Bodega FOR UPDATE""", (f,))
    headers = list(c.fetchall())
    c.execute("""SELECT Articulo,PorMayor+0,Consec,Bodega,Cant FROM facturasbodegasdet
                 WHERE Factura=%s ORDER BY Articulo,PorMayor,Consec,Bodega FOR UPDATE""", (f,))
    return headers, list(c.fetchall())


def record(c, p, result, *, repair=False, verify=False):
    """Caller owns the invoice transaction. Only an exact repeat is harmless."""
    f = result['native']
    check(c.erp78_dispatch and D == 'pruebas_sgadata' and p['native'] == f
          and type(f) is int and f > 0 and p['ref'] == result['ref'], 'dispatch scope')
    items = expected_lines(p)
    when, box, ref, number = row(c, """SELECT FechaVenta,Estacion,PedidoCliente,Preimpresos
        FROM facturas WHERE Factura=%s AND Usuario='ERP78' AND Estacion IN (1,2)
        AND Impresiones=1 AND Anulada=0 AND FacturaMadre IS NULL AND DigitalConsec=0
        AND DigitalClave IS NULL AND DigitalEnviaCliente=0 FOR UPDATE""", f)
    check(when and (box, ref, number) == (p['box'], p['ref'], result['number']), 'dispatch origin')
    c.execute("""SELECT Articulo,PorMayor+0,Consec,CantVendida,Servicio+0,Bodega
                 FROM facturasdet WHERE Factura=%s ORDER BY Articulo,PorMayor,Consec FOR UPDATE""", (f,))
    check(list(c.fetchall()) == [(k,1,1,q,0,None) for k,q in items], 'dispatch mismatch')
    # Single warehouse, immediate counter delivery. No picking approval or carrier inferred.
    expected = ([(1, when, when, 'ERP78', box, 0)], [(k,1,1,1,q) for k,q in items])
    before = documents(c, f)
    if verify or before != ([], []):
        check((verify or repair) and before == expected, 'dispatch conflict')
        return False
    mutate(c, 'INSERT INTO facturasbodegas ('+INSERT['facturasbodegas']+
           ") VALUES (%s,1,%s,%s,'ERP78',%s,NOW())", f, when, when, box)
    for k,q in items:
        mutate(c, 'INSERT INTO facturasbodegasdet ('+INSERT['facturasbodegasdet']+
               ') VALUES (%s,1,%s,1,1,%s)', f, k, q)
    check(documents(c, f) == expected, 'warehouse readback')
    return True


def attach(c, p, result):
    check(record(c, p, result), 'new warehouse dispatch')
    items = expected_lines(p)
    result['dispatch'] = dict(warehouse=1, lines=len(items), units=sum(q for _, q in items))
