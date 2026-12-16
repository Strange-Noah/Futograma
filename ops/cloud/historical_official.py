"""Official calendars and exact, ordered cross-provider fixture joins."""
import json,re
from collections import Counter
from urllib.parse import urlsplit
from squad_pipeline.live_parse import canon,psg_catalogue,mancity_catalogue
from squad_pipeline.canonical_fixture import instant,score_fields
from squad_pipeline.cloud.quality import sha
from squad_pipeline.international_store import digest


def psg_rows(raw,url,club,season):
    for x in psg_catalogue(raw,url,club,season):
        label=x['competition']['competition_short_name']
        if canon(label) in {'clubfriendlies','friendly','matchamical','friendlies','amical'}:continue
        if x['source_status']!='Played' or any(t.get('Gender')!='Male' for t in x['teams'].values()):
            raise ValueError('NON_FINAL_OFFICIAL_FIXTURE')
        yield dict(id=str(x['provider_match_id']),time=instant(x['kickoff']),date=x['source_match_date'],
                   score=dict(home_score=int(x['home_score']),away_score=int(x['away_score'])),label=label,
                   names=[x['teams'][k]['Name_official'] for k in ('home','away')],
                   sides=x['teams'],own=int(str(x['teams']['away']['id'])==x['provider_team_id']))


def city_rows(raw,url,club,season):
    for x in mancity_catalogue(raw,url,club):
        if x['source_season'].replace('/','-')!=season or x['datetime_conflict']:raise ValueError('OFFICIAL_TIME_CONFLICT')
        names=[x['home_name'],x['away_name']]
        yield dict(id=None,time=instant(x['source_start']),date=x['source_start'][:10],
                   score=score_fields(x['score']),label=x.get('competition_label'),names=names,
                   own=int(canon(names[1])=='manchestercity'))


ADAPTERS={'PSG':('www.psg.fr',psg_rows),'Mancity':('www.mancity.com',city_rows)}


def season_calendar(ref):
    """Only parsers that verify native season selection and visible coverage."""
    return provider_for(ref) in {'PSG'}


def provider_for(ref):
    u=urlsplit(ref['url'])
    providers=[k for k,(host,_) in ADAPTERS.items() if host==u.netloc and u.scheme=='https']
    if len(providers)!=1 or ref.get('provider',providers[0])!=providers[0]:raise ValueError('UNSUPPORTED_OFFICIAL_PROVIDER')
    return providers[0]


def official_rows(ref,path,club,season):
    provider=provider_for(ref)
    if sha(path)!=ref['sha256']:raise ValueError('OFFICIAL_CAPTURE_CORRUPT')
    values=list(ADAPTERS[provider][1](path.read_text(),ref['url'],club,season))
    if not values or len({v['time'] for v in values})!=len(values):raise ValueError('EMPTY_OR_DUPLICATE_OFFICIAL_CALENDAR')
    return values


def reference(db,cid,season,body):
    seen={}
    for provider,e in db.execute("""SELECT DISTINCT s.provider,s.evidence_json FROM canonical_fixture_sources s
          JOIN canonical_fixtures f USING(match_id) WHERE s.domain='CLUB' AND ? IN (f.home_key,f.away_key)""",('club:'+str(cid),)):
        if provider not in ADAPTERS:continue
        item=json.loads(e)
        url=item.get('url','')
        if not urlsplit(url).path.rstrip('/').endswith(season) or not item.get('sha256'):continue
        token=item['sha256']
        if token in seen:continue
        path=body(token)
        if path:seen[token]=dict(provider=provider,url=url,sha256=token,path=str(path),season=season)
    if len(seen)==1:return next(iter(seen.values()))


def verify_calendar(ref,path,w,fixtures):
    values=official_rows(ref,path,w['club_id'],ref['season'])
    inside=[v for v in values if w['start']<=v['date']<w['end_exclusive']]
    if not inside or not fixtures:raise ValueError('OFFICIAL_CALENDAR_EMPTY')
    def signature(t,side,score):
        return (instant(t),side,score['home_score'],score['away_score'])
    observed=Counter(signature(x['time'],x['own'],x['score']) for x in inside)
    expected=Counter(signature(f['kickoff'],int(str(f['away']['id'])==str(w['club_id'])),score_fields(f['score'])) for f in fixtures)
    if expected!=observed or max(observed.values())!=1:raise ValueError('OFFICIAL_CALENDAR_DIFFERENCE')
    return values


def name_key(name):
    import unicodedata
    words=re.findall('[a-z0-9]+',unicodedata.normalize('NFKD',name.casefold()).encode('ascii','ignore').decode())
    return ''.join(w for w in words if w not in {'club','de','fc','cf','afc','fk','ac','sc','sv','sk','rcd','ca'})


def equivalent(a,b):
    # Some official adapters retain compact labels with all separators removed.
    def forms(v):
        parts=[name_key(w) for w in v.split() if name_key(w)]
        return {name_key(v)}|{''.join(parts[:i])+'de'+''.join(parts[i:]) for i in range(1,len(parts))}
    return bool((forms(a)&forms(b))-{''})


def fixture_bridge(db,row,f,proof,extra=(),body=None):
    """No same-day inference. Require the managed side, full UTC, result and a second retained provider."""
    if not row['result'] or not f['score'] or row['match_state']!='COMPLETED':return None
    if instant(row['kickoff'])!=instant(f['kickoff']) or score_fields(row['result'])!=score_fields(f['score']):return None
    direct=[s for s in ('home','away') if row[s+'_key']=='club:'+str(f[s]['id'])]
    if len(direct)!=1:return None
    s='away' if direct[0]=='home' else 'home'
    key=row[s+'_key']
    if key.startswith('club:') or (row[s+'_id'] is not None and str(row[s+'_id'])!=str(f[s]['id'])):return None
    name=db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",(key,)).fetchone()
    if not name or not name[0] or not name_key(name[0]):return None
    from squad_pipeline.canonical_fixture import resolve_entity
    existing=resolve_entity(db,'TEAM','FotMob',provider_id=f[s]['id'])
    registry=None
    if existing not in (None,key):
        # A namespaced provider token is distinct from a conflicting canonical club.
        # Keep both keys and prove their association for this fixture only.
        if existing!='fotmob-club:'+str(f[s]['id']):return None
        named=db.execute("SELECT name FROM canonical_entities WHERE kind='TEAM' AND entity_id=?",(existing,)).fetchone()
        if not named or not named[0] or not equivalent(named[0],f[s]['name']):return None
        contradictory=db.execute("""SELECT 1 FROM canonical_provider_entities
            WHERE kind='TEAM' AND provider='FotMob' AND entity_id IN (?,?) AND provider_id<>?""",
            (key,existing,str(f[s]['id']))).fetchone()
        if contradictory:return None
        registry=dict(key=existing,name=named[0])
    sources=[]
    for provider,mid,e in db.execute("""SELECT provider,provider_match_id,evidence_json FROM canonical_fixture_sources
          WHERE domain='CLUB' AND match_id=?""",(row['match_id'],)):
        item=json.loads(e)
        if provider=='FotMob' and str(mid)!=str(f['provider_match_id']):return None
        if provider in {'UEFA','Sky','PSG','LALIGA','Mancity','DFB','BUNDESLIGA'} and mid and item:
            sources.append([provider,str(mid),digest(item)])
    if not sources:return None
    bulletin=None
    if not equivalent(name[0],f[s]['name']):
        bulletin=report_binding(row,f,s,name[0],sources,extra,body)
        if not bulletin:return None
    data=dict(provider='FotMob',native=str(f[s]['id']),canonical=key,side=s,kickoff=instant(f['kickoff']),
              competition=row['competition_id'],fixture=f['provider_match_id'],match=row['match_id'],
              directory=proof['sha256'],corroboration=sorted(sources))
    if registry:data['registry']=registry
    if bulletin:data['report']=bulletin
    return dict(data,fingerprint=digest(data))


def report_sides(raw,day):
    """Only header cells of the verified full-time report can supply the long forms."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError
    from io import BytesIO
    from datetime import date
    try:
        page=PdfReader(BytesIO(raw),strict=True).pages[0]
        if page.rotation or round(page.mediabox.width) not in (595,596):return
        cells=[]
        def visitor(value,cm,tm,font,size):
            if value.strip():
                cells.append((round(tm[4]*cm[0]+cm[4]),round(float(page.mediabox.height)-tm[5]*cm[3]-cm[5]),
                              ' '.join(value.split())))
        page.extract_text(visitor_text=visitor)
    except (PdfReadError,ValueError,KeyError,IndexError):return
    label=date.fromisoformat(day).strftime('%d %B %Y')
    if not any(v=='Full Time Report' and y<135 for x,y,v in cells):return
    if not any((label in v or ' '+label.lstrip('0') in v) and y<160 for x,y,v in cells):return
    return [(x,y,v) for x,y,v in cells if 70<y<235 and name_key(v)]


def report_binding(row,f,side,keyname,sources,extra,body):
    if not body or str(f['competition_key'])!='42':return
    mids={m for p,m,_ in sources if p=='UEFA'}
    if len(mids)!=1:return
    mid=next(iter(mids))
    if not mid.isdigit():return
    day=f['kickoff'][:10]
    year=int(day[:4])+int(int(day[5:7])>=7)
    url=f'https://www.uefa.com/newsfiles/UCL/{year}/{mid}_FR.pdf'
    refs=[r for r in extra if r['url']==url and r.get('sha256')]
    if len(refs)!=1:return
    ref=refs[0]
    path=body(ref['sha256'])
    if not path or sha(path)!=ref['sha256']:raise ValueError('REPORT_REPLAY_DIGEST')
    cells=report_sides(path.read_bytes(),day) or []
    def terms(v):
        return [name_key(w)for w in v.split() if name_key(w) and not w.isdigit()]
    def check(club,label):
        return equivalent(club,label) or terms(club)==terms(label) and bool(terms(club))
    pairs=[(home,away) for x,y,home in cells if x<265 and check(f['home']['name'],home)
           for u,v,away in cells if u>300 and abs(y-v)<=5 and check(f['away']['name'],away)]
    if len(pairs)!=1:return
    label=pairs[0][int(side=='away')]
    if not (equivalent(keyname,label) or name_key(keyname) in terms(label)):return
    return dict(url=url,sha256=ref['sha256'],teams=list(pairs[0]),match=mid)
