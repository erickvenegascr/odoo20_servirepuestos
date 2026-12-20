"""Open the test directory, shed privileges, and forward only fresh authenticated snapshots."""
import os
import pwd
import sys
import time
import tempfile
from observar import KEY, PATH, read_raw, validated

def start():
    os.umask(0o077)
    user=pwd.getpwnam('sgagwtest')
    folder=os.open('/media/datos/shares/sgadatos/VER13_PRUEBAS',os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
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
        time.sleep(4)

if __name__=='__main__':
    start()
