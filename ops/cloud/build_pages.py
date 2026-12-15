"""Stage the exact payload checked by the release gate."""
import json
import os
import shutil
import subprocess
from pathlib import Path

from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.release_gate import verify_frontend
from squad_pipeline.core import ROOT


def stage_data(source, out, pointer, head, frontend):
    manifest_bytes = (source / 'manifest.json').read_bytes()
    manifest = json.loads(manifest_bytes)
    browser = (source / 'browser.json').read_bytes()
    receipt = verify_frontend(manifest, pointer, head, frontend, browser)
    out.mkdir(parents=True, exist_ok=False)
    data = out / 'data'
    data.mkdir()
    for name, content in [('browser.json', browser), ('manifest.json', manifest_bytes)]:
        with (data / name).open('xb') as stream:
            stream.write(content)
    for path in source.rglob('*.json'):
        relative = path.relative_to(source)
        if relative in (Path('browser.json'), Path('manifest.json')):
            continue
        target = data / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('xb') as stream:
            stream.write(path.read_bytes())
    return receipt


def main():
    require_hosted()
    pointer = json.loads((ROOT / 'private-pointer/current.json').read_bytes())
    head = subprocess.check_output(
        ['git', '-C', 'private-pointer', 'log', '-1', '--format=%H', 'HEAD', '--', 'current.json'],
        text=True).strip()
    if len(head) != 40:
        raise ValueError('CURRENT_POINTER_COMMIT_NOT_FOUND')
    frontend = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    out = ROOT / '.cloud/pages'
    receipt = stage_data(ROOT / 'private-site/data', out, pointer, head, frontend)
    for name in ['index.html', 'app.js', 'style.css']:
        shutil.copyfile(ROOT / 'web' / name, out / name)
    (out / '.nojekyll').touch()
    with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
        stream.write(f"data_commit={head}\nsqlite_sha256={receipt['sqlite_sha256']}\n")
    print(json.dumps({'release_gate': receipt}))


if __name__ == '__main__':
    main()
