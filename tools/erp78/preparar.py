"""One-time provisioning. Reader and writer never share privileges."""
import getpass, grp, os, secrets, subprocess
from pathlib import Path
import pymysql

D='pruebas_sgadata'
R='pruebas_e2e_261219.erp78_receipt'
W='erp78test'
CFG=Path('/etc/sga-gateway-pruebas/erp78.key')
INSERTS={
 'clientes':'Cliente,ClienteNomb,TipoCredito,TipoCliente,LimiteCredito,FechaCreacion,Usuario,Estacion,FechaActualizacion',
 'clientesformapago':'Cliente,Dias,Porc,Cuota,Usuario,Estacion,FechaActualizacion',
 'clientesvendedores':'Cliente,Vendedor,Primario,Usuario,Estacion,FechaActualizacion',
 'pedidos':'Pedido,Proveedor,FechaPedido,DiasEntrega,Comentario,Usuario,Estacion,FechaActualizacion',
 'pedidosarticulos':'Pedido,PorMayor,Articulo,CantPedida,UltCostoCotizado,Usuario,Estacion,FechaActualizacion',
 'articulosproveedor':'Articulo,Proveedor,Prioridad,Usuario,Estacion,FechaActualizacion',
 'facturas':'Factura,TipoFactura,Cliente,ClienteNomb,Vendedor,FechaPedido,PedidoCliente,TipoCredito,ImptoVenta,Observaciones,SubtotalGravable,MontoImptoVenta,MontoTotal,Usuario,Estacion,FechaActualizacion',
 'facturasdet':'Factura,PorMayor,Articulo,Consec,CantVendida,ArticuloNomb,IVA,CostoUnit,PrecioUnit',
 'facturasformapago':'Factura,Dias,Porc,Cuota,Usuario,Estacion,FechaActualizacion',
 'cuentaspagar':'Proveedor,FacturaPrimaria,FechaDeuda,FormaPago,MontoPagarColones,MontoDeudaReal,Observaciones,Usuario,Estacion,FechaActualizacion',
 'cuentaspagardet':'Proveedor,FacturaPrimaria,Acreedor,Factura,Fecha,Monto,MontoImptoVenta,TipoCredito,TipoCambio,ImptoVenta,Generada,Actualizada,Usuario,Estacion,FechaActualizacion',
 'pagos':'Pago,Acreedor,Banco,FechaPago,TipoCambio,Monto,Motivo,Usuario,Estacion,FechaActualizacion',
 'pagosfacturas':'Pago,Factura,Monto'}
UPDATES={'pgconsecutivos':'Factura,Pedido,Pago','artsservs':'CantFacturada,CantPedida',
         'articulosproveedor':'CantPedida','proveedores':'MontoDeuda','cuentaspagardet':'MontoPagosPend'}
TABLES=set(INSERTS)|set(UPDATES)|{'vendedores','bancos','articulosbodegas'}

def setup():
    os.umask(0o077)
    if CFG.exists():
        raise ValueError('existing')
    subprocess.run(['sha256sum','-c','SHA256SUMS'],cwd='/var/backups/sga-gateway-pruebas/erp78',check=True)
    db=pymysql.connect(user='sga',password=getpass.getpass(),database=D,host='127.0.0.1',autocommit=True)
    with db.cursor() as c:
        c.execute('SELECT DATABASE(),COUNT(*) FROM mysql.user WHERE user=%s',(W,))
        if c.fetchone()!=(D,0):
            raise ValueError('scope')
        c.execute('SELECT TABLE_NAME FROM information_schema.tables WHERE table_schema=%s AND ENGINE="InnoDB"',(D,))
        if not TABLES.issubset({r[0] for r in c.fetchall()}):
            raise ValueError('engine')
        c.execute('SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=%s',(D,))
        if c.fetchone()[0]:
            raise ValueError('triggers')
        c.execute('CREATE TABLE '+R+' (mid CHAR(36) PRIMARY KEY, op VARCHAR(16) UNIQUE NOT NULL, fingerprint CHAR(64) NOT NULL, receipt TEXT NOT NULL) ENGINE=InnoDB')
        key=secrets.token_hex(30)
        c.execute("CREATE USER %s@'127.0.0.1' IDENTIFIED BY %s",(W,key))
        try:
            for t in TABLES:
                rights=['SELECT']
                if t in INSERTS: rights+=['INSERT ('+INSERTS[t]+')']
                if t in UPDATES: rights+=['UPDATE ('+UPDATES[t]+')']
                c.execute("GRANT "+','.join(rights)+" ON "+D+"."+t+" TO %s@'127.0.0.1'",(W,))
            c.execute("GRANT SELECT,INSERT ON "+R+" TO %s@'127.0.0.1'",(W,))
            with CFG.open('x') as f:
                f.write(key)
                os.fchown(f.fileno(),0,grp.getgrnam('sgagwtest').gr_gid)
                os.fchmod(f.fileno(),0o640)
        except Exception:
            c.execute("DROP USER %s@'127.0.0.1'",(W,))
            raise
    print('ERP78 isolated writer ready',len(TABLES))

if __name__=='__main__':
    try: setup()
    except Exception as exc:
        print('Error',type(exc).__name__,exc.args[0] if type(exc.args[0]) is int else 'scope')
        raise SystemExit(1)
