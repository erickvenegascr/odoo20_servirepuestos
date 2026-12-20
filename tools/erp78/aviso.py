"""Only local events. A request is a fresh nonce, never a command or a query."""
import ctypes
import fcntl
import hashlib
import hmac
import os
import re
import select
import secrets
import struct
import tempfile
import threading
import time
from observar import PATH, current

REQUEST=PATH.with_name('wake78')
CHANGE=PATH.with_name('change78')
SIGNAL='/var/lib/mysql/pruebas_e2e_261219/erp78_signal.MYD'
SHARE='/media/datos/shares/sgadatos/VER13_PRUEBAS'
_guard=threading.Lock()


def watch(path,mask=0x80):
    libc=ctypes.CDLL(None,use_errno=True)
    fd=libc.inotify_init1(os.O_CLOEXEC|os.O_NONBLOCK)
    if fd<0 or libc.inotify_add_watch(fd,os.fsencode(path),mask|0x400|0x800)<0:
        if fd>=0:
            os.close(fd)
        raise OSError('watch')
    return fd


def changed(fd,target):
    buf=os.read(fd,65536)
    pos=0
    match=False
    while pos<len(buf):
        _,mask,_,length=struct.unpack_from('iIII',buf,pos)
        pos+=16
        name=buf[pos:pos+length].rstrip(b'\0')
        pos+=length
        if mask & (0x400|0x800|0x8000):
            raise OSError('watch lost')
        if mask & 0x4000 or name==os.fsencode(target):
            match=True
    return match


def publish(path,raw):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as out:
        out.write(raw)
    os.replace(out.name,path)


def send_challenge(folder,key):
    nonce=REQUEST.read_bytes()
    if not re.fullmatch(b'[a-f0-9]{32}',nonce):
        raise ValueError('request')
    data=b'ERP78-READ.'+str(int(time.time())).encode()+b'.'+nonce
    raw=data+b'.'+hmac.digest(key,data,hashlib.sha256).hex().encode()
    name='tmp-'+secrets.token_hex(16)
    with os.fdopen(os.open(name,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600,dir_fd=folder),'wb') as out:
        out.write(raw)
        os.fchmod(out.fileno(),0o644)
    os.replace(name,'read78-'+nonce.decode()+'.txt',src_dir_fd=folder,dst_dir_fd=folder)
    return nonce.decode()


def fresh():
    with _guard, os.fdopen(os.open(PATH.with_name('odbc78.lock'),
            os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600),'wb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        token=secrets.token_hex(16)
        fd=watch(PATH.parent)
        try:
            start=time.monotonic()
            publish(REQUEST,token.encode())
            while True:
                wait=5-(time.monotonic()-start)
                if wait<=0 or not select.select([fd],[],[],wait)[0]:
                    raise TimeoutError('odbc nonce')
                if changed(fd,PATH.name):
                    sample=current()
                    if sample.get('challenge')==token:
                        print('odbc response ms',round((time.monotonic()-start)*1000),flush=True)
                        return sample
        finally:
            os.close(fd)
