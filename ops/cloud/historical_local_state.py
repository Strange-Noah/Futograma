"""Durable local single-writer checkpoints. A remote ref is never advanced here."""
from contextlib import closing, contextmanager
from pathlib import Path
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys

from squad_pipeline.cloud.quality import sha
from squad_pipeline.cloud.storage import StaleWriter


def safe(root, path):
    root, path = Path(root).absolute(), Path(path).absolute()
    if (root != root.resolve() or path != path.resolve() or
            not path.is_relative_to(root) or '..' in path.parts or path == root):
        raise ValueError('LOCAL_PATH_ESCAPE')
    return path


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    safe(path.parent, path)
    tmp = safe(path.parent, path.with_name(path.name+'.writing'))
    with tmp.open('w') as out:
        json.dump(value, out, ensure_ascii=False, separators=(',',':'), allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


def read(path):
    return json.loads(path.read_bytes())


@contextmanager
def exclusive(root):
    lock = safe(root, root/'writer.lock')
    with lock.open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield handle


def assert_parent(expected, actual):
    if not expected or expected != actual:
        raise StaleWriter('REMOTE_PARENT_CHANGED_ISOLATE_LOCAL_PROGRESS')


def settle_db(path):
    # Opening normally first runs SQLite hot-journal recovery. Never unlink sidecars.
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=0)) as db:
        if db.execute('PRAGMA journal_mode').fetchone()[0]=='wal':
            if db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]:
                raise RuntimeError('LIVE_WAL')
        if db.execute('PRAGMA quick_check').fetchone()!=('ok',):
            raise ValueError('LOCAL_DATABASE_CORRUPT')
    if any(Path(str(path)+s).exists() for s in ('-wal','-shm','-journal')):
        raise RuntimeError('DATABASE_STILL_OPEN')


def clone_closed(src, dest):
    # Stay within the worker boundary, including on macOS.
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    shutil.copyfile(src,dest)
    with dest.open('rb') as f:
        os.fsync(f.fileno())
    sync_dir(dest.parent)


class Journal:
    def __init__(self, root, database, binding, remote):
        self.root = root
        self.database = safe(root, database)
        self.binding = binding
        self.remote = remote
        self.state = safe(root, root/'progress.json')
        self.undo = safe(root, root/'rollback.sqlite')

    def recover(self):
        assert_parent(self.binding['parent'],self.remote())
        if not self.state.exists():
            if self.undo.exists():
                raise ValueError('MISSING_STATE')
            settle_db(self.database)
            if sha(self.database)!=self.binding['database']:
                raise ValueError('BASE_DIGEST')
            save(self.state,dict(binding=self.binding,position=0,batches=[],
                                 database=self.binding['database']))
        state = read(self.state)
        if state['binding']!=self.binding:
            raise ValueError('RESUME_BINDING_CHANGED')
        settle_db(self.database)
        if sha(self.database)!=state['database']:
            if not self.undo.is_file() or sha(self.undo)!=state['database']:
                raise ValueError('UNVERIFIED_LOCAL_DATABASE')
            os.replace(self.undo,self.database)
            sync_dir(self.database.parent)
        self.undo.unlink(missing_ok=True)
        if state['batches']:
            last = state['batches'][-1]
            if sha(safe(self.root,self.root/last['result']))!=last['digest']:
                raise ValueError('RESULT_DIGEST')
        return state

    def rebind(self, setup, previous, frozen, proof, lease):
        """The journal is the commit point. A crash before setup update is replayable."""
        meta=read(setup)
        controller=self.root.parent if self.binding.get('full') and self.root.name=='production' else self.root
        lock=safe(controller,controller/'writer.lock')
        if (not lease or lease.closed or not os.path.samestat(os.fstat(lease.fileno()),lock.stat())
                or meta['binding']!=previous or sha(frozen)!=meta['frozen'] or self.undo.exists()
                or proof.get('parents')!=[previous['parent'],self.binding['parent']]
                or not proof.get('compatibility') or any(previous[k]!=self.binding[k]
                   for k in ('database','restore'))):
            raise ValueError('REBIND_GUARD')
        fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert_parent(self.binding['parent'],self.remote())
        state=read(self.state)
        settle_db(self.database)
        if state['database']!=sha(self.database):
            raise ValueError('REBIND_CANDIDATE')
        if state['batches']:
            last=state['batches'][-1]
            if last['after']!=state['database'] or sha(safe(self.root,self.root/last['result']))!=last['digest']:
                raise ValueError('REBIND_RESULT')
        elif state['database']!=previous['database']:
            raise ValueError('REBIND_DATABASE')
        event=dict(before=previous,after=self.binding,position=state['position'],proof=proof,
                   candidate=state['database'],frozen=meta['frozen'])
        if state['binding']==previous:
            state.setdefault('upgrades',[]).append(event)
            state['binding']=self.binding
            assert_parent(self.binding['parent'],self.remote())
            save(self.state,state)
        elif state['binding']!=self.binding or state.get('upgrades',[])[-1:]!=[event]:
            raise ValueError('REBIND_CHAIN')
        meta.update(binding=self.binding,upgrades=state['upgrades'])
        save(setup,meta)
        return meta

    def batch(self, token, run, matrix=None):
        if not re.fullmatch('[A-Za-z0-9_-]{1,80}',token):
            raise ValueError('BATCH_ID')
        state = self.recover()
        if any(x['id']==token for x in state['batches']):
            raise ValueError('ALREADY_COMMITTED')
        result = safe(self.root,self.root/('batch-'+token+'.json'))
        clone_closed(self.database,self.undo)
        if sha(self.undo)!=state['database']:
            raise ValueError('UNDO_DIGEST')
        report, files = run(state)
        settle_db(self.database)
        current = sha(self.database)
        if (report['input_sha256']!=state['database'] or report['output_sha256']!=current or
                report['resume']!='PASS' or report['replay']!='PASS'):
            raise ValueError('BATCH_VALIDATION')
        save(result,dict(report=report,files=files,matrix=matrix))
        item = dict(id=token,result=result.name,digest=sha(result),before=state['database'],
                    after=current,counts=report['counts'],dispatch=report['dispatch'],
                    net=report['net'],added=report.get('added',[]),archives=report.get('archives',[]),
                    delta=report.get('local_delta'),transfer=report.get('transfer'),
                    execution_binding=self.binding,position=state['position']+1)
        state['batches'].append(item)
        state.update(position=state['position']+1,database=current)
        assert_parent(self.binding['parent'],self.remote())
        save(self.state,state)
        self.undo.unlink()
        if len(state['batches'])>1:
            # Retain each checked summary and the first delta, not a duplicate report set.
            old = state['batches'][-2]
            safe(self.root,self.root/old['result']).unlink(missing_ok=True)
        return state
