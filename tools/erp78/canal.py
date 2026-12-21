"""Outbound notifications only. A frame is never authority to execute a payload."""
import concurrent.futures as futures
import threading
import time
import uuid

from intercambio import APP, check, fresh, identity, report, run_one, validate

LANES = {'ping','internal','vendor','customer','stock','read-odbc',
         'read-cuenta','read-proveedor','read-numeracion'}
LIMIT = 3


def inspect_read(m, cfg):
    """Bounded indexed reads compare Windows with the test DB. Never return a tax key."""
    from tools.stage1_gateway import CatalogSource, assert_copy_grants, COMMERCIAL
    p=m['payload']
    key=p['check']
    if key == 'abc78':
        from compras import abc
        return abc(fresh(),p)
    if key == 'mirror78':
        from existencias import stock_page
        return stock_page(cfg,p)
    if key in ('stock78', 'price78'):
        from movimiento import snapshot
        return snapshot(cfg,p)
    if key in ('ventas_dia','clientes','articulos'):
        from jornada import read_batch
        return read_batch(cfg, p)
    if key=='vendedores':
        from retorno import reader
        check(set(p)==set('action database source company currency run op check'.split()),'scope')
        with reader(cfg) as src:
            sellers=src.rows("""SELECT Vendedor code,TRIM(VendedorNomb) name,Activo+0 active
                      FROM vendedores ORDER BY Vendedor LIMIT 101""")
        check(0<len(sellers)<=100 and all(r['code'] and r['name'] and r['active'] in (0,1) for r in sellers),'roster')
        return dict(detail='Vendedores de la copia SGA',verified=True,sellers=sellers)
    check(key in ('cuenta','proveedor','numeracion') and type(p['step']) is int and p['step'] in (1,2)
          and str(uuid.UUID(p['batch']))==p['batch'], 'verification')
    d=fresh()
    s=d['commercial']
    with CatalogSource(cfg['source']) as src:
        with src.connection.cursor() as c:
            c.execute('SHOW GRANTS FOR CURRENT_USER()')
            assert_copy_grants(c.fetchall())
        check(src.rows('SELECT DATABASE() db')[0]['db']==COMMERCIAL==s['db'], 'scope')
        if key=='cuenta':
            from cajas import account_report
            note=account_report(src,s)
        elif key=='proveedor':
            r=src.rows("""SELECT f.FacturaPrimaria ref,f.MontoDeudaReal saldo,p.MontoDeuda deuda
                FROM cuentaspagar f JOIN proveedores p USING(Proveedor)
                WHERE f.Proveedor='ZQ1' LIMIT 3""")
            bills={x['Factura']:x['saldo'] for x in s['bills']}
            total=sum(bills.values())
            check(0<len(r)==len(bills)==len(s['bills'])<=2 and
                  all(x['saldo']==bills[x['ref']] and x['deuda']==total for x in r),'supplier')
            note='Proveedor ZQ1 · saldo ₡{:,.2f}'.format(total)
        else:
            r=src.rows("""SELECT f.Factura id,f.Estacion station, f.Preimpresos IS NULL empty_pre,
                f.DigitalClave IS NULL empty_key, f.DigitalConsec digital,
                (SELECT COUNT(*) FROM pgdocumentospreimp p WHERE p.Documento=f.Factura
                 AND p.TipoDocumento IN ('FAC','FEL','TEL')) printed
                FROM facturas f WHERE f.Factura=1864115 AND f.Cliente='T26OD'
                AND f.PedidoCliente='ERP78V'""")[0]
            check(r['empty_pre'] and r['empty_key'] and r['digital']==0 and r['printed']==0
                  and any(x['Factura']==r['id'] for x in s['sales']), 'unexpected numbering')
            from retorno import numbers
            start=time.perf_counter()
            # One InnoDB snapshot even when both tills commit between the reads.
            with src.connection.cursor() as c:
                c.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            series=numbers(src)
            ms=(time.perf_counter()-start)*1000
            note='Últimos contadores · '+ ' · '.join(
                '%s %d%s' % (kind,a,'' if a==b and qty==1 and taken==0 else ' REVISAR') for kind,(a,b,qty,taken) in series.items())
            note+=' · SQL %.2f ms · sin reservar' % ms
            if p.get('preflight') is True:
                from cajas import audit, display, case_report
                tills=audit(src,series)
                cases=case_report(src,series,s)
                return dict(report(d),detail='\n'.join((note,display(tills),cases)),series=series,
                            stations=tills,reserved=False)
    return dict(report(d),detail='%s/%s · %s' % (p['step'],2,note))


def process(evt, cfg):
    from tools.stage1_gateway import CatalogOdoo, read_copy
    begin=time.monotonic()
    cli=CatalogOdoo(cfg['odoo'],timeout=(6,10))
    try:
        mid=evt['message_id']
        data=cli.call('claim',message_id=mid)
        check(data['application_id']==APP,'identity')
        m=data['message']
        if m is None:
            retry=data['retry_after']
            check(retry is None or type(retry) is int and 1<=retry<=125,'lease')
            return retry
        check(m['message_id']==mid,'message')
        op=validate(m)
        if op=='consulta' and 'check' in m['payload']:
            result=inspect_read(m,cfg)
            if m['payload']['check']=='mirror78':
                cli.timeout=(6,65)
        else:
            if op not in ('consulta','ping'):
                identity(cfg,cli.call('catalog_info'))
            if op in ('so78','pos78'):
                from retorno import reader
                with reader(cfg) as src:
                    check(src.rows("SELECT Vendedor code FROM vendedores WHERE Activo=1 AND Vendedor=%s",
                                   (m['payload']['seller'],))==[{'code':m['payload']['seller']}],'inactive seller')
            result=run_one(m,read_copy(cfg))
        if op!='ping':
            result['detail']+=' · WSS'
            result['delivery_sequence']=evt['sequence']
        reply=cli.call('ack',message_id=mid,lease=m['lease'],result=result)
        check(reply['status']=='acknowledged' and reply['message_id']==mid,'ack')
        print('confirmed',evt['sequence'],op,m['payload'].get('check','-'),m['payload'].get('step',0),
              threading.current_thread().name,round(1000*(time.monotonic()-begin)),flush=True)
    finally:
        cli.close()


class Dispatch:
    """Bounded working set. Odoo remains the durable source, including on restart."""
    def __init__(self, pool, handle):
        self.pool=pool
        self.handle=handle
        self.jobs={}
        self.active={}

    def add(self, events):
        check(isinstance(events,list) and len(events)<=256,'frame')
        for e in events:
            check(set(e)=={'sequence','resources','message_id'} and type(e['sequence']) is int
                  and 0<e['sequence']<2**63 and str(uuid.UUID(e['message_id']))==e['message_id']
                  and isinstance(e['resources'],list) and 1<=len(e['resources'])<=4
                  and set(e['resources'])<=LANES,'event')
            check(len(self.jobs)<512 or e['sequence'] in self.jobs,'capacity')
            existing=self.jobs.setdefault(e['sequence'],(e,0))
            check(existing[0]==e,'changed identity')

    def advance(self):
        for k,future in list(self.active.items()):
            if not future.done():
                continue
            del self.active[k]
            try:
                delay=future.result()
            except Exception as exc:
                print('deferred',k,type(exc).__name__,flush=True)
                delay=8
            if delay is None:
                del self.jobs[k]
            else:
                self.jobs[k]=(self.jobs[k][0],time.monotonic()+delay)
        blocked=set()
        for k in sorted(self.jobs):
            if len(self.active)>=LIMIT:
                break
            job,ready=self.jobs[k]
            lanes=set(job['resources'])
            if k not in self.active and not blocked & lanes and ready<=time.monotonic():
                self.active[k]=self.pool.submit(self.handle,job)
                print('started',k,'parallel',len(self.active),flush=True)
            blocked.update(lanes)


def _stream(cli,cfg):
    from bridge.event_transport import OdooEventStream
    # Each session gets a fresh cookie. Only 'recover' on (re)connect, never poll for work.
    with OdooEventStream(cli) as stream, futures.ThreadPoolExecutor(
            max_workers=LIMIT,thread_name_prefix='erp78') as pool:
        scheduler=Dispatch(pool,lambda evt:process(evt,cfg))
        start=time.monotonic()
        cursor=0
        for _ in range(5):
            page=cli.call('recover',after=cursor)
            check(page['application_id']==APP,'scope')
            scheduler.add(page['events'])
            nxt=page['next_after']
            if nxt is None:
                break
            check(type(nxt) is int and nxt>cursor,'cursor')
            cursor=nxt
        print('stream connected · recovered',len(scheduler.jobs),flush=True)
        while time.monotonic()-start<600:
            scheduler.advance()
            timeout=0.10 if scheduler.active else (0.5 if scheduler.jobs else 25)
            events=stream.read(timeout=timeout)
            if events:
                print('notification',len(events),flush=True)
                scheduler.add(events)


def serve(cli,cfg):
    _stream(cli,cfg)
