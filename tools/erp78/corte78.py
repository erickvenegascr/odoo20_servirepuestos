"""One cut-off action per POS invoice, only the 23 signed test cases in this copy."""
import hashlib
import json
import time
import uuid

from intercambio import APP, check, validate
from documentos import row, mutate
from pos78 import scope, session, add, NOTES, NOTEITEM, D, R

CASES={1837959: [1864236,"00100001010000094272",2,5290,5290,0],
       1837995: [1864451,"00100001040000591607",2,154202,154202,34202],
       1838010: [1864237,"00100001010000094273",2,77150,77150,0],
       1838016: [1864160,"00100001040000591349",1,12798,0,0],
       1838019: [1864163,"00100001040000591352",2,1539,0,0],
       1838027: [1864444,"00100001010000094296",2,6617,6617,0],
       1838050: [1864238,"00100001010000094274",1,50642,50642,0],
       1838060: [1864452,"00100001040000591608",2,136158,136158,116158],
       1838096: [1864445,"00100001010000094297",1,15167,15167,0],
       1838098: [1864446,"00100001040000591603",2,16040,16040,0],
       1838109: [1864239,"00100001010000094275",1,41014,41014,0],
       1838110: [1864240,"00100001010000094276",2,32205,32205,0],
       1838127: [1864253,"00100001010000094279",2,53039,53039,0],
       1838128: [1864254,"00100001040000591429",1,13768,13768,0],
       1838139: [1864263,"00100001040000591438",1,11368,0,0],
       1838187: [1864306,"00100001040000591476",1,15763,0,0],
       1838196: [1864453,"00100001040000591609",2,15133,15133,10008],
       1838240: [1864448,"00100001010000094298",1,2493,2493,0],
       1838241: [1864340,"00100001010000094287",2,47307,47307,0],
       1838246: [1864341,"00100001010000094288",1,4150,4150,0],
       1838252: [1864454,"00100001040000591610",1,125627,125627,0],
       1838274: [1864449,"00100001040000591605",1,14119,14119,0],
       1838295: [1864455,"00100001010000094299",2,38167,38167,18167]}
CASH={1838016:737398,1838019:737401,1838139:737494,1838187:737537}


def contract(mid,p):
    check(set(p)==set('action database source company currency run op original invoice box native number total before after receipts notes'.split()),'settlement keys')
    k=p['original']
    check(type(k) is int and k in CASES and type(p['invoice']) is int and p['invoice']>0
          and [p[x] for x in ('native','number','box','total','before','after')]==CASES[k]
          and mid==str(uuid.uuid5(uuid.UUID(APP),'ERP78/CUT'+str(k))),'settlement reference')
    check(isinstance(p['receipts'],list) and len(p['receipts'])<=2 and isinstance(p['notes'],list)
          and len(p['notes'])<=2 and all(type(n) is int and 0<v<=p['total'] for n,v in p['receipts'])
          and all(type(n) is int and t in (0,2,3) and 0<v<=p['total'] and 0<=tax<v for n,t,v,tax in p['notes']),
          'settlement detail')
    check(p['total']-sum(v for n,v in p['receipts'])-sum(v for n,t,v,tax in p['notes'])==p['after'],'settlement amount')


def record(cols,values):
    return {k:int.from_bytes(v,'big') if isinstance(v,bytes) and len(v)==1 else v for k,v in zip(cols,values)}


def returned(c,old,new,f,box):
    cols=NOTEITEM.split(',')
    c.execute('SELECT '+NOTEITEM+' FROM notasventaart WHERE NotaVenta=%s',(old,))
    result=[]
    for values in c.fetchall():
        item=record(cols,values)
        k=item['Articulo']
        check(item['Bodega']==item['Cant']==1 and not item['Servicio'] and
              row(c,"SELECT CantVendida FROM facturasdet WHERE Factura=%s AND Articulo=%s",f,k)[0]>=1,'item')
        qty,=row(c,'SELECT CantDisponible FROM artsservs WHERE Articulo=%s FOR UPDATE',k)
        check(row(c,'SELECT Cant FROM articulosbodegas WHERE Articulo=%s AND Bodega=1 FOR UPDATE',k)==(qty,),'warehouse')
        item.update(NotaVenta=new,Factura=f)
        mutate(c,'INSERT INTO notasventaart ('+NOTEITEM+') VALUES ('+','.join(['%s']*len(cols))+')',*item.values())
        mutate(c,'UPDATE artsservs SET CantDisponible=CantDisponible+1 WHERE Articulo=%s',k)
        mutate(c,'UPDATE articulosbodegas SET Cant=Cant+1 WHERE Articulo=%s AND Bodega=1',k)
        result.append(k)
    return result


def credit(c,p,old,kind,amount,tax,now):
    f,box=p['native'],p['box']
    seq,=row(c,'SELECT NotaVenta FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check(3138772<=seq<3138782 and row(c,'SELECT MAX(NotaVenta) FROM notasventa')==(seq,),'note counter')
    check(row(c,'SELECT EstacNotaVenta,Terminal FROM pgestaciones WHERE Estacion=%s FOR UPDATE',box)==(4,1),'NCE station')
    prev,=row(c,'SELECT UltNumNotaCredElec FROM pgestaciones WHERE Estacion=4 AND Terminal=1 FOR UPDATE')
    check(prev-44501==seq-3138772,'NCE series')
    n,idx=seq+1,prev+1
    number='0010000103'+str(idx).zfill(10)
    check(row(c,"""SELECT COUNT(*) FROM pgdocumentospreimp FORCE INDEX(Preimpreso)
         WHERE TipoDocumento='NCE' AND Serie=0 AND Terminal=1 AND Preimpreso=%s""",idx)==(0,),'NCE duplicate')
    cols=NOTES.split(',')
    v=record(cols,row(c,'SELECT '+NOTES+' FROM notasventa WHERE NotaVenta=%s AND Factura=%s AND Anulada=0',old,p['original']))
    check(v['MontoTotal']==amount and v['MontoImptoVenta']==tax and v['TipoNota']==kind,'note original')
    v.update(NotaVenta=n,FechaNota=now,Factura=f,Concepto='ERP78 PRUEBA '+str(old),
             Preimpresos=number,Usuario='ERP78',Estacion=box,FechaActualizacion=now)
    mutate(c,'UPDATE pgconsecutivos SET NotaVenta=%s WHERE Llave=0 AND NotaVenta=%s',n,seq)
    mutate(c,'UPDATE pgestaciones SET UltNumNotaCredElec=%s WHERE Estacion=4 AND UltNumNotaCredElec=%s',idx,prev)
    mutate(c,'INSERT INTO notasventa ('+NOTES+') VALUES ('+','.join(['%s']*len(cols))+')',*v.values())
    returned_items=returned(c,old,n,f,box)
    check(len(returned_items)==int(kind==0),'stock return')
    add(c,'pgdocumentospreimp','NCE',n,idx,0,1,number,now,amount,round(v['SubtotalGravable']-v['DesctoGravable'],4),'ERP78',box,now)
    check(row(c,"SELECT DigitalConsec,DigitalEnviaCliente+0,DigitalClave IS NULL,DigitalEmail IS NULL FROM notasventa WHERE NotaVenta=%s",n)==(0,0,1,1),'neutrality')
    return dict(source=old,native=n,number=number,amount=amount,kind=kind,tax=tax,items=returned_items)


def apply(c,p,observed):
    k=p['original']
    f,num,box,total,before,after=CASES[k]
    stamp,=row(c,'SELECT NOW()')
    base,seq,note=row(c,'SELECT Factura,Cobro,NotaVenta FROM pgconsecutivos WHERE Llave=0 FOR UPDATE')
    check((base,seq,note)==tuple(observed['commercial']['seq'][0][k] for k in ('Factura','Cobro','NotaVenta'))
          and base==1864455 and 737674<=seq<=737694 and row(c,'SELECT MAX(Cobro) FROM cobros')==(seq,),'counters')
    code,ref,days=row(c,"""SELECT Cliente,PedidoCliente,TipoCredito FROM facturas WHERE Factura=%s AND Preimpresos=%s
        AND Observaciones=%s AND Usuario='ERP78' AND Estacion=%s AND Anulada=0 AND Impresiones=1
        AND MontoTotal=%s AND MontoCancelado=%s AND MontoNotas=0 AND DigitalConsec=0 AND DigitalClave IS NULL FOR UPDATE""",
        f,num,'D261002-'+str(k),box,total,total-before)
    proof=json.loads(row(c,'SELECT receipt FROM '+R+' WHERE op=%s',ref)[0])
    check(proof['native']==f and proof['number']==num and proof['original']==k and proof['balance']==before,'POS link')
    check(row(c,'SELECT Cliente,MontoTotal,TipoCredito FROM facturas WHERE Factura=%s AND Anulada=0',k)==(code,total,days),'original')
    debt,=row(c,'SELECT MontoDeuda FROM clientes WHERE Cliente=%s FOR UPDATE',code)
    c.execute('SELECT Cobro,MontoCancelado FROM cobrosfacturas WHERE Factura=%s ORDER BY Cobro',(k,))
    check([list(x) for x in c.fetchall()]==p['receipts'],'source receipts')
    c.execute('SELECT NotaVenta,TipoNota,MontoTotal,MontoImptoVenta FROM notasventa WHERE Factura=%s AND Anulada=0 ORDER BY NotaVenta',(k,))
    check([list(x) for x in c.fetchall()]==p['notes'],'source notes')
    paid=sum(v for _,v in p['receipts'])
    credited=sum(v for _,_,v,t in p['notes'])
    check(row(c,'SELECT MontoCancelado,MontoNotas FROM facturas WHERE Factura=%s',k)==(paid,-credited),'cutoff')
    notes=[credit(c,p,*n,stamp) for n in p['notes']]
    receipts=[]
    if k in CASH:
        # In SGA the end-of-day cash receipt is net. Keep the initial event receipt immutable.
        r=CASH[k]
        check(r==proof['receipt'] and not days and total-paid==credited and after==0 and c.erp78_returns,'cash return')
        mutate(c,"UPDATE cobros SET MontoTotal=%s WHERE Cobro=%s AND Cliente=%s AND Usuario='ERP78' AND Observaciones=%s AND MontoTotal=%s",paid,r,code,ref,total)
        mutate(c,"UPDATE cobrosdocumentos SET Monto=%s WHERE Cobro=%s AND Modo='E' AND Monto=%s",paid,r,total)
        mutate(c,'UPDATE cobrosfacturas SET MontoCancelado=%s WHERE Cobro=%s AND Factura=%s AND MontoCancelado=%s',paid,r,f,total)
    else:
        check(days>0 and not proof['receipt'] and total==before,'credit')
        for old,amount in p['receipts']:
            mode,bank=row(c,"SELECT Modo,Banco FROM cobrosdocumentos WHERE Cobro=%s",old)
            check(mode in ('S','E') and bank in ('BCR','BSJ','BCAC','EFEC'),'mode')
            seq+=1
            mutate(c,'UPDATE pgconsecutivos SET Cobro=Cobro+1 WHERE Llave=0 AND Cobro=%s',seq-1)
            add(c,'cobros',seq,code,stamp,stamp,1,amount,'C'+str(old),'ERP78',box,stamp)
            add(c,'cobrosdocumentos',seq,mode,bank,'PRUEBA',1,amount)
            add(c,'cobrosfacturas',seq,f,amount)
            receipts.append([old,seq,amount])
        mutate(c,'UPDATE clientes SET MontoDeuda=MontoDeuda-%s,FechaUltPago=IF(%s,NOW(),FechaUltPago) WHERE Cliente=%s AND MontoDeuda=%s',
               total-after,int(bool(paid)),code,debt)
    check(row(c,'SELECT MontoDeuda FROM clientes WHERE Cliente=%s',code)==(debt-before+after,),'customer delta')
    mutate(c,'UPDATE facturas SET MontoNotas=%s,MontoCancelado=%s,FechaCancelado=%s,FechaSaldoCero=%s,FechaActualizacion=NOW() WHERE Factura=%s AND Usuario=%s',
        -credited,paid,None if after else stamp,None if after else stamp,f,'ERP78')
    remaining=total-after
    c.execute("SELECT Cuota,MontoCuota,MontoCancelado FROM facturasformapago WHERE Factura=%s ORDER BY Cuota FOR UPDATE",(f,))
    for i,value,previous in c.fetchall():
        part=min(remaining,value)
        remaining=round(remaining-part,2)
        if days and part:
            check(previous==0,'previous application')
            mutate(c,'UPDATE facturasformapago SET MontoCancelado=%s,FechaCancel=%s WHERE Factura=%s AND Cuota=%s',
                part,stamp if value==part else None,f,i)
    check(not remaining and row(c,'SELECT COALESCE(SUM(MontoCancelado),0) FROM cobrosfacturas WHERE Factura=%s',f)==(paid,),'applications')
    check(row(c,'SELECT MontoTotal-MontoCancelado+MontoNotas FROM facturas WHERE Factura=%s',f)==(after,),'due')
    return dict(original=k,native=f,number=num,notes=notes,receipts=receipts,paid=paid,balance=after,credit=credited)


def apply_event(m,observed):
    check(validate(m)=='corte78' and observed['commercial']['db']==D and observed['account']['db']=='pruebas_sgacontadata'
          and abs(time.time()-observed['utc'])<60,'scope')
    p,mid=m['payload'],m['message_id']
    key=hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    with session() as db,db.cursor() as c:
        scope(c)
        check(c.erp78_finance,'grants')
        c.execute('SELECT fingerprint,receipt FROM '+R+' WHERE mid=%s FOR UPDATE',(mid,))
        saved=c.fetchone()
        if saved:
            check(saved[0]==key,'changed replay')
            db.rollback()
            return json.loads(saved[1])
        result=apply(c,p,observed)
        mutate(c,'INSERT INTO '+R+' VALUES (%s,%s,%s,%s)',mid,'CUT'+str(p['original']),key,json.dumps(result))
        db.commit()
        return result


def confirm(p,r,s):
    check(s['db']==D and r['native']==p['native'] and r['balance']==p['after'],'confirmation')
    with session() as db,db.cursor() as c:
        scope(c)
        check(row(c,'SELECT Preimpresos,MontoTotal,MontoCancelado,MontoNotas FROM facturas WHERE Factura=%s',
              p['native'])==(p['number'],p['total'],r['paid'],-r['credit']),'reread')
        check(all(s['seq'][0]['NotaVenta']>=n['native'] for n in r['notes'])
              and all(s['seq'][0]['Cobro']>=a[1] for a in r['receipts']),'ODBC')
    return dict(corte78=r,native=r['native'],detail='Saldo a la fecha de copia · '+str(r['balance']))
