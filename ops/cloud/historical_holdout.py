"""External controller. No predictions are passed into input construction."""
import copy,json,sqlite3
from collections import Counter,defaultdict
from contextlib import closing
from .historical_dependencies import build_inputs,import_project,mask_games,upgrade,read,sha
from .historical_workload.identity import madrid,team
from squad_pipeline.international_store import digest


def rows(data,k):
    cols,items=data['tables'][k]
    return [dict(zip(cols,x)) for x in items]


def replace(data,k,items):
    fields=data['tables'][k][0]
    data['tables'][k][1]=[[x[f] for f in fields] for x in items]


def originals(data,context):
    names={r['player_id']:r for r in rows(data,'players')}
    teams={r['team_key']:r for r in rows(data,'football_teams')}
    matches={r['match_id']:r for r in rows(data,'international_matches')}
    facts={(r['match_id'],str(r['player_id'])):r for r in rows(data,'international_appearances')}
    for obj in context['snapshots'].values():
        f=obj['facts']
        for r in f['players']:names.setdefault(r['player_id'],r)
        for r in f['national_teams']:teams.setdefault(r['team_key'],r)
        for r in f['national_fixtures']:matches.setdefault(r['match_id'],r)
        for r in f['national_appearances']:facts.setdefault((r['match_id'],str(r['player_id'])),r)
    return names,teams,matches,facts


def clock(row):
    return dict(row,minutes=None,reported_minutes=None,derived_minutes=None,minutes_precision=None,metadata_json='{}')


def prepare(folder,schema,context,spells,parent,cal,truth,body):
    data=copy.deepcopy(schema)
    x,_=upgrade(copy.deepcopy(context),spells,parent)
    names,teams,matches,facts=originals(schema,context)
    chosen=truth['modes']
    targets=defaultdict(set)
    modes={}
    tokens=set(chosen)
    days=set()
    for t,mode in chosen.items():
        for mid in truth['aliases'][t]:
            modes[mid]=mode
            days.add(matches[mid]['madrid_date'])
    for z in truth['gold']:
        for mid in truth['aliases'][z['sha']]+[z['match']]:
            targets[mid].add(z['player'])
            modes.setdefault(mid,z['mode'])
    def hide(mid,p):
        return modes.get(mid)=='WHOLE' or str(p) in targets.get(mid,())
    whole={m for m,k in modes.items() if k=='WHOLE'}
    roster={r['player_id']:r for r in rows(data,'players')}
    sides={r['team_key']:r for r in rows(data,'football_teams')}
    event={r['match_id']:r for r in rows(data,'international_matches') if r['match_id'] not in whole}
    actual={(r['match_id'],str(r['player_id'])):r for r in rows(data,'international_appearances') if not hide(r['match_id'],r['player_id'])}
    for z in truth['gold']:
        mid,p=z['match'],z['player']
        if mid in whole:continue
        game=dict(matches[mid],metadata_json='{}')
        if game['kickoff_utc']:game['madrid_date']=madrid(game['kickoff_utc'])
        event[mid]=game
        for k in ('home_team_key','away_team_key'):sides.setdefault(game[k],teams[game[k]])
        if modes[mid]=='CLOCK':
            roster.setdefault(int(p),dict(names[int(p)],identity_status='FROZEN_ROSTER'))
            actual[mid,p]=clock(facts[mid,p])
    for k,values in [('players',roster),('football_teams',sides),('international_matches',event),('international_appearances',actual)]:
        replace(data,k,values.values())
    mappings=rows(data,'international_match_provider_ids')
    hidden={r['evidence_id'] for r in mappings if r['match_id'] in modes}
    hidden.update(r['evidence_id'] for r in rows(data,'persistent_source_evidence') if r['body_sha256'] in tokens)
    replace(data,'international_match_provider_ids',[r for r in mappings if r['match_id'] not in modes and r['evidence_id'] not in hidden])
    for k in ('football_team_provider_ids','national_affiliation_events'):
        replace(data,k,[r for r in rows(data,k) if r['evidence_id'] not in hidden and not
            (k=='national_affiliation_events' and r['observed_on'] in days and not r['effective_from'])])
    retain={r['evidence_id'] for k in data['tables'] if k!='persistent_source_evidence' for r in rows(data,k) if r.get('evidence_id')}
    replace(data,'persistent_source_evidence',[r for r in rows(data,'persistent_source_evidence') if r['evidence_id'] in retain-hidden])
    for unit,obj in x['snapshots'].items():
        f=obj['facts']
        f['national_fixtures']=[r for r in f['national_fixtures'] if r['match_id'] not in whole]
        f['national_appearances']=[r for r in f['national_appearances'] if not hide(r['match_id'],r['player_id'])]
        x['snapshots'][unit]=dict(facts=f,facts_sha256=digest(f),events=obj['events'],unit=obj['unit'],
            frozen_roster=dict(player_ids=obj['frozen_roster']['player_ids']))
    x['anchors']=[a for a in x['anchors'] if a['sha256'] not in tokens and a.get('match') not in modes]
    x['profiles']=[a for a in x['profiles'] if a['sha256'] not in tokens and not any(m in str(a) for m in modes)]
    x['careers']=mask_games(x['careers'],[cal[t]['item'] for t in chosen])
    x['bodies']={cal[t]['url']:t for t in chosen}
    x['directories']=[dict(url=d['url'],match_links=[r for r in d['match_links'] if r['url'] in x['bodies']]) for d in x['directories']]
    x['directories']=[d for d in x['directories'] if d['match_links']]
    windows=sorted({(d['url'],r['day']) for d in x['directories'] for r in d['match_links']})
    import_project(folder/'base.sqlite',data)
    from .historical_workload.view import plus
    build_inputs(folder,x,[[d,a,plus(a,1)] for d,a in windows],body)
    with closing(sqlite3.connect((folder/'base.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row
        assert not db.execute('pragma foreign_key_check').fetchone()
        inp=read(folder/'input.json')
        assert set(inp['bodies'].values())==tokens
        checks=[]
        for z in truth['gold']:
            p=z['player'];mid=z['match']
            game=db.execute('select 1 from international_matches where match_id=?',(mid,)).fetchone()
            aliases=set(truth['aliases'][z['sha']])|{mid}
            for alias in aliases:
                if alias in whole:assert not db.execute('select 1 from international_matches where match_id=?',(alias,)).fetchone()
                assert not db.execute('select 1 from international_match_provider_ids where match_id=?',(alias,)).fetchone()
                assert not any(r['match_id']==alias and str(r['player_id'])==p for s in inp['snapshots'].values() for r in s['facts']['national_appearances'])
                r=db.execute('select * from international_appearances where match_id=? and player_id=?',(alias,p)).fetchone()
                if r:
                    assert modes[alias]=='CLOCK' and all(r[k] is None for k in ('minutes','derived_minutes','reported_minutes','minutes_precision'))
                    assert r['participation_status']==z['role'] and r['represented_team_key']==facts[mid,p]['represented_team_key']
                if alias==mid:
                    assert bool(game)==(modes[mid]!='WHOLE') and bool(r)==(modes[mid]=='CLOCK')
            checks.append([mid,p,modes[mid],bool(game),True])
        return dict(checks=checks,base=sha(folder/'base.sqlite'),inputs=sha(folder/'input.json'),
                    before={k:len(v[1]) for k,v in schema['tables'].items()},after={k:len(v[1]) for k,v in data['tables'].items()},
                    frozen=len(inp['snapshots']),profiles=len(inp['profiles']),anchors=len(inp['anchors']),removed_sources=len(hidden))


def score(truth,expected,result,base,context):
    """Score actual re-opened keys against pre-existing truth, never the reported outcome."""
    names,teams,matches,facts=originals(base,context)
    values=defaultdict(list)
    outputs=defaultdict(list)
    for o in result['observations']:
        if o.get('player'):values[o['sha256'],o['player']].append(o)
    for z in result['links']:
        outputs[z['origin']['sha256'],str(z['row']['player_id'])].append(z)
    attempted=set(result['parsed'])|set(result['hits'])
    fixtures={x['sha256']:x for x in result['fixtures']}
    audit=[]
    seen=set()
    for g in truth['gold']:
        p=g['player'];t=g['sha'];m=g['match']
        seen.add((t,p))
        fixture=matches[m]
        day=madrid(fixture['kickoff_utc']) if fixture['kickoff_utc'] else fixture['madrid_date']
        prior=facts[m,p]
        represented=prior['represented_team_key']
        x=fixtures.get(t,{})
        keys=outputs[t,p]
        matches_truth=expected.get(x.get('match'))==expected[m]
        def same(z):
            return (matches_truth and z['row']['participation_status']==g['role'] and
                    team(teams[represented]['display_name'])==team(z['origin']['side']) and
                    any(k[:4]==[g['unit'],p,day,'N'] and expected.get(k[4])==expected[m] for k in z['keys']))
        found=[z for z in keys if same(z)]
        mins=found[0]['row']['minutes'] if found else None
        audit.append(dict(g,canonical=expected[m],canonical_day=day,requested=t in attempted,parsed=t in fixtures,
                          bound=matches_truth,candidate=any(p in o['candidates'] for o in result['observations'] if o['sha256']==t),
                          identity=bool(values[t,p]),timed=any(o['minutes'] is not None for o in values[t,p]),
                          sql=bool(keys),correct=bool(found),misassigned=bool(keys and not found and any(z['keys'] for z in keys)),
                          pred=mins,absolute=abs(mins-g['minutes']) if mins is not None else None,
                          exact=mins==g['minutes'],dynamic=any(row['match_id']==m and str(row['player_id'])==p for row in rows(base,'international_appearances'))))
    def stats(items):
        return dict(n=len(items),absolute=sum(x['absolute'] or 0 for x in items),
            **{k:sum(x[k] for x in items) for k in ('requested','parsed','bound','candidate','identity','timed','sql','correct','misassigned','exact')})
    unique={(x['canonical'],x['player']):x for x in audit}
    def group(k):return {str(v):stats([x for x in audit if x[k]==v]) for v in sorted({x[k] for x in audit})}
    groups={k:group(k) for k in ('unit','mode','dynamic','top')}
    return dict(original=stats(audit),physical=stats(list(unique.values())),items=audit,strata=groups,
        macro={k:{metric:sum(x[metric]/x['n'] for x in layer.values())/len(layer) for metric in ('correct','exact')} for k,layer in groups.items() if layer},
        negatives=[[t,p,s,n,[o['role'] for o in values[t,p]],bool(outputs[t,p])] for t,p,s,n in truth['negatives']],
        extra=[[t,p] for (t,p),out in outputs.items() if out and (t,p) not in seen])
