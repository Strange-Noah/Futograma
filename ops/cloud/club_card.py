"""Link a club's published full label to an already verified person, for one sheet only."""
from datetime import datetime
import hashlib
import html
import json
import re

from squad_pipeline.identity_sources import key
from .club_identity_review import known, require
from .club_bound_identity import roster_identity

CATALOGS={8634:('Barcelona','https://www.fcbarcelona.com/en/football/first-team/players')}


def checked_card(catalog,url,index,raw,label,secondary,birth):
    prefix=re.escape(catalog)+r'/([0-9]+)/([a-z0-9-]+)'
    links=set()
    for href in re.findall('href="([^"]+)"',index.decode()):
        match=re.fullmatch(prefix,href)
        if match and key(match[2])==key(label):
            links.add(href)
    require(links=={url} and len(label.split())>=2,'NON_UNIQUE_CLUB_LINK')
    body=html.unescape(raw.decode())
    require(re.findall('<link rel="canonical" href="([^"]+)"',body)==[url],'CARD_URL')
    docs=[json.loads(x) for x in re.findall('(?s)<script[^>]+ld[+]json[^>]*>(.*?)</script>',body)
          if '"Person"' in x]
    require(len(docs)==1 and isinstance(docs[0],dict) and docs[0].get('@type')=='Person','PERSON')
    person=docs[0]
    require(datetime.strptime(person['birthDate'],'%d %B %Y').date().isoformat()==birth,'BIRTH')
    visible=key(re.sub('<[^>]+>',' ',body))
    require(key(person['name']) and key(person['name']) in key(secondary)
            and key(secondary) in visible and key(label) in visible,'CLUB_LABEL')
    return url.split('/')[-2]


def verify_card(db,club,pid,fid,day,primary,secondary,item,client):
    provider,catalog=CATALOGS[club]
    url=item['url']
    require(str(item['fid'])==fid and club==item['club'],'CARD_SCOPE')
    sources=roster_identity(db,club,pid,fid,day)
    dates={s['birth_date'] for s in sources if s.get('birth_date')}
    require(len(dates)==1 and len({s['provider'] for s in sources if s.get('birth_date')})>=2
            and any(s.get('authority')=='OFFICIAL' for s in sources)
            and any(s['provider']=='FotMob' and s.get('birth_date') and
                    key(secondary) in {key(n) for n in s['names']} for s in sources),'PERSON_UNVERIFIED')
    birth=next(iter(dates))
    def load(link,digest):
        rec,raw=client.fetch(link,'official_identity',conditional=False)
        require(rec['status']=='SUCCESS' and rec['url']==link and rec['http_status']==200
                and hashlib.sha256(raw).hexdigest()==rec['sha256']==digest,'CLUB_CAPTURE')
        return raw
    uid=checked_card(catalog,url,load(catalog,item['index']),load(url,item['digest']),primary,secondary,birth)
    require(known(db,provider,uid) in (None,pid) and not db.execute(
        'select 1 from verified_identity_links where player_id=? and provider=? and provider_player_id!=?',
        (pid,provider,uid)).fetchone(),'OFFICIAL_ID_CONFLICT')
    return dict(rule='OFFICIAL_DIRECTORY_FULL_NAME',url=url,official=uid,dob=birth,
                catalog=item['index'],digest=item['digest'])
