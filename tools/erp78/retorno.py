"""Read-only numbering preflight and change-only commercial projection."""
import ctypes
import hashlib
import json
import os
import select
import time
from contextlib import contextmanager

from intercambio import APP, BASE, DB, SRC, check, current, identity


@contextmanager
def reader(cfg):
    from tools.stage1_gateway import CatalogSource, assert_copy_grants, COMMERCIAL
    with CatalogSource(cfg['source']) as src:
        with src.connection.cursor() as c:
            c.execute('SHOW GRANTS FOR CURRENT_USER()')
            assert_copy_grants(c.fetchall())
        check(src.rows('SELECT DATABASE() db')[0]['db']==COMMERCIAL=='pruebas_sgadata','scope')
        yield src


def numbers(src):
    # Authoritative station value vs history. MAX is diagnostic, never an allocator.
    r=src.rows("""SELECT a.UltNumFacturaElec FEL,a.UltNumTiqueteElec TEL,
        a.UltNumNotaCredElec NCE,a.UltNumNotaDebElec NDE,a.UltNumNotaCompra NOC
        FROM pgestaciones e JOIN pgestaciones a ON a.Estacion=e.EstacFactura
        WHERE e.Estacion=15 AND e.Terminal=1 AND a.Estacion=4 AND a.Terminal=1
        AND e.EstacNotaVenta=a.Estacion AND e.EstacNotaCompra=a.Estacion
        AND a.EstacFactura IS NULL AND a.EstacNotaVenta IS NULL AND a.EstacNotaCompra IS NULL""")
    check(len(r)==1,'station ownership')
    result={}
    for kind,number in r[0].items():
        last=src.rows("""SELECT Preimpreso num FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
            WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1 ORDER BY Preimpreso DESC LIMIT 1""",(kind,))
        check(len(last)==1 and type(number) is int and number>=0,'series')
        footprint=src.rows("""SELECT Preimpreso n, COUNT(*) qty FROM pgdocumentospreimp
            FORCE INDEX (Preimpreso) WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1
            AND Preimpreso BETWEEN %s AND %s GROUP BY Preimpreso""",(kind,number,number+1))
        seen={x['n']:x['qty'] for x in footprint}
        result[kind]=[number,last[0]['num'],seen.get(number,0),seen.get(number+1,0)]
    return result


def balance_status(total,paid,due):
    return 'cancelada' if due==0 else ('parcial' if paid else 'abierta')


def sales_details(src, sales):
    # Bound all three reads to the synthetic parties, never expose the electronic key.
    lines=src.rows("""SELECT f.Factura number,d.Articulo code,d.CantVendida qty,d.PrecioUnit price
        FROM facturas f JOIN facturasdet d USING(Factura)
        WHERE f.Cliente IN ('T261A','T261B','T26OD') ORDER BY f.Factura,d.Consec LIMIT 401""")
    prints=src.rows("""SELECT f.Factura number,p.TipoDocumento kind,p.Serie serie,p.Terminal terminal,
        p.Preimpreso num FROM facturas f JOIN pgdocumentospreimp p ON p.Documento=f.Factura
        WHERE f.Cliente IN ('T261A','T261B','T26OD') AND p.TipoDocumento IN ('FAC','FEL','TEL')
        AND p.Anulado=0 ORDER BY f.Factura LIMIT 21""")
    result={r['number']:dict(number=r['number'],seller=r['seller'],days=r['days'],base=r['base'],
                tax=r['tax'],paid=r['paid'],notes=r['notes'],lines=[],print=None) for r in sales}
    for x in lines:
        check(x['code'] in (272,1749),'item')
        result[x['number']]['lines'].append([x['code'],x['qty'],x['price']])
    for x in prints:
        item=result[x['number']]
        check(item['print'] is None,'ambiguous print')
        item['print']=[x['kind'],x['serie'],x['terminal'],x['num']]
    check(all(1<=len(x['lines'])<=20 and x['seller'] in ('034','044') for x in result.values()),'details')
    return list(result.values())


def project(d,cfg):
    s=d['commercial']
    docs=[]
    with reader(cfg) as src:
        series=numbers(src)
        sale_rows=src.rows("""SELECT f.Cliente code,f.Factura number,f.PedidoCliente ref,
             f.MontoTotal total,f.MontoCancelado paid,f.MontoTotal-f.MontoCancelado+f.MontoNotas due,
             f.Vendedor seller,f.TipoCredito days,f.SubtotalGravable base,f.MontoImptoVenta tax,
             f.MontoNotas notes,f.Impresiones copies,f.FechaVenta IS NOT NULL sold,f.Anulada+0 voided
             FROM facturas f WHERE Cliente IN ('T261A','T261B','T26OD') ORDER BY Factura LIMIT 21""")
        check(len(sale_rows)==len(s['sales'])<21,'sales')
        for x,y in zip(s['sales'],sale_rows):
            check([x[k] for k in ('Cliente','Factura','PedidoCliente','MontoTotal','MontoCancelado',
                  'Impresiones','vendida','anulada')]==[y[k] for k in ('code','number','ref','total',
                  'paid','copies','sold','voided')],'inconsistent reads')
            sold=y['sold'] and y['copies'] and not y['voided']
            status=('anulada' if y['voided'] else balance_status(y['total'],y['paid'],y['due'])
                    if sold else 'prefactura')
            docs.append(['venta',y['number'],y['code'],status,y['total'],y['due'] if sold else None,
                         'Odoo' if y['number']==1864115 and y['ref']=='ERP78V' else 'SGA',y['ref']])
        details=sales_details(src,sale_rows)
        for x in s['bills']:
            docs.append(['compra',x['Factura'],'ZQ1',balance_status(x['Monto'],x['MontoCancelado'],x['saldo']),
                         x['Monto'],x['saldo'],'Odoo' if x['Factura']=='ERP78S' else 'SGA','ERP78S'])
        for x in s['orders']:
            check(x['Articulo']==272,'item')
            state='recibido' if x['CantRecibida']==x['CantPedida'] else 'parcial' if x['CantRecibida'] else 'pendiente'
            docs.append(['pedido',x['Pedido'],'ZQ1',state,x['CantPedida'],None,
                         'Odoo' if x['Pedido']==57057 else 'SGA','ERP78OC' if x['Pedido']==57057 else ''])
        for x in s['receipts']:
            docs.append(['cobro',x['Cobro'],x['Cliente'],'aplicado' if x['impreso'] else 'registrado',
                         x['MontoTotal'],None,'Odoo' if x['Cobro']==737361 else 'SGA',
                         'ERP78V' if x['Cobro']==737361 else ''])
        for x in s['payments']:
            docs.append(['pago',x['Pago'],'ZQ1','aplicado' if x['aplicado'] else 'registrado',
                         x['Monto'],None,'Odoo' if x['Pago']==28358 else 'SGA',
                         'ERP78S' if x['Pago']==28358 else ''])
    return dict(docs=docs,series=series,sales=details)


def send(cfg,d,last):
    from tools.stage1_gateway import CatalogOdoo
    data=project(d,cfg)
    digest=hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    if digest==last:
        return last
    client=CatalogOdoo(cfg['odoo'],timeout=(5,10))
    try:
        identity(cfg,client.call('catalog_info'))
        check(abs(time.time()-d['utc'])<60,'stale')
        result=client.session.post('https://'+DB+'.dev.odoo.com/sga_gateway/api/v1/erp78/estado',
                headers={'Authorization':'Bearer '+client.token,'X-Odoo-Database':DB},
                json=dict(data,application=APP,source=SRC,utc=d['utc']),timeout=(5,10),allow_redirects=False)
        check(result.status_code==200 and result.json()==dict(application=APP,digest=digest),'projection')
        print('mirror confirmed',len(data['docs']),'documents',d['utc'],flush=True)
        return digest
    finally:
        client.close()


def follow(cfg,stop):
    # Inotify on the local, atomically replaced, HMAC-verified observation.
    libc=ctypes.CDLL(None,use_errno=True)
    fd=libc.inotify_init1(os.O_CLOEXEC|os.O_NONBLOCK)
    if fd<0:
        raise OSError('watch')
    try:
        check(libc.inotify_add_watch(fd,os.fsencode(BASE),0x80|0x400)>=0,'watch source')
        seen=None
        while not stop.is_set():
            try:
                seen=send(cfg,current(),seen)
            except Exception as exc:
                print('mirror delayed',type(exc).__name__,flush=True)
            while not stop.is_set():
                if select.select([fd],[],[],1)[0]:
                    os.read(fd,65536)
                    break
    finally:
        os.close(fd)
