"""Recheck disclosed national match links against both raw documents."""
from collections import defaultdict, Counter
import json
from ops.cloud.historical_workload import facts
from ops.cloud.historical_workload.adapters import Fields
from ops.cloud.historical_workload.collect import venue_map
from ops.cloud.historical_national_window import ZONES
from .intake import previous, data, require, read


def disclose(page, label, url, day, score):
    if not label or ' v ' not in label:
        return None
    entries = facts.nt.match_links(page,label.split(' v ')[0],'2024-07-01','2026-07-01',personal=True)
    for item in entries:
        if (url==item['url'] and item['day']==day and ' v '.join(item['teams'])==label
                and item['score']==facts.nt.normal_score(score).split()[0]):
            return item


def add(db,job,sheets,urls):
    db.execute('create table intake_linked(url TEXT PRIMARY KEY,sha256 TEXT,status TEXT,details TEXT)')
    index = job.work/'caps-missing.json'
    if not index.exists():
        return
    pages = {v['sha256']:v for v in previous(job.work/'caps').values()}
    folder = job.work/'eleven-games'
    found = previous(folder)
    refs = {}
    documents = []
    details = {}
    for url,claims in sorted(read(index).items()):
        matches = []
        for claim in claims:
            rec = pages.get(claim['source'])
            if not rec or rec['url'].rstrip('/').rsplit('-',1)[-1]!=claim['number']:
                continue
            item = disclose(data(rec,job.work/'caps'),claim['name'],url,claim['day'],claim['score'])
            if item:
                matches.append((rec,item))
        details[url] = dict(claims=claims,status='MISSING' if url not in found else 'DIRECTORY_REVIEW')
        if url not in found or not matches or any(item!=matches[0][1] for _,item in matches):
            continue
        rec,item = matches[0]
        details[url].update(status='PENDING',sha256=found[url]['sha256'])
        refs[rec['url']] = rec
        refs[url] = found[url]
        documents.append(dict(url=rec['url'],match_links=[item]))
    if documents:
        paths = {rec['sha256']:folder/rec['path'] for url,rec in refs.items() if url in found}
        for url,rec in refs.items():
            if url in found:
                data(rec,folder)
        # The shared decoder binds fixtures only. Identity and clock adjudication
        # belong to the same operation for retained and newly fetched sheets.
        fields = Fields(paths,{})
        registry = dict(names={},index={'teams':{}},verified={})
        zones = {**venue_map(),**ZONES}
        # Extend only when all documents mentioning a city use a registered venue.
        scoped = {'Malšovická aréna, Hradec Králové':'Europe/Prague',
                  'Peter Mokaba Stadium, Polokwane':'Africa/Johannesburg',
                  "Stadion Z'dežele, Celje":'Europe/Ljubljana',
                  'Rose Bowl, Pasadena':'America/Los_Angeles',
                  'Estadio Rommel Fernández, Panama City':'America/Panama',
                  'Hristo Botev Stadium, Plovdiv':'Europe/Sofia', 'Andrův Stadion, Olomouc':'Europe/Prague',
                  'Allianz Stadium, Turin':'Europe/Rome', 'Stadion Hristo Botev, Plovdiv':'Europe/Sofia',
                  'State Farm Stadium, Glendale':'America/Phoenix', 'Kyle Field, College Station TX':'America/Chicago',
                  'Jordan–Hare Stadium, Auburn AL':'America/Chicago', 'Karaiskakis Stadium, Piraeus':'Europe/Athens',
                  'Estadio Municipal de Villa Ingenio, El Alto':'America/La_Paz',
                  'Obed Itani Chilume Stadium, Francistown':'Africa/Gaborone',
                  'Estadio Metropolitano Roberto Meléndez, Barranquilla':'America/Bogota'}
        labels = defaultdict(set)
        for token in paths:
            try:
                venues = fields.read('11v11:head',token,facts.retain_detail)['labels'].get('Venue',[])
            except (ValueError,KeyError):
                continue
            for venue in venues:
                if isinstance(venue,str):
                    labels[venue.split(', ')[-1]].add(scoped.get(venue))
        for city,choices in labels.items():
            if len(choices)==1 and None not in choices and city not in zones:
                zones[city] = next(iter(choices))
        output = facts.replay(db,dict(directories=documents,club=[]),refs,fields,zones,[],
                              links=[],permit=set(),registry=registry)
        by_sha = defaultdict(list)
        for row in output['observations']:
            by_sha[row['sha256']].append(row)
        for event in output['fixtures']:
            url,token = event['url'],event['sha256']
            require(token not in sheets and url not in urls,'DUPLICATE_CAPTURE')
            urls[url] = token
            sheets[token] = dict(output=dict(fixtures=[event],observations=by_sha[token]))
            details[url].update(status=event['status'],sheet=sheets[token])
    for url,entry in details.items():
        db.execute('insert into intake_linked values(?,?,?,?)',
                   (url,entry.get('sha256'),entry['status'],json.dumps(entry,ensure_ascii=False)))
    print('linked reports',dict(Counter(r['status'] for r in details.values())))


def collect(job,limit):
    """Fetch only missing links verified against a retained personal page."""
    from .intake import service, stopped
    from squad_pipeline.source_interface import SourceRequest
    folder = job.work/'eleven-games'
    found = previous(folder)
    pages = {r['sha256']:r for r in previous(job.work/'caps').values()}
    pool = read(job.work/'caps-missing.json')
    todo = sorted((u for u in pool if u not in found),
                   key=lambda u:(-sum(r['eligible'] for r in pool[u]),-len(pool[u]),u))
    client = service(folder,'www.11v11.com',limit+2)
    for url in todo[:limit]:
        require(any(c['source'] in pages and disclose(data(pages[c['source']],job.work/'caps'),
                    c['name'],url,c['day'],c['score']) for c in pool[url]),'UNBOUND_MATCH')
        reply = client.acquire(SourceRequest('11v11','match',url,'Personal international gap',policy='LIVE_ALLOWED'))
        print('linked',url.rsplit('-',1)[-1],reply.outcome,reply.reason,flush=True)
        if stopped(client,reply,folder):
            break
