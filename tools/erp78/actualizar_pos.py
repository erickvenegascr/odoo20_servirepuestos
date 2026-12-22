"""Upgrade only the local ERP78 test writer from direct sale to order settlement."""
import getpass
import pymysql
from provisionar_pos import USER, D, EDIT
from documentos import row, check
from pos78 import session, scope
from instalar_avisos import definitions, OWNER


def main():
    assert USER=='erp78pos' and D=='pruebas_sgadata'
    with pymysql.connect(host='127.0.0.1',user='sga',password=getpass.getpass(),database=D,autocommit=True) as db:
        with db.cursor() as c:
            check(row(c,"SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE User=%s AND Host='127.0.0.1'",USER)==(D,1),'identity')
            c.execute('SELECT trigger_name,definer,action_statement FROM information_schema.triggers WHERE trigger_schema=%s',(D,))
            expected={n:(OWNER+'@127.0.0.1',''.join(q.split('FOR EACH ROW ')[1].split())) for n,q in definitions()}
            check({n:(u,''.join(b.split())) for n,u,b in c.fetchall()}==expected,'triggers')
            for t in ('artsservs','facturas','facturasformapago'):
                c.execute('GRANT UPDATE ('+EDIT[t]+') ON '+D+'.'+t+" TO %s@'127.0.0.1'",(USER,))
    with session() as db:
        with db.cursor() as c:
            scope(c)
    print('Ready order settlement on',D)


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Blocked',type(exc).__name__,exc.args[0] if exc.args and isinstance(exc.args[0],int) else 'scope')
        raise SystemExit(1)
