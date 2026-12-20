"""Isolated consumer for the ERP78 rehearsal. No remote SQL or general RPC."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid
from observar import current

APP='f995dfa7-db26-49a8-be57-3518b0cee6be'
DB='servirepuestos-codex-sga-pruebas-etapa1-44426998'
SRC='servirepuestos-pruebas-sgadata'
ROOT='/opt/sga-gateway-pruebas/app'
BASE=Path('/var/lib/sga-gateway-pruebas')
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
          and info['reverse_transport'] in ('durable_poll','event_websocket') and info['sga_writes_enabled'] is False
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
    check(op in {'consulta','compra','cliente','servicio','pago','venta'} | APPLY,'unsupported')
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
                station_utc=d['utc'],verified=True,finance78=1)


def run_one(m, article):
    op=validate(m)
    if op=='ping':
        return dict(status='pong',sga_mode='read_only',environment='pruebas',source_instance=SRC,copy_read=article)
    observed=current()
    if op=='consulta':
        return dict(report(observed), detail='Lectura ODBC verificada en las dos copias')
    if op in APPLY:
        from comercial import apply_event, confirm
    else:
        from documentos import apply_event, confirm
    receipt=apply_event(m,observed)
    for _ in range(18):
        time.sleep(2)
        try:
            observed=current(after=receipt['utc'])
        except ValueError:
            continue
        return dict(report(observed), **confirm(m['payload'],receipt,observed['commercial']))
    raise TimeoutError('odbc_confirmation')


def run():
    from tools.stage1_gateway import CONFIG_ROOT,CatalogOdoo,read_copy,validate_config,verify_odoo,exchange_ping,initialize_state,STATE
    cfg=validate_config(json.loads((CONFIG_ROOT/'stage1.json').read_text()))
    destination(cfg)
    cli=CatalogOdoo(cfg['odoo'],timeout=(8,15))
    while True:
        info=cli.call('catalog_info')
        if 'erp78_contract' not in info:
            verify_odoo(cli,cfg)
            sqlite=initialize_state(STATE,APP)
            try:
                exchange_ping(cli,sqlite,APP,read_copy(cfg))
            finally:
                sqlite.close()
        else:
            identity(cfg,info)
            if info['reverse_transport']=='event_websocket':
                from canal import serve
                serve(cli,cfg)
                continue
            article=read_copy(cfg)
            current()
            page=cli.call('poll')
            check(page['application_id']==APP,'scope')
            for m in page['messages']:
                validate(m)
            for m in page['messages']:
                try:
                    result=run_one(m,article)
                    reply=cli.call('ack',message_id=m['message_id'],lease=m['lease'],result=result)
                    check(reply['status']=='acknowledged' and reply['message_id']==m['message_id'],'ack')
                    print('verified',validate(m),m['message_id'],flush=True)
                except Exception as err:
                    code=err.args[0] if err.args and type(err.args[0]) is int else 0
                    import traceback
                    print('blocked',type(err).__name__,code,traceback.extract_tb(err.__traceback__)[-1].lineno,flush=True)
                    raise
        time.sleep(6)

if __name__=='__main__':
    try:
        run()
    except Exception as exc:
        print('stopped',type(exc).__name__,getattr(exc,'code','-'),flush=True)
        sys.exit(1)
