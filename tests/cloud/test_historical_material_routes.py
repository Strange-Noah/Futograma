"""Historical provider fixtures are synthetic, requests and writes stay offline."""
import base64,gzip,hashlib,json,sqlite3,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from ops.cloud import historical_material_index as packs, historical_sky_replay as sky

def token(data):
    return hashlib.sha256(data).hexdigest()


class Material(unittest.TestCase):
    def test_pack_verifies_body_and_binding(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            p=root/'reports/historical/body.json'
            p.parent.mkdir(parents=True)
            data=b'raw'
            payload=base64.b64encode(gzip.compress(data)).decode()
            row=dict(match='M',offset=0,size=3,sha256=token(data),url='archive')
            group=dict(payload=payload,encoded_sha256=token(payload.encode()),raw_bytes=3,index=[row])
            def restore():
                p.write_text(json.dumps(dict(bundles=[group])))
                return packs.unpack(root,[dict(path='reports/historical/body.json',sha256=token(p.read_bytes()))],root,({},{}))
            self.assertEqual(restore()['M'][0]['sha256'],token(data))
            row['offset']=1
            with self.assertRaisesRegex(ValueError,'REPLAY_PACK_RESPONSE'):restore()

    def test_exact_sky_detail_both_teams(self):
        def field(k,v):
            return f'<div class="sdc-site-match-header__{k}">{v}</div>'
        def column(team):
            def player(i):
                return (f'<div class="sdc-site-team-lineup__player-number">{i}</div>'
                        '<div class="sdc-site-team-lineup__player-name">'
                        f'<span class="sdc-site-team-lineup__player-initial" title="{team}">A</span>'
                        f'<span class="sdc-site-team-lineup__player-surname">Name{chr(65+i)}</span></div>')
            return ('<div class="sdc-site-team-lineup__col">'
                    f'<div class="sdc-site-team-lineup__team-name">{team}</div>'
                    '<div class="sdc-site-team-lineup__players">'+''.join(player(i) for i in range(1,12))+
                    '</div><div class="sdc-site-team-lineup__players sdc-site-team-lineup__players--subs">'+player(12)+'</div></div>')
        body=('<div class="sdc-site-match-header" data-status="4">'+field('detail-fixture','International Match')+
              field('detail-time','7:00pm, Wednesday 1 January 2025')+
              ''.join(field('team-name-block-target',t) for t in ('Alpha','Beta'))+
              field('team-score-block','1')+field('team-score-block','0')+'</div>'+column('Alpha')+column('Beta')).encode()
        ctx=dict(match_id='M',home='Alpha',away='Beta',home_team_key='h',away_team_key='a',
                 madrid_date='2025-01-01',kickoff_utc='2025-01-01T19:00:00+00:00',score='1-0',
                 duration_minutes=90,competition_key='OFFICIAL_COMPETITION:SENIOR_FRIENDLY')
        ref=dict(url='https://www.skysports.com/football/alpha-vs-beta/teams/123',token=token(body))
        self.assertEqual(len(sky.panel(ctx,ref,body)[1]['home']),12)
        for change in (dict(score='0-1'),dict(home='Beta'),dict(duration_minutes=120),
                       dict(kickoff_utc='2025-01-01T20:00:00+00:00')):
            with self.assertRaises(ValueError):sky.panel(dict(ctx,**change),ref,body)
        with self.assertRaises(RuntimeError):sky.panel(ctx,ref,body+b'!')

    def test_only_unbound_obligations_are_eligible(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript('CREATE TABLE international_match_provider_ids(provider,provider_match_id,match_id);'
                         'CREATE TABLE international_appearances(match_id,player_id);')
        url='https://www.skysports.com/football/alpha-vs-beta/teams/123'
        job=dict(ctx=dict(madrid_date='2025-01-01'),refs={url:dict(url=url,token='t')})
        needed={('A','M','2025-01-01'):{1,2}}
        held=[dict(reason='REPORT'),['M',1,'NO_REPORT_BINDING:'],['M',2,'POSSIBLE_SHEET_PLAYER']]
        with patch.object(sky,'panel',return_value=({},{})),patch.object(sky,'exclude',return_value=['M',1,'e']) as write:
            self.assertEqual(sky.replay(db,{'M':job},needed,held,[],lambda t:b'')[0],[['M',1,'e']])
            self.assertEqual(write.call_count,1)
            db.execute("INSERT INTO international_match_provider_ids VALUES('Sky','123','other')")
            self.assertEqual(sky.replay(db,{'M':job},needed,held,[],lambda t:b'')[0],[])
            self.assertEqual(write.call_count,1)


    def test_archive_needs_two_consistent_reports_and_current_database(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            folder=root/'reports/historical/20261201'
            folder.mkdir(parents=True)
            track=dict(report='reports/historical/20261201/matrix.md',autonomous=dict(epoch='23'))
            base=dict(db='db',task='t',run='runs/23',candidate='v',head='h',code='c')
            (folder/'matrix-evidence.json').write_text(json.dumps(dict(base,rawArchive='m-sources.json')))
            group=dict(provider_group='p',encoded_sha256='s',raw_bytes=1,index=[])
            record=dict(group,encodedCheck=True)
            p=folder/'m-sources.json'
            p.write_text(json.dumps(dict(bundles=[group])))
            def refs(db):
                (folder/'matrix-club.json').write_text(json.dumps(dict(base,rawIndex=[record])))
                return packs.references(root,track,{},db)
            self.assertEqual(refs('different'),[])
            self.assertEqual(refs('db')[0]['sha256'],token(p.read_bytes()))
            record['raw_bytes']=2
            with self.assertRaisesRegex(ValueError,'REPORT_INDEX'):refs('db')

    def test_dfl_full_half_time_pair(self):
        from ops.cloud.historical_official_minutes import dfl,Hold
        clock='2025-03-08T14:30:00+00:00'
        m=dict(matchId='m',dflDatalibraryMatchId='m',matchStatus='FINAL_WHISTLE',matchDateFixed=True,
               dflDatalibraryCompetitionId='DFL-COM-000001',plannedKickOff=clock,teams={},score={},
               liveBlogEntries={'end':dict(entryType='finalWhistle',order=3)})
        panel={}
        for i,k in enumerate(('home','away')):
            m['teams'][k]=dict(dflDatalibraryClubId=k)
            m['score'][k]=dict(fulltime=0)
            def person(n):
                return dict(dflDatalibraryObjectId=k+str(n),imageUrl='/'+k+'/',name=k+str(n),shirtNumber=n)
            panel[k]=dict(startingEleven=dict(persons=list(map(person,range(1,12)))),bench=dict(persons=[person(12),person(13)]))
            m['liveBlogEntries'][k]=dict(entryType='sub',order=i,side=k,matchSection='HALF',
                playtime=dict(minute=45),detail={'in':person(12),'out':person(7)})
        def replay():
            return dfl(m,panel,dict(provider_match_id='m'),dict(kickoff=clock,result='0 - 0',match_state='COMPLETED'),1,'home')
        ps=replay()['players']
        self.assertEqual([ps[j]['derived_minutes'] for j in (6,11,12)],[45,45,0])
        m['liveBlogEntries']['away']['playtime']['minute']=44
        with self.assertRaisesRegex(Hold,'DFL_HALF_TIME'):replay()

    def test_paris_requires_positive_unused_evidence_and_paired_endpoints(self):
        from ops.cloud.historical_official_minutes import paris,Hold
        clock='2025-03-08T14:30:00+00:00'
        own=dict(id='a',Name_official='Paris Saint-Germain',Gender='Male',Local_section='Pros',
                 scores=dict(total_regular=0),players=[],cards=[])
        for i in range(1,14):
            stat=[dict(type='gameStarted',value='1')] if i<12 else []
            if i<13:stat.append(dict(type='minsPlayed',value=60 if i==1 else 30 if i==12 else 90))
            else:stat.append(dict(type='formationPlace',value='0'))
            sub=dict(type='in' if i==12 else 'out',contestantId='a',periodId=2,
                     playerOnId=12,playerOffId=1,timeMin=60,timeMinSec='60:00') if i in (1,12) else None
            own['players'].append(dict(id=i,firstName='Test',lastName=str(i),stat=stat,substitution=sub,
                                       position='Substitute' if i>=12 else 'Field'))
        m=dict(id='m',matchStatus='Played',currentPeriod=dict(state='fullTime',baseTime=90),
               lineupStatus=dict(available=True,show=True),matchStartDateTime=clock,
               teams=dict(home=own,away=dict(id='b',scores=dict(total_regular=0))))
        def replay():
            return paris(m,dict(provider_match_id='m'),dict(kickoff=clock,result='0 - 0',match_state='COMPLETED'),9847,'home')
        self.assertEqual(replay()['players'][-1]['status'],'UNUSED_SUBSTITUTE')
        own['players'][0]['substitution']['timeMinSec']='62:01'
        with self.assertRaisesRegex(Hold,'PSG_SUBS'):replay()
        own['players'][-1]['stat']=[]
        with self.assertRaisesRegex(Hold,'PSG_UNRESOLVED_BENCH'):replay()


    def test_distinct_dfl_feed_requires_registered_match_and_complete_roster(self):
        from ops.cloud.historical_official_minutes import bind_roster,Hold
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""CREATE TABLE squad_observations(club_id,match_id,player_id,role,source_name,shirt_number,artifact_id);
          CREATE TABLE raw_artifacts(artifact_id,sha256,source_id);
          CREATE TABLE acquisition_sources(source_id,url);
          CREATE TABLE canonical_fixture_sources(domain,match_id,provider,provider_match_id);
          INSERT INTO squad_observations VALUES(9823,'m',42,'bench','Example',NULL,1);
          INSERT INTO raw_artifacts VALUES(1,'roster',4);
          INSERT INTO acquisition_sources VALUES(4,'roster_url');
          INSERT INTO canonical_fixture_sources VALUES('CLUB','m','BUNDESLIGA','n');""")
        ref=dict(native='n',url='https://www.bundesliga.com/en/bundesliga/matchday/2024-2025/2/a-vs-b/liveticker',
                 sha256='feed',pack='p',declared_ids=dict(match='n'))
        ref['metadata']=dict(url=ref['url'],sha256='feed',http_status=200)
        src,=packs.roster_sources(db,'m',9823,{'m':[ref]})
        sheet=dict(players=[dict(name='Example',shirt=0,role='bench')])
        bind_roster(db,'m',9823,src,sheet)
        self.assertEqual(sheet['players'][0]['player_id'],42)
        self.assertEqual(src['roster_sha256'],['roster'])
        sheet['players'][0]['role']='starters'
        with self.assertRaises(Hold):bind_roster(db,'m',9823,src,sheet)
        db.execute("INSERT INTO canonical_fixture_sources VALUES('CLUB','other','BUNDESLIGA','n')")
        self.assertEqual(list(packs.roster_sources(db,'m',9823,{'m':[ref]})),[])
        with self.assertRaises(Hold):bind_roster(db,'m',9823,src,sheet)


    def test_retained_fifa_edition_exact_ordered_tuple(self):
        from ops.cloud.historical_catalogue import retained_fifa,fifa_packet
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            (root/'bodies').mkdir()
            data=b"""<div class="scores-full"><div class="scores-team nomob">Alpha</div>
              <div class="scores-team nomob">Beta</div><div class="scores-final">2 - 1</div>
              <div class="scores-match-info">20 June 2025, 14:00, Sample Park</div></div>"""
            page=root/'bodies'/(token(data)+'.response')
            page.write_bytes(data)
            scope=dict(url='https://fifaclubworldcup25.hospitality.fifa.com/scores/',sha256=token(data),
                       venue_timezones={'Sample Park':'America/New_York'})
            (root/'foundation-input.json').write_text(json.dumps(dict(directories=[dict(provider='FIFA',capture=scope)])))
            refs=retained_fifa(root)
            self.assertEqual(len(refs),1)
            fixture=dict(home=dict(name='Alpha'),away=dict(name='Beta'),score='2 - 1',kickoff='2025-06-20T18:00:00Z',
                         competition_label='Club World Cup')
            src=dict(request=dict(context=dict(season='2025')))
            def packet(f):
                return fifa_packet(f,src,78,refs,lambda k:page)
            self.assertEqual(packet(fixture)['official'],scope)
            self.assertIsNone(packet(dict(fixture,score='1 - 2')))
            self.assertIsNone(packet(dict(fixture,kickoff='2025-06-20T17:00:00Z')))
            self.assertIsNone(packet(dict(fixture,home=fixture['away'],away=fixture['home'])))

    def test_event_names_only_by_registered_id_and_ordered_sides(self):
        from ops.cloud.historical_official import dfl_binding
        clock='2025-04-13T15:00:00Z'
        row=dict(result='3 - 0',kickoff=clock,match_state='COMPLETED')
        fixture=dict(competition_key=54,home=dict(id=9823),away=dict(id=10,name='Example'))
        event=dict(matchId='event',dflDatalibraryMatchId='event',matchStatus='FINAL_WHISTLE',matchDateFixed=True,
                   dflDatalibraryCompetitionId='DFL-COM-000001',plannedKickOff=clock,
                   teams=dict(home=dict(nameFull='FC Bayern',nameShort='Bayern',dflDatalibraryClubId='DFL-CLU-00000G'),
                              away=dict(nameFull='VfL Example 1890',nameShort='Example',dflDatalibraryClubId='b')),
                   score=dict(home=dict(fulltime=3),away=dict(fulltime=0)))
        state=dict(data=dict(b=dict(event=event)),teams=dict(b={k:dict(startingEleven={}) for k in ('home','away')}))
        body=('<script id="ng-state">'+json.dumps(state)+'</script>').encode()
        ref=dict(sha256=token(body),event='event',url='https://www.bundesliga.com/en/bundesliga/matchday/2024-2025/1/a-vs-b/liveticker')
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'event'
            p.write_bytes(body)
            def bind(native,label):
                return dfl_binding(row,fixture,'away',label,[('BUNDESLIGA',native,'x')],[ref],lambda k:p)
            self.assertTrue(bind('event','VfL Example 1890'))
            self.assertIsNone(bind('other','VfL Example 1890'))
            self.assertIsNone(bind('event','Bayern'))
            self.assertIsNone(bind('event','VfL Example Other'))
