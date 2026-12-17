"""Position-aware UEFA full-time report extraction. No canonical writes."""
import re
from collections import defaultdict


def panels(doc):
    pages=[]
    for page in doc.pages:
        cells=[]
        marks=[]
        def visit(s,c,t,font,size):
            if s.strip():
                cells.append((round(t[4]*c[0]+c[4]),round(float(page.mediabox.height)-t[5]*c[3]-c[5]),s.strip()))
        def mark(op,args,c,t):
            if op==b'Do':
                marks.append((round(c[4]),round(float(page.mediabox.height)-c[5]),round(c[0]),str(args[0])))
        page.extract_text(visitor_text=visit,visitor_operand_before=mark)
        pages.append(dict(text=cells,marks=marks))
    return pages


def sheet(cells,home):
    rows=defaultdict(list)
    numbers=[(y,s) for x,y,s in cells if 225<=y<490 and (30<=x<=47 if home else 438<=x<=457) and s.isdigit()]
    require(any(s=='Coach:' and 480<=y<=510 and (x<50 if home else x>420) for x,y,s in cells),'TEAM_SHEET_END')
    for x,y,s in cells:
        if 225<=y<=505 and (20<=x<180 if home else 425<=x<586):
            rows[y].append((x,s))
    players={}
    for y,parts in sorted(rows.items()):
        line=' '.join(s for x,s in sorted(parts,key=lambda v:v[0]))
        m=re.fullmatch(r'(\d{1,2})\s+([^\d]+)',line)
        if not m or not (30<=min(parts)[0]<=47 if home else 438<=min(parts)[0]<=457):continue
        if m[1] in players:raise ValueError('DUPLICATE_SHIRT')
        players[m[1]]=dict(name=m[2],role='starters' if len(players)<11 else 'bench')
    require([v for y,v in sorted(numbers)]==list(players),'UNPARSED_SHIRT')
    if not 12<=len(players)<=26:raise ValueError('UNRESOLVED_ROSTER_LAYOUT')
    return players


def parse(pages):
    data=pages[0]['text']
    labels=[s for x,y,s in sorted(data) if 130<y<200 and (x<183 or x>395) and s[0].isalpha()]
    text=' '.join(s for p in pages for x,y,s in p['text'])
    duration=120 if "120'" in text and 'extra time' in text.lower() else 90 if "90'" in text and len(pages)==1 else None
    shootout=re.search(r'win\s+(\d+)\s*-\s*(\d+)\s+on penalties',text,re.I)
    result=dict(team_labels=labels,duration=duration,shootout=list(map(int,shootout.groups())) if shootout else None,
                sides={},status='REVIEW_EVENT_LAYOUT')
    for side in ('home','away'):
        result['sides'][side]=sheet(data,side=='home')
    teams=[s for x,y,s in sorted(data) if y==175 and (x<180 or x>395) and s[0].isalpha()]
    scores=[int(s) for x,y,s in sorted(data) if x in (24,547) and 210<=y<=244 and s.isdigit()]
    times=[s[:5] for x,y,s in data if re.fullmatch(r'\d\d:\d\dCET',s)]
    require(len(teams)==2 and len(scores)==2 and len(times)==1 and duration,'REPORT_HEADER')
    result.update(teams=teams,score=scores,time=times[0],events={})
    for side,roster in result['sides'].items():
        swaps=substitutions(pages,side=='home',roster)
        result['events'][side]=swaps
        result['sides'][side]=timeline(roster,swaps,duration)
    result['status']='VERIFIED_LEDGER'
    return result

def normalized(name):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD',name.casefold()) if c.isalnum())


def require(test,reason):
    if not test:raise ValueError(reason)


def timeline(roster,swaps,duration):
    """Nominal playing time excludes added time and any shootout."""
    require(duration in (90,120),'MATCH_DURATION')
    starters={k for k,v in roster.items() if v['role']=='starters'}
    require(len(starters)==11 and len(roster)>11,'TEAM_SIZE')
    starts=dict.fromkeys(starters,0)
    stops={}
    for item in swaps:
        incoming,outgoing=item['in'],item['out']
        clock=item['minute']
        require(type(clock)==int and 0<clock<=duration,'SWAP_TIME')
        require(incoming in roster and incoming not in starts and outgoing in starts
                and outgoing not in stops and clock>=starts[outgoing],'SWAP_CONFLICT')
        starts[incoming]=clock
        stops[outgoing]=clock
    result={}
    for k,p in roster.items():
        status='STARTER' if k in starters else 'SUBSTITUTE_USED' if k in starts else 'UNUSED_SUBSTITUTE'
        result[k]=dict(p,status=status,minutes=stops.get(k,duration)-starts[k] if k in starts else 0)
    require(sum(p['minutes'] for p in result.values())==11*duration,'MINUTES_CONFLICT')
    return result


def event_name(cells,y,home,roster):
    parts=sorted((x,s) for x,b,s in cells if abs(b-y)<=1.5 and (147<x<260 if home else 336<x<438))
    name=' '.join(s for _,s in parts)
    m=re.fullmatch(r'(\d{1,2})\s*(\D.*)',name)
    require(m and m[1] in roster and normalized(m[2])==normalized(roster[m[1]]['name']),'SWAP_IDENTITY:'+name)
    return m[1]


def substitutions(pages,home,roster):
    output=[]
    for page in pages:
        cells=page['text']
        marks=page['marks']
        legends=[(x,y) for x,y,s in cells if s=='Substitution' and y>700]
        require(len(legends)==1,'LEGEND')
        lx,ly=legends[0]
        icon=[k for x,y,w,k in marks if 0<lx-x<24 and abs(y-ly)<9 and 10<=w<=16]
        require(len(icon)==1,'LEGEND_SYMBOL')
        require(not any(s in ('R','YR') for x,y,s in cells if 190<y<735 and 252<x<342),'DISMISSAL_REVIEW')
        for x,y,w,k in marks:
            if k!=icon[0] or y>=740:continue
            require(abs(x-268)<=3 or abs(x-317)<=3,'SWAP_COLUMN')
            if (x<300)!=home:continue
            clocks=[(b,s) for a,b,s in cells if abs(b-(y-3))<3 and
                    (274<=a<=291 if home else 298<=a<=315) and "'" in s]
            require(len(clocks)==1,'SWAP_CLOCK')
            base,value=clocks[0]
            m=re.fullmatch(r"(\d{1,3})'",value)
            require(m,'ADDED_TIME_REVIEW')
            minute=int(m[1])
            output.append({'in':event_name(cells,base-3.5,home,roster),
                           'out':event_name(cells,base+3.5,home,roster),
                           'minute':45 if minute==46 else 105 if minute==106 else minute})
    require(0<len(output)<=6,'SUBSTITUTION_COUNT')
    return sorted(output,key=lambda x:x['minute'])
