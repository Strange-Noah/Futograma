"""Offline render only. Does not approve software, change refs or dispatch runs."""
import json
import re
from pathlib import Path
from squad_pipeline.cloud.release_gate import require_ci, verify_frontend


def render(sha, tree, runs, review):
    """Require live CI even for review drafts. Never upgrade a supplied review state."""
    if not all(re.fullmatch('[0-9a-f]{40}',v) for v in (sha,tree)):
        raise ValueError('FULL_COMMIT_AND_TREE_REQUIRED')
    expected = dict(sha=sha,tree=tree,workflow='.github/workflows/ci.yml',
                    python='3.14',run=require_ci(runs,sha),conclusion='success')
    if review.get('state') not in ('proposed','approved') or review!=dict(expected,state=review['state']):
        raise ValueError('REVIEW_MISMATCH')
    files={}
    for name in ('data-platform','release-operations'):
        raw=(Path(__file__).parent/'workflows'/(name+'.json')).read_text()
        obj=json.loads(raw.replace('__APPROVED_SHA__',sha))
        if obj['env']['REVIEWED_SOFTWARE']!='__SOFTWARE_RECEIPT__':
            raise ValueError('RECEIPT_TEMPLATE_CHANGED')
        obj['env']['REVIEWED_SOFTWARE']=json.dumps(review,separators=(',',':'))
        files[name+'.yml']=obj
    return files


def pages(workflow, review, pointer, head, manifest, browser, *, runs, tree):
    """Use the reviewed SHA only after the existing byte-level cutover gate."""
    if review['state']!='approved' or not re.fullmatch('[0-9a-f]{40}',review['sha']):
        raise ValueError('REVIEW_REQUIRED')
    if (review['tree'] != tree or not re.fullmatch('[0-9a-f]{40}', tree)
            or review['run'] != require_ci(runs, review['sha'])
            or review['workflow'] != '.github/workflows/ci.yml' or review['python'] != '3.14'
            or review['conclusion'] != 'success'):
        raise ValueError('FRONTEND_REVIEW_MISMATCH')
    if manifest.get('acceptance_dataset') is not False or manifest.get('dataset_ref') != 'main':
        raise ValueError('PRODUCTION_ONLY')
    verify_frontend(manifest,pointer,head,review['sha'],browser)
    result=json.loads(json.dumps(workflow))
    for job in ('publish','health'):
        if result['jobs'][job]['steps'][0]['with']['ref']!='${{ env.APPROVED_PAGES_SHA }}':
            raise ValueError('SPLIT_FRONTEND_PIN')
    result['env']['APPROVED_PAGES_SHA']=review['sha']
    return result
