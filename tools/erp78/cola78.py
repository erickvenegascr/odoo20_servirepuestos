"""Committed events and a separate, non-fiscal contention fixture."""
import time
import uuid
from contextlib import contextmanager
import pymysql
from instalar_avisos import KEY, USER, LAB


@contextmanager
def connect():
    with pymysql.connect(user=USER,password=KEY.read_text(),host='127.0.0.1',database=LAB,
                         read_timeout=8,write_timeout=5,autocommit=False) as db:
        with db.cursor() as c:
            c.execute('SELECT DATABASE(),CURRENT_USER()')
            if c.fetchone()!=(LAB,USER+'@127.0.0.1'):
                raise ValueError('scope')
            c.execute('SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED')
            c.execute('SET SESSION innodb_lock_wait_timeout=4')
            yield db,c


def waiting():
    with connect() as (db,c):
        # The wake may arrive BEFORE the originating COMMIT. Wait for its row,
        # without a business-table lock. No high-water mark can skip a late commit.
        c.execute('SELECT id FROM erp78_outbox FORCE INDEX (delivery) WHERE done=0 ORDER BY id LIMIT 256 LOCK IN SHARE MODE')
        rows=[r[0] for r in c.fetchall()]
        db.rollback()
        return rows


def acknowledge(ids):
    if not ids:
        return
    with connect() as (db,c):
        c.execute('UPDATE erp78_outbox SET done=1 WHERE done=0 AND id IN %s',(tuple(ids),))
        db.commit()


def latest():
    with connect() as (_,c):
        c.execute('SELECT n,origin FROM erp78_labdoc ORDER BY n DESC LIMIT 1')
        return list(c.fetchone() or (0,'-'))


def issue(mid,origin,*,abort=False,hold=0):
    if str(uuid.UUID(mid))!=mid or origin not in ('Odoo','LAB'):
        raise ValueError('fixture')
    with connect() as (db,c):
        c.execute('SELECT n FROM erp78_lane WHERE id=1 FOR UPDATE')
        previous,=c.fetchone()
        c.execute('SELECT n,origin FROM erp78_labdoc WHERE mid=%s',(mid,))
        found=c.fetchone()
        if found:
            db.rollback()
            if found[1]!=origin:
                raise ValueError('reused event')
            return found[0]
        n=previous+1
        c.execute('UPDATE erp78_lane SET n=%s WHERE id=1 AND n=%s',(n,previous))
        if c.rowcount!=1:
            raise ValueError('counter')
        c.execute('INSERT INTO erp78_labdoc(mid,origin,n,previous) VALUES(%s,%s,%s,%s)',(mid,origin,n,previous))
        if hold:
            time.sleep(hold)
        if abort:
            db.rollback()
            return None
        db.commit()
        return n
