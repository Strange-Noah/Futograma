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
    compact=any(y in (467,474) and x==30 and s=='Coach:' for x,y,s in cells)
    top=225 if compact else 230
    bottom=465 if compact else 500
    numbers=[(y,s.split()[0]) for x,y,s in cells if top<=y<bottom and (30<=x<=47 if home else 438<=x<=460) and re.match(r'^\d{1,2}(?:\s|$)',s)]
    require(compact or any(re.match(r'^(?:Assistant )?Coach:(?:\s|$)',s) and 480<=y<=510 and (x<50 if home else x>420) for x,y,s in cells),'TEAM_SHEET_END')
    require(len({y for y,_ in numbers})==len(numbers),'AMBIGUOUS_SHIRT_ROWS')
    for x,y,s in cells:
        if top-1<=y<bottom+1 and (20<=x<180 if home else 425<=x<586):
            anchors=[z for z,_ in numbers if abs(z-y)<=1]
            if re.match(r'^\d{1,2}(?:\s|$)',s) and (30<=x<=49 if home else 435<=x<=463):
                require(len(anchors)==1,'UNPARSED_SHIRT')
            if (home and 170<=x<180 and re.fullmatch(r'\d{1,2}\s+\D+',s)
                    and sum(265<=a<=275 and b==y and t=='Y' for a,b,t in cells)==1):
                # A yellow-card caption can extend into the team column.
                # Require a separate name on this row and an exact roster witness.
                shirt,name=s.split(None,1)
                if (len(anchors)==1 and any(50<=a<160 and abs(b-anchors[0])<=1 and t[0].isalpha()
                       for a,b,t in cells) and sum(n==shirt for _,n in numbers)==1):
                    line=next(b for b,n in numbers if n==shirt)
                    witness=' '.join(t for a,b,t in sorted(cells) if 50<=a<170 and abs(b-line)<=1)
                    if line!=anchors[0] and normalized(name)==normalized(witness):continue
            if len(anchors)==1:rows[anchors[0]].append((x,s))
    players={}
    for y,parts in sorted(rows.items()):
        line=' '.join(s for x,s in sorted(parts,key=lambda v:v[0]))
        m=re.fullmatch(r'(\d{1,2})\s+([^\d]+)',line)
        if not m or not (30<=min(parts)[0]<=47 if home else 438<=min(parts)[0]<=460):continue
        if m[1] in players:raise ValueError('DUPLICATE_SHIRT')
        players[m[1]]=dict(name=m[2],role='starters' if len(players)<11 else 'bench')
    require([v for y,v in sorted(numbers)]==list(players),'UNPARSED_SHIRT')
    if not 12<=len(players)<=26:raise ValueError('UNRESOLVED_ROSTER_LAYOUT')
    return players


def report_heading(cells):
    """Read the competition stage and date immediately below the full-time heading."""
    anchors=[y for x,y,s in cells if x<100 and s.strip()=='Full Time Report']
    require(len(anchors)==1,'REPORT_TITLE')
    line=sorted((x,s) for x,y,s in cells if 10<=y-anchors[0]<=20)
    require(line,'REPORT_STAGE')
    return ' '.join(s for _,s in line)


def report_time(cells):
    times=[s[:5].replace('.',':') for x,y,s in cells
           if re.fullmatch(r'(?:[01]\d|2[0-3])[.:][0-5]\dCET',s)]
    require(len(times)==1,'REPORT_HEADER')
    return times[0]


def image_rosters(page):
    """Extract only the text layer. The central graphic contains the event ledger."""
    cells = page['text']
    coaches = sorted((x,y) for x,y,s in cells if s == 'Coach:' and 480 <= y <= 510)
    layouts = {495: (172,230,41,529,249,[478,742]),
               506: (172,230,41,529,249,[478,742]),
               483: (188,243,35,534,257,[465,712])}
    end = coaches[0][1]
    require(end in layouts and coaches == [(44,end),(447,end)], 'TEAM_SHEET_END')
    ty,sy,left,right,first,panels_y = layouts[end]
    require(sorted(y for x,y,w,_ in page['marks'] if x == 164 and w == 266) == panels_y,
            'EVENT_PANEL_LAYOUT')
    require(sum(s == 'Full Time Report' for _,_,s in cells) == 1, 'REPORT_TITLE')
    result = dict(status='ROSTER_ONLY_IMAGE_EVENTS', teams=[], score=[], sides={},
                  duration=None, time=report_time(cells))
    for side,score_x,number_x,name_x,limit in (
            ('home',left,45,63,164), ('away',right,447,466,586)):
        labels = [s for x,y,s in cells if y == ty and (x < 185 if side=='home' else x > 350)]
        scores = [s for x,y,s in cells if (x,y) == (score_x,sy)]
        require(len(labels)==len(scores)==1 and labels[0][0].isalpha()
                and re.fullmatch(r'\d{1,2}',scores[0]), 'REPORT_HEADER')
        result['teams'].append(labels[0])
        result['score'].append(int(scores[0]))
        region = [(x,y,s) for x,y,s in cells if sy+2 <= y < end and number_x-1 <= x < limit]
        shirts = sorted((y,s) for x,y,s in region if number_x <= x <= number_x+4
                        and re.fullmatch(r'[1-9]\d?',s))
        require(20 <= len(shirts) <= 26 and shirts[0][0]==first and
                len({s for _,s in shirts})==len(shirts), 'UNPARSED_SHIRT')
        require(all(y - shirts[i-1][0] in ((14,) if i==11 else (9,10))
                    for i,(y,_) in enumerate(shirts) if i), 'STARTER_BOUNDARY')
        require(all(sum(abs(y-b)<=1 for b,_ in shirts)==1 for _,y,_ in region),
                'UNALIGNED_ROSTER_TEXT')
        roster = {}
        for i,(y,shirt) in enumerate(shirts):
            parts = sorted((x,s) for x,b,s in region if abs(y-b)<=1)
            require(len(parts)>=2 and parts[0][1]==shirt and parts[1][0]==name_x,
                    'UNPARSED_SHIRT')
            name = ' '.join(s for _,s in parts[1:])
            require(any(c.isalpha() for c in name) and not re.search(r'\d',name), 'ROSTER_NAME')
            roster[shirt] = dict(name=name,role='starters' if i<11 else 'bench')
        result['sides'][side] = roster
    require(result['teams'][0]!=result['teams'][1], 'REPORT_HEADER')
    return result


def ordered_header(data):
    teams=[]
    scores=[]
    for home,score_x in ((True,24),(False,547)):
        region=[(x,y,s) for x,y,s in data if (x<190 if home else x>350)]
        names=sorted((x,s) for x,y,s in region if y==175 and s[0].isalpha())
        marks=[x for x,y,s in region if y==172 and s=='\u0307']
        # The combining dot is emitted as a separate glyph at the start of
        # the second run. Never join independent names or cross the centre.
        if (len(names)==2 and marks==[names[1][0]] and names[0][1].endswith('i')
                and names[1][1].islower() and 0<names[1][0]-names[0][0]<=60):
            names=[(names[0][0],names[0][1]+names[1][1])]
        else:
            require(not marks,'REPORT_HEADER')
        values=[(y,int(s)) for x,y,s in data if x==score_x and 210<=y<=244 and s.isdigit()]
        require(len(names)==len(values)==1,'REPORT_HEADER')
        teams.append(names[0][1])
        scores.extend(values)
    require(abs(scores[0][0]-scores[1][0])<=2 and normalized(teams[0])!=normalized(teams[1]),'REPORT_HEADER')
    return teams,[value for _,value in scores]


def parse(pages):
    data=pages[0]['text']
    if any(x==44 and 480<=y<=510 and s=='Coach:' for x,y,s in data):
        return image_rosters(pages[0])
    labels=[s for x,y,s in sorted(data) if 130<y<200 and (x<183 or x>395) and s[0].isalpha()]
    text=' '.join(s for p in pages for x,y,s in p['text'])
    duration=120 if "120'" in text and 'extra time' in text.lower() else 90 if "90'" in text and len(pages)==1 else None
    shootout=re.search(r'win\s+(\d+)\s*-\s*(\d+)\s+on penalties',text,re.I)
    result=dict(team_labels=labels,duration=duration,shootout=list(map(int,shootout.groups())) if shootout else None,
                sides={},status='REVIEW_EVENT_LAYOUT')
    for side in ('home','away'):
        result['sides'][side]=sheet(data,side=='home')
    teams,scores=ordered_header(data)
    require(duration,'REPORT_HEADER')
    result.update(teams=teams,score=scores,time=report_time(data),events={})
    for side,roster in result['sides'].items():
        swaps=substitutions(pages,side=='home',roster)
        result['events'][side]=swaps
        result['sides'][side]=timeline(roster,swaps,duration,dismissals(pages,side=='home',roster,duration))
    result['status']='VERIFIED_LEDGER'
    return result

def normalized(name):
    import unicodedata
    return ''.join(c for c in unicodedata.normalize('NFKD',name.casefold()) if c.isalnum())


def require(test,reason):
    if not test:raise ValueError(reason)


def timeline(roster,swaps,duration,cards=()):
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
    loss=0
    dismissed=set()
    for card in cards:
        k,when=card['player'],card['minute']
        require(k in roster and k not in dismissed and 0<=when<=duration,'RED_IDENTITY_OR_CLOCK')
        dismissed.add(k)
        if k not in starts or stops.get(k,duration)<when:continue
        require(k not in stops and when>=starts[k],'SWAP_AFTER_DISMISSAL')
        loss+=duration-when
        stops[k]=when
    result={}
    for k,p in roster.items():
        status='STARTER' if k in starters else 'SUBSTITUTE_USED' if k in starts else 'UNUSED_SUBSTITUTE'
        result[k]=dict(p,status=status,minutes=stops.get(k,duration)-starts[k] if k in starts else 0)
        if status=='SUBSTITUTE_USED' and result[k]['minutes']==0:
            result[k]['entry_clock']=[starts[k],stops.get(k,duration)]
    require(sum(p['minutes'] for p in result.values())==11*duration-loss,'MINUTES_CONFLICT')
    return result


def separate_statistic(cells,y,parts):
    """For narrow gaps require an aligned, regularly spaced statistics column."""
    x,value=parts[0]
    start=parts[1][0]
    if start>=165:return True
    # One and two digit counts share a right edge (about five points per digit).
    edge=x+5*len(value)
    if start-edge<4:return False
    # Anchor the column to the actual count baseline, not the rounded clock.
    anchors=[b for a,b,s in cells if a==x and s==value and abs(b-y)<=1.5]
    if len(anchors)!=1:return False
    offsets=[b-anchors[0] for a,b,s in cells
             if 140<=a<=148 and re.fullmatch(r'\d{1,2}',s) and abs(a+5*len(s)-edge)<=1]
    return any(all(sum(abs(d-step*10.5)<=1.5 for d in offsets)==1 for step in pair)
               for pair in ((-2,-1),(-1,1),(1,2)))


def event_name(cells,y,home,roster):
    # PDF ligatures often share an x-coordinate with the following glyphs.
    parts=sorted(((x,s) for x,b,s in cells if abs(b-y)<=1.5 and (141<x<260 if home else 336<x<438)),
                 key=lambda part:part[0])
    # A standalone statistic in the left margin can share the event baseline.
    # Keep long labels starting at that margin. Never discard a second shirt
    # in the event column, or numbers embedded in a name.
    if (home and len(parts)>=2 and parts[0][0]<=148 and re.fullmatch(r'\d{1,2}',parts[0][1])
            and re.match(r'^\d{1,2}(?:\s|$)',parts[1][1]) and separate_statistic(cells,y,parts)):
        parts=parts[1:]
    name=' '.join(s for _,s in parts)
    m=re.fullmatch(r'(\d{1,2})\s*(\D+)',name)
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

        for x,y,w,k in marks:
            if k!=icon[0] or y>=740:continue
            require(abs(x-268)<=3 or abs(x-317)<=3,'SWAP_COLUMN')
            if (x<300)!=home:continue
            clocks=[(b,s) for a,b,s in cells if abs(b-(y-3))<3 and
                    (274<=a<=291 if home else 298<=a<=315) and "'" in s]
            # Only a substitution symbol inside the explicitly bounded
            # second-half stoppage column gets the nominal end minute.
            # A duration such as 4'21'' is a period-end marker, not a clock.
            if len(clocks)==1 and re.fullmatch(r"\d+'\d\d''",clocks[0][1]):
                anchor=clocks[0][0]
                ends=[s for a,b,s in cells if 283<=a<=293 and 10<=anchor-b<=20 and s in ("45'","90'","105'","120'")]
                require(len(ends)==1,'PERIOD_BOUNDARY')
                clocks=[(anchor,ends[0])]
            if not clocks and page is pages[0]:
                ends=[b for a,b,s in cells if 284<=a<=293 and s=="90'"]
                added=[b for a,b,s in cells if 285<=a<=293 and re.fullmatch(r"[1-9]\d*'\d\d''",s)
                       and len(ends)==1 and 10<=b-ends[0]<=20]
                if len(added)==1 and ends[0]<y-3<added[0]:
                    clocks=[(y-3,"90'")]
            if not clocks and not home:
                # A paired left and right time can be delivered as one PDF text run.
                # Require two literal clocks and independently anchored right-side names.
                paired=[s for a,b,s in cells if 279<=a<=284 and 3<=y-3-b<=7
                         and re.fullmatch(r"\d{1,3}' \d{1,3}'",s)]
                if len(paired)==1:
                    clocks=[(y-3,paired[0].split()[1])]
            require(len(clocks)==1,'SWAP_CLOCK')
            base,value=clocks[0]
            minute=clock(value)
            output.append({'in':event_name(cells,base-3.5,home,roster),
                           'out':event_name(cells,base+3.5,home,roster),
                           'minute':minute})
    require(0<len(output)<=6,'SUBSTITUTION_COUNT')
    return sorted(output,key=lambda x:x['minute'])

def clock(value):
    if value in ('HT','ET HT'):return 45 if value=='HT' else 105
    m=re.fullmatch(r"(\d{1,3})(?:\+(\d+))?'",value)
    require(m and (not m[2] or int(m[1]) in (45,90,105,120)),'ADDED_TIME_REVIEW')
    return int(m[1])


def dismissals(pages,home,roster,duration):
    cards=[]
    for page in pages:
        cells=page['text']
        for x,y,s in cells:
            if s not in ('R','YR') or not (190<y<735 and 252<x<342) or (x<300)!=home:continue
            side=[(a,t) for a,b,t in cells if abs(b-y)<=1 and (147<a<265 if home else 325<a<439)]
            label=' '.join(t for a,t in sorted(side))
            if re.fullmatch(r'(Coach|Assistant coach): .+',label):continue
            m=re.fullmatch(r'(\d{1,2})\s+(.+)',label)
            require(m and m[1] in roster and normalized(m[2])==normalized(roster[m[1]]['name']),'RED_IDENTITY')
            values=[t for a,b,t in cells if abs(b-y)<=1 and (274<=a<=291 if home else 298<=a<=315) and "'" in t]
            if not values and any(abs(b-y)<=1 and re.fullmatch(r"\d+'\d\d''",t) for a,b,t in cells):
                values=[t for a,b,t in cells if 285<=a<=293 and 10<=y-b<=20 and t==str(duration)+"'"]
            require(len(values)==1,'RED_CLOCK')
            cards.append(dict(player=m[1],minute=clock(values[0]),type=s))
    return cards

def club_side(players,roster):
    require(len(players)>11 and set(players)==set(roster),'CLUB_SHIRTS')
    result=[]
    for shirt,v in players.items():
        row=roster[shirt]
        require(v['role']==row['role'] and normalized(v['name'])==normalized(row['source_name']),'CLUB_SHEET_IDENTITY')
        result.append(dict(player_id=row['player_id'],role=v['role'],status=v['status'],provider_key=shirt,derived_minutes=v['minutes']))
    require(len(set(p['player_id'] for p in result))==len(result),'CLUB_DUPLICATE_PLAYER')
    return result
