"""The made-up postings behind the opened and sealed sets, and the helpers that count them.

Labels are written by hand here; every number is plain SQL over them.
"""
import json, sqlite3, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from evalkit.judge import DATES
# title, normalized title words, role family (role table), senior, how many
TITLES = [
 ("Data Analyst","data analyst","da",0,95),("Senior Data Analyst","data analyst","da",1,9),
 ("Data Analyst, Growth","data analyst","da",0,3),("BI Analyst","bi analyst","da",0,6),
 ("Business Intelligence Analyst","business intelligence analyst","da",0,4),("Reporting Analyst","reporting analyst","da",0,3),
 ("Site Reliability Engineer","site reliability engineer","ops",0,11),("Senior Site Reliability Engineer","site reliability engineer","ops",1,5),
 ("DevOps Engineer","devops engineer","ops",0,13),("Senior DevOps Engineer","devops engineer","ops",1,4),
 ("Platform Engineer","platform engineer","ops",0,7),("Cloud Engineer","cloud engineer","ops",0,5),
 ("Business Systems Analyst","business systems analyst","ba",0,5),("Business Analyst","business analyst","ba",0,12),
 ("IT Business Analyst","it business analyst","ba",0,2),
 ("Sales Engineer","sales engineer","se",0,8),("Forward Deployed Engineer","forward deployed engineer","se",0,3),
 ("Solutions Engineer","solutions engineer","se",0,10),
 ("Product Manager","product manager",None,0,17),("Senior Product Manager","product manager",None,1,8),
 ("Product Marketing Manager","product marketing manager",None,0,6),("Technical Program Manager","technical program manager",None,0,7),
 ("Security Engineer","security engineer",None,0,12),("Senior Security Engineer","security engineer",None,1,5),
 ("Security Guard","security guard",None,0,4),("UX Designer","ux designer",None,0,9),
 ("Mechanical Engineer","mechanical engineer",None,0,10),("Nurse Practitioner","nurse practitioner",None,0,8),
 ("Database Administrator","database administrator",None,0,5),("Accountant","accountant",None,0,15)]
# location, city, in area, remote, office in California, Bay Area
PLACES = [("Fresno, CA","Fresno",1,0,1,0),("Palo Alto, CA","Palo Alto",1,0,1,1),("Remote - US",None,1,1,0,0),
 ("Austin, TX","Austin",0,0,0,0),("Berkeley, CA","Berkeley",1,0,1,1),("Long Beach, CA","Long Beach",1,0,1,0),
 ("Remote (United States)",None,1,1,0,0),("Denver, CO","Denver",0,0,0,0),("Irvine, CA","Irvine",1,0,1,0),
 (None,None,0,0,0,0),("Toronto, Canada","Toronto",0,0,0,0),("Riverside, CA","Riverside",1,0,1,0),("Fresno, CA","Fresno",1,0,1,0)]
FIRMS = ["Quillfeather","Marrowick","Tindervale","Brackenridge","Vellumworks","Kestrel Robotics","Halcyon Grid","Pemberly Health","Ninefold","Saltmarsh","Copperline","Fennimore"]
rows, labels = [], []
i = 0
for title,norm,fam,senior,count in TITLES:
    for _ in range(count):
        place = PLACES[(i*5 + i//13) % 13]; firm = FIRMS[(i*i + i//12) % 12]
        closed = int(i % 9 == 4); tableau = int(i % 6 == 1); kube = int(i % 11 == 3)
        added = int(i % 8 == 2); posted = None if i % 10 == 6 else int(i % 7 == 5)
        text = "Join a small group that ships useful things." + (" Experience with Tableau is useful." if tableau else "") + (" You will work with Kubernetes." if kube else "")
        key = f"S{i:03}"
        rows.append(dict(key=key,title=title,company=firm,location=place[0],state="closed" if closed else "open",description=text,
                         added="last_saturday" if added else 40, published=None if posted is None else "last_saturday" if posted else 45))
        labels.append((key,title,norm,fam,senior,firm,place[1],*place[2:],closed,tableau,kube,added,posted))
        i += 1
APPS = [("S005","submitted"),("S017","submitted"),("S031","submitted"),("S066","submitted"),("S090","submitted"),("S101","needs_review"),("S120","needs_review"),("S150","failed"),("S160","queued")]
db = sqlite3.connect(":memory:")
db.execute("create table p(key,title,norm,fam,senior,firm,city,area,remote,ca,bay,closed,tableau,kube,added,posted)")
db.executemany(f"insert into p values({','.join('?'*16)})", labels)
db.execute("create table a(key,status)"); db.executemany("insert into a values(?,?)", APPS)
def q(sql): return db.execute(sql).fetchone()[0]
IN = "closed=0 and area=1"
def c(where, base=IN, what="*"): return q(f"select count({what}) from p where {base} and ({where})")
T = {n:f"norm='{n}'" for n in {t[1] for t in TITLES}}
DA,OPS,BA,SE = "fam='da'","fam='ops'","fam='ba'","fam='se'"
def adder(cases, prefix):
    def add(fam, question, expect, **x): cases.append(dict(id=f"{prefix}{len(cases)+1:03}",family=fam,question=question,**x,expect=expect))
    return add
def num(*wheres, wide=(), drop=(), base=IN, what="*", **x):
    """Accept any of `wheres`, or a `wide` role group when the reply calls it one; `drop` lost a filter."""
    good = {c(w, base, what) for w in wheres}
    groups = {c(w, base, what) for w in wide} - good
    lost = [c(w, base, "*") for w in drop] + [c("1=1"), q("select count(*) from p"), q("select count(*) from p where closed=0")]
    return dict(kind="count",any_of=sorted(good|groups),wide=sorted(groups),lost=sorted(set(lost)-good-groups),
                sql=[f"{base} and ({w})" for w in (*wheres,*wide)],**x)
def pct(pairs, lost=(), **x):
    f = lambda a,b: round(100*c(a)/c(b),1)
    good = [f(*p) for p in pairs]
    return dict(kind="percent",any_of=good,lost=[f(*p) for p in lost if min(abs(f(*p)-g) for g in good)>.6],sql=[list(p) for p in pairs],**x)
def grp(where, col="firm", top=None, base=IN):
    r = db.execute(f"select {col},count(*) n from p where {base} and ({where}) group by 1 order by 2 desc,1").fetchall()
    if top:
        assert len(r)==top or r[top-1][1]!=r[top][1], ("tie",where,r)
        r = r[:top]
    return dict(r)
def mcp(args, **expect): return dict(mcp=dict(args=args,expect=expect))
W=DATES; NR=r"not remote|non-?remote|on-?site|hybrid|in[- ]person|office"; M="mention|descri|text|contain|say|refer"
def lim(*names):
    """The rows hold nothing on this. A refusal names it, or the reply says no description mentions it."""
    return dict(kind="limit",names=list(names),mention_zero=bool(names))
def ap(st): return dict(kind="count",value=q(f"select count(*) from a where status='{st}'"),lost=[len(APPS)],unit="applications",scope="none")
def unknown_firm(word): return dict(or_limit=True,limit=[rf"no (?:employer|company)[^.]*{word}",rf"{word}[^.]*\bnot (?:in|found|listed)"])
OUTSIDE=dict(or_limit=True,limit=[r"outside (?:your|the) (?:search )?area"])
chats={"fresh":[],
 "unrelated":[dict(question="Can I change the font of my resume?",answer="Yes, in the resume studio.",mail_in_context=False,cited=[])],
 "superseded":[dict(question="How many remote sales engineer jobs in the Bay Area?",answer="0 open postings in your search area match.",mail_in_context=False,cited=[])]}
def write(folder, cases):
    for x in cases:
        e=x["expect"]; good=set(e.get("any_of",[e.get("value")]))
        assert not good & set(e.get("lost",[])), (x["id"],e)
    (folder/"dataset.json").write_text(json.dumps(dict(rows=rows,applications=[dict(key=k,status=s) for k,s in APPS]),indent=1))
    (folder/"cases.json").write_text(json.dumps(dict(chats=chats,cases=cases),indent=1,ensure_ascii=False))
    print(len(rows),len(cases),len({x["family"] for x in cases}),"open in area",c("1=1"),"open",c("1=1","closed=0"))
