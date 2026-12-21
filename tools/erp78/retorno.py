"""Read-only numbering preflight and change-only commercial projection."""
import hashlib
import json
import os
import select
import time
from contextlib import contextmanager

from intercambio import APP, BASE, DB, SRC, check, identity
from aviso import CHANGE, changed, watch, fresh
from cola78 import latest, waiting, acknowledge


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
    # Use the full leading key. A join on Documento alone scanned years of history.
    ids=tuple(x['number'] for x in sales)
    prints=src.rows("""SELECT Documento number,TipoDocumento kind,Serie serie,Terminal terminal,
        Preimpreso num FROM pgdocumentospreimp FORCE INDEX (PRIMARY)
        WHERE TipoDocumento IN ('FAC','FEL','TEL') AND Documento IN %s AND Anulado=0
        ORDER BY Documento LIMIT 21""",(ids,)) if ids else []
    result={r['number']:dict(number=r['number'],seller=r['seller'],days=r['days'],base=r['base'],
                tax=r['tax'],paid=r['paid'],notes=r['notes'],lines=[],print=None) for r in sales}
    for x in lines:
        check(type(x['code']) is int and 0<x['code']<2**31,'item')
        result[x['number']]['lines'].append([x['code'],x['qty'],x['price']])
    for x in prints:
        item=result[x['number']]
        check(item['print'] is None,'ambiguous print')
        item['print']=[x['kind'],x['serie'],x['terminal'],x['num']]
    for row in sales:
        item=result[row['number']]
        # Access commits an empty header while the operator is entering items.
        # Never classify a paid, voided, printed or posted document as an empty header.
        if not item['lines'] and not item['print'] and row.get('author')==0 and all(
                row[k] in (0,None) for k in ('copies','sold','voided','total','paid','notes','tax','base')):
            del result[row['number']]
            continue
        check(1<=len(item['lines'])<=20 and isinstance(item['seller'],str) and 0<len(item['seller'])<=5 and item['seller'].isprintable(),'details')
    return list(result.values())


def project(d,cfg):
    s=d['commercial']
    docs=[]
    with reader(cfg) as src:
        series=numbers(src)
        sale_rows=src.rows("""SELECT f.Cliente code,f.Factura number,f.PedidoCliente ref,
             f.MontoTotal total,f.MontoCancelado paid,f.MontoTotal-f.MontoCancelado+f.MontoNotas due,
             f.Vendedor seller,f.TipoCredito days,(f.Usuario='ERP78') author,f.SubtotalGravable base,f.MontoImptoVenta tax,
             f.MontoNotas notes,f.Impresiones copies,f.FechaVenta IS NOT NULL sold,f.Anulada+0 voided
             FROM facturas f WHERE Cliente IN ('T261A','T261B','T26OD') ORDER BY Factura LIMIT 21""")
        check(len(sale_rows)==len(s['sales'])<21,'sales')
        details=sales_details(src,sale_rows)
        ready={r['number'] for r in details}
        for x,y in zip(s['sales'],sale_rows):
            check([x[k] for k in ('Cliente','Factura','PedidoCliente','MontoTotal','MontoCancelado',
                  'Impresiones','vendida','anulada')]==[y[k] for k in ('code','number','ref','total',
                  'paid','copies','sold','voided')],'inconsistent reads')
            if y['number'] not in ready:
                docs.append(['venta',y['number'],y['code'],'en edición',0,None,'SGA',''])
                continue
            sold=y['sold'] and y['copies'] and not y['voided']
            status=('anulada' if y['voided'] else balance_status(y['total'],y['paid'],y['due'])
                    if sold else 'prefactura')
            ref=y['ref'] or ''
            odoo=(y['number']==1864115 and ref=='ERP78V') or (
                ref=='ERP78RT' and y['code']=='T26OD' and y['author']==1) or (
                (ref in ('POS78F1','POS78F2','POS78T1','POS78T2') or (len(ref)==9 and ref[0]=='P' and ref[1:].isdigit())) and y['author']==1)
            docs.append(['venta',y['number'],y['code'],status,y['total'],y['due'] if sold else None,
                         'Odoo' if odoo else 'SGA',ref])
        for x in s['bills']:
            docs.append(['compra',x['Factura'],'ZQ1',balance_status(x['Monto'],x['MontoCancelado'],x['saldo']),
                         x['Monto'],x['saldo'],'Odoo' if x['Factura'] in ('ERP78S','ERP78M') else 'SGA',x['Factura']])
        for x in s['orders']:
            check(x['Articulo']==272,'item')
            state='recibido' if x['CantRecibida']==x['CantPedida'] else 'parcial' if x['CantRecibida'] else 'pendiente'
            docs.append(['pedido',x['Pedido'],'ZQ1',state,x['CantPedida'],None,
                         'Odoo' if x['Pedido']==57057 else 'SGA','ERP78OC' if x['Pedido']==57057 else ''])
        collections={x['id']:x['ref'] for x in src.rows("""SELECT h.Cobro id,f.PedidoCliente ref
            FROM cobros h JOIN cobrosfacturas d USING(Cobro) JOIN facturas f ON f.Factura=d.Factura
            WHERE h.Cliente IN ('T26OD','T261A') AND h.Usuario='ERP78'
            AND d.Factura IN (1864115,1864120) AND h.Cliente=f.Cliente LIMIT 20""")} if s["receipts"] else {}
        payments={x['id']:x['ref'] for x in src.rows("""SELECT h.Pago id,d.Factura ref
            FROM pagos h JOIN pagosfacturas d USING(Pago)
            WHERE h.Acreedor='ZQ1' AND h.Usuario='ERP78' AND d.Factura IN ('ERP78S','ERP78M') LIMIT 20""")} if s["payments"] else {}
        for x in s['receipts']:
            docs.append(['cobro',x['Cobro'],x['Cliente'],'aplicado' if x['impreso'] else 'registrado',
                         x['MontoTotal'],None,'Odoo' if x['Cobro'] in collections else 'SGA',
                         collections.get(x['Cobro'],'')])
        for x in s['payments']:
            docs.append(['pago',x['Pago'],'ZQ1','aplicado' if x['aplicado'] else 'registrado',
                         x['Monto'],None,'Odoo' if x['Pago'] in payments else 'SGA',
                         payments.get(x['Pago'],'')])
    return dict(docs=docs,series=series,sales=details)


def send(cfg,d,last,client):
    capture_ns=time.time_ns()
    data=project(d,cfg)
    data.update(internal=d['commercial']['seq'][0],lab=latest(),
                debts={x['Cliente']:x['MontoDeuda'] for x in d['commercial']['customers']})
    digest=hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    if digest==last:
        return last
    check(abs(time.time()-d['utc'])<60,'stale')
    result=client.session.post('https://'+DB+'.dev.odoo.com/sga_gateway/api/v1/erp78/estado',
            headers={'Authorization':'Bearer '+client.token,'X-Odoo-Database':DB},
            json=dict(data,application=APP,source=SRC,utc=capture_ns//10**9,capture_ns=capture_ns),timeout=(5,10),allow_redirects=False)
    check(result.status_code==200 and result.json()==dict(application=APP,digest=digest),'projection')
    print('mirror confirmed',len(data['docs']),'documents',d['utc'],'LAB',data['lab'][0],flush=True)
    return digest


def wait_for_change(fd,stop,timeout=None):
    # A fresh signal always interrupts backoff. The deadline only applies to errors.
    end=None if timeout is None else time.monotonic()+timeout
    while not stop.is_set():
        wait=1 if end is None else min(1,end-time.monotonic())
        if wait<=0:
            return False
        if select.select([fd],[],[],wait)[0] and changed(fd,CHANGE.name):
            return True
    return False


def consume(cfg,stop,fd,client):
    seen=None
    retry=1
    while not stop.is_set():
        try:
            begin=time.monotonic()
            ids=waiting()
            if ids or seen is None:
                from existencias import publish_changes
                inventory = publish_changes(client,ids) if ids else 0
                if len(ids)>inventory or seen is None:
                    seen=send(cfg,fresh(),seen,client)
                acknowledge(ids)
                print('outbox confirmed',len(ids),'ms',round(1000*(time.monotonic()-begin)),flush=True)
            retry=1
            if len(ids)==256:
                continue
        except Exception as exc:
            print('mirror delayed',type(exc).__name__,flush=True)
            if wait_for_change(fd,stop,retry):
                retry=1
            else:
                retry=min(30,retry*2)
            continue
        wait_for_change(fd,stop)


def follow(cfg,stop):
    # Subscribe before recovery. Reuse this worker's own authenticated HTTPS
    # session. The staging controller checks the full identity on every push.
    from tools.stage1_gateway import CatalogOdoo
    fd=watch(BASE)
    try:
        client=CatalogOdoo(cfg['odoo'],timeout=(5,10))
        try:
            identity(cfg,client.call('catalog_info'))
            consume(cfg,stop,fd,client)
        finally:
            client.close()
    finally:
        os.close(fd)
