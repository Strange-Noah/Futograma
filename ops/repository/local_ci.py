"""Check a clean local revision and emit an unapproved, portable test receipt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
CHECKS = ('stdlib', 'cloud_tests', 'tracked_paths', 'browser_capture', 'web_module', 'expressions')


def fingerprint(report):
    data = json.dumps(report, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def validate(review, sha, tree, runtime, *, proposed=False):
    expected = ('proposed', 'approved') if proposed else ('approved',)
    if (not isinstance(review, dict) or review.get('state') not in expected
            or review.get('source') != 'local' or 'run' in review or 'workflow' in review
            or not re.fullmatch('[0-9a-f]{40}', sha) or not re.fullmatch('[0-9a-f]{40}', tree)
            or review.get('sha') != sha or review.get('tree') != tree or runtime != '3.14'
            or review.get('python') != runtime or review.get('conclusion') != 'success'):
        raise ValueError('LOCAL_REVIEW_MISMATCH')
    proof = review.get('evidence')
    if (not isinstance(proof, dict) or proof.get('sha') != sha or proof.get('tree') != tree
            or proof.get('python') != runtime or proof.get('checks') != list(CHECKS)
            or proof.get('repository') != 'Strange-Noah/Futograma'
            or type(proof.get('tests')) != int or type(proof.get('skipped')) != int
            or not 0 <= proof['skipped'] < proof['tests']
            or not re.fullmatch('[0-9a-f]{64}', str(proof.get('test_log_sha256')))
            or review.get('digest') != fingerprint(proof)):
        raise ValueError('INVALID_LOCAL_EVIDENCE')
    return review['digest']


def check(root=ROOT):
    if os.environ.get('GITHUB_ACTIONS') or sys.version_info[:2] != (3, 14) or not __debug__:
        raise RuntimeError('LOCAL_PYTHON_314_REQUIRED')
    def command(*args, data=None):
        result = subprocess.run(args, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                input=data, env=env)
        if result.returncode:
            sys.stderr.buffer.write(result.stdout)
            raise RuntimeError('LOCAL_CHECK_FAILED: ' + args[0])
        return result.stdout
    def git(*args):
        return command('git', *args).decode().strip()
    def clean():
        if git('status', '--porcelain', '--untracked-files=all') or git('diff', '--name-only', 'HEAD'):
            raise ValueError('CHECKOUT_CHANGED')
        return git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}')
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1')
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONOPTIMIZE', None)
    for key in ('GITHUB_TOKEN','GH_TOKEN','FUTBOL_DATA_TOKEN'):
        env.pop(key, None)
    if git('rev-parse', '--show-toplevel') != str(root):
        raise RuntimeError('EXPECTED_CHECKOUT_ROOT')
    sha, tree = clean()
    if any(line.strip() and not line.lstrip().startswith('#')
           for line in (root / 'requirements-cloud.txt').read_text().splitlines()):
        raise RuntimeError('REVIEW_CHANGED_DEPENDENCIES')
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        env['TMPDIR'] = tmp
        log = command(sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests/cloud', '-v')
        total = re.search(rb'^Ran (\d+) tests? in ', log, re.M)
        success = re.search(rb'^OK(?: \(skipped=(\d+)\))?\s*\Z', log, re.M)
        if not total or not success:
            raise RuntimeError('UNRECOGNIZED_TEST_SUMMARY')
        command(sys.executable, '-B', 'ops/repository/check_tracked.py')
        command('node', '--check', 'ops/cloud/official_browser_capture.mjs')
        command('node', '--input-type=module', '--check', data=(root / 'web/app.js').read_bytes())
        command('node', '--input-type=module', '-', data=(
            b'import {expressions} from "./ops/cloud/browser_expressions.mjs";\n'
            b'for (const value of Object.values(expressions)) new Function("return ("+value+")");'))
    if (sha, tree) != clean():
        raise RuntimeError('REVISION_CHANGED')
    proof = dict(sha=sha, tree=tree, repository='Strange-Noah/Futograma', python='3.14',
                 tests=int(total[1]), skipped=int(success[1] or 0), checks=list(CHECKS),
                 node=command('node', '--version').decode().strip(),
                 test_log_sha256=hashlib.sha256(log).hexdigest())
    review = dict(sha=sha, tree=tree, source='local', python='3.14', conclusion='success',
                  state='proposed', evidence=proof, digest=fingerprint(proof))
    validate(review, sha, tree, '3.14', proposed=True)
    return review


if __name__ == '__main__':
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(check(), ensure_ascii=False, indent=2))
