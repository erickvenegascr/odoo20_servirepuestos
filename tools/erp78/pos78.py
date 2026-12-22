"""Order and POS contract, retaining the original fixture receipts. Never allocate outside the isolated test ledger."""
from decimal import Decimal, ROUND_HALF_UP
import datetime as dt
import hashlib
import json
import time
import uuid

import pymysql
from intercambio import APP, check, validate
from documentos import row, mutate, grants
import despacho
from provisionar_pos import D, R, FILE, USER, ADD, EDIT, ONLY

BOX = {1: ('T26OD', 'ERP78 CLIENTE ODOO'), 2: ('T261A', 'E2E261219 CLIENTE A')}
SERIES = {0: ('TEL', 'UltNumTiqueteElec', '0010000104'), 30: ('FEL', 'UltNumFacturaElec', '0010000101')}


# Historical-only approvals. Each source is rechecked on the same connection.
CREDIT_EXCEPTIONS = {1838027,1838096,1838098,1838240,1838274}


FINANCED = {
    1837995:(90,154202,9202.28,51400.67),1838060:(360,136158,24158.55,11346.50),
    1838196:(180,15133,1533.48,2522.17),1838252:(270,125627,17654.44,13958.55),
    1838295:(180,38167,3867.61,6361.17),
}


def schedule(key):
    # Rebuild the opening instalments before the subsequent prepayments.
    days,total,interest,first=FINANCED[key]
    count=days//30
    principal=round(total-interest,2)
    accrued=0
    rows=[]
    for i in range(1,count+1):
        due=first if i<count else round(total-first*(count-1),2)
        charge=round(principal*0.3769/12,2) if i<count else round(interest-accrued,2)
        part=round(due-charge,2)
        rows.append([i*30,due,part,charge])
        principal=round(principal-part,2)
        accrued=round(accrued+charge,2)
    return rows


def order_contract(mid,p):
    pre=p['op']=='so78'
    fields=set('action database source company currency run op date model id order ref box code seller items net tax total balance days'.split())
    if 'original' in p:
        check(type(p['original']) is int and 1837313<=p['original']<=1838347 and p.get('series') in ('FEL','TEL'),'day')
        fields.add('original')
        if p['original'] in FINANCED:
            days,total,charge,_=FINANCED[p['original']]
            check((p['days'],p['total'],p.get('interest'))==(days,total,charge)
                  and p.get('plan')==schedule(p['original']),'financing contract')
            fields.update(('plan','interest'))
    if 'series' in p:
        check(p['series'] in ('FEL','TEL'),'series')
        fields.add('series')
    check(set(p)==fields|(set() if pre else {'uuid','origin','native'}),'fields')
    check(all(type(p[k]) is int for k in ('box','id','days','company')) and p['box'] in (1,2)
          and 0<=p['days']<=360 and p['id']>0 and p['model']==('sale.order' if pre else 'pos.order'),'operation')
    if not pre:
        check(str(uuid.UUID(p['uuid']))==p['uuid'] and type(p['native']) is int
              and type(p['origin']) is int and min(p['native'],p['origin'])>0,'origin')
    order_id=p['id' if pre else 'origin']
    check(order_id<10**8 and p['ref']==f'P{order_id:08d}'
          and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+('SO' if pre else '')+p['ref'])), 'order reference')
    for k,n in [('order',30),('seller',5),('code',5)]:
        check(isinstance(p[k],str) and 0<len(p[k])<=n and p[k].isprintable() and p[k]==p[k].strip(),'code')
    def money(v, places=2):
        check(type(v) in (int,float) and 0<=v<=100000000 and round(v,places)==v,'amount')
        return Decimal(str(v))
    check(isinstance(p['items'],list) and 1<=len(p['items'])<=20,'items')
    net=vat=Decimal(0)
    last=0
    for k,q,u,d,t,i,x,auth in p['items']:
        # PrecioUnit is DOUBLE(19,4). The document totals still have two decimals.
        unit=money(u,4)
        check(type(k) is type(q) is int and last<k<2**31 and 1<=q<=999 and unit>0,'article')
        if p.get('original')==1838054:
            check(k==29523 and q==1 and d==4.91801724,'discount precision')
            pct=Decimal(str(d))
        else:
            pct=money(d)
        check(0<=pct<100 and t in TARIFF and money(i)+money(x)==TARIFF[t]
              and ((not x and auth=='') or (x and not i and isinstance(auth,str) and len(auth)==2)),'tax')
        base=q*unit*(1-pct/100)
        net+=base
        vat+=base*money(i)/100
        last=k
    net=net.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    tax=vat.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    if 'original' in p:
        # The staging copy rounds the tax-inclusive ticket to CRC, after discounts.
        check(abs(money(p['net'])-net-money(p.get('interest',0)))<=1 and money(p['tax'])==tax and money(p['total'])==money(p['net'])+tax
              and money(p['balance'])==(money(p['total']) if p['days'] else 0),'rounded totals')
        return
    check(money(p['net'])==net and money(p['tax'])==tax and money(p['total'])==net+tax
          and money(p['balance'])==(net+tax if p['days'] else 0),'totals')


TARIFF={'01':0,'02':1,'03':2,'04':4,'06':4,'07':8,'08':13,'09':Decimal('0.5'),'10':0,'11':0}


def breakdown(p):
    g=e=gd=ed=0
    for k,q,u,d,t,i,x,auth in p['items']:
        if i or x:
            g+=q*u
            gd+=q*u*d/100
        else:
            e+=q*u
            ed+=q*u*d/100
    return tuple(round(n,4) for n in (g,e,gd,ed))


def verify_original(c,p,pre):
    old=p['original']
    prefix=SERIES[30 if p['series']=='FEL' else 0][2]
    check(row(c,"""SELECT Cliente,Vendedor,TipoCredito,LEFT(Preimpresos,10),MontoTotal,ROUND(CAST(MontoImptoVenta AS DECIMAL(20,4)),2)+0e0
          FROM facturas WHERE Factura=%s AND Anulada=0 AND Interes=%s AND Impresiones>0
          AND FechaVenta>='2026-10-02' AND FechaVenta<'2026-10-03' FOR UPDATE""",old,p.get('interest',0))
          ==(p['code'],p['seller'],p['days'],prefix,p['total'],p['tax']),'historical header')
    c.execute("""SELECT Articulo,CantVendida,PrecioUnit,ROUND(DesctoAplicado*100,IF(Factura=1838054,8,5)),TipoIVA,
            ROUND(IVA*100,2),ROUND(Exonera*100,2) FROM facturasdet WHERE Factura=%s ORDER BY Articulo""",(old,))
    original=c.fetchall()
    check(len(original)==len(p['items']) and all(tuple(item[:7])==src for item,src in zip(p['items'],original)),
          'historical lines')
    # Only one fresh sale per original, across both sessions and event retries.
    label='D261002-'+str(old)
    c.execute("""SELECT Factura,PedidoCliente FROM facturas FORCE INDEX(PRIMARY) WHERE Factura>1864132
                 AND Usuario='ERP78' AND Observaciones=%s FOR UPDATE""",(label,))
    check(list(c.fetchall())==([] if pre else [(p['native'],p['ref'])]),'already replayed')


def label(p):
    return 'D261002-'+str(p['original']) if 'original' in p else p['order']


def inspect_order(c,p,pre):
    if 'original' in p:
        verify_original(c,p,pre)
    code=p['code']
    name,credit,limit,before,ex,kind,doc=row(c,"""SELECT ClienteNomb,TipoCredito,LimiteCredito,MontoDeuda,ROUND(Exento,6),TipoExonera,(LENGTH(TRIM(NumExonera))>0 AND LENGTH(TRIM(InstitExonera))>0 AND FechaExonera IS NOT NULL)
        FROM clientes WHERE Cliente=%s FOR UPDATE""",code)
    # A cash ticket has zero receivable impact. Avoid scanning years of counter sales.
    if not p['days'] and p['balance']==0:
        gap=None
    else:
        gap=round((debt(c,code) or 0)-before,4)
    allowed={'00011':708,'10699':65601,'OTR':44907822}.get(code,0) if 'original' in p else 0
    check(name and (not p['days'] or p.get('original') in FINANCED or (credit==p['days'] and (before+p['balance']<=limit or p.get('original') in CREDIT_EXCEPTIONS)))
          and (gap is None or abs(gap-allowed)<0.005),'customer')
    check(row(c,'SELECT COUNT(*) FROM clientesvendedores WHERE Cliente=%s AND Vendedor=%s',
              code,p['seller'])==(1,), 'customer seller')
    source="SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s"
    if 'original' in p:
        source="SELECT COUNT(*) FROM facturas FORCE INDEX(PRIMARY) WHERE Factura>1864132 AND Cliente=%s AND PedidoCliente=%s"
    check(row(c,source,code,p['ref'])==(0 if pre else 1,), 'reference')
    items=[]
    for k,q,u,d,t,i,x,auth in p['items']:
        check((not ex and not x) or (ex and x==round(ex*100,2) and doc and auth==kind),'exemption')
        item,cost,qty,reserved=row(c,"""SELECT ArticuloNomb,CostoUnit,CantDisponible,CantFacturada
            FROM artsservs WHERE Articulo=%s AND Retenido=0 AND TipoIVA=%s AND ABS(IVA-%s)<0.000001
            AND Exento=%s AND Servicio=0 AND Combo=0 AND PorLote=0 FOR UPDATE""",k,t,(i+x)/100,int(not(i+x)))
        check((qty-reserved>=q if pre else qty>=reserved>=q) and row(c,"""SELECT Cant FROM articulosbodegas
              WHERE Articulo=%s AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""",k)==(qty,), 'stock')
        items.append((k,q,u,item,cost,qty,d,t,i,x))
    return name,before,items,gap


def reserve_order(c,p,s):
    prev, = row(c,'SELECT Factura FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(prev==s['seq'][0]['Factura'] and row(c,'SELECT MAX(Factura) FROM facturas')==(prev,), 'internal')
    name,before,items,gap=inspect_order(c,p,True)
    now,=row(c,'SELECT NOW()')
    check(now.date()==dt.date.fromisoformat(p['date']), 'order day')
    audit=('ERP78',p['box'],now)
    f=prev+1
    mutate(c,'UPDATE pgconsecutivos SET Factura=%s WHERE Llave=0 AND Factura=%s',f,prev)
    g,e,gd,ed=breakdown(p)
    extra=()
    if 'plan' in p:
        check(c.erp78_finance and row(c,"SELECT Cuotas,ROUND(PorcInteres,4) FROM facturas WHERE Factura=%s",p['original'])==
              (len(p['plan']),0.3769),'finance terms')
        extra=(len(p['plan']),0.3769,p['interest'])
    add(c,'facturas',f,0,p['code'],name,p['seller'],now,p['ref'],p['days'],0.13,label(p),
        g,p['tax'],p['total'],*audit,None,0,1,None,0,0.36 if p['days'] else 0,'504003',None,
        gd,e,ed,int(any(r[6] for r in p['items'])),*extra)
    for k,q,u,item,cost,_,d,t,i,x in items:
        add(c,'facturasdet',f,1,k,1,q,item,i/100,cost,u,t,d/100,int(not (i+x)),x/100)
        mutate(c,'UPDATE artsservs SET CantFacturada=CantFacturada+%s WHERE Articulo=%s',q,k)
    if 'original' not in p:
        c.execute('SELECT Articulo,CantVendida,PrecioUnit,ROUND(DesctoAplicado*100,2) FROM facturasdet WHERE Factura=%s ORDER BY Articulo',(f,))
        check(list(c.fetchall())==[(k,q,u,d) for k,q,u,d,*_ in p['items']],'stored order lines')
        check(row(c,'SELECT MontoTotal,MontoImptoVenta FROM facturas WHERE Factura=%s',f)
              ==(p['total'],p['tax']),'stored order totals')
    if 'plan' in p:
        for num,(day,due,principal,interest) in enumerate(p['plan'],1):
            add(c,'facturasformapago',f,day,1/len(p['plan']),num,*audit,due,principal,0,interest)
    else:
        add(c,'facturasformapago',f,p['days'] or 1,1,1,*audit,0,0,0)
    check(row(c,'SELECT FechaVenta,Impresiones,Preimpresos,DigitalConsec FROM facturas WHERE Factura=%s',f)
          ==(None,0,None,0),'pre')
    return dict(odoo=p['id'],order=p['order'],native=f,code=p['code'],ref=p['ref'],total=p['total'],
                status='prefactura',debt=before,original=p.get('original'),series=p.get('series'),items=p['items'],seller=p['seller'],box=p['box'],days=p['days'])


def contract(mid, p):
    if 'items' in p:
        return order_contract(mid,p)
    pre = p['op']=='so78'
    extra = set() if pre else {'uuid','origin','native'}
    check(set(p) == set('action database source company currency run op date model id order ref box code seller article quantity net tax total balance days'.split()) | extra, 'fields')
    check(isinstance(p['order'],str) and 0<len(p['order'])<=30 and p['order'].isprintable(), 'order')
    if not pre:
        check(str(uuid.UUID(p['uuid']))==p['uuid'] and type(p['native']) is int
              and type(p['origin']) is int and min(p['native'],p['origin'])>0, 'link')
    for k in 'company id box article quantity net tax total balance days'.split():
        check(type(p[k]) is int, 'integer')
    b, days = p['box'], p['days']
    check(b in BOX and days in SERIES and p['model']==('sale.order' if pre else 'pos.order') and p['id']>0
          and p['code']==BOX[b][0]
          and p['ref']=='POS78'+SERIES[days][0][0]+str(b)
          and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/'+('SO' if pre else '')+p['ref'])), 'POS scope')
    check((p['seller'],p['article'],p['quantity'],p['net'],p['tax'],p['total'],p['balance'])
          == ('044',272,1,2100,273,2373,2373 if days else 0),'amounts')


def session():
    return pymysql.connect(host='127.0.0.1',user=USER,password=FILE.read_text(),database=D,
        charset='utf8',read_timeout=8,write_timeout=5,connect_timeout=3,autocommit=False)


MOVEMENT = 'articulosfisicoaju'
STOCK_ADD = dict(ADD, articulosfisicoaju='Articulo,Bodega,Fecha,Consec,Referencia,Ajuste,Consumo,CantAjuste,CantAjusteDet,Costo,CostoDet,VariacionCosto,SegContable,Descripcion,Usuario,Estacion,FechaActualizacion')
STOCK_EDIT = dict(EDIT, pgconsecutivos=EDIT['pgconsecutivos']+',Ajuste')


NOTES='NotaVenta,TipoNota,FechaNota,Factura,Cliente,ClienteNomb,PorcFactura,PorcExento,ImptoVenta,TipoCambio,SubtotalExento,SubtotalGravable,DesctoExento,DesctoGravable,MontoImptoVenta,Interes,MontoTotal,Concepto,Actualizada,Aprobada,Preimpresos,Usuario,Estacion,FechaActualizacion'
NOTEITEM='NotaVenta,PorMayor,Articulo,Consec,Bodega,Cant,DesctoAplicado,ArticuloNomb,Exento,TipoIVA,IVA,Exonera,Servicio,CostoUnit,PrecioUnit,Factura'
NEW_ADD={'notasventa':NOTES,'notasventaart':NOTEITEM,'facturas':'Cuotas,PorcInteres,Interes','facturasformapago':'Intereses'}
NEW_EDIT={'pgconsecutivos':'NotaVenta','pgestaciones':'UltNumNotaCredElec','facturas':'MontoNotas,FechaSaldoCero','facturasformapago':'Intereses,PagoExtra,FechaCancel'}
REFUND_EDIT={'cobros':'MontoTotal','cobrosdocumentos':'Monto','cobrosfacturas':'MontoCancelado'}


def extend(orig, extra):
    return dict(orig,**{t:orig[t]+','+v if t in orig else v for t,v in extra.items()})


def scope(c):
    check(row(c,'SELECT DATABASE(),CURRENT_USER()')==(D,USER+'@127.0.0.1'),'writer')
    c.execute('SHOW GRANTS FOR CURRENT_USER()')
    rules=c.fetchall()
    c.erp78_dispatch=any('.facturasbodegas ' in r[0].replace(chr(96),'') for r in rules)
    c.erp78_movements=any('.'+MOVEMENT+' ' in r[0].replace(chr(96),'') for r in rules)
    c.erp78_finance=any('.notasventa ' in r[0].replace(chr(96),'') for r in rules)
    c.erp78_returns=any('.cobros ' in r[0].replace(chr(96),'') and 'UPDATE' in r[0] for r in rules)
    try:
        if c.erp78_finance:
            check(c.erp78_movements,'stock')
            shipping = despacho.INSERT if c.erp78_dispatch else {}
            grants(rules, ONLY|{MOVEMENT,'notasventa','notasventaart'}|set(shipping),
                   extend(STOCK_ADD,dict(NEW_ADD,**shipping)),
                   extend(STOCK_EDIT,dict(NEW_EDIT,**REFUND_EDIT) if c.erp78_returns else NEW_EDIT))
        elif c.erp78_movements:
            grants(rules, ONLY|{MOVEMENT}, STOCK_ADD, STOCK_EDIT)
        else:
            grants(rules, ONLY, ADD, EDIT)
        c.erp78_extended=True
    except ValueError:
        check(not c.erp78_movements,'movement rights')
        # Original writer can only accept a full-rate sale with no discount.
        limited=dict(ADD,facturas=ADD['facturas'].split(',DesctoGravable')[0],
                     facturasdet=ADD['facturasdet'].split(',DesctoAplicado')[0])
        grants(rules, ONLY, limited, EDIT)
        c.erp78_extended=False
    c.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION'")
    c.execute('SET SESSION innodb_lock_wait_timeout=3')


def debt(c, code):
    return row(c, """SELECT SUM(MontoTotal-MontoCancelado+MontoNotas) FROM facturas
                WHERE Cliente=%s AND Anulada=0 AND Impresiones>0""",code)[0]


def allocate(c, p, seq):
    box, days = p['box'], p['days']
    series=p.get('series') or ('FEL' if days else 'TEL')
    kind, col, prefix = SERIES[30 if series=='FEL' else 0]
    f, r = row(c,'SELECT Factura,Cobro FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check((f,r)==(seq['Factura'],seq['Cobro']) and row(c,'SELECT MAX(Factura) FROM facturas')==(f,),
          'internal counters')
    check(row(c, """SELECT EstacFactura,EstacFacturaCont,Terminal FROM pgestaciones
          WHERE Estacion=%s FOR UPDATE""",box)==(4,4,1),'station')
    prev, = row(c,'SELECT '+col+''' FROM pgestaciones WHERE Estacion=4 AND Terminal=1
                AND EstacFactura IS NULL AND EstacFacturaCont IS NULL FOR UPDATE''')
    check(0<prev<9999999999, 'range')
    c.execute("""SELECT Preimpreso FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
          WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1 AND Preimpreso BETWEEN %s AND %s
          ORDER BY Preimpreso LIMIT 2 FOR UPDATE""",(kind,prev,prev+1))
    check(list(c.fetchall())==[(prev,)], 'series drift')
    if not days:
        check(row(c,'SELECT MAX(Cobro) FROM cobros')==(r,), 'receipt counter')
    if not days:
        mutate(c,'UPDATE pgconsecutivos SET Cobro=Cobro+1 WHERE Llave=0')
    mutate(c,'UPDATE pgestaciones SET '+col+'=%s WHERE Estacion=4 AND '+col+'=%s',prev+1,prev)
    return dict(odoo=p['id'], uuid=p['uuid'], box=box, ref=p['ref'], code=p['code'], kind=kind,
                total=p['total'], balance=p['balance'], sequence=prev+1, number=prefix+str(prev+1).zfill(10),
                native=p["native"],receipt=0 if days else r+1)


def add(c, table, *args):
    columns=ADD[table].split(',')
    if len(args)>len(columns) and table in ('facturas','facturasformapago') and c.erp78_finance:
        columns+=NEW_ADD[table].split(',')
    check(len(args)==len(columns),'columns '+table)
    if not c.erp78_extended and table in ('facturas','facturasdet'):
        count=4 if table=='facturas' else 3
        check(not any(args[-count:]) and (table!='facturasdet' or args[-count-1]=='08'),
              'extra columns unavailable')
        columns=columns[:-count]
        args=args[:-count]
    mutate(c,'INSERT INTO '+table+' ('+','.join(columns)+') VALUES ('+','.join(['%s']*len(args))+')',*args)


def reserve(c,p,s):
    if 'items' in p:
        return reserve_order(c,p,s)
    code, box, days = p['code'], p['box'], p['days']
    seq=s['seq'][0]
    prev, = row(c,'SELECT Factura FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(prev==seq['Factura'] and row(c,'SELECT MAX(Factura) FROM facturas')==(prev,), 'internal')
    name,credit,limit,before = row(c,"""SELECT ClienteNomb,TipoCredito,LimiteCredito,MontoDeuda
        FROM clientes WHERE Cliente=%s FOR UPDATE""",code)
    check(name==BOX[box][1] and credit==30 and before+p['balance']<=limit and before==debt(c,code)
          and row(c,'SELECT Vendedor FROM clientesvendedores WHERE Cliente=%s',code)==('044',)
          and row(c,'SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s',code,p['ref'])==(0,),
          'customer')
    item,cost,iva,qty,reserved = row(c,"""SELECT ArticuloNomb,CostoUnit,IVA,CantDisponible,CantFacturada
        FROM artsservs WHERE Articulo=272 AND Retenido=0 FOR UPDATE""")
    check(iva==0.13 and qty-reserved>=1 and row(c,"""SELECT Cant FROM articulosbodegas
        WHERE Articulo=272 AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""")== (qty,), 'stock')
    f=prev+1
    now,=row(c,'SELECT NOW()')
    check(now.date()==dt.date.fromisoformat(p['date']), 'order day')
    audit=('ERP78',box,now)
    mutate(c,'UPDATE pgconsecutivos SET Factura=%s WHERE Llave=0 AND Factura=%s',f,prev)
    add(c,'facturas',f,0,code,name,'044',now,p['ref'],days,iva,p['order'],2100,273,2373,*audit,
        None,0,1,None,0,0.36 if days else 0,'504003',None,0,0,0,0)
    add(c,'facturasdet',f,1,272,1,1,item,iva,cost,2100,'08',0,0,0)
    add(c,'facturasformapago',f,days or 1,1,1,*audit,0,0,0)
    mutate(c,'UPDATE artsservs SET CantFacturada=CantFacturada+1 WHERE Articulo=272')
    check(row(c,'SELECT FechaVenta,Impresiones,Preimpresos,DigitalConsec FROM facturas WHERE Factura=%s',f)
          ==(None,0,None,0),'pre')
    return dict(odoo=p['id'],order=p['order'],native=f,code=code,ref=p['ref'],total=2373,
                status='prefactura',debt=int(before))


def settle_order(c, p, s):
    code, box, days = p['code'], p['box'], p['days']
    ref, paid = p['ref'], p['total']-p['balance']
    check(row(c,'SELECT CURRENT_DATE()')[0]==dt.date.fromisoformat(p['date']), 'day')
    saved, = row(c,'SELECT receipt FROM '+R+' WHERE op=%s FOR UPDATE','SO'+ref)
    so=json.loads(saved)
    check((so['native'],so['odoo'],so['order'],so['code'],so['ref'],so['status'])==
          (p['native'],p['origin'],p['order'],code,ref,'prefactura'), 'origin')
    result = allocate(c,p,s['seq'][0])
    f, r = result['native'], result['receipt']
    check(so.get('original')==p.get('original') and so.get('series')==p.get('series') and all(so[k]==p[k] for k in ('items','seller','box','days','total')),'changed')
    name,before,items,gap=inspect_order(c,p,False)
    now, = row(c,'SELECT NOW()')
    audit = ('ERP78',box,now)
    g,e,gd,ed=breakdown(p)
    check(row(c,"""SELECT Cliente,PedidoCliente,Observaciones,Estacion,TipoCredito FROM facturas
        WHERE Factura=%s AND Usuario='ERP78' AND Anulada=0 AND FechaVenta IS NULL AND Impresiones=0
        AND ABS(DesctoGravable-%s)<0.0001 AND SubtotalExento=%s AND ABS(DesctoExento-%s)<0.0001
        AND PorcExento=%s AND Vendedor=%s AND Preimpresos IS NULL AND MontoTotal=%s AND MontoCancelado=0
        AND MontoImptoVenta=%s AND SubtotalGravable=%s AND MontoNotas=0 AND EnUso=0 AND DigitalConsec=0
        AND DigitalClave IS NULL AND DigitalEnviaCliente=0 FOR UPDATE""",f,gd,e,ed,int(any(r[6] for r in p['items'])),p["seller"],p["total"],p["tax"],g)==(code,ref,label(p),box,days),'pending')
    c.execute("""SELECT Articulo,CantVendida,PrecioUnit,TipoIVA,ROUND(DesctoAplicado*100,IF(Articulo=29523 AND ABS(DesctoAplicado-0.0491801724)<0.00000001,8,2)),ROUND(IVA*100,2),
              ROUND(Exonera*100,2),Exento+0 FROM facturasdet WHERE Factura=%s
              ORDER BY Articulo FOR UPDATE""",(f,))
    check(list(c.fetchall())==[(k,q,u,t,d,i,x,int(not (i+x))) for k,q,u,d,t,i,x,auth in p['items']] and
          row(c,'SELECT COUNT(*) FROM facturasdet WHERE Factura=%s',f)==(len(items),),'pending lines')
    check(row(c,"""SELECT COUNT(*) FROM pgdocumentospreimp FORCE INDEX(PRIMARY)
          WHERE TipoDocumento IN ('FAC','FEL','TEL') AND Documento=%s""",f)==(0,), 'existing preprint')
    mutate(c,"""UPDATE facturas SET FechaVenta=NOW(),Impresiones=1,Preimpresos=%s,
          MontoCancelado=%s,FechaCancelado=%s,FechaActualizacion=NOW()
          WHERE Factura=%s AND Impresiones=0 AND FechaVenta IS NULL""",result['number'],paid,None if days else now,f)
    if 'plan' in p:
        c.execute("""SELECT Dias,MontoCuota,MontoPrincipal,Intereses FROM facturasformapago
                     WHERE Factura=%s AND MontoCancelado=0 ORDER BY Cuota FOR UPDATE""",(f,))
        plan=[list(r) for r in c.fetchall()]
        check(plan==p['plan'] and row(c,'SELECT Cuotas,Interes FROM facturas WHERE Factura=%s',f)
              ==(len(plan),p['interest']),'financed')
        result.update(plan=plan,interest=p['interest'])
    else:
        mutate(c,"""UPDATE facturasformapago SET MontoCuota=%s,MontoPrincipal=%s,MontoCancelado=%s
              WHERE Factura=%s AND Cuota=1 AND Dias=%s AND MontoCuota=0 AND MontoPrincipal=0 AND MontoCancelado=0""",
              p['total'],p['total'],paid,f,days or 1)
    add(c,'pgdocumentospreimp',result['kind'],f,result['sequence'],0,1,result['number'],now,p['total'],round(g-gd,4),*audit)
    if r:
        add(c,'cobros',r,code,now,now,1,paid,ref,*audit)
        add(c,'cobrosdocumentos',r,'E','EFEC','Efectivo',1,paid)
        add(c,'cobrosfacturas',r,f,paid)
    for k,q,u,item,cost,qty,d,t,i,x in items:
        mutate(c,'UPDATE articulosbodegas SET Cant=Cant-%s,FechaUltVenta=NOW() WHERE Articulo=%s AND Bodega=1',q,k)
        mutate(c,'UPDATE artsservs SET CantDisponible=CantDisponible-%s,CantFacturada=CantFacturada-%s,FechaUltVenta=NOW() WHERE Articulo=%s',q,q,k)
    if gap is None:
        check(row(c,'SELECT MontoTotal-MontoCancelado+MontoNotas FROM facturas WHERE Factura=%s',f)==(0,),'cash balance')
        after=before
    else:
        after = round(debt(c,code)-gap,4)
    check(abs(after-before-p['balance'])<0.005, 'balance')
    if gap is None:
        c.execute("UPDATE clientes SET FechaUltVenta=NOW(),FechaUltPago=NOW() WHERE Cliente=%s",(code,))
        check(row(c,"SELECT MontoDeuda FROM clientes WHERE Cliente=%s",code)==(before,), 'cash debt')
    else:
        mutate(c,"""UPDATE clientes SET MontoDeuda=%s,FechaUltVenta=NOW(),
                    FechaUltPago=IF(%s,NOW(),FechaUltPago) WHERE Cliente=%s AND MontoDeuda=%s""",
               after, int(bool(r)),code,before)
    check(row(c,"""SELECT MontoTotal,MontoCancelado,DigitalConsec,DigitalEnviaCliente+0,
          DigitalClave IS NULL,DigitalEmail IS NULL,Preimpresos FROM facturas WHERE Factura=%s""",f)
          ==(p["total"],paid,0,0,1,1,result['number']),'neutrality')
    check(row(c,"""SELECT Documento,Clave FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
          WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1 AND Preimpreso=%s""",
          result['kind'],result['sequence'])==(f,result['number']), 'uniqueness')
    if 'original' in p:
        result.update(original=p['original'],tax=p['tax'],discount=round(gd+ed,4),gap=gap)
    result.update(debt=round(after,4),stock=[[k,qty-q] for k,q,u,item,cost,qty,d,t,i,x in items])
    return result


def create(c, p, s):
    if 'items' in p:
        return settle_order(c,p,s)
    code, box, days = p['code'], p['box'], p['days']
    ref, paid = p['ref'], p['total']-p['balance']
    check(row(c,'SELECT CURRENT_DATE()')[0]==dt.date.fromisoformat(p['date']), 'day')
    saved, = row(c,'SELECT receipt FROM '+R+' WHERE op=%s FOR UPDATE','SO'+ref)
    so=json.loads(saved)
    check((so['native'],so['odoo'],so['order'],so['code'],so['ref'],so['status'])==
          (p['native'],p['origin'],p['order'],code,ref,'prefactura'), 'origin')
    result = allocate(c,p,s['seq'][0])
    f, r = result['native'], result['receipt']
    name,credit,limit,before = row(c,"""SELECT ClienteNomb,TipoCredito,LimiteCredito,MontoDeuda
        FROM clientes WHERE Cliente=%s FOR UPDATE""",code)
    check(name==BOX[box][1] and credit==30 and before+p['balance']<=limit and before==debt(c,code)
          and row(c,'SELECT Vendedor FROM clientesvendedores WHERE Cliente=%s',code)==('044',)
          and row(c,'SELECT COUNT(*) FROM facturas WHERE Cliente=%s AND PedidoCliente=%s',code,ref)==(1,),
          'customer')
    item,cost,iva,qty,reserved = row(c,"""SELECT ArticuloNomb,CostoUnit,IVA,CantDisponible,CantFacturada
        FROM artsservs WHERE Articulo=272 AND Retenido=0 FOR UPDATE""")
    check(iva==0.13 and qty>=reserved>=1 and row(c,"""SELECT Cant FROM articulosbodegas
        WHERE Articulo=272 AND Bodega=1 AND Deshabilitado=0 FOR UPDATE""")== (qty,), 'stock')
    now, = row(c,'SELECT NOW()')
    audit = ('ERP78',box,now)
    check(row(c,"""SELECT Cliente,PedidoCliente,Observaciones,Estacion,TipoCredito FROM facturas
        WHERE Factura=%s AND Usuario='ERP78' AND Anulada=0 AND FechaVenta IS NULL AND Impresiones=0
        AND Vendedor='044' AND Preimpresos IS NULL AND MontoTotal=2373 AND MontoCancelado=0
        AND MontoImptoVenta=273 AND SubtotalGravable=2100 AND MontoNotas=0 AND EnUso=0 AND DigitalConsec=0
        AND DigitalClave IS NULL AND DigitalEnviaCliente=0 FOR UPDATE""",f)==(code,ref,p['order'],box,days),'pending')
    check(row(c,'SELECT Articulo,CantVendida,PrecioUnit,TipoIVA FROM facturasdet WHERE Factura=%s FOR UPDATE',f)
          ==(272,1,2100,'08'), 'pending line')
    check(row(c,"""SELECT COUNT(*) FROM pgdocumentospreimp FORCE INDEX(PRIMARY)
          WHERE TipoDocumento IN ('FAC','FEL','TEL') AND Documento=%s""",f)==(0,), 'existing preprint')
    mutate(c,"""UPDATE facturas SET FechaVenta=NOW(),Impresiones=1,Preimpresos=%s,
          MontoCancelado=%s,FechaCancelado=%s,FechaActualizacion=NOW()
          WHERE Factura=%s AND Impresiones=0 AND FechaVenta IS NULL""",result['number'],paid,None if days else now,f)
    mutate(c,"""UPDATE facturasformapago SET MontoCuota=2373,MontoPrincipal=2373,MontoCancelado=%s
          WHERE Factura=%s AND Cuota=1 AND Dias=%s AND MontoCuota=0 AND MontoPrincipal=0 AND MontoCancelado=0""",
          paid,f,days or 1)
    add(c,'pgdocumentospreimp',result['kind'],f,result['sequence'],0,1,result['number'],now,2373,2100,*audit)
    if r:
        add(c,'cobros',r,code,now,now,1,paid,ref,*audit)
        add(c,'cobrosdocumentos',r,'E','EFEC','Efectivo',1,paid)
        add(c,'cobrosfacturas',r,f,paid)
    mutate(c,'UPDATE articulosbodegas SET Cant=Cant-1,FechaUltVenta=NOW() WHERE Articulo=272 AND Bodega=1')
    mutate(c,'UPDATE artsservs SET CantDisponible=CantDisponible-1,CantFacturada=CantFacturada-1,FechaUltVenta=NOW() WHERE Articulo=272')
    after = debt(c,code)
    check(after==before+p['balance'], 'balance')
    mutate(c,"""UPDATE clientes SET MontoDeuda=%s,FechaUltVenta=NOW(),
                FechaUltPago=IF(%s,NOW(),FechaUltPago) WHERE Cliente=%s AND MontoDeuda=%s""",
           after, int(bool(r)),code,before)
    check(row(c,"""SELECT MontoTotal,MontoCancelado,DigitalConsec,DigitalEnviaCliente+0,
          DigitalClave IS NULL,DigitalEmail IS NULL,Preimpresos FROM facturas WHERE Factura=%s""",f)
          ==(2373,paid,0,0,1,1,result['number']),'neutrality')
    check(row(c,"""SELECT Documento,Clave FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
          WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1 AND Preimpreso=%s""",
          result['kind'],result['sequence'])==(f,result['number']), 'uniqueness')
    result.update(debt=int(after),stock=int(qty)-1)
    return result


def apply_event(m,observed):
    check(validate(m) in ('pos78','so78') and observed['commercial']['db']==D and
          observed['account']['db']=='pruebas_sgacontadata' and abs(time.time()-observed['utc'])<60,'scope')
    p,mid=m['payload'],m['message_id']
    key=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    start=time.monotonic()
    with session() as db:
        with db.cursor() as c:
            scope(c)
            c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
            saved=c.fetchone()
            if saved:
                check(saved[0]==key,'changed replay')
                db.rollback()
                return json.loads(saved[1])
            pre = p['op']=='so78'
            check(c.erp78_dispatch, 'warehouse grants')
            result=(reserve if pre else create)(c,p,observed['commercial'])
            if not pre:
                despacho.attach(c,p,result)
            mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,('SO' if pre else '')+p['ref'],key,json.dumps(result))
        db.commit()
        print('POS SQL commit ms',p['ref'],round((time.monotonic()-start)*1000),flush=True)
        return result


def confirm(p,r,s):
    if 'dispatch' in r:
        with session() as db, db.cursor() as c:
            scope(c)
            despacho.record(c,p,r,verify=True)
            db.rollback()
    if 'items' in p and p['code'] not in ('T26OD','T261A','T261B'):
        # Windows only exposes its synthetic sample and the global counters.
        # Re-read the acknowledged primary key on a distinct connection.
        paid=0 if p['op']=='so78' else p['total']-p['balance']
        check(s['db']==D and s['seq'][0]['Factura']>=r['native'],'ODBC internal')
        with session() as db, db.cursor() as c:
            scope(c)
            check(row(c,"""SELECT Cliente,PedidoCliente,MontoTotal,MontoCancelado,Impresiones,DigitalClave IS NULL
                   FROM facturas WHERE Factura=%s AND Usuario='ERP78' AND Anulada=0 AND DigitalConsec=0""",
                   r['native'])==(p['code'],p['ref'],p['total'],paid,int(p['op']=='pos78'),1),'cross check')
            if 'original' in p and p['op']=='pos78':
                check(row(c,"""SELECT Preimpresos,MontoImptoVenta,ROUND(DesctoGravable+DesctoExento,4),
                     MontoTotal-MontoCancelado+MontoNotas,Observaciones,Estacion,Vendedor
                     FROM facturas WHERE Factura=%s""",r['native'])==
                      (r['number'],p['tax'],r['discount'],p['balance'],label(p),p['box'],p['seller']),'replay crosscheck')
                check(row(c,"""SELECT COUNT(*) FROM pgdocumentospreimp WHERE TipoDocumento=%s AND Documento=%s
                          AND Preimpreso=%s AND Clave=%s""",r['kind'],r['native'],r['sequence'],r['number'])==(1,),'series')
            if r.get('receipt'):
                check(s['seq'][0]['Cobro']>=r['receipt'] and row(c,'SELECT MontoCancelado FROM cobrosfacturas WHERE Factura=%s AND Cobro=%s',r['native'],r['receipt'])==(paid,),'receipt')
        return {p['op']:r,'native':r['native'],'detail':p['ref']+' · SGA '+str(r['native'])}
    sale = [x for x in s['sales'] if x['Factura']==r['native']]
    if p.get('op')=='so78':
        check(len(sale)==1 and not sale[0]['vendida'] and not sale[0]['Impresiones']
              and not sale[0]['anulada'] and sale[0]['Cliente']==p['code'] and sale[0]['PedidoCliente']==p['ref']
              and sale[0]['MontoTotal']==p['total'] and not sale[0]['MontoCancelado'], 'odbc pending')
        return dict(so78=r, native=r['native'], detail=f"{p['order']} · prefactura {r['native']}")
    check(len(sale)==1 and sale[0]['vendida'] and not sale[0]['anulada'] and sale[0]['Impresiones']==1
          and sale[0]['Cliente']==p['code'] and sale[0]['PedidoCliente']==p['ref']
          and sale[0]['MontoTotal']==p['total'] and sale[0]['MontoCancelado']==p['total']-p['balance'], 'odbc sale')
    if r['receipt']:
        check(any(x['Cliente']==p['code'] and x['Cobro']==r['receipt'] and x['impreso']
                  and x['MontoTotal']==p['total'] for x in s['receipts']), 'odbc receipt')
    check(any(x['Cliente']==p['code'] and x['MontoDeuda']==r['debt'] for x in s['customers']), 'odbc debt')
    return dict(pos78=r, native=r['native'], detail=f"{p['ref']} · {r['kind']} {r['sequence']} · saldo {p['balance']}")
