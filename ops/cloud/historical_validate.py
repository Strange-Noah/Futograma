"""Historical validation, with a read-only remote and an explicit offline boundary."""
import argparse
import base64
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.request import OpenerDirector
from urllib.parse import urlsplit

from squad_pipeline.core import ROOT
from squad_pipeline.cloud.quality import sha, inspect, unpack
from squad_pipeline.international_store import digest
from ops.cloud.historical_local import Transport, BRANCH, DEV, git, checked_checkout, require
from ops.cloud.historical_local_state import safe, read, save, exclusive

from . import historical_dependencies as dep
OWNER = None
STEPS = ('preflight','restore-check','history-sample','replay','acceptance-check','summary')


def deny(*args, **kwargs):
    raise PermissionError('VALIDATION_READ_ONLY')


@contextmanager
def boundary(mode):
    if mode=='batch' or mode not in dep.MODES+('restore','history-sample','replay'):
        deny()
    hosts = {'preflight':{'api.github.com'},'restore':{
        'api.github.com','release-assets.githubusercontent.com','objects.githubusercontent.com','github.com'},
        'real-sample':{'www.fotmob.com','pub.fotmob.com','www.11v11.com','www.skysports.com'},
        'cold-check':{'api.github.com'}}.get(mode,set())
    original = OpenerDirector.open
    def restricted(opener, req, *args, **kw):
        parsed = urlsplit(req if isinstance(req,str) else req.full_url)
        if (parsed.scheme!='https' or parsed.netloc not in hosts or
                getattr(req,'get_method',lambda:'GET')()!='GET' or kw.get('data') is not None
                or (args and args[0] is not None)):
            deny()
        return original(opener,req,*args,**kw)
    with patch.object(OpenerDirector,'open',restricted):
        if hosts:
            yield
        else:
            with patch.object(socket.socket,'connect',deny),patch('socket.create_connection',deny):
                yield


class ReadOnly(Transport):
    upload = publish = prune = publish_foundation_receipt = deny

    def api(self, method, path, data=None, allow404=False):
        if method!='GET' or data is not None or not path.startswith(self.base+'/'):
            deny()
        for i in range(3):
            self.stats['api_reads'] += 1
            try:
                return super().api(method,path,None,allow404)
            except (OSError,RuntimeError,json.JSONDecodeError):
                if i==2:
                    raise
                time.sleep(2**i)

    def pinned(self,parent,name):
        path = safe(self.directory,self.directory/'inputs'/parent/name)
        proof = safe(self.directory,path.parent/'.verified'/path.name)
        if path.is_file() and proof.is_file() and sha(path)==proof.read_text():
            self.stats['git_hits'] += 1
            return read(path)
        item = self.api('GET',self.base+'/contents/'+name+'?ref='+parent)
        raw = self.read_content(item)
        require(hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()==item['sha'],'INPUT_BLOB')
        path.parent.mkdir(parents=True,exist_ok=True)
        proof.parent.mkdir(exist_ok=True)
        tmp = safe(self.directory,path.with_suffix('.partial'))
        tmp.write_bytes(raw)
        tmp.replace(path)
        proof.write_text(sha(path))
        self.stats['git_bytes']+=len(raw)
        return json.loads(raw)


def main():
    ap=argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument('mode',choices=['preflight','verify-output'])
    for key in ('workspace','parent','database','code','case'):
        ap.add_argument('--'+key,required=True)
    args=ap.parse_args()
    root=Path(args.workspace)
    with exclusive(root),boundary(args.mode if args.mode!='preflight' else 'verify-output'):
        if args.mode=='preflight':
            print('preflight',digest(dep.preflight(root,args)))
        else:
            from .historical_validation_replay import run_stage
            scope=dep.verify_scope(root,dep.bind(root,args),root/'scope.json')
            require(scope['case']==args.case,'CASE_DRIFT')
            run_stage(root,scope)


if __name__=='__main__':
    main()
