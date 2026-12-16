"""Portable response material for children of completed historical tasks."""
import base64,gzip,json,hashlib
from dataclasses import asdict
from squad_pipeline.source_interface import EvidenceStore
from squad_pipeline.cloud.quality import sha
from ops.cloud.historical_unit import artifact


def recover(store,refs,folder):
    from ops.cloud.historical_delivery import download
    restored={}
    for ref in refs:
        if not ref or ref['sha256'] in restored:continue
        target=folder/ref['sha256']
        target.mkdir(parents=True,exist_ok=True)
        archive=download(store,ref,target/'sources.gz')
        if archive.stat().st_size>64000000:raise ValueError('SOURCE_SET_SIZE')
        with gzip.open(archive) as stream:
            data=stream.read(128000001)
        if len(data)>128000000:raise ValueError('SOURCE_EXPANSION_LIMIT')
        entries=json.loads(data)
        service=EvidenceStore(target)
        for item in entries:
            record=item['artifact']
            record['request']['policy']='ARCHIVE_ONLY'
            old=artifact(record)
            body=base64.b64decode(item['body'],validate=True)
            if hashlib.sha256(body).hexdigest()!=old.content_sha256:raise ValueError('SOURCE_BODY_CHANGED')
            service.import_body(old.request,body,old.metadata,old.authority)
        restored[ref['sha256']]=len(entries)
    return restored


def retain(store,release,folder,records,service):
    material={}
    for record in records:
        if record.get('outcome')!='FOUND' or record.get('cached') or not record.get('artifact'):continue
        obj=dict(record['artifact'])
        obj['request']=dict(obj['request'],policy='ARCHIVE_ONLY')
        value=artifact(obj)
        material[value.key]=dict(artifact=obj,body=base64.b64encode(service.read(value)).decode())
    if not material:return None
    data=json.dumps(list(material.values()),sort_keys=True).encode()
    blob=gzip.compress(data,mtime=0)
    token=hashlib.sha256(blob).hexdigest()
    path=folder/('source-set-'+token+'.json.gz')
    path.write_bytes(blob)
    prior=None
    for page in range(1,11):
        assets=store.api('GET',store.base+'/releases/'+str(release)+'/assets?per_page=100&page='+str(page))
        prior=next((a for a in assets if a['name']==path.name),None)
        if prior or len(assets)<100:break
    else:raise ValueError('SOURCE_ASSET_LIST_TRUNCATED')
    remote=prior or store.upload(release,path)
    if store.download(remote['id'],None)!=(len(blob),token):raise ValueError('SOURCE_CHECKPOINT_READBACK')
    return dict(id=remote['id'],name=path.name,size=len(blob),sha256=token)


def previous_parses(previous,root,parser,active):
    from ops.cloud.historical_queue import task
    for old in previous.values():
        if old['task_type']!='PARSE_EVIDENCE' or not old.get('capture') or old['unit'] not in active:continue
        mid,club,token=old['entity']
        obj=old['capture']
        obj['request']['policy']='ARCHIVE_ONLY'
        raw=artifact(obj)
        if raw.content_sha256!=token:raise ValueError('UNBOUND_RESPONSE')
        path=next(root.glob('**/bodies/'+token+'.response'),None)
        if not path or sha(path)!=token:raise ValueError('MISSING_CHILD_RESPONSE')
        src=old['source']
        if src['sha256']!=token or src['url']!=raw.request.url:raise ValueError('PARSE_SOURCE_MISMATCH')
        item=task('PARSE_EVIDENCE',old['entity'],[src,parser],old['unit'],9,[token])
        item.update(capture=obj,source=src)
        yield item,(mid,club,src,path)
