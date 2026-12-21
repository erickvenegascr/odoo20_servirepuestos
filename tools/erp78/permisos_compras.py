"""One-time provisioning and scoped copy of the affected test data."""
import getpass
import grp
import hashlib
import json
import os
from pathlib import Path
import secrets

import pymysql

from avisos_stock import changes
from instalar_avisos import OWNER, definitions
from compras import D, R, INS, EDIT, KEY, USER, TABLES, check, row, session, scope

BACK = Path('/var/backups/sga-gateway-pruebas/erp78/compras-44426998')
FILTERS = {
    'clientes':"Cliente IN ('T26OD','T261A')", 'proveedores':"Proveedor='ZQ1'",
    'cuentaspagar':"Proveedor='ZQ1'",'cuentaspagardet':"Acreedor='ZQ1'",
    'pgconsecutivos':'Llave=0', 'artsservs':'Articulo=272', 'articulosbodegas':'Articulo=272 AND Bodega=1',
    'articulosproveedor':"Articulo=272 AND Proveedor='ZQ1'",'pedidos':'Pedido=57057','pedidosarticulos':'Pedido=57057',
    'facturas':'Factura IN (1864115,1864120)','facturasformapago':'Factura IN (1864115,1864120)',
    'pagos':"Acreedor='ZQ1'",'recibos':"Proveedor='ZQ1'"}


def main():
    os.umask(0o077)
    check(not KEY.exists() and D=='pruebas_sgadata' and R=='pruebas_e2e_261219.erp78_receipt','target')
    with pymysql.connect(host='127.0.0.1',database=D,user='sga',password=getpass.getpass(),
                         autocommit=True) as db,db.cursor() as c:
        check(row(c,"SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE user=%s",USER)==(D,0),'account')
        c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND engine='InnoDB'",(D,))
        check(TABLES<={t for t, in c.fetchall()},'engines')
        c.execute("SELECT trigger_name,definer,action_statement FROM information_schema.triggers WHERE trigger_schema=%s",(D,))
        expected={n:(OWNER+'@127.0.0.1',''.join(q.split('FOR EACH ROW ')[1].split()))
                  for n,q in list(definitions())+list(changes())}
        check({n:(u,''.join(b.split())) for n,u,b in c.fetchall()}==expected,'triggers')
        c.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT')
        data={}
        for t,where in FILTERS.items():
            c.execute('SHOW INDEX FROM '+t+" WHERE Key_name='PRIMARY'")
            keys=','.join(x[4] for x in sorted(c.fetchall(),key=lambda item:item[3]))
            check(bool(keys),'primary key')
            columns=keys+','+EDIT[t]
            c.execute('SELECT '+columns+' FROM '+t+' WHERE '+where)
            data[t]=[where,columns,c.fetchall()]
        db.rollback()
        path=BACK/'before'/'balances.json'
        with path.open('x') as f:
            json.dump(data,f,default=str)
        print('backup',hashlib.sha256(path.read_bytes()).hexdigest(),flush=True)
        key=secrets.token_hex(30)
        c.execute("CREATE USER %s@'127.0.0.1' IDENTIFIED BY %s",(USER,key))
        try:
            for t in sorted(TABLES):
                rights=['SELECT']
                for perm,cols in [('INSERT',INS),('UPDATE',EDIT)]:
                    if t in cols:
                        rights.append(perm+' ('+cols[t]+')')
                c.execute('GRANT '+','.join(rights)+' ON '+D+'.'+t+" TO %s@'127.0.0.1'",(USER,))
            c.execute("GRANT SELECT,INSERT ON "+R+" TO %s@'127.0.0.1'",(USER,))
            with KEY.open('x') as f:
                f.write(key)
                os.fchown(f.fileno(),0,grp.getgrnam('sgagwtest').gr_gid)
                os.fchmod(f.fileno(),0o640)
            with session() as test,test.cursor() as cur:
                scope(cur)
        except Exception:
            c.execute("DROP USER %s@'127.0.0.1'",(USER,))
            if KEY.exists() and KEY.read_text()==key:
                KEY.unlink()
            raise
    print('verified',USER,D,len(TABLES))


if __name__=='__main__':
    try:
        main()
    except Exception as ex:
        print('error',type(ex).__name__,ex.args[0] if type(ex) is ValueError or type(ex.args[0]) is int else 'scope')
        raise SystemExit(1)
