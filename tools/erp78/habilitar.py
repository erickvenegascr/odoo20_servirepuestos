"""One-time grants for ERP78 commercial tests on isolated copies only."""
import getpass
import grp
import os
from pathlib import Path
import secrets
import subprocess

import pymysql
from preparar import D, R
from observar import current

USER = 'erp78fin'
FILE = Path('/etc/sga-gateway-pruebas/erp78fin.key')
BACKUP = '/var/backups/sga-gateway-pruebas/erp78/aplicacion-v1'
ADD = {
    'cobros': 'Cobro,Cliente,FechaPago,FechaImpresion,TipoCambio,MontoTotal,Observaciones,Usuario,Estacion,FechaActualizacion',
    'cobrosfacturas': 'Cobro,Factura,MontoCancelado',
    'cobrosdocumentos': 'Cobro,Modo,Banco,Cheque,TipoCambio,Monto',
}
EDIT = {
    'pagos': 'Aplicado',
    'cuentaspagardet': 'MontoCancelado,MontoPagosPend',
    'cuentaspagar': 'MontoDeudaReal',
    'proveedores': 'MontoDeuda,FechaUltPago',
    'facturas': 'FechaVenta,Impresiones,MontoCancelado',
    'facturasformapago': 'MontoCuota,MontoPrincipal,MontoCancelado',
    'clientes': 'MontoDeuda,FechaUltVenta,FechaUltPago',
    'artsservs': 'CantDisponible,CantFacturada,FechaUltVenta',
    'articulosbodegas': 'Cant,FechaUltVenta',
    'pgconsecutivos': 'Cobro',
}
ONLY = set(ADD) | set(EDIT) | {'pagosfacturas','facturasdet','pgdocumentospreimp'}


def provision():
    os.umask(0o077)
    if FILE.exists() or current()['commercial']['db'] != D:
        raise ValueError('scope')
    secret = getpass.getpass()
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=BACKUP,check=True)
    with pymysql.connect(user='sga',password=secret,host='127.0.0.1',database=D,autocommit=True) as db:
        with db.cursor() as c:
            c.execute('SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE User=%s',(USER,))
            if c.fetchone() != (D,0):
                raise ValueError('existing account or wrong target')
            c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND engine='InnoDB'",(D,))
            if not ONLY.issubset({x[0] for x in c.fetchall()}):
                raise ValueError('engine')
            c.execute('SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=%s',(D,))
            if c.fetchone() != (0,):
                raise ValueError('triggers')
            key = secrets.token_hex(30)
            c.execute("CREATE USER %s@'127.0.0.1' IDENTIFIED BY %s",(USER,key))
            try:
                for table in sorted(ONLY):
                    rights = ['SELECT']
                    for verb, cols in [('INSERT',ADD),('UPDATE',EDIT)]:
                        if table in cols:
                            rights.append(verb+' ('+cols[table]+')')
                    c.execute('GRANT '+','.join(rights)+' ON '+D+'.'+table+" TO %s@'127.0.0.1'",(USER,))
                c.execute('GRANT SELECT,INSERT ON '+R+" TO %s@'127.0.0.1'",(USER,))
                with FILE.open('x') as f:
                    f.write(key)
                    os.fchown(f.fileno(),0,grp.getgrnam('sgagwtest').gr_gid)
                    os.fchmod(f.fileno(),0o640)
            except Exception:
                c.execute("DROP USER %s@'127.0.0.1'",(USER,))
                raise
    print('Ready',len(ONLY),'commercial tables in',D)


if __name__ == '__main__':
    try:
        provision()
    except Exception as exc:
        print('Blocked',type(exc).__name__,exc.args[0] if exc.args and isinstance(exc.args[0],int) else 'scope')
        raise SystemExit(1)
