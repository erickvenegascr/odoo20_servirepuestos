"""Subscribe to the test-only signal inode, the share and local requests, then drop privileges."""
import os
import pwd
import select
import stat
import sys
import time

from observar import KEY, PATH, read_raw, validated
from aviso import SIGNAL, SHARE, CHANGE, REQUEST, watch, changed, publish, send_challenge


def start():
    os.umask(0o077)
    user=pwd.getpwnam('sgagwtest')
    folder=os.open(SHARE,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
    target=os.open('avisos78',os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY,dir_fd=folder)
    owner=os.fstat(target)
    if owner.st_uid!=user.pw_uid or owner.st_mode & 0o022 or not stat.S_ISREG(os.lstat(SIGNAL).st_mode):
        raise ValueError('scope')
    pulse=watch(SIGNAL,2)
    remote=watch('/proc/self/fd/%d' % folder,0x80|0x08)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    if not os.getuid() or os.geteuid()!=user.pw_uid or os.getgroups():
        sys.exit(1)
    local=watch(PATH.parent)
    key=KEY.read_bytes()
    publish(CHANGE,b'start')
    active=None
    def release(token):
        if token is not None:
            try:
                os.unlink('read78-'+token+'.txt',dir_fd=target)
            except FileNotFoundError:
                pass
    while True:
        ready=select.select([pulse,local,remote],[],[])[0]
        if pulse in ready and changed(pulse,''):
            publish(CHANGE,b'signal')
        if local in ready and changed(local,REQUEST.name):
            release(active)
            active=send_challenge(target,key)
        if remote in ready and changed(remote,PATH.name) and active:
            try:
                data=read_raw(os.open(PATH.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=folder))
                row=validated(data,key,time.time())
                if row.get('challenge')!=active:
                    raise ValueError('replay')
                release(active)
                publish(PATH,data)
                active=None
            except Exception as exc:
                print('blocked',type(exc).__name__,flush=True)


if __name__=='__main__':
    start()
