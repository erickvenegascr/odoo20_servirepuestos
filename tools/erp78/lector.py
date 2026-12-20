"""Alta única del lector de la estación de pruebas. No almacena la clave de administración."""
import getpass, grp, hashlib, os, secrets, subprocess, tempfile
from pathlib import Path
import pymysql

share = Path('/media/datos/shares/sgadatos/VER13_PRUEBAS')
pin = 'fb91a2a2757a838ed7316c3a09551bd355978b99'
dest = Path('/etc/sga-gateway-pruebas/odbc-78.key')
user = 'odbc78test'
host = '192.168.2.78'
db = 'pruebas_sgadata'
tables = {
    'pgconsecutivos': 'Llave,Factura,Pedido,Cobro,Pago,NotaVenta,NotaCompra,Recibo',
    'artsservs': 'Articulo,Clasificacion,CantDisponible,CantFacturada,CantPedida',
    'clientes': 'Cliente,MontoDeuda,TipoCredito',
    'facturas': 'Cliente,Factura,PedidoCliente,MontoTotal,MontoCancelado,FechaVenta,Impresiones,Anulada',
    'cobros': 'Cliente,Cobro,MontoTotal,FechaImpresion',
    'pedidos': 'Pedido,Proveedor,Procesado',
    'pedidosarticulos': 'Pedido,Articulo,CantPedida,CantRecibida,UltCostoCotizado',
    'cuentaspagardet': 'Acreedor,Factura,Monto,MontoCancelado,MontoPagosPend,MontoNotas,Retencion',
    'pagos': 'Acreedor,Pago,Monto,Aplicado,Transfer',
}
def main():
    os.umask(0o077)
    cert = (share/'odbc-read-261219.cer').read_bytes()
    # Compare Windows certificate thumbprint as shown on the RDP console.
    if dest.exists() or hashlib.sha1(cert).hexdigest() != pin:
        raise ValueError('reader exists or wrong Windows certificate')
    key = secrets.token_hex(30).encode('ascii')
    with tempfile.NamedTemporaryFile() as tmp:
        tmp.write(subprocess.check_output(['openssl','x509','-inform','DER'],input=cert))
        tmp.flush()
        envelope = subprocess.check_output(['openssl','cms','-encrypt','-binary','-aes256',
                                             '-outform','PEM',tmp.name],input=key)
    con = pymysql.connect(user='sga',password=getpass.getpass(),host='127.0.0.1',database=db,autocommit=True)
    with con.cursor() as c:
        c.execute('SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE User=%s',(user,))
        if c.fetchone() != (db,0):
            raise ValueError('database or identity')
        c.execute('CREATE USER %s@%s IDENTIFIED BY %s',(user,host,key.decode()))
        try:
            for table,cols in tables.items():
                c.execute('GRANT SELECT ('+cols+') ON pruebas_sgadata.'+table+' TO %s@%s',(user,host))
            c.execute('GRANT SELECT ON pruebas_sgacontadata.centroscosto TO %s@%s',(user,host))
            with dest.open('xb') as fp:
                fp.write(key)
                os.fchown(fp.fileno(),0,grp.getgrnam('sgagwtest').gr_gid)
                os.fchmod(fp.fileno(),0o640)
            with (share/'lector78.cms').open('xb') as fp:
                fp.write(envelope)
                os.fchmod(fp.fileno(),0o644)
        except Exception:
            c.execute('DROP USER %s@%s',(user,host))
            raise
    con.close()
    print('OK lector restringido a las dos copias, host',host)
if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Error',type(exc).__name__,exc.args[0] if isinstance(exc.args[0],int) else 'config')
        raise SystemExit(1)
