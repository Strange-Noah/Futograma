"""Local, reviewed release operation. No dispatch, collection or Pages deployment."""
import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zoneinfo import ZoneInfo

from squad_pipeline.cloud.export_publish import (bind_clubs, export_all_matches,
    publish_with_export_preflight, validate_export)
from squad_pipeline.cloud.github_store import GitHubStore
from squad_pipeline.cloud.quality import inspect, pack, sha
from squad_pipeline.core import ROOT
from squad_pipeline.workload import key
from squad_pipeline.workload.authority import GitAuthority, Ledger
from ops.cloud.phase3_ci_gate import verify_local
from squad_pipeline.cloud.release_gate import require_ci, verify_frontend

DATA = 'Strange-Noah/Futograma-data'
PUBLIC = 'Strange-Noah/Futograma'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def git(*args):
    return subprocess.check_output(['git', '-C', str(ROOT), *args], text=True).strip()


def reviewed_software(store, head, app, tree):
    def get(path):
        return store.api('GET', path)
    def flow(repo, filename, revision):
        entry = get(f'/repos/{repo}/contents/.github/workflows/{filename}.yml?ref={revision}')
        return json.loads(base64.b64decode(entry['content']))['env']
    data = flow(DATA, 'data-platform', head)
    front = flow(PUBLIC, 'pages', 'main')
    require(data['EXPECTED_CODE_SHA'] == data['REPORTING_CODE_SHA'] == app, 'CONTROLLER_DRIFT')
    require(front['APPROVED_PAGES_SHA'] == app, 'SEPARATE_FRONTEND_REVIEW_REQUIRED')
    require(get(f'/repos/{PUBLIC}/git/commits/{app}')['tree']['sha'] == tree, 'REMOTE_TREE_DRIFT')
    review = json.loads(data['REVIEWED_SOFTWARE'])
    require(review == json.loads(front['FRONTEND_REVIEW']) and review['state'] == 'approved'
            and review['sha'] == app and review['tree'] == tree and review['python'] == '3.14'
            and review['conclusion'] == 'success', 'REVIEW_DRIFT')
    if review.get('source') == 'local':
        verify_local(review, app, tree, '3.14')
    else:
        runs = get(f'/repos/{PUBLIC}/actions/runs?head_sha={app}&per_page=100')
        require(len(runs['workflow_runs']) == runs['total_count']
                and review['workflow'] == '.github/workflows/ci.yml'
                and require_ci(runs['workflow_runs'], app, tree=tree) == review['run'], 'CI_CHANGED')
    return review


def check_input(args):
    require(args.operation in ('promote','rollback'), 'UNKNOWN_OPERATION')
    rollback = args.operation == 'rollback'
    require(args.source_ref == 'main' if rollback else
            bool(re.fullmatch(r'acceptance/[A-Za-z0-9_./-]+', args.source_ref))
            and '..' not in args.source_ref, 'SOURCE_REF')
    require(all(re.fullmatch('[0-9a-f]{40}', s) for s in
            [args.expected_production_head, args.expected_source_head, args.expected_code_sha])
            and re.fullmatch('[0-9a-f]{64}', args.expected_sqlite_sha256), 'FULL_BINDINGS_REQUIRED')
    require(not args.apply or args.approval == args.operation.upper()+'_REVIEWED_PHASE3',
            'EXPLICIT_EXACT_VERSION_PROMOTION_APPROVAL_REQUIRED')
    require(not os.environ.get('GITHUB_ACTIONS') and __debug__
            and sys.version_info[:2] == (3,14), 'LOCAL_PYTHON_314_REQUIRED')


def checked_parent(old, source, app, rollback):
    item = source['previous' if rollback else 'current']
    require(item and item['code_commit'] == app, 'REVIEWED_CANDIDATE_CHANGED')
    require(old == source if rollback else source['previous'] == old['current'], 'PARENT_CHANGED')
    require(item['database']['sha256'] != old['current']['database']['sha256'], 'ALREADY_CURRENT')
    return item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--operation', choices=['promote','rollback'], required=True)
    for name in ['source-ref','expected-source-head','expected-production-head',
                 'expected-code-sha','expected-sqlite-sha256']:
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--approval')
    args = parser.parse_args()
    check_input(args)
    app = args.expected_code_sha
    tree = git('rev-parse','HEAD^{tree}')
    def clean():
        require(git('rev-parse','HEAD') == app and git('rev-parse','HEAD^{tree}') == tree
                and not git('status','--porcelain','--untracked-files=all'), 'CHECKOUT_CHANGED')
    clean()
    require(ROOT.resolve().is_relative_to(Path('/Users/strangenoah/Desktop/Futbol')), 'PROJECT_ROOT')
    token = subprocess.check_output(['gh','auth','token'],text=True).strip()
    store = GitHubStore(DATA, token)
    src = GitHubStore(DATA, token, args.source_ref)
    authority = GitAuthority(store)
    head, old, state = authority.read()
    require(head == args.expected_production_head and not state.get('owner')
            and not state.get('interrupted'), 'PRODUCTION_BASE_CHANGED')
    source_head, source = src.head()
    require(source_head == args.expected_source_head, 'SOURCE_CHANGED')
    rollback = args.operation == 'rollback'
    item = checked_parent(old, source, app, rollback)
    digest = args.expected_sqlite_sha256
    require(item['database']['sha256'] == digest, 'SOURCE_DIGEST')
    proof = reviewed_software(store, head, app, tree)
    def idle():
        for repo in (PUBLIC, DATA):
            for status in ('queued','in_progress','waiting','pending','requested'):
                runs = store.api('GET', f'/repos/{repo}/actions/runs?status={status}&per_page=1')
                require(runs['total_count'] == 0, 'ACTIVE_JOB')
    idle()
    window = key('local-snapshot',args.operation,app,digest,old['current']['version'])
    local = ROOT.resolve()/'.cloud'
    require(not local.is_symlink(), 'WORKSPACE_REDIRECT')
    suffix = '-apply' if args.apply else '-check-' + str(os.getpid())
    work = local/('snapshot-'+window+suffix)
    work.mkdir(mode=0o700,parents=True,exist_ok=False)
    data = work/'reviewed.sqlite'
    require(src.restore(data, previous=rollback) == (source_head, source)
            and sha(data) == digest, 'RESTORE_CHANGED')
    require(store.restore(work/'previous.sqlite') == (head, old), 'RECOVERY_CHANGED')
    require(inspect(work/'previous.sqlite',old['current']['database'])['tables']
            == old['current']['database']['tables'], 'RECOVERY_TABLES')
    meta = inspect(data,item['database'])
    bind_clubs(data,meta)
    enabled = {str(c['club_id']) for c in json.loads((ROOT/'ops/cloud/clubs.json').read_bytes())
               if c['enabled']}
    require(set(meta['club_catalog']) == enabled and meta['tables']==item['database']['tables'],
            'CATALOG_OR_TABLE_MISMATCH')
    day = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
    p = dict(current=dict(item,database=meta),dataset_ref=src.ref)
    export_all_matches(data,work/'test',source_head,p,day,False)
    validate_export(data,work/'test',p,source_head)
    if not args.apply:
        print('LOCAL_PREFLIGHT_PASSED', window)
        return
    archive = work/'snapshot.sqlite.gz'
    pack(data,archive)
    binding = dict(origin='mac-formal',controller=head,parent=old['current']['database']['sha256'],
                   version=old['current']['version'],app=app,tree=tree,window=window,
                   plan='reviewed-snapshot-'+args.operation,run='mac-release-'+window[:20],
                   attempt='1',source_ref=args.source_ref,source_commit=source_head,sqlite=digest)
    def approve(owner):
        clean()
        idle()
        same = store.head()[1] == old if rollback else src.head() == (source_head, source)
        require(owner == binding and sha(data) == digest and same, 'APPROVAL_DRIFT')
        require(reviewed_software(store,head,app,tree) == proof, 'REVIEW_CHANGED')
        return True
    ledger = Ledger(authority,approve)
    claim = ledger.claim(head,old,binding)
    require(claim, 'ALREADY_SETTLED')
    (work/'claim.json').write_text(json.dumps(claim))
    revision, pointer, manifest = publish_with_export_preflight(
        store,data,archive,claim[0],app,work/'export',day,acceptance=False,fence=(ledger,claim))
    pointer.pop('dataset_ref')
    check = work/'readback.sqlite'
    require(pointer['previous'] == old['current'], 'ROLLBACK_POINTER_NOT_RETAINED')
    require(store.restore(check) == (revision,pointer) and sha(check) == digest, 'READBACK_FAILED')
    verify_frontend(manifest,pointer,revision,app,(work/'export/site/data/browser.json').read_bytes())
    print('LOCAL_RELEASE_VERIFIED', revision, digest, 'TRANSPORT_PENDING')


if __name__ == '__main__':
    main()
