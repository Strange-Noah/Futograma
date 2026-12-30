"""Require approved local test evidence or a previously approved hosted result."""
import json
import os
import subprocess
import sys
import urllib.request
from squad_pipeline.cloud.release_gate import require_ci
from ops.repository.local_ci import validate as verify_local


def verify(runs, sha, tree, receipt, context, runtime):
    if receipt is not None and receipt.get('source') == 'local':
        if (context.get('GITHUB_REPOSITORY') != 'Strange-Noah/Futograma-data'
                or context.get('GITHUB_REF') != 'refs/heads/main'
                or context.get('GITHUB_EVENT_NAME') != 'schedule'):
            raise ValueError('INVALID_LOCAL_REVIEW_CONTEXT')
        return verify_local(receipt, sha, tree, runtime), 'local'
    if receipt is not None:
        if (context.get('GITHUB_REPOSITORY') != 'Strange-Noah/Futograma-data'
                or context.get('GITHUB_REF') != 'refs/heads/main'
                or context.get('GITHUB_EVENT_NAME') not in ('schedule', 'workflow_dispatch')
                or receipt.get('state') != 'approved'
                or receipt.get('sha') != sha or receipt.get('tree') != tree
                or receipt.get('python') != runtime or runtime != '3.14'
                or receipt.get('workflow') != '.github/workflows/ci.yml'
                or type(receipt.get('run')) is not int or receipt['run'] <= 0
                or receipt.get('conclusion') != 'success'):
            raise ValueError('INVALID_OR_REVOKED_SOFTWARE_APPROVAL')
    if runtime!="3.14":
        raise ValueError("PYTHON_RUNTIME_MISMATCH")
    try:
        return require_ci(runs, sha,tree=tree), 'live'
    except ValueError as exc:
        if receipt is None or str(exc) != 'SAME_COMMIT_CI_NOT_FOUND':
            raise
        return receipt['run'], 'reviewed-private-pin'


def main():
    sha = os.environ['EXPECTED_CODE_SHA']
    def git(*args):
        return subprocess.check_output(['git', *args], text=True).strip()
    if git('rev-parse', 'HEAD') != sha or git('status', '--porcelain', '--untracked-files=no'):
        raise ValueError('CHECKOUT_CHANGED')
    receipt = json.loads(os.environ.get("REVIEWED_SOFTWARE", "null"))
    if receipt is not None and receipt.get('source') == 'local':
        digest, origin = verify([], sha, git('rev-parse', 'HEAD^{tree}'), receipt, os.environ,
                                '%d.%d' % sys.version_info[:2])
        print(json.dumps(dict(software='PASS', source_commit=sha, digest=digest, proof=origin)))
        return
    url = 'https://api.github.com/repos/Strange-Noah/Futograma/actions/runs?head_sha='+sha+'&per_page=100'
    request = urllib.request.Request(url, headers={'Authorization':'Bearer '+os.environ['GITHUB_TOKEN'],
                                                  'Accept':'application/vnd.github+json'})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.load(response)
    runs = data['workflow_runs']
    if len(runs) != data['total_count']:
        raise ValueError('INCOMPLETE_CI_HISTORY')
    run, source = verify(runs, sha, git('rev-parse', 'HEAD^{tree}'),
                         json.loads(os.environ.get('REVIEWED_SOFTWARE', 'null')),
                         os.environ, '%d.%d' % sys.version_info[:2])
    print(json.dumps(dict(software='PASS', source_commit=sha, required_ci_run=run, proof=source)))


if __name__ == '__main__':
    main()
