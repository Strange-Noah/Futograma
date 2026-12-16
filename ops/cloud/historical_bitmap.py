"""UEFA full-time reports with embedded event panels. Reject unknown glyphs."""
import hashlib
from ops.cloud.historical_match_report import require,Hold

def bands(seq):
    first=None
    for pos,item in enumerate([*seq,False]):
        if item and first is None:first=pos
        if not item and first is not None:
            yield first,pos
            first=None

def panel(page,index):
    obj=page['/Resources']['/XObject']['/Image'+str(index)]
    require((obj['/Width'],obj['/Height'],obj['/ColorSpace'])==(1110,1092,'/DeviceRGB'),'PANEL_LAYOUT')
    a=obj['/SMask'].get_data()
    raw=obj.get_data()[::3]
    require(len(a)==len(raw)==1110*1092,'IMAGE_SIZE')
    b=bytes(1 if v and c<128 else 0 for v,c in zip(a,raw))
    return [b[i:i+1110] for i in range(0,len(b),1110)]

def glyphs(b,x,end,y,last):
    for u,v in bands([any(t[i] for t in b[y:last]) for i in range(x,end)]):
        cols=[t[x+u:x+v]for t in b[y:last]]
        nn=[j for j,t in enumerate(cols) if any(t)]
        if nn:
            yield x+u,x+v,cols[nn[0]:nn[-1]+1]

def symbol(g):
    return hashlib.sha256(b'|'.join(g)).hexdigest()[:16]

def events(b,home):
    x=418 if home else 639
    for y,z in bands([any(r[x:x+51])for r in b]):
        if z-y<14:continue
        center=(y+z)//2
        icon=[r[x:x+51] for r in b[y:z]]
        tx=482 if home else 552
        timer=list(glyphs(b,tx,550 if home else 631,center-16,center+16))
        shirt=[]
        for k in (-14,14):
            a,c=(0,381) if home else (728,1109)
            parts=list(glyphs(b,a,c,center+k-12,center+k+12))
            shirt.append(parts)
        yield center,icon,timer,shirt
# Exact glyph signatures for the two sizes used in official reports.
ICONS = {'1f94277bdcd2b7fc': 'sub', '94d028f31ca15a74': 'sub', '511fa3ccdf3f8068': 'sub', 'a333f35a261c37a6': 'sub', '682f03c441202e54': 'sub', '0246db3ada1a6dbd': 'sub', '8e45f8e84143f273': 'sub', 'bc3f71691b92b86d': 'sub', '79422bd273b25c24': 'sub', '71f94437743059e5': 'sub', '53f11f94d4c12ed1': 'goal', '551b776e813a19a3': 'goal', '59f64cb173d2288a': 'goal', '3b2a5aab543000c0': 'goal', 'dce107b38317606b': 'goal', '8426b10a6e44f221': 'goal', 'e451295f20f8efd7': 'goal', 'b90b8c33f8699653': 'goal', 'c6f3bf10e041dab1': 'goal', 'ccd4888fba7f2906': 'goal', '664e7d66cb416934': 'goal', '7f7776ae34c3a776': 'yellow', '9ae7b27800b2d5c7': 'yellow', '2f801bf1d8eb02e8': 'yellow', '73cd24ebbf84b758': 'yellow', '86920e0350435c93': 'yellow', 'ee69e281d2fd395f': 'yellow'}
DIGITS = {'d9450c6c909a228d': '5', '0a45d7741f79b8cc': '9', 'b34871de476e41ed': "'", '33e9f7e8dd49884d': '5', '57b3c118d72a5536': '3', '53d8ebd06dc18742': '3', '8140d515f7c397c6': '0', 'cb1df898435bcc54': '5', '21f8babc371393f9': '1', '96c61f80162ae9f9': '2', '5ec265d82b63bee0': '7', '2c0895a05d9bc25e': '4', '60e94ce8db21a445': '1', 'f9e2606c570e03ee': '9', '54151a3b663c6fbf': '9', 'a1660efb90407ee3': '3', '1fc5695e4f337f6d': '1', 'a40b5fbb0aa3f178': '7', 'c167aee271ec12ec': '3', '55652e63c88fb8e5': "'", 'd80e6d3b3b8ea1a6': '3', 'a2c53d73ee95c812': '7', '4978597d7d48373f': '6', 'ac2d0af756102b00': '2', '54aea3c333593144': "'", 'ef5872646f393a6c': '2', '1bcc0ebeaf9c2782': '1', 'aa5472199dd01ca8': '7', 'a2b68f0002880979': '1', '597e999e44723a97': '6', '8262eee23885a903': '6', '1e227a8d890474e7': '7', '0eea221fbe57fde8': '4', 'a44330cb0969428e': '2', 'd6413fc400ad3265': '4', '3c9c81ce83c7ebe0': '7', '6aabfccafdbbc0f0': '3', 'cafdcfebc5564753': '3', '742b4e07d1908f65': '5', 'b0129a62ad05dfe5': '9', '9dfa668cfaa4edbe': '6', '92a99c8dc70502a4': '6', 'b80dea9f556d51c0': '6', '59acd7e5b6f9c652': '7', '2354fac19d3beb9e': '2', 'd059fdc8fcea8076': '8', '20d4a25aa3ce96fb': '0', '5438764ff374c0db': '1', 'f1b9d0a081252d86': '8', 'b4fc1814b80f8a01': '7', '73f44a745d4f3303': "'", '06b9af76665bcd79': '8', '994d23a3e9c6aa0e': '9', 'fb5da6ba6a55e303': '8', '463ecb187e595359': '9', 'e527e4a50ed85495': '1', 'c17140d3d5a8cdf3': '2', 'cd878f54a8123d41': '3', '932f528d49520220': '2', '6bc73d2c14f3455a': '4', '4ef7ba505ab0235a': '0', 'ea2efc6c42e2c590': '2', 'a1dc319a7fae10ec': '4', '18ee7fce2557c529': '3', 'bdc27477754cf344': '3', '7ee8790587f13f93': '8', '2ef6a58f04a612ec': '8', 'e30d6c614f425b9a': '3', '1b212fe2f5aba80c': '3', '0380de4eb294f1da': '3', 'ad7302cd3f7bce28': '7', '23d5ae0ed8cf7ace': '2', '56dd2afcb4b6cdbf': '9', 'afd6f6efd84e2c3d': '8', '6023ebb8bba765c4': '4', '17f3738ed70a6772': '3', '105349ca799723a3': '5', 'c81ec1611b62b066': '2', 'aa367060dca5997f': '3', '5ec727224bbb26ce': '2', '180d261c9671f124': '4', '6689de737f11ba97': '2', 'afbe1df19762fb5d': '5', 'b342fbcd33d77078': '7', 'db92c04eaed5c932': '2', 'a17cc7e429de2cf7': '3', 'a4ae9334264b4d52': '2', '23b69e6e2772752e': '4', '07c84f835527cb41': '4'}
# Joined character pair in the number font.
DIGITS['d2d5dd239d442d16']='39'


def shirt(parts):
    require(len(parts)>=2,'MISSING_ENDPOINT')
    left= DIGITS.get(symbol(parts[0][2]),'')
    require(left.isdecimal(),'UNSUPPORTED_SHIRT_GLYPH')
    gap=parts[1][0]-parts[0][1]
    right=DIGITS.get(symbol(parts[1][2]),'')
    if gap<=9 and right.isdecimal():
        left+=right
    else:
        require(gap>=9,'UNCERTAIN_SHIRT_BOUNDARY')
    require(len(left)<=2,'INVALID_NUMBER')
    return left


def parse(page,side,match,roster):
    import datetime,re
    from squad_pipeline.canonical_fixture import score_fields
    label=page.extract_text()
    on=datetime.date.fromisoformat(match['local_date'])
    require('Full Time Report' in label and on.strftime('%-d %B %Y') in label and on.strftime('%A') in label,'MATCH_DATE')
    finals=[]
    def score(text,cm,tm,font,size):
        if round(size*cm[0],1)==45.8 and text.strip().isdecimal():
            finals.append((tm[4]*cm[0]+cm[4],int(text.strip())))
    page.extract_text(visitor_text=score)
    require([v for x,v in sorted(finals)]==list(score_fields(match['result']).values()),'MATCH_SCORE')
    subs=[]
    for n in (2,1):
        b=panel(page,n)
        if n==1:
            require(symbol([x[520:597] for x in b[959:995]])=='818a6f82d3feddf0','NOMINAL_END_MISSING')
        for y,icon,timer,parts in events(b,side=='home'):
            kind=ICONS.get(symbol(icon))
            require(kind is not None,'UNRECOGNIZED_EVENT')
            if kind!='sub':continue
            if y>=1000 and n==1:
                base=90
            else:
                text=''.join(DIGITS.get(symbol(q),'?')for _,_,q in timer)
                require(re.fullmatch(r"[0-9]{1,2}'",text),'ABSENT_OR_AMBIGUOUS_CLOCK')
                base=int(text[:-1])
                require((n==2 and 0<base<=45)or(n==1 and 45<=base<=90),'CLOCK_OUTSIDE_PERIOD')
            incoming,outgoing=map(shirt,parts)
            require(incoming in roster and outgoing in roster,'UNBOUND_SQUAD_ID')
            subs.append(dict(type='sub',provider_key=incoming,out_key=outgoing,clock=dict(base=base,added=0)))
    require(1<=len(subs)<=5,'SUB_COUNT')
    return subs
