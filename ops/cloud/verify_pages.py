"""Post-deployment readback: compare public JSON version with the already published data revision."""
import hashlib,json,sys,time,urllib.request,urllib.error
from pathlib import Path
from urllib.parse import urlsplit
url=sys.argv[1];expected=dict(data_commit=sys.argv[2],sqlite_sha256=sys.argv[3])
if urlsplit(url).scheme!='https':raise SystemExit('HTTPS Pages URL required')
staged=Path('.cloud/pages/data/manifest.json').read_bytes()
expected_browser=json.loads(staged)['browser_sha256']
for attempt in range(8):
 try:
  with urllib.request.urlopen(url.rstrip('/')+'/data/manifest.json',timeout=20) as r:manifest=r.read(1000000)
  if manifest==staged and all(json.loads(manifest)['version'].get(k)==v for k,v in expected.items()):
   with urllib.request.urlopen(url.rstrip('/')+'/data/browser.json',timeout=30) as r:
    if hashlib.file_digest(r,'sha256').hexdigest()==expected_browser:
     for name in ('index.html','app.js','style.css','target.json'):
      with urllib.request.urlopen(url.rstrip('/')+'/'+name,timeout=20) as asset:
       if hashlib.file_digest(asset,'sha256').digest()!=hashlib.sha256((Path('.cloud/pages')/name).read_bytes()).digest():
        raise ValueError('STATIC_ASSET_MISMATCH')
     print('Published manifest, browser and static files match gated payload');break
 except (OSError,ValueError,KeyError):pass
 if attempt==7:raise SystemExit('Pages readback did not match the published database version')
 time.sleep(10)
