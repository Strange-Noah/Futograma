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


def owns_calendar(provider,url,cid,season):
    """Check the native request identity before deduplication or archive I/O."""
    routes={'PSG':('9847','/en/mens-football/fixtures/season/'),
            'Mancity':('8456','/results/mens/season-')}
    if provider not in routes or not re.fullmatch(r'20\d{2}-\d{2}',season):return False
    owner,prefix=routes[provider]
    return (str(cid)==owner and int(season[-2:])==(int(season[:4])+1)%100
            and url=='https://'+ADAPTERS[provider][0]+prefix+season)


def reference(db,cid,season,body):
    seen={}
    for provider,e in db.execute("""SELECT DISTINCT s.provider,s.evidence_json FROM canonical_fixture_sources s
          JOIN canonical_fixtures f USING(match_id) WHERE s.domain='CLUB' AND ? IN (f.home_key,f.away_key)""",('club:'+str(cid),)):
        if provider not in ADAPTERS:continue
        item=json.loads(e)
        url=item.get('url','')
        if not owns_calendar(provider,url,cid,season) or not item.get('sha256'):continue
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


def documented_pair(page,printed,listed):
    """The printed prefix and directory name must form the federation's own full name."""
    prefix=printed.casefold().split()
    suffix=listed.casefold().split()
    if min(len(prefix),len(suffix))<2 or prefix[-1]!=suffix[0]:return False
    full=' '.join(prefix+suffix[1:])
    page=' '.join(page.casefold().split())
    return (bool(re.search(r'\bclub facts:\s*'+re.escape(' '.join(suffix))+r'\b',page))
            and bool(re.search(r'\b'+re.escape(full)+r'\s+formed:\s*\d{4}\b',page)))


def dfl_binding(row,f,side,label,sources,extra,body):
    """Replay both names published on the registered official event, scoped to one match."""
    if not body or str(f['competition_key'])!='54':return
    natives={m for p,m,_ in sources if p=='BUNDESLIGA'}
    if len(natives)!=1:return
    native=next(iter(natives))
    refs=[r for r in extra if r.get('event')==native and r.get('sha256') and re.fullmatch(
        r'https://www\.bundesliga\.com/en/bundesliga/matchday/\d{4}-\d{4}/\d+/[a-z0-9-]+/liveticker',r['url'])]
    if len(refs)!=1:return
    ref=refs[0]
    path=body(ref['sha256'])
    if not path or sha(path)!=ref['sha256']:raise ValueError('DFL_EVENT_DIGEST')
    from ops.cloud.historical_official_minutes import dfl_payload,result
    try:
        match,_=dfl_payload(path.read_text(),native)
        if (match['dflDatalibraryMatchId']!=native or match['matchStatus']!='FINAL_WHISTLE'
            or match['dflDatalibraryCompetitionId']!='DFL-COM-000001' or not match['matchDateFixed']):return
        result(row,match['plannedKickOff'],[match['score'][s]['fulltime'] for s in ('home','away')])
        own='away' if side=='home' else 'home'
        teams=match['teams']
        if (str(f[own]['id'])!='9823' or teams[own]['dflDatalibraryClubId']!='DFL-CLU-00000G'
            or teams[side]['dflDatalibraryClubId']==teams[own]['dflDatalibraryClubId']):return
        labels={s:[teams[s]['nameFull'],teams[s]['nameShort']] for s in ('home','away')}
        for printed in (label,f[side]['name']):
            if [s for s in labels if any(equivalent(printed,n) for n in labels[s])]!=[side]:return
        return dict(url=ref['url'],sha256=ref['sha256'],event=native,labels=labels)
    except (KeyError,TypeError,IndexError,ValueError,AttributeError):return


def reciprocal(db,row,f,side,key,label,fixtures,scope,sources,*,routing=False):
    """Two league legs, exact independent ordered tuples and one unique short label."""
    issuers={p for p,_,_ in sources if p in {'LALIGA','BUNDESLIGA','PSG','UEFA','Mancity'}}
    if not issuers:return
    short=f[side]['name']
    terms=[name_key(w) for w in label.split() if name_key(w)]
    token=name_key(short)
    if routing:
        # For scheduling only, let a verified reverse leg establish the link
        # across translations. Both fixtures must have independent IDs.
        if not token or not terms or not f[side].get('id'):return
    else:
        if (len(terms)<2 or len(token)<5 or terms.count(token)!=1 or
                token in {'united','athletic','racing','sporting','borussia','olympique','real','dynamo'}):return
        if 'LALIGA' in issuers and terms[0]==token and ' de ' in label.lower():pass
        elif not all(x==token or x.isdigit() or x in {'tsg','vfl','fsv','ud','cd','rcd','sport','bayer'} for x in terms):return
    native=str(f[side]['id'])
    if {str(x[s]['id']) for x in fixtures for s in ('home','away')
        if name_key(x[s]['name'])==name_key(short)}!={native}:return
    if db.execute("""SELECT 1 FROM canonical_provider_entities WHERE kind='TEAM'
        AND provider='FotMob' AND entity_id=? AND provider_id<>?""",(key,native)).fetchone():return
    reverse=[x for x in fixtures if all(str(x[k]['id'])==str(f[j]['id']) for k,j
        in [('home','away'),('away','home')]) and x['competition_key']==f['competition_key']]
    if len(reverse)!=1:return
    other=reverse[0]
    opp='home' if side=='away' else 'away'
    if (not other['score'] or other['provider_match_id']==f['provider_match_id']
        or other['kickoff'][:10]==f['kickoff'][:10] or other[opp]['name']!=short):return
    matches=[x for x in scope if x['competition_id']==row['competition_id'] and
              x['local_date']==other['kickoff'][:10]]
    if len(matches)!=1:return
    partner=matches[0]
    if routing:
        if partner[opp+'_id'] is not None and str(partner[opp+'_id'])!=native:return
        if db.execute("""SELECT 1 FROM canonical_fixture_sources
                WHERE provider='FotMob' AND domain='CLUB' AND provider_match_id=? AND match_id<>?""",
                (str(other['provider_match_id']),partner['match_id'])).fetchone():return
    if (partner['match_state']!='COMPLETED' or not partner['result'] or not partner['kickoff']
        or partner[opp+'_key']!=key or partner[side+'_key']!=row[opp+'_key']
        or instant(partner['kickoff'])!=instant(other['kickoff'])
        or score_fields(partner['result'])!=score_fields(other['score'])):return
    refs=list(db.execute("""SELECT provider,provider_match_id,evidence_json FROM canonical_fixture_sources
        WHERE match_id=? AND domain='CLUB'""",(partner['match_id'],)))
    if any(p=='FotMob' and str(i)!=str(other['provider_match_id']) for p,i,e in refs):return
    distinct=[(str(i),digest(json.loads(e))) for p,i,e in refs if p in issuers and i and e and json.loads(e)
              and str(i) not in {m for src,m,_ in sources if src==p}]
    if len(distinct)!=1:return
    return dict(match=partner['match_id'],fixture=other['provider_match_id'],source=list(distinct[0]),
                name=label,short=short)


def route_witness(row,side,f,labels):
    """Use a displayed opponent label only inside an already corroborated fixture."""
    printed=json.loads(row.get('metadata_json') or '{}').get(side+'_team') or ''
    listed=f[side]['name']
    if not printed or not listed:
        return
    label=name_key(printed.replace('&',' and '))
    if not label:
        return
    if label==name_key(listed.replace('&',' and ')):
        return dict(label=printed,basis='ORDERED_FIXTURE_LABEL')
    aliases=labels.get(label,{})
    native=str(f[side]['id'])
    if set(aliases)=={native}:
        support=sorted(set(aliases[native])-{row['match_id']})
        if support:
            return dict(label=printed,basis='OTHER_VERIFIED_FIXTURE',matches=support)


def fixture_bridge(db,row,f,proof,extra=(),body=None,fixtures=(),scope=(),*,routing=False,route_labels=None):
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
    bulletin=pair=witness=None
    if not equivalent(name[0],f[s]['name']):
        bulletin=report_binding(row,f,s,name[0],sources,extra,body) or dfl_binding(row,f,s,name[0],sources,extra,body)
        if not bulletin:
            pair=reciprocal(db,row,f,s,label=name[0],key=key,fixtures=fixtures,scope=scope,sources=sources,routing=routing)
            if not pair:
                if not routing or route_labels is None:return None
                if db.execute("SELECT 1 FROM canonical_provider_entities WHERE kind='TEAM' "
                              "AND provider='FotMob' AND entity_id=? AND provider_id<>?",
                              (key,str(f[s]['id']))).fetchone():return None
                witness=route_witness(row,s,f,route_labels)
                if not witness:return None
    data=dict(provider='FotMob',native=str(f[s]['id']),canonical=key,side=s,kickoff=instant(f['kickoff']),
              competition=row['competition_id'],fixture=f['provider_match_id'],match=row['match_id'],
              directory=proof['sha256'],corroboration=sorted(sources))
    if witness:data['route_witness']=witness
    if pair:data['reciprocal']=pair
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
    extra_proof={}
    if not pairs:
        from ops.cloud.historical_reviewed_sources import normalized,approved_url
        profiles=[]
        for rec in extra:
            link=rec['url']
            if '/uefachampionsleague/news/' not in link or not rec.get('sha256'):continue
            if approved_url(link)!='www.uefa.com':continue
            asset=body(rec['sha256'])
            if not asset or sha(asset)!=rec['sha256']:raise ValueError('PROFILE_REPLAY_DIGEST')
            page=normalized(asset.read_bytes())
            for x,y,home in cells:
                if x>=265:continue
                for u,v,away in cells:
                    if u<=300 or abs(y-v)>5:continue
                    labels=dict(home=home,away=away)
                    own='away' if side=='home' else 'home'
                    if not check(f[own]['name'],labels[own]) or not equivalent(labels[side],keyname):continue
                    if documented_pair(page,labels[side],f[side]['name']):
                        profiles.append(((home,away),dict(url=link,sha256=rec['sha256'])))
        if len(profiles)!=1:return
        pairs=[profiles[0][0]]
        extra_proof['club_profile']=profiles[0][1]
    if len(pairs)!=1:return
    label=pairs[0][int(side=='away')]
    if not (equivalent(keyname,label) or name_key(keyname) in terms(label)):return
    return dict(url=url,sha256=ref['sha256'],teams=list(pairs[0]),match=mid,**extra_proof)
