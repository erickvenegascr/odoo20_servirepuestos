"""Validate station 78, both schemas and age before accepting a Windows observation."""
import base64
import hashlib
import hmac
import json
import os
import stat
import subprocess
import time
from pathlib import Path

PATH = Path('/var/lib/sga-gateway-pruebas/odbc78.json')
KEY = Path('/etc/sga-gateway-pruebas/odbc-78.key')

def unseal(body):
    # Called only after authenticating the complete ciphertext.
    try:
        return subprocess.run(
            ['/usr/bin/openssl','cms','-decrypt','-binary','-inform','DER',
             '-recip',str(KEY.with_name('mirror78.pem')),
             '-inkey',str(KEY.with_name('mirror78.key'))],
            input=body,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            timeout=3,check=True).stdout
    except subprocess.SubprocessError as exc:
        raise ValueError('invalid envelope') from exc


def validated(data, key, now, after=0):
    envelope=json.loads(data)
    body=base64.b64decode(envelope['data'],validate=True)
    if not hmac.compare_digest(hmac.digest(key,body,hashlib.sha256),base64.b64decode(envelope['mac'],validate=True)):
        raise ValueError('mac')
    d=json.loads(unseal(body))
    if (d['schema']!=1 or d['bits']!=32 or d['station']!='192.168.2.78' or
        not -5<=now-d['utc']<=60 or d['utc']<=after or d['account']['db']!='pruebas_sgacontadata' or
        d['commercial']['db']!='pruebas_sgadata' or len(d['commercial']['seq'])!=1 or
        [i['Articulo'] for i in d['commercial']['items']] != [272,1749]):
        raise ValueError('stale or wrong origin')
    return d

def read_raw(fd):
    with os.fdopen(fd,'rb') as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('not regular')
        raw=f.read(65537)
        if len(raw)>65536:
            raise ValueError('oversize')
    return raw

def current(after=0):
    raw=read_raw(os.open(PATH,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK))
    return validated(raw,KEY.read_bytes(),time.time(),after)

if __name__=='__main__':
    print(json.dumps(current(),sort_keys=True))
