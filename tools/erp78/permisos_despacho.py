"""One-time ERP78 scope change. Run after backing up the two empty test ranges."""
import getpass
from pathlib import Path
import subprocess
import pymysql
from despacho import INSERT
from documentos import row, check
from pos78 import D, USER, session, scope

BASE = Path('/var/backups/sga-gateway-pruebas/erp78/despacho-44426998')


def main():
    check((D, USER) == ('pruebas_sgadata', 'erp78pos'), 'test writer')
    password = getpass.getpass()
    subprocess.run(['sha256sum','-c','SHA256SUMS'], cwd=BASE, check=True)
    # The challenge must belong to the unprivileged ODBC service.
    subprocess.run(['runuser', '-u', 'sgagwtest', '--', '/opt/sga-gateway/venv/bin/python',
                    '-B', '-c', 'from aviso import fresh; from intercambio import check; o=fresh(); '
                    'check(o["commercial"]["db"]=="pruebas_sgadata" and '
                    'o["account"]["db"]=="pruebas_sgacontadata", "ODBC")'], check=True)
    with session() as db, db.cursor() as c:
        scope(c)
        check(c.erp78_returns and not c.erp78_dispatch, 'prior permissions')
    with pymysql.connect(host='127.0.0.1', user='sga', password=password, database=D,
                         autocommit=True) as db, db.cursor() as c:
        check(row(c,'SELECT DATABASE(),@@log_bin') == (D,0), 'copy')
        rules = []
        for t, columns in INSERT.items():
            check(row(c, 'SELECT ENGINE FROM information_schema.tables WHERE table_schema=%s AND table_name=%s',
                      D,t)==('InnoDB',), 'engine')
            check(row(c, 'SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=%s AND event_object_table=%s',
                      D,t)==(0,), 'warehouse trigger')
            check(row(c,'SELECT COUNT(*) FROM '+D+'.'+t+' WHERE Factura BETWEEN 1864133 AND 1864455')==(0,), 'empty range')
            rules.append('SELECT, INSERT ('+columns+') ON '+D+'.'+t)
        applied = []
        try:
            for rule in rules:
                c.execute('GRANT '+rule+" TO 'erp78pos'@'127.0.0.1'")
                applied.append(rule)
            with session() as test, test.cursor() as cur:
                scope(cur)
                check(cur.erp78_dispatch and cur.erp78_returns, 'rights')
        except Exception:
            for rule in reversed(applied):
                c.execute('REVOKE '+rule+" FROM 'erp78pos'@'127.0.0.1'")
            raise
        print('ERP78 verified: SELECT and column INSERT on two warehouse tables, no updates')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Blocked', type(exc).__name__, exc.args[0] if isinstance(exc, ValueError) or
              (exc.args and isinstance(exc.args[0],int)) else 'scope')
        raise SystemExit(1)
