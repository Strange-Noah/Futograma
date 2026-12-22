"""Read-only public target verification. Reads the accepted private transport by immutable ref."""
import hashlib,json,subprocess,urllib.request,sys,concurrent.futures
APP='2c4a30c1c5d26ac7c1ae3d15af2fffc6ed829c0d'
def gh(path):
    return subprocess.check_output(['gh','api','--method','GET','-H','Accept: application/vnd.github.raw+json',path])
def verify(site):
    data='repos/Strange-Noah/Futograma-data/'
    pub='repos/Strange-Noah/Futograma/'
    def live(k):
        with urllib.request.urlopen("https://strange-noah.github.io/Futograma/"+k,timeout=45) as r:
            return r.read(64000000)
    def sha(b):return hashlib.sha256(b).hexdigest()
    def row(k):
        official=gh((data+'contents/'+k+'?ref='+site) if k.startswith('data/') else pub+'contents/web/'+k+'?ref='+APP)
        body=live(k)
        return k,dict(size=len(body),actual=sha(body),expected=sha(official),equal=body==official)
    files=['index.html','app.js','style.css','data/manifest.json','data/browser.json']
    with concurrent.futures.ThreadPoolExecutor(4) as ex:rows=dict(ex.map(row,files))
    target=json.loads(live('target.json'))
    expected=dict(frontend=APP,manifest=rows[files[3]]['expected'],browser=rows[files[4]]['expected'],
                  static={k:rows[k]['expected'] for k in files[:3]})
    return dict(files=rows,target=target,expected=expected,site=site,
                verified=all(x['equal'] for x in rows.values()) and target==expected)
if __name__=='__main__':print(json.dumps(verify(sys.argv[1])))
