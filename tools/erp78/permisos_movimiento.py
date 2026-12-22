"""Apply only the approved test movement grant after a scoped backup."""
import os
import getpass
import pymysql
from provisionar_pos import USER, D
import provisionar_pos as setup
from pathlib import Path
import subprocess
from documentos import row, check
from pos78 import session, scope, MOVEMENT, STOCK_ADD
from instalar_avisos import definitions, OWNER


def main():
    os.umask(0o077)
    assert USER=='erp78pos' and D=='pruebas_sgadata'
    setup.BACKUP='/var/backups/sga-gateway-pruebas/erp78/stock-44426998'
    with session() as conn,conn.cursor() as c:
        scope(c)
        check(c.erp78_extended and not c.erp78_movements,'original rights')
    password=getpass.getpass()
    if not (Path(setup.BACKUP)/'SHA256SUMS').exists():
        setup.backup(password)
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=setup.BACKUP,check=True)
    with pymysql.connect(host='127.0.0.1',user='sga',password=password,database=D,autocommit=True) as db:
        with db.cursor() as c:
            check(row(c,"SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE User=%s AND Host='127.0.0.1'",USER)==(D,1),'identity')
            c.execute('SELECT trigger_name,definer,action_statement FROM information_schema.triggers WHERE trigger_schema=%s',(D,))
            expected={n:(OWNER+'@127.0.0.1',''.join(q.split('FOR EACH ROW ')[1].split())) for n,q in definitions()}
            check({n:(u,''.join(b.split())) for n,u,b in c.fetchall()}==expected,'triggers')
            check(row(c,"SELECT engine FROM information_schema.tables WHERE table_schema=%s AND table_name=%s",D,MOVEMENT)==('InnoDB',),'engine')
            check(row(c,"SELECT Ajuste,(SELECT MAX(Consec) FROM articulosfisicoaju) FROM pgconsecutivos WHERE Llave=0")== (30496,30496),'counter')
            c.execute("GRANT SELECT,INSERT ("+STOCK_ADD[MOVEMENT]+") ON pruebas_sgadata.articulosfisicoaju TO 'erp78pos'@'127.0.0.1'")
            try:
                c.execute("GRANT UPDATE (Ajuste) ON pruebas_sgadata.pgconsecutivos TO 'erp78pos'@'127.0.0.1'")
            except Exception:
                c.execute("REVOKE SELECT,INSERT ("+STOCK_ADD[MOVEMENT]+") ON pruebas_sgadata.articulosfisicoaju FROM 'erp78pos'@'127.0.0.1'")
                raise
    with session() as db:
        with db.cursor() as c:
            scope(c)
            check(c.erp78_movements,'rights')
    print('Ready movements on',D)


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Blocked',type(exc).__name__,exc.args[0] if exc.args and isinstance(exc.args[0],int) else 'scope')
        raise SystemExit(1)
