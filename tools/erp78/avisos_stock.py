"""Install 6 tiny AFTER triggers on the ERP78 copy only, leaving all stock values intact."""
import getpass
import hashlib
import json
import os
from pathlib import Path
import pymysql

from instalar_avisos import SRC, LAB, OWNER, definitions, ensure, login

BACKUP=Path('/var/backups/sga-gateway-pruebas/erp78/stock-44426998-v1')
COLUMNS={
    'artsservs':('Articulo','CantDisponible','CantDisponibleDet','CantFacturada','CantFacturadaDet',
                 'NumeroUnidades','Retenido','PorLote','Servicio','Combo'),
    'articulosbodegas':('Articulo','Bodega','Cant','CantDet','Deshabilitado')
}
ACCOUNT="'erp78notify'@'127.0.0.1'"


def changes():
    for table,cols in COLUMNS.items():
        for op in ['INSERT','UPDATE','DELETE']:
            name='erp78_qty_'+table+'_'+op[0].lower()
            def emit(ref,extra=''):
                wh=' AND '+ref+'.Bodega=1' if table=='articulosbodegas' else ''
                return (f"IF {ref}.Articulo>0{wh}{extra} THEN INSERT INTO {LAB}.erp78_outbox"
                        f"(topic,entity) VALUES ('qty78',{ref}.Articulo); END IF;")
            if op=='UPDATE':
                changed=' OR '.join(f'NOT(NEW.{field} <=> OLD.{field})' for field in cols)
                gone=' OR NEW.Bodega<>1' if table=='articulosbodegas' else ''
                old=emit('OLD',f' AND (OLD.Articulo<>NEW.Articulo{gone})')
                sql='IF '+changed+' THEN '+old+' '+emit('NEW')+' END IF;'
            else:
                sql=emit('NEW' if op=='INSERT' else 'OLD')
            yield name,(f'CREATE DEFINER={ACCOUNT} TRIGGER {SRC}.{name} AFTER {op} ON {SRC}.{table} '
                        f'FOR EACH ROW BEGIN {sql} END')


def install():
    ensure((SRC,LAB,OWNER)==('pruebas_sgadata','pruebas_e2e_261219','erp78notify'),'scope')
    os.umask(0o077)
    password=getpass.getpass()
    with login('sga',password,SRC) as db, db.cursor() as c:
        c.execute("SELECT DATABASE(),@@log_bin")
        ensure(c.fetchone()==(SRC,0),'test copy')
        c.execute("SET SESSION lock_wait_timeout=3")
        c.execute("SELECT table_name,engine FROM information_schema.tables WHERE table_schema=%s AND table_name IN %s",(SRC,tuple(COLUMNS)))
        ensure(dict(c.fetchall())==dict.fromkeys(COLUMNS,'InnoDB'),'engines')
        def triggers():
            c.execute("SELECT trigger_name,definer,action_statement FROM information_schema.triggers WHERE trigger_schema=%s",(SRC,))
            return {name:(user,''.join(body.split())) for name,user,body in c.fetchall()}
        def spec(entries):
            return {n:(OWNER+'@127.0.0.1',''.join(sql.split('FOR EACH ROW ')[1].split())) for n,sql in entries}
        orig=triggers()
        ensure(orig==spec(definitions()),'existing triggers')
        c.execute("SELECT table_name,privilege_type FROM information_schema.table_privileges WHERE table_schema=%s AND grantee=%s AND table_name IN %s",(SRC,ACCOUNT,tuple(COLUMNS)))
        ensure(not c.fetchall(),'new grants')
        c.execute(f"SELECT COUNT(*) FROM {LAB}.erp78_outbox WHERE topic='qty78'")
        ensure(c.fetchone()==(0,),'new queue')
        before={'scope':SRC,'triggers_before':sorted(orig),'add':list(dict(changes())),'schema':{}}
        for t in COLUMNS:
            c.execute(f'SHOW CREATE TABLE {SRC}.{t}')
            before['schema'][t]=c.fetchone()[1]
        path=BACKUP/'schema-stock.json'
        if path.exists():
            ensure(json.loads(path.read_bytes())==before,'preimage')
        else:
            with path.open('xb') as f:
                f.write(json.dumps(before,sort_keys=True).encode())
            (BACKUP/'schema-stock.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest()+'  schema-stock.json\n')
        grants=[]
        added=[]
        try:
            for t in COLUMNS:
                c.execute(f"GRANT SELECT, TRIGGER ON {SRC}.{t} TO {ACCOUNT}")
                grants.append(t)
            for name,statement in changes():
                c.execute(statement)
                added.append(name)
            ensure(triggers()=={**orig,**spec(changes())},'trigger comparison')
        except Exception:
            for name in reversed(added):
                c.execute(f'DROP TRIGGER {SRC}.{name}')
            for t in reversed(grants):
                c.execute(f'REVOKE SELECT, TRIGGER ON {SRC}.{t} FROM {ACCOUNT}')
            raise
        print('Verified',len(added),'new triggers;',len(orig),'unchanged;',SRC,'only')


if __name__=='__main__':
    try:
        install()
    except Exception as exc:
        print('Blocked',type(exc).__name__,exc.args[0] if isinstance(exc,(ValueError,pymysql.Error)) else 'unexpected')
        raise SystemExit(1)
