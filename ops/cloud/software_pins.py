"""Offline render only. Does not approve software, change refs or dispatch runs."""
import json
import re
from pathlib import Path
from squad_pipeline.cloud.release_gate import require_ci, verify_frontend


def render(sha, tree, runs, review):
    """Render the scheduled collector. Promotion has no hosted workflow."""
    if review.get('source') == 'local':
        from ops.repository.local_ci import validate
        validate(review, sha, tree, '3.14', proposed=True)
    else:
        if not all(re.fullmatch('[0-9a-f]{40}',v) for v in (sha,tree)):
            raise ValueError('FULL_COMMIT_AND_TREE_REQUIRED')
        expected = dict(sha=sha,tree=tree,workflow='.github/workflows/ci.yml',
                        python='3.14',run=require_ci(runs,sha,tree=tree),conclusion='success')
        if review.get('state') not in ('proposed','approved') or review!=dict(expected,state=review['state']):
            raise ValueError('REVIEW_MISMATCH')
    files={}
    for name in ('data-platform',):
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
    if review.get('source') == 'local':
        from ops.repository.local_ci import validate
        validate(review, review['sha'], tree, '3.14')
    else:
        if (review['tree'] != tree or not re.fullmatch('[0-9a-f]{40}', tree)
                or review['run'] != require_ci(runs, review['sha'],tree=tree)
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
    publish=result['jobs']['publish']
    steps=publish['steps']
    if len(steps)>1 and not any(x.get("id")=="target" for x in steps):
        if (steps[4].get("with",{}).get("path")!="private-site" or
            steps[5].get("with",{}).get("path")!="private-pointer" or steps[6].get("id")!="build"):
            raise ValueError("UNKNOWN_PAGES_LAYOUT")
        index=json.loads(json.dumps(steps[4]))
        index["with"].update({"path":"site-index","sparse-checkout":"data/manifest.json","sparse-checkout-cone-mode":False})
        deploy=[steps[4],*steps[6:]]
        for step in deploy:
            if "if" in step:
                raise ValueError("UNKNOWN_PAGES_CONDITION")
            step["if"]="steps.target.outputs.same != 'true'"
        publish["steps"]=steps[:4]+[index,steps[5],dict(id="target",name="Read deployed target",run="python -m ops.cloud.pages_target")]+deploy
        for k in ("data_commit","sqlite_sha256"):
            publish["outputs"][k]="${{ steps.build.outputs."+k+" || steps.target.outputs."+k+" }}"
    result['env']['APPROVED_PAGES_SHA']=review['sha']
    result['env']['FRONTEND_REVIEW']=json.dumps(review,separators=(',',':'))
    return result
