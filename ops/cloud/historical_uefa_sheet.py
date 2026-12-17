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
    for x,y,s in cells:
        if 196<=y<=505 and (20<=x<180 if home else 425<=x<586):
            rows[y].append((x,s))
    players={}
    for y,parts in sorted(rows.items()):
        line=' '.join(s for x,s in sorted(parts))
        m=re.fullmatch(r'(\d{1,2})\s+([^\d]+)',line)
        if not m or sorted(parts)[0][0]>(52 if home else 460):continue
        if m[1] in players:raise ValueError('DUPLICATE_SHIRT')
        players[m[1]]=dict(name=m[2],role='starters' if len(players)<11 else 'bench')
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
    return result
