"""Fail closed before acceptance dispatch or exporting mismatched website/data versions."""
import hashlib,json,re
from .pages_contract import decode, validate, VERSION

def require_ci(runs,sha,repository='Strange-Noah/Futograma',*,tree=None):
    matching=[r for r in runs if r.get('head_sha')==sha and r.get('path')=='.github/workflows/ci.yml' and r.get('head_repository',{}).get('full_name')==repository]
    if not matching:raise ValueError('SAME_COMMIT_CI_NOT_FOUND')
    main=[x for x in matching if x.get("event")=="push" and x.get("head_branch")=="main"]
    latest=max(main or matching,key=lambda r:(r['run_number'],r.get('run_attempt',1)))
    if latest.get('status')!='completed' or latest.get('conclusion')!='success':raise ValueError('SAME_COMMIT_CI_NOT_SUCCESSFUL')
    if latest.get("event")!="push" or latest.get("head_branch")!="main":
        raise ValueError("MAIN_PUSH_REQUIRED")
    if tree is not None and (latest.get("head_commit") or {}).get("tree_id")!=tree:
        raise ValueError("CI_TREE_MISMATCH")
    return latest['id']

def verify_frontend(manifest,pointer,data_head,frontend_commit,browser_bytes=None):
    v=manifest['version'];current=pointer['current']
    expected={'data_commit':data_head,'sqlite_sha256':current['database']['sha256'],'data_version':current['version'],'code_commit':current['code_commit']}
    for k,value in expected.items():
        if v.get(k)!=value:raise ValueError('VERSION_MISMATCH:'+k)
    if not re.fullmatch('[0-9a-f]{40}', frontend_commit):
        raise ValueError('FRONTEND_PIN_REQUIRED')
    if not all(re.fullmatch('[0-9a-f]{40}',v[k]) for k in ('data_commit','code_commit')) or not re.fullmatch('[0-9a-f]{64}',v['sqlite_sha256']) or not isinstance(v['data_version'],str) or not v['data_version'].strip():
        raise ValueError('INVALID_PROVENANCE')
    if type(manifest.get('schema_version')) is not int or manifest['schema_version'] != VERSION:
        raise ValueError('UNSUPPORTED_BROWSER_SCHEMA')
    if browser_bytes is None:raise ValueError('BROWSER_PAYLOAD_REQUIRED')
    if hashlib.sha256(browser_bytes).hexdigest()!=manifest.get('browser_sha256'):raise ValueError('BROWSER_HASH_MISMATCH')
    browser=decode(browser_bytes)
    if browser.get('schema_version')!=manifest['schema_version'] or browser.get('version')!=v:raise ValueError('BROWSER_VERSION_MISMATCH')
    try:
        stats=validate(browser, manifest, catalog=current['database'].get('club_catalog'))
        if not browser['acceptance_dataset']:
            for table,n in [('player_match_minutes',stats['club_rows']),('clubs',len(browser['clubs'])),('players',len(browser['players']))]:
                if current['database']['tables'][table]['rows']!=n:
                    raise ValueError('ROW_COUNT_MISMATCH:'+table)
    except (KeyError,TypeError,AttributeError,IndexError) as exc:
        raise ValueError('INVALID_BROWSER_STRUCTURE:'+str(exc)) from exc
    return dict(**stats,data_version=v['data_version'],frontend_commit=frontend_commit,export_code_commit=v['code_commit'],data_commit=data_head,sqlite_sha256=v['sqlite_sha256'],browser_sha256=manifest['browser_sha256'])

def status_matrix(results):
    allowed={'PASS','FAIL','SKIPPED','DEGRADED','DISABLED','PENDING'}
    required=('software','live_sources','roster_completeness','international_coverage','data_publication','website','production_authority')
    result={k:results.get(k,'PENDING') for k in required}
    if any(v not in allowed for v in result.values()):raise ValueError('INVALID_STATUS')
    result['production_ready']=all(result[k]=='PASS' for k in required)
    return result
