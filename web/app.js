const el=id=>document.getElementById(id);
const labels={INCLUDED:'当前俱乐部管理',EXCLUDED:'已离开管理范围',UNKNOWN:'管理归属待核实',YOUTH:'YOUTH · 青训/发展系统'};
let data,selectedClub,selectedPlayer;
const safeLink=url=>{try{const u=new URL(url);return u.protocol==='https:'?u.href:null;}catch{return null;}};
function navigate(club,player){selectedClub=club;selectedPlayer=player;history.replaceState(null,'',`#club=${encodeURIComponent(club.club_id)}&player=${encodeURIComponent(player.player_id)}`);renderMain();renderTeams();}
function periodFor(club){
  return data.workload?.find(x=>x.club_id===club?.club_id && x.period===el('period').value);
}
function renderLoad(){
  const container=el('load'), period=periodFor(selectedClub);
  const p=period?.players[selectedPlayer?.player_id];
  container.replaceChildren();
  container.hidden=!p;
  if(!p)return;
  const line=(s,tag='p')=>{const t=document.createElement(tag);t.textContent=s;container.append(t);};
  line(period.period+' · 截至 '+period.through+' 的已知负荷','h2');
  for(const t of p.intervals){
    line(t.start+' 至 '+t.end+' 前 · '+t.status+' · 观察日 '+t.observed+' · '+t.precision);
  }
  if(!p.intervals.length) line('管理区间待核实，保留原始出场记录。');
  const label=x=>x.records?(x.complete?'已核 ':'已知 ')+'俱乐部 '+x.club+' 分钟 · 国家队 '+x.national+' 分钟 · 合计 '+x.total+' 分钟 · 分钟待核 '+x.unknown+' 人场':'无已核记录';
  if(p.national_status)line('国家队窗口 · '+({NOT_APPLICABLE:'已证不适用',EMPTY:'窗口内无比赛',APPLICABLE:'有适用窗口',INSUFFICIENT:'资料不足',CONFLICT:'证据冲突'}[p.national_status]));
  line('本期已知 · '+label(p.known));
  for(const [days,x] of Object.entries(p.windows))line('近 '+days+' 日 · '+label(x),'p');
  for(const [competition,x] of Object.entries(p.competitions))line(competition+' · '+x.total+' 已知分钟');
  line('有记录比赛侧 '+period.covered+' / 发现 '+period.sides+' · 完整分母 '+(period.denominator??'未核')+' · '+(period.complete?'覆盖已核':'覆盖待核'));
  if(p.opportunities)line('近期主力 · 已核 '+p.opportunities.checked+' / 已发现机会 '+p.opportunities.observed_opportunities);
  line('合计仅覆盖管理期内已知分钟。下表同时保留归属待核的记录。');
}
// A dated interval alone cannot establish current first-team membership.
function rosterGroup(club, player) {
  const period = periodFor(club);
  if (!period || period.period === data.workload[0].period) {
    if (player.management.included) return 'first';
    return player.management.state === 'YOUTH' ? 'youth' : 'history';
  }
  const spans = period.players[player.player_id]?.intervals || [];
  if (spans.some(s => ['FIRST_TEAM','FIRST_TEAM_INJURED','LOAN_IN'].includes(s.status))) return 'first';
  if (spans.some(s => s.status === 'CLUB_MANAGED_DEVELOPMENT')) return 'youth';
  return 'history';
}
function renderTeams() {
  const nav = el('teams');
  nav.replaceChildren();
  for (const club of data.clubs) {
    const details = document.createElement('details');
    details.className = 'team';
    details.open = selectedClub?.club_id === club.club_id;
    const summary = document.createElement('summary');
    summary.textContent = club.name;
    details.append(summary);
    const list = document.createElement('ul');
    const roster = club.players.map(player => ({player,group:rosterGroup(club,player)}));
    const entries = roster.filter(({group}) => group === 'first' || el(group).checked);
    const name = p => data.players[p.player_id].name;
    entries.sort((a,b) => name(a.player).localeCompare(name(b.player)));
    for (const {player,group} of entries) {
      const li = document.createElement('li');
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = name(player);
      if (group !== 'first') {
        const tag = document.createElement('small');
        tag.textContent = group === 'youth' ? 'YOUTH' :
          player.management.state === 'UNKNOWN' ? '待核实' : '历史关联';
        button.append(tag);
      }
      if (details.open && selectedPlayer?.player_id === player.player_id) {
        button.classList.add('active');
        button.setAttribute('aria-current','true');
      }
      button.addEventListener('click', () => navigate(club,player));
      li.append(button);
      list.append(li);
    }
    if (!entries.length) {
      const li = document.createElement('li');
      li.className = 'hint';
      li.textContent = '本期筛选范围内暂无可显示的球员';
      list.append(li);
    }
    details.append(list);
    const note = document.createElement('p');
    note.className = 'hint roster-note';
    const count = group => roster.filter(p => p.group === group).length;
    note.textContent = `一线队 ${count('first')} 人 · YOUTH ${count('youth')} 人 · 历史关联与待核实 ${count('history')} 人`;
    details.append(note);
    nav.append(details);
  }
}
function renderSourceIssues(){const list=el('source-issues-list');list.replaceChildren();for(const issue of data.source_issues||[]){if(selectedPlayer&&issue.player_id!=null&&String(issue.player_id)!==selectedPlayer.player_id)continue;if(selectedClub&&issue.club_id!=null&&String(issue.club_id)!==selectedClub.club_id)continue;const li=document.createElement('li');li.textContent=`${issue.failure_classification||'来源待核实'} · ${issue.state||'UNKNOWN'} · ${issue.canonical_match_id||issue.scope||'尚未关联比赛'}`;const href=safeLink(issue.url||issue.source_url);if(href){const a=document.createElement('a');a.href=href;a.rel='noopener noreferrer';a.target='_blank';a.textContent=' 查看来源';li.append(a);}list.append(li);}}
function renderMain(){renderSourceIssues();if(!selectedPlayer)return;const p=data.players[selectedPlayer.player_id];el('breadcrumb').textContent=`${selectedClub.name} / ${p.name} / 比赛记录`;el('player-name').textContent=p.name;el('player-context').textContent=`${selectedClub.name} · ${labels[selectedPlayer.management.state]} · 参考日 ${data.as_of}`;el('message').textContent=selectedPlayer.management.included?'':`此球员不计入该俱乐部当前管理名单。以下历史比赛记录完整保留。`;const tbody=el('records');tbody.replaceChildren();renderLoad();const slice=periodFor(selectedClub);const rows=(data.records[selectedPlayer.player_id]||[]).filter(r=>!slice||!r.date||(r.date>=slice.start&&r.date<=slice.through));el('caption').textContent=`${p.name} · 俱乐部与国家队比赛记录（已记录的实际比赛）`;if(selectedPlayer.management.state==='YOUTH')el('message').textContent='YOUTH：保留俱乐部比赛及既有历史，默认不计入一线队负荷，不主动采集青年球员国际比赛。';
for(const row of rows){const tr=document.createElement('tr');tr.dataset.matchId=row.match_id;tr.dataset.recordKind=row.record_kind||'APPEARANCE_FACT';for(const value of [row.date,row.competition,row.opponent,row.represented_team||row.club]){const td=document.createElement('td');td.textContent=value||'—';tr.append(td);}const score=document.createElement('td');score.textContent=row.score_state==='SOURCE_CONFLICT'?'比分有冲突':Number.isInteger(row.home_score)&&Number.isInteger(row.away_score)?`${row.home_score}–${row.away_score}${row.duration_minutes===120?'（加时）':''}`:'—';tr.append(score);const minutes=document.createElement('td');minutes.className='minutes';minutes.textContent=row.minute_state==='CONFIRMED_ZERO'?'0':row.minute_state==='RECORDED_MINUTES'?String(row.minutes):row.minute_state==='PENDING_SOURCE'?'待来源':'—';tr.append(minutes);const status=document.createElement('td');const label=document.createElement('span');label.className='status '+(row.pending?'waiting':'recorded');label.textContent=row.pending?(row.queue_state==='PENDING'?'待补数据 · 未确认是否入选':'需人工核查 · 未入库'):row.minute_state==='UNKNOWN'?'分钟未核实':row.minute_state==='CONFIRMED_ZERO'?'已记录：确认零分钟':'比赛分钟已记录';const role={STARTER:'首发',SUBSTITUTE_USED:'替补登场',APPEARED:'登场已核，首发或替补待核',UNUSED_SUBSTITUTE:'未用替补',NOT_IN_MATCHDAY_SQUAD:'未列入比赛名单'}[row.participation_status];if(role)label.textContent+=' · '+role;const relation=row.workload_scope?.[selectedClub.club_id];if(relation)label.textContent+=' · '+({managed:'管理期内',outside:'管理范围外',pending:'归属待核'}[relation]);status.append(label);const detail=document.createElement('small');detail.textContent=row.pending?row.verification_status:row.match_type==='NATIONAL'?`国家队 ${row.team_level} · ${row.verification_status} · ${row.evidence_scope}`:row.new_source_warning?`新来源待核查：${row.new_source_warning}`:'球员独立身份核验未全覆盖';const choice=row.minute_source_decisions?.find(d=>d.accepted&&d.minutes===row.minutes&&d.selected_source);if(choice)detail.textContent+=` · 分钟来源：${choice.selected_source.provider==='RETAINED_ACCEPTED'?'保留已接受来源':choice.selected_source.provider}（差异≤5分钟）`;status.append(detail);const href=safeLink(row.source_url);if(href){const link=document.createElement('a');link.href=href;link.target='_blank';link.rel='noopener noreferrer';link.textContent='查看来源 ↗';status.append(link);}tr.append(status);tbody.append(tr);}if(!rows.length){const tr=document.createElement('tr');const td=document.createElement('td');td.colSpan=7;td.className='empty';td.textContent='暂无已记录比赛；不能据此推断零出场或伤病。';tr.append(td);tbody.append(tr);}}
// The only data inputs are a public manifest and its immutable snapshot bytes.
let digest, refreshing = false, checkedAt = 0;
async function get(path) {
  const response = await fetch('data/' + path, {cache:'no-cache'});
  if (!response.ok) throw Error('HTTP ' + response.status);
  return response;
}
async function readSnapshot() {
  const manifest = await (await get('manifest.json')).json();
  if (![2,3].includes(manifest.schema_version) || manifest.endpoint !== 'browser.json' ||
      !/^[a-f0-9]{64}$/.test(manifest.browser_sha256)) throw Error('不兼容的数据清单');
  if (manifest.browser_sha256 === digest) return null;
  const bytes = await (await get('browser.json')).arrayBuffer();
  const hash = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
    b => b.toString(16).padStart(2,'0')).join('');
  if (hash !== manifest.browser_sha256) throw Error('数据版本正在切换');
  const next = JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(bytes));
  if (!Array.isArray(next.clubs) || !next.clubs.length || !next.players || !next.records ||
      next.as_of !== manifest.as_of || next.schema_version !== manifest.schema_version ||
      next.generated_at !== manifest.exported_at || next.acceptance_dataset !== manifest.acceptance_dataset ||
      ['data_commit','code_commit','data_version','sqlite_sha256'].some(k =>
        !manifest.version[k] || next.version[k] !== manifest.version[k])) throw Error('快照与数据清单不符');
  return {next,hash};
}
function display(next) {
  const period = el('period');
  const previous = period.value;
  const followLatest = !data || previous === data.workload?.[0]?.period;
  data = next;
  el('club-count').textContent = data.clubs.length + ' CLUBS';
  el('source-issues').textContent = '来源待处理 ' + (data.source_issues?.length || 0) + ' 项（不代表球员已入选或出场）';
  el('reference').textContent = '名单参考日 ' + data.as_of + ' · ' + (data.acceptance_dataset ? '隔离验收预览' : '已发布数据库快照');
  el('version').textContent = '数据版本 ' + data.version.data_version + ' · ' +
    (data.workload ? '俱乐部当地日，国家队按 Europe/Madrid' : '比赛日期按 Europe/Madrid');
  const periods = new Set((data.workload || []).map(x => x.period));
  period.replaceChildren();
  el('period-label').hidden = !periods.size;
  for (const id of periods) period.add(new Option(id,id));
  if (!followLatest && periods.has(previous)) period.value = previous;
  const params = new URLSearchParams(location.hash.slice(1));
  selectedClub = data.clubs.find(c => c.club_id === params.get('club'));
  selectedPlayer = selectedClub?.players.find(p => p.player_id === params.get('player'));
  if (selectedPlayer) {
    const group = rosterGroup(selectedClub,selectedPlayer);
    if (group !== 'first') el(group).checked = true;
  }
  if (!selectedPlayer) {
    el('player-name').textContent = '从一名球员开始';
    el('player-context').textContent = '在左侧展开球队，查看球员的原始比赛记录。';
    el('breadcrumb').textContent = '球队 / 球员 / 比赛记录';
    el('caption').textContent = '比赛明细';
    el('records').replaceChildren();
    el('load').hidden = true;
    el('message').textContent = params.has('player') ? '该球员不在本次快照的球队名单中。' : '请选择球队与球员';
  }
  renderTeams();
  renderMain();
}
async function refresh() {
  if (refreshing || document.hidden) return;
  refreshing = true;
  checkedAt = Date.now();
  try {
    const update = await readSnapshot();
    if (update) {
      const previous = data;
      try {
        display(update.next);
      } catch (error) {
        data = previous;
        if (previous) display(previous);
        throw error;
      }
      digest = update.hash;
    }
    el('sync').textContent = '';
  } catch (error) {
    el('sync').textContent = data ? '暂时无法更新，继续显示上次核验的数据。' : '数据暂不可用，稍后自动重试。';
    if (!data) el('reference').textContent = '数据暂不可用';
  } finally {
    refreshing = false;
  }
}
el('history').addEventListener('change',renderTeams);
el('youth').addEventListener('change',renderTeams);
el('period').addEventListener('change',()=>{renderTeams();renderMain();});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && (!data || Date.now() - checkedAt > 60000)) refresh();
});
await refresh();
setInterval(refresh, 15 * 60 * 1000);
