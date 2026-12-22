"""Extend just the POS staging writer for the four test cash refunds."""
from pathlib import Path
import os, subprocess, getpass
import pymysql
from pos78 import scope, session, USER, D, REFUND_EDIT as NEW_EDIT
NEW_ADD={}
from instalar_avisos import definitions, OWNER
from documentos import row, check


def main():
    os.umask(0o077)
    check(USER=='erp78pos' and D=='pruebas_sgadata','test writer')
    base=Path('/var/backups/sga-gateway-pruebas/erp78/corte-44426998')
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=base,check=True)
    with session() as db,db.cursor() as c:
        scope(c)
        check(c.erp78_movements and c.erp78_finance and not c.erp78_returns,'existing permissions')
    password=getpass.getpass()
    with pymysql.connect(host='127.0.0.1',user='sga',password=password,database=D,autocommit=True) as db,db.cursor() as c:
        check(row(c,'SELECT DATABASE()')==(D,), 'scope')
        c.execute('SELECT trigger_name,definer,action_statement FROM information_schema.triggers WHERE trigger_schema=%s',(D,))
        expected={n:(OWNER+'@127.0.0.1',''.join(q.split('FOR EACH ROW ')[1].split())) for n,q in definitions()}
        check({n:(u,''.join(b.split())) for n,u,b in c.fetchall()}==expected,'triggers')
        todo=[]
        for t in sorted(set(NEW_ADD)|set(NEW_EDIT)):
            check(row(c,'SELECT engine FROM information_schema.tables WHERE table_schema=%s AND table_name=%s',D,t)==('InnoDB',),'engine')
            rules=['SELECT'] if t in ('notasventa','notasventaart') else []
            if t in NEW_ADD:
                rules.append('INSERT ('+NEW_ADD[t]+')')
            if t in NEW_EDIT:
                rules.append('UPDATE ('+NEW_EDIT[t]+')')
            todo.append(','.join(rules)+' ON pruebas_sgadata.'+t)
        done=[]
        try:
            for rule in todo:
                c.execute('GRANT '+rule+" TO 'erp78pos'@'127.0.0.1'")
                done.append(rule)
            with session() as test,test.cursor() as cur:
                scope(cur)
                check(cur.erp78_finance and cur.erp78_returns,'verification')
        except Exception:
            for rule in reversed(done):
                c.execute('REVOKE '+rule+" FROM 'erp78pos'@'127.0.0.1'")
            raise
    print('Validated 3 scoped table grants on pruebas_sgadata.')


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Blocked',type(exc).__name__,exc.args[0] if exc.args and isinstance(exc.args[0],int) else 'scope')
        raise SystemExit(1)
