"""One-time grants for ERP78 commercial tests on isolated copies only."""
import getpass
import grp
import os
from pathlib import Path
import secrets
import subprocess

import pymysql
from preparar import D, R
from aviso import fresh
from instalar_avisos import definitions, OWNER

from habilitar import ADD as CASH
from preparar import INSERTS
USER = 'erp78pos'
FILE = Path('/etc/sga-gateway-pruebas/erp78pos.key')
BACKUP = '/var/backups/sga-gateway-pruebas/erp78/pos-44426998'
ADD = dict(CASH,
    facturas=INSERTS['facturas']+',FechaVenta,Impresiones,Aprobada,Preimpresos,MontoCancelado,PorcInteresMor,CodActividad,FechaCancelado,DesctoGravable,SubtotalExento,DesctoExento,PorcExento',
    facturasdet=INSERTS['facturasdet']+',TipoIVA,DesctoAplicado,Exento,Exonera',
    facturasformapago=INSERTS['facturasformapago']+',MontoCuota,MontoPrincipal,MontoCancelado',
    pgdocumentospreimp='TipoDocumento,Documento,Preimpreso,Serie,Terminal,Clave,FechaImpresion,MontoPreimpreso,SubtotalGravable,Usuario,Estacion,FechaActualizacion')
EDIT = {
    'clientes':'MontoDeuda,FechaUltVenta,FechaUltPago',
    'artsservs':'CantDisponible,FechaUltVenta,CantFacturada',
    'facturas':'FechaVenta,Impresiones,Preimpresos,MontoCancelado,FechaCancelado,FechaActualizacion',
    'facturasformapago':'MontoCuota,MontoPrincipal,MontoCancelado',
    'articulosbodegas':'Cant,FechaUltVenta',
    'pgconsecutivos':'Factura,Cobro',
    'pgestaciones':'UltNumFacturaElec,UltNumTiqueteElec',
}
ONLY = set(ADD) | set(EDIT) | {'clientesvendedores'}


def backup(secret):
    import gzip
    import hashlib
    path = Path(BACKUP)
    assert D == 'pruebas_sgadata' and R == 'pruebas_e2e_261219.erp78_receipt'
    limits = {
        'clientes':"Cliente IN ('T261A','T26OD','T261B','02475','09042')", 'pgestaciones':'Estacion IN (1,2,4)',
        'artsservs':'Articulo IN (272,1749,12902,36949,34883,35756,3097)', 'articulosbodegas':'Articulo IN (272,1749,12902,36949,34883,35756,3097) AND Bodega=1',
        'pgconsecutivos':'Llave=0', 'facturas':'Factura>=1864115', 'facturasdet':'Factura>=1864115',
        'facturasformapago':'Factura>=1864115', 'cobros':'Cobro>=737361', 'cobrosdocumentos':'Cobro>=737361',
        'cobrosfacturas':'Cobro>=737361', 'pgdocumentospreimp':"TipoDocumento IN ('FEL','TEL') AND Documento>=1864115"}
    assert set(limits) == set(EDIT) | set(ADD)
    data = path/'antes.sql.gz'
    with gzip.open(data,'xb') as out:
        for table, where in list(limits.items())+[(R,'1=1')]:
            base, name = table.split('.') if table == R else (D,table)
            out.write(('USE '+base+';\n').encode())
            dump = subprocess.check_output(['mysqldump','-h127.0.0.1','-usga','--single-transaction',
                '--skip-lock-tables','--skip-add-locks','--no-create-info','--skip-triggers','--complete-insert',
                '--where='+where,base,name],env=dict(os.environ,MYSQL_PWD=secret))
            out.write(dump)
    with (path/'SHA256SUMS').open('x') as f:
        for name in ('antes.sql.gz','intercambio.py','retorno.py'):
            f.write(hashlib.sha256((path/name).read_bytes()).hexdigest()+'  '+name+'\n')

def provision():
    os.umask(0o077)
    if FILE.exists() or D != 'pruebas_sgadata':
        raise ValueError('scope')
    secret = getpass.getpass()
    subprocess.run(['runuser','-u','sgagwtest','--',os.sys.executable,'-B','-c',
                    "from aviso import fresh; assert fresh()['commercial']['db']=='pruebas_sgadata'"],check=True)
    if not (Path(BACKUP)/'SHA256SUMS').exists():
        backup(secret)
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd=BACKUP,check=True)
    with pymysql.connect(user='sga',password=secret,host='127.0.0.1',database=D,autocommit=True) as db:
        with db.cursor() as c:
            c.execute('SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE User=%s',(USER,))
            if c.fetchone() != (D,0):
                raise ValueError('existing account or wrong target')
            c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND engine='InnoDB'",(D,))
            if not ONLY.issubset({x[0] for x in c.fetchall()}):
                raise ValueError('engine')
            c.execute('SELECT trigger_name,definer,action_statement FROM information_schema.triggers WHERE trigger_schema=%s',(D,))
            expected = {n:(OWNER+'@127.0.0.1', ''.join(q.split('FOR EACH ROW ')[1].split())) for n,q in definitions()}
            if {n:(owner,''.join(body.split())) for n,owner,body in c.fetchall()} != expected:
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
