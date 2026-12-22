"""Commission the isolated inventory triggers. No net SGA change, no documents."""
from instalar_avisos import SRC,LAB,login,ensure
import getpass
import pymysql

ARTICLE=36582

def proof():
    ensure(SRC=='pruebas_sgadata' and LAB=='pruebas_e2e_261219','scope')
    with login('sga',getpass.getpass(),SRC) as db,db.cursor() as c:
        c.execute('SELECT DATABASE()')
        ensure(c.fetchone()==(SRC,),'destination')
        c.execute("SET SESSION innodb_lock_wait_timeout=3")
        c.execute("SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=%s AND trigger_name LIKE 'erp78\\_qty\\_%%' AND definer='erp78notify@127.0.0.1'",(SRC,))
        ensure(c.fetchone()==(6,),'hooks')
        def latest():
            c.execute(f"SELECT COALESCE(MAX(id),0) FROM {LAB}.erp78_outbox WHERE topic='qty78' AND entity=%s",(ARTICLE,))
            return c.fetchone()[0]
        def item():
            c.execute(f'SELECT * FROM {SRC}.artsservs WHERE Articulo=%s FOR UPDATE',(ARTICLE,))
            return c.fetchone()
        def hold(old,new):
            c.execute(f'UPDATE {SRC}.artsservs SET CantFacturada=%s,PGTS=PGTS WHERE Articulo=%s AND CantDisponible=4 AND CantFacturada=%s AND Retenido=0',(new,ARTICLE,old))
            ensure(c.rowcount==1,'fixture moved')
        try:
            db.begin()
            baseline=item()
            first=latest()
            hold(0,1)
            ensure(latest()>first,'missing wake')
            db.rollback()
            db.begin()
            ensure(item()==baseline and latest()==first,'rollback')
            # Both events commit together. The reader must observe only the final row.
            hold(0,1)
            hold(1,0)
            ensure(item()==baseline,'not identical')
            c.execute(f"SELECT id FROM {LAB}.erp78_outbox WHERE topic='qty78' AND entity=%s AND id>%s ORDER BY id",(ARTICLE,first))
            events=[r[0] for r in c.fetchall()]
            ensure(len(events)==2,'batch')
            db.commit()
            print('OK',ARTICLE,'rollback, identical full source row, committed events',events)
        except Exception:
            db.rollback()
            raise

if __name__=='__main__':
    try:
        proof()
    except Exception as exc:
        print('Blocked',type(exc).__name__,exc.args[0] if isinstance(exc,(ValueError,pymysql.Error)) else 'unexpected')
        raise SystemExit(1)
