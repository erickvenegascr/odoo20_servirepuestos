"""Open the test directory, shed privileges, and forward only fresh authenticated snapshots."""
import ctypes
import os
import select
import struct
import pwd
import sys
import time
import tempfile
from observar import KEY, PATH, read_raw, validated

def watch(folder):
    libc=ctypes.CDLL(None,use_errno=True)
    fd=libc.inotify_init1(os.O_CLOEXEC|os.O_NONBLOCK)
    path=os.fsencode('/proc/self/fd/%d' % folder)
    if fd<0 or libc.inotify_add_watch(fd,path,0x80|0x08|0x400|0x800)<0:
        raise OSError('watch')
    return fd


def wait_for_snapshot(fd):
    # Samba atomically renames the completed file. Recheck on overflow or timeout.
    until=time.monotonic()+45
    while time.monotonic()<until:
        if not select.select([fd],[],[],max(0,until-time.monotonic()))[0]:
            return
        buf=os.read(fd,65536)
        pos=0
        while pos<len(buf):
            _,mask,_,length=struct.unpack_from('iIII',buf,pos)
            pos+=16
            name=buf[pos:pos+length].rstrip(b'\0')
            pos+=length
            if mask & (0x400|0x800|0x8000):
                raise OSError('watch lost')
            if mask & 0x4000 or name==b'odbc78.json':
                return


def start():
    os.umask(0o077)
    user=pwd.getpwnam('sgagwtest')
    folder=os.open('/media/datos/shares/sgadatos/VER13_PRUEBAS',os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
    fd=watch(folder)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    if not os.getuid() or os.geteuid()!=user.pw_uid or os.getgroups():
        sys.exit(1)
    key=KEY.read_bytes()
    last=0
    try:
        last=validated(read_raw(os.open(PATH,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)),key,time.time())['utc']
    except (OSError,ValueError,KeyError,TypeError):
        pass
    previous=None
    while True:
        try:
            data=read_raw(os.open('odbc78.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder))
            row=validated(data,key,time.time())
            if row['utc']<last:
                raise ValueError('replay')
            if row['utc']>last:
                with tempfile.NamedTemporaryFile(dir=PATH.parent,delete=False) as out:
                    out.write(data)
                os.replace(out.name,PATH)
                last=row['utc']
            state='verified'
        except Exception as exc:
            state='blocked '+type(exc).__name__
        if previous!=state:
            print(state,flush=True)
            previous=state
        wait_for_snapshot(fd)

if __name__=='__main__':
    start()
