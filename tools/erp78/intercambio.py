"""Isolated consumer for the ERP78 rehearsal. No remote SQL or general RPC."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid
from aviso import fresh

APP='f995dfa7-db26-49a8-be57-3518b0cee6be'
DB='servirepuestos-codex-sga-pruebas-etapa1-44426998'
SRC='servirepuestos-pruebas-sgadata'
ROOT='/opt/sga-gateway-pruebas/app'
BASE=Path('/var/lib/sga-gateway-pruebas')
BUY = {'recepcion78','factura78','pago78','recibo78a','recibo78b'}
APPLY = {'aplicar_pago', 'aplicar_venta', 'abono'}
sys.path.insert(0,ROOT)


def check(test, code):
    if not test:
        raise ValueError(code)


def destination(cfg):
    o=cfg['odoo']
    check(o['url']=='https://'+DB+'.dev.odoo.com' and o['database']==DB
          and o['company_id']==1 and o['application_id']==APP,'destination')


def identity(cfg, info):
    destination(cfg)
    o=cfg['odoo']
    check(o['url']=='https://'+DB+'.dev.odoo.com' and o['database']==info['database']==DB
          and o['company_id']==info['company_id']==1 and o['application_id']==info['application_id']==APP
          and info['source_instance']==SRC and info['neutralized'] is True
          and info['reverse_transport']=='event_websocket' and info['sga_writes_enabled'] is False
          and info.get('erp78_contract')==1 and info['stage1_ping_only'] is False,'odoo_scope')


def validate(m):
    mid=m['message_id']
    check(str(uuid.UUID(mid))==mid and str(uuid.UUID(m['lease']))==m['lease'],'ids')
    p=m['payload']
    if m['kind']=='ping' and p=={}:
        return 'ping'
    check(m['kind']=='request' and p['action']=='test.erp.v1' and p['database']==DB and p['source']==SRC
          and p['company']==1 and p['currency']=='CRC' and p['run']=='ERP78','event_scope')
    op=p['op']
    if op in BUY:
        from compras import contract
        contract(mid,p)
        return op
    if op=='corte78':
        from corte78 import contract
        contract(mid,p)
        return op
    if op=='entrada78':
        from movimiento import contract
        contract(mid,p)
        return op
    if op in ('so78','pos78'):
        from pos78 import contract as pos_contract
        pos_contract(mid,p)
        return op
    if op=='serie_lab':
        check(set(p)=={'action','database','source','company','currency','run','op'},'lab scope')
        return op
    check(op in {'consulta','compra','cliente','servicio','pago','venta','previa_rt'} | APPLY,'unsupported')
    if op!='consulta':
        check(mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+op)) and type(p['id']) is int and p['id']>0,'business_id')
        check(abs((dt.date.fromisoformat(p['date'])-dt.datetime.now(dt.timezone(dt.timedelta(hours=-6))).date()).days)<=1,'stale_date')
    if op in APPLY:
        from comercial import contract
        contract(p)
    return op


def report(d):
    s=d['commercial']
    stamp=dt.datetime.fromtimestamp(d['utc'],dt.timezone(dt.timedelta(hours=-6))).strftime('%d/%m/%Y %H:%M:%S')
    lines=['Access ODBC · estación 78 · '+stamp+' CR · CRC',
           'Consecutivos internos · '+' · '.join(f'{k} {v}' for k,v in s['seq'][0].items()),
           'Artículos · '+' · '.join(f"{x['Articulo']:06d} clase {x['Clasificacion']}" for x in s['items'])]
    for x in s['customers']:
        lines.append(f"{x['Cliente']} · deuda ₡{x['MontoDeuda']:,.2f}")
    for x in s['sales']:
        what='Anulada' if x['anulada'] else ('Venta' if x['vendida'] and x['Impresiones'] else 'Prefactura')
        lines.append(f"{what} {x['Factura']} · {x['PedidoCliente']} · ₡{x['MontoTotal']:,.2f} · cancelado ₡{x['MontoCancelado']:,.2f}")
    for x in s['orders']:
        lines.append(f"Pedido {x['Pedido']} · {x['Articulo']:06d} · {x['CantPedida']} pedidas · {x['CantRecibida']} recibidas")
    for x in s['bills']:
        lines.append(f"ZQ1 · {x['Factura']} · total ₡{x['Monto']:,.2f} · saldo ₡{x['saldo']:,.2f} · pendiente de aplicar ₡{x['MontoPagosPend']:,.2f}")
    for x in s['payments']:
        lines.append(f"Pago {x['Pago']} · ₡{x['Monto']:,.2f} · "+('Aplicado' if x['aplicado'] else 'Sin aplicar'))
    for x in s['receipts']:
        lines.append(f"Cobro {x['Cobro']} · ₡{x['MontoTotal']:,.2f}")
    return dict(report='\n'.join(lines),classes={str(x['Articulo']):x['Clasificacion'] for x in s['items']},
                station_utc=d['utc'],verified=True,finance78=1,compras78=1)


def run_one(m, article):
    op=validate(m)
    if op=='ping':
        return dict(status='pong',sga_mode='read_only',environment='pruebas',source_instance=SRC,copy_read=article)
    observed=fresh()
    if op=='serie_lab':
        from cola78 import issue
        number=issue(m['message_id'],'Odoo')
        return dict(report(observed),detail='Reserva auxiliar LAB-%06d · sin numeración fiscal' % number)
    if op=='consulta':
        return dict(report(observed), detail='Lectura ODBC verificada en las dos copias')
    if op in BUY:
        from compras import apply_event, confirm
    elif op=='corte78':
        from corte78 import apply_event, confirm
    elif op=='entrada78':
        from movimiento import apply_event, confirm
    elif op in ('so78','pos78'):
        from pos78 import apply_event, confirm
    elif op in APPLY:
        from comercial import apply_event, confirm
    else:
        from documentos import apply_event, confirm
    receipt=apply_event(m,observed)
    # A brand new signed challenge is emitted only after the SQL commit.
    observed=fresh()
    return dict(report(observed), **confirm(m['payload'],receipt,observed['commercial']))


def run():
    import threading
    from tools.stage1_gateway import CONFIG_ROOT,CatalogOdoo,validate_config
    from retorno import follow
    from canal import serve
    cfg=validate_config(json.loads((CONFIG_ROOT/'stage1.json').read_text()))
    destination(cfg)
    cli=CatalogOdoo(cfg['odoo'],timeout=(8,15))
    stop=threading.Event()
    try:
        info=cli.call('catalog_info')
        identity(cfg,info)
        thread=threading.Thread(target=follow,args=(cfg,stop),daemon=True,name='return78')
        thread.start()
        while thread.is_alive():
            serve(cli,cfg)
            info=cli.call('catalog_info')
            identity(cfg,info)
        raise RuntimeError('mirror closed')
    finally:
        stop.set()
        cli.close()


if __name__=='__main__':
    try:
        run()
    except Exception as exc:
        print('stopped',type(exc).__name__,getattr(exc,'code','-'),flush=True)
        sys.exit(1)
