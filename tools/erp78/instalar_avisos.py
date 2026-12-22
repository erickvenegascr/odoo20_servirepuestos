"""One-time isolated installer for the ERP78 test outbox. Run on .2 only."""
import getpass, grp, hashlib, json, os, secrets, sys
from pathlib import Path
import pymysql

SRC='pruebas_sgadata'
LAB='pruebas_e2e_261219'
KEY=Path('/etc/sga-gateway-pruebas/avisos78.key')
BACKUP=Path('/var/backups/sga-gateway-pruebas/erp78/tiemporeal-v1')
OWNER='erp78notify'
USER='erp78feed'
TABLES={
    'pgconsecutivos': ('u','Llave','{r}.Llave=0'),
    'pgestaciones': ('iud','Estacion','{r}.Estacion IN (4,15)'),
    'pgdocumentospreimp': ('iud','Documento',"{r}.TipoDocumento IN ('FAC','FEL','TEL','NCE','NDE','NOC')"),
    'facturas': ('iud','Factura',"{r}.Cliente IN ('T26OD','T261A','T261B')"),
    'facturasdet': ('iud','Factura','{r}.Articulo IN (272,1749)'),
    'cobros': ('iud','Cobro',"{r}.Cliente='T26OD'"),
    'pedidos': ('iud','Pedido',"{r}.Proveedor='ZQ1'"),
    'pedidosarticulos': ('iud','Pedido','{r}.Articulo=272'),
    'cuentaspagardet': ('iud','0',"{r}.Acreedor='ZQ1'"),
    'pagos': ('iud','Pago',"{r}.Acreedor='ZQ1'"),
}
ACTIONS={'i':'INSERT','u':'UPDATE','d':'DELETE'}
def definitions():
    for table,(actions,key,condition) in TABLES.items():
        for act in actions:
            ref='OLD' if act=='d' else 'NEW'
            cond=condition.format(r=ref)
            if act=='u':
                cond='('+cond+' OR '+condition.format(r='OLD')+')'
            num='0' if key=='0' else ref+'.'+key
            name='erp78_rt_'+table+'_'+act
            yield name, f"""CREATE TRIGGER {SRC}.{name} AFTER {ACTIONS[act]} ON {SRC}.{table}
                FOR EACH ROW BEGIN IF {cond} THEN
                INSERT INTO {LAB}.erp78_outbox(topic,entity) VALUES ('{table}.{act}',{num});
                END IF; END"""

def login(user,secret,db):
    return pymysql.connect(user=user,password=secret,host='127.0.0.1',database=db,
                           charset='utf8',autocommit=True,read_timeout=10,write_timeout=5)

def ensure(condition,name):
    if not condition:
        raise ValueError(name)

def install():
    os.umask(0o077)
    pw=getpass.getpass()
    admin=login('sga',pw,SRC)
    names=[n for n,_ in definitions()]
    with admin.cursor() as c:
        c.execute("SELECT DATABASE(),@@log_bin,@@datadir")
        ensure(c.fetchone()==(SRC,0,'/var/lib/mysql/'),'scope')
        c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s AND engine='InnoDB'",(SRC,))
        ensure(set(TABLES).issubset({t for t, in c.fetchall()}),'engine')
        c.execute("SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=%s",(SRC,))
        ensure(c.fetchone()==(0,),'existing triggers')
        c.execute("SELECT COUNT(*) FROM mysql.user WHERE User IN (%s,%s)",(USER,OWNER))
        ensure(c.fetchone()==(0,) and not KEY.exists(),'user')
        c.execute("SELECT COUNT(*) FROM "+LAB+".erp78_receipt")
        ensure(c.fetchone()==(8,),'fixture')
        c.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s AND table_name IN ('erp78_outbox','erp78_signal','erp78_lane','erp78_labdoc')",(LAB,))
        ensure(c.fetchone()==(0,),'target')
        meta={}
        for table in TABLES:
            c.execute('SHOW CREATE TABLE '+SRC+'.'+table)
            meta[table]=c.fetchone()[1]
        payload=json.dumps(dict(tables=meta,previous_triggers=[],added=names)).encode()
        with (BACKUP/'schema-before.json').open('xb') as f:
            f.write(payload)
        (BACKUP/'schema-before.sha256').write_text(hashlib.sha256(payload).hexdigest()+'  schema-before.json\n')
        c.execute(f"""CREATE TABLE {LAB}.erp78_outbox(
          id BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,topic VARCHAR(48) NOT NULL,entity BIGINT NOT NULL,
          created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,done TINYINT NOT NULL DEFAULT 0,KEY delivery(done,id)
          ) ENGINE=InnoDB""")
        # A lossy doorbell only. Never store a document or a counter in this table.
        c.execute(f"CREATE TABLE {LAB}.erp78_signal(id INT PRIMARY KEY,bitval TINYINT NOT NULL) ENGINE=MyISAM")
        c.execute(f"INSERT INTO {LAB}.erp78_signal VALUES(1,0)")
        c.execute(f"CREATE TABLE {LAB}.erp78_lane(id INT PRIMARY KEY,n BIGINT NOT NULL) ENGINE=InnoDB")
        c.execute(f"INSERT INTO {LAB}.erp78_lane VALUES(1,0)")
        c.execute(f"""CREATE TABLE {LAB}.erp78_labdoc(mid CHAR(36) PRIMARY KEY,origin CHAR(4) NOT NULL,
                    n BIGINT NOT NULL UNIQUE,previous BIGINT NOT NULL) ENGINE=InnoDB""")
        trigger_password=secrets.token_hex(30)
        feed_password=secrets.token_hex(30)
        for user,password in ((OWNER,trigger_password),(USER,feed_password)):
            c.execute("CREATE USER %s@'127.0.0.1' IDENTIFIED BY %s",(user,password))
        for t in TABLES:
            c.execute(f"GRANT SELECT, TRIGGER ON {SRC}.{t} TO '{OWNER}'@'127.0.0.1'")
        c.execute(f"GRANT TRIGGER,SELECT,INSERT ON {LAB}.erp78_outbox TO '{OWNER}'@'127.0.0.1'")
        c.execute(f"GRANT SELECT,UPDATE(bitval) ON {LAB}.erp78_signal TO '{OWNER}'@'127.0.0.1'")
        c.execute(f"GRANT SELECT,TRIGGER ON {LAB}.erp78_labdoc TO '{OWNER}'@'127.0.0.1'")
        c.execute(f"GRANT SELECT,UPDATE(done) ON {LAB}.erp78_outbox TO '{USER}'@'127.0.0.1'")
        c.execute(f"GRANT SELECT,UPDATE(n) ON {LAB}.erp78_lane TO '{USER}'@'127.0.0.1'")
        c.execute(f"GRANT SELECT,INSERT ON {LAB}.erp78_labdoc TO '{USER}'@'127.0.0.1'")
        with KEY.open('x') as f:
            f.write(feed_password)
            os.fchown(f.fileno(),0,grp.getgrnam('sgagwtest').gr_gid)
            os.fchmod(f.fileno(),0o640)
    with login(OWNER,trigger_password,LAB) as builder:
        with builder.cursor() as c:
            c.execute('SET SESSION lock_wait_timeout=3')
            c.execute(f"""CREATE TRIGGER {LAB}.erp78_wake AFTER INSERT ON {LAB}.erp78_outbox
                      FOR EACH ROW UPDATE {LAB}.erp78_signal SET bitval=1-bitval WHERE id=1""")
            c.execute(f"""CREATE TRIGGER {LAB}.erp78_shadow AFTER INSERT ON {LAB}.erp78_labdoc
                      FOR EACH ROW INSERT INTO {LAB}.erp78_outbox(topic,entity) VALUES('lab.i',NEW.n)""")
            added=[]
            try:
                for name,sql in definitions():
                    c.execute(sql)
                    added.append(name)
            except Exception:
                for name in reversed(added):
                    c.execute(f'DROP TRIGGER {SRC}.'+name)
                raise
    print('ready',len(added),'triggers on test copy only')

if __name__=='__main__':
    try:
        install()
    except Exception as e:
        import traceback
        print(type(e).__name__,e.args[0] if isinstance(e,(ValueError,pymysql.Error)) else '-',traceback.extract_tb(e.__traceback__)[-1].lineno)
        sys.exit(1)
