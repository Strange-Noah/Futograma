"""Stage the exact payload checked by the release gate."""
import json
import os
import subprocess
from pathlib import Path

from squad_pipeline.cloud.hosted_guard import require_hosted
from squad_pipeline.cloud.release_gate import verify_frontend
from squad_pipeline.cloud.pages_contract import decode
from squad_pipeline.core import ROOT


def stage_data(source, out, pointer, head, frontend):
    manifest_bytes = (source / 'manifest.json').read_bytes()
    manifest = decode(manifest_bytes)
    browser = (source / 'browser.json').read_bytes()
    receipt = verify_frontend(manifest, pointer, head, frontend, browser)
    out.mkdir(parents=True, exist_ok=False)
    data = out / 'data'
    data.mkdir()
    for name, content in [('browser.json', browser), ('manifest.json', manifest_bytes)]:
        with (data / name).open('xb') as stream:
            stream.write(content)
    return receipt


def stage_site(source, database, out, pointer, head, frontend):
    from ops.cloud.club_pages import render
    from ops.cloud.pages_target import target
    assets = render(database, pointer)
    receipt = stage_data(source, out, pointer, head, frontend)
    raw = (out / 'data/manifest.json').read_bytes()
    manifest = decode(raw)
    if manifest['acceptance_dataset'] is not False or manifest['dataset_ref'] != 'main':
        raise ValueError('PRODUCTION_ONLY')
    for name, content in assets.items():
        (out / name).write_bytes(content)
    (out / 'target.json').write_text(json.dumps(target(raw,frontend,out),sort_keys=True))
    (out / '.nojekyll').touch()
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
    if frontend != os.environ['APPROVED_PAGES_SHA']:
        raise ValueError('UNREVIEWED_FRONTEND')
    out = ROOT / '.cloud/pages'
    from ops.cloud.pages_generation import delivery
    from datetime import datetime,timezone
    transport=decode((ROOT/'private-site/data/manifest.json').read_bytes())
    state=delivery(pointer,head,transport,transport,datetime.now(timezone.utc))
    print(json.dumps(dict(build=state)),flush=True)
    receipt = stage_site(ROOT / 'private-site/data', ROOT / 'private-pointer/database',
                         out, pointer, head, frontend)
    with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
        stream.write(f"data_commit={head}\nsqlite_sha256={receipt['sqlite_sha256']}\n")
    print(json.dumps({'release_gate': receipt}))


if __name__ == '__main__':
    main()
