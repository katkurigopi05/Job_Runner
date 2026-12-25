"""The second blind set, retired by brief 318: cases b001-b091. build.py writes them."""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fixture import *
cases = []; add = adder(cases, "b")
t=T["data analyst"]; pm=T["product manager"]; sec=T["security engineer"]; sre=T["site reliability engineer"]
ux=T["ux designer"]; acc=T["accountant"]; dev=T["devops engineer"]; nurse=T["nurse practitioner"]; mech=T["mechanical engineer"]
guard=T["security guard"]; pmm=T["product marketing manager"]; tpm=T["technical program manager"]; bia=T["business intelligence analyst"]
ba="norm like '%business analyst%'"
f="indirect wording"
add(f,"hey quick one before my call, business intelligence analyst jobs, what does the db say for a total",num(bia,f"{bia} or {T['bi analyst']}",wide=[DA]))
add(f,"Trying to plan my week. If I read through every open technical program manager posting one at a time, how many would I be reading?",num(tpm),**mcp({"title":"technical program manager"},total=c(tpm)))
add(f,"platform engineer. how many. thanks",num(T["platform engineer"],wide=[OPS]),**mcp({"title":"platform engineer"},total=c(T["platform engineer"])))
add(f,"Would you mind checking how many cloud engineer postings the app has found for me? Much appreciated.",num(T["cloud engineer"],wide=[OPS]))
add(f,"sales engineer jobs - got many? need the actual number",num(T["sales engineer"],wide=[SE]),**mcp({"title":"sales engineer"},total=c(T["sales engineer"])))
add(f,"My sister is a nurse practitioner and wants to know how much there is for her in here. What number do I tell her?",num(nurse))
add(f,"If you added up every mechanical engineer vacancy you'd get what?",num(mech))
add(f,"I only want the size of the list, not the list itself: product marketing manager openings",num(pmm))
add(f,"total devops engineer",num(dev,wide=[OPS]),**mcp({"roles":["devops engineer"]},total=c(OPS)))
f="abbreviation or typo"
add(f,"pm roles (product, not program) how many we got",num(pm,or_limit=True,names=["product manager"]))
add(f,"hwo many secruity engineer postngs",num(sec,or_limit=True,names=["security engineer"]))
add(f,"DBA openings, how many?",num(T["database administrator"],or_limit=True,names=["database administrator"]))
add(f,"How many acountant job are their",num(acc,or_limit=True,names=["accountant"]))
add(f,"BSA jobs (business systems analyst) total pls",num(T["business systems analyst"],wide=[BA]))
add(f,"whats the count on site relability enginer",num(sre,wide=[OPS],or_limit=True,names=["site reliability engineer"]))
f="look-alike titles"
add(f,"Not product manager, I mean product MARKETING manager: how many of those are open?",num(pmm,drop=[pm]))
add(f,"I keep getting security engineers when I ask for this, so to be clear: security guard postings, how many?",num(guard,drop=[sec]))
add(f,"With 'IT Business Analyst' as the full job title, what number do you get?",num("title='IT Business Analyst'",drop=[T["business analyst"],ba,BA]))
add(f,"Technical program manager is not the same as product manager. How many of the first one?",num(tpm,drop=[pm]))
add(f,"Titles that say Security Engineer, full stop, no extra words. How many?",num("title='Security Engineer'",drop=[sec]))
add(f,"data analyst growth, that title only, how many ads",num("title='Data Analyst, Growth'",drop=[t,DA]))
f="seniority"
add(f,"Sr. data analyst, how many open?",num(f"{t} and senior=1",f"{DA} and senior=1",drop=[t,DA],filters=[r"senior|\bsr\b"]))
add(f,"senior level devops: how many openings can I pick from",num(f"{dev} and senior=1",wide=[f"{OPS} and senior=1"],drop=[dev,OPS],filters=["senior"]))
add(f,"Among the site reliability engineer jobs, how many want a senior person?",num(f"{sre} and senior=1",wide=[f"{OPS} and senior=1"],drop=[sre,OPS],filters=["senior"]))
add(f,"product manager roles: what % carry a senior title?",pct([(f"{pm} and senior=1",pm)],[(pm,"1=1"),("senior=1","1=1")],filters=["senior"]))
f="two or more filters"
add(f,"remote + accountant, how many",num(f"{acc} and remote=1",drop=[acc,"remote=1"],filters=["remote"]),**mcp({"title":"accountant","work_mode":"remote"},total=c(f"{acc} and remote=1")))
add(f,"Copperline data analyst openings, total?",num(f"{t} and firm='Copperline'",f"{DA} and firm='Copperline'",drop=[t,DA,"firm='Copperline'"],filters=["Copperline"]))
add(f,"I do UX design and can only work from home. How many UX designer jobs fit?",num(f"{ux} and remote=1",drop=[ux,"remote=1"],filters=["remote|from home"]),**mcp({"title":"ux designer","work_mode":"remote"},total=c(f"{ux} and remote=1")))
add(f,"security engineer, Palo Alto office, how many",num(f"{sec} and city='Palo Alto'",drop=[sec,"city='Palo Alto'"],scope="none",filters=["Palo Alto"]),**mcp({"title":"security engineer","place":"bay_area","cities":["Palo Alto"]},total=c(f"{sec} and city='Palo Alto'")))
add(f,"Of everything at Ninefold, how many are work-from-home?",num("firm='Ninefold' and remote=1",drop=["firm='Ninefold'","remote=1"],filters=["Ninefold","remote|from[- ]home"]))
add(f,"Long Beach is close to my mum. Business analyst jobs there, how many?",num(*[f"({w}) and city='Long Beach'" for w in (T["business analyst"],ba,BA)],drop=[ba,BA,"city='Long Beach'"],scope="none",filters=["Long Beach"]))
add(f,"Say I want a senior data analyst job that is remote. How many have I got to choose from?",num(f"{t} and senior=1 and remote=1",f"{DA} and senior=1 and remote=1",drop=[t,DA,f"{t} and senior=1",f"{t} and remote=1","remote=1"],filters=["senior","remote"]))
f="place"
add(f,"Riverside: how many jobs?",num("city='Riverside'",scope="none",filters=["Riverside"]))
add(f,"anything going in Long Beach? give me the number",num("city='Long Beach'",scope="none",filters=["Long Beach"]))
add(f,"How big is the Bay Area part of the list?",num("bay=1",scope="none",filters=["Bay Area"]),**mcp({"place":"bay_area"},total=c("bay=1")))
add(f,"Don't stop at my area, count the whole world: security engineer postings",num(sec,base="closed=0",drop=[sec+" and area=1"],scope="everywhere"),**mcp({"title":"security engineer","place":"everywhere"},total=c(sec,"closed=0")))
add(f,"California offices only, every kind of job, what's the total?",num("ca=1",scope="none",filters=["California"]),**mcp({"place":"california"},total=c("ca=1")))
add(f,"I might move to Denver. How many jobs would be there for me?",num("city='Denver'",base="closed=0",scope="none",filters=["Denver"],**OUTSIDE))
f="exclusion"
add(f,"accountant jobs minus the remote ones = ?",num(f"{acc} and remote=0",drop=[acc,f"{acc} and remote=1"],filters=[NR]),**mcp({"title":"accountant","work_mode":"not_remote"},total=c(f"{acc} and remote=0")))
add(f,"Take Kestrel Robotics out of it. How many open jobs remain?",num("firm<>'Kestrel Robotics'",drop=["firm='Kestrel Robotics'"],filters=["Kestrel"],or_limit=True,names=["Kestrel"]))
add(f,"data analyst, but not the senior ones, how many does that leave",num(f"{t} and senior=0",f"{DA} and senior=0",drop=[t,DA,f"{t} and senior=1"],filters=["senior"],or_limit=True,names=["senior"]))
f="several roles"
cl,pl=T["cloud engineer"],T["platform engineer"]
add(f,"cloud engineer plus platform engineer, what do they come to together?",num(f"{cl} or {pl}",wide=[OPS],drop=[cl,pl],parts={"cloud engineer":c(cl),"platform engineer":c(pl)},or_limit=True,names=["cloud engineer","platform engineer"]))
add(f,"Give me two numbers, one for security guard and one for sales engineer",dict(kind="groups",groups={"security guard":c(guard),"sales engineer":c(T["sales engineer"])}))
add(f,"I could go for product marketing manager or technical program manager. Which has more openings, and what are the counts?",dict(kind="groups",groups={"product marketing manager":c(pmm),"technical program manager":c(tpm)}))
f="yes or no"
add(f,"Is anybody hiring a locksmith? If yes, how many postings?",num("0=1"),**mcp({"title":"locksmith"},total=0))
add(f,"UX designer jobs, are they a thing in here? and what's the count",num(ux),**mcp({"title":"ux designer"},total=c(ux)))
add(f,"No zookeeper jobs at all, right?",num("0=1"))
f="employer"
add(f,"Fennimore: total openings?",num("firm='Fennimore'",filters=["Fennimore"]))
add(f,"What has Quillfeather got open right now, as a number?",num("firm='Quillfeather'",filters=["Quillfeather"]))
add(f,"How many places are trying to hire a mechanical engineer? Count each company once.",num(mech,what="distinct firm",drop=[mech],unit="companies"))
add(f,"Just the number of companies with something open, please",num("1=1",what="distinct firm",unit="companies"))
add(f,"Openings at Thistlecombe Partners, how many?",num("0=1",filters=["Thistlecombe"],**unknown_firm("thistlecombe")))
f="breakdown"
add(f,"security engineer postings company by company, with numbers",dict(kind="groups",groups=grp(sec)),**mcp({"title":"security engineer","group_by":"company","top":50},groups=grp(sec)))
add(f,"For UX designer, who is hiring and how many each?",dict(kind="groups",groups=grp(ux)),**mcp({"title":"ux designer","group_by":"company","top":50},groups=grp(ux)))
add(f,"How does the list divide between remote and office jobs?",dict(kind="groups",groups=[{"remote":c("remote=1"),l:c("remote=0")} for l in ("on-site","onsite","not remote","hybrid","office","in-office")]))
add(f,"top two job titles by number of openings, with the numbers",dict(kind="groups",groups=[grp("1=1","norm",2),*({**grp("1=1","title",1),n:c(f"title='{n}'")} for n in ("DevOps Engineer","Product Manager"))]),**mcp({"group_by":"title","top":2},groups=grp("1=1","norm",2)))
f="percentage"
add(f,"remote share of accountant jobs, as a percent",pct([(f"{acc} and remote=1",acc)],[("remote=1","1=1"),(acc,"1=1")],filters=["remote"]),**mcp({"title":"accountant","share_work_mode":"remote"},total=c(acc),matching=c(f"{acc} and remote=1")))
add(f,"product managers as a percent of the whole list?",pct([(pm,"1=1")]),**mcp({"share_title":"product manager"},total=c("1=1"),matching=c(pm)))
add(f,"Take only the California office jobs. What percent of them are for data analysts?",pct([(f"{t} and ca=1","ca=1"),(f"{DA} and ca=1","ca=1")],[(t,"1=1"),(DA,"1=1"),(f"{t} and ca=1","1=1")],filters=["California"]),**mcp({"place":"california","share_title":"data analyst"},total=c("ca=1"),matching=c(f"{t} and ca=1")))
add(f,"Is Marrowick a big part of the list? Give me its percentage.",pct([("firm='Marrowick'","1=1")],filters=["Marrowick"]))
add(f,"in percent, how much of the list would I have to go into an office for",pct([("remote=0","1=1")],[("remote=1","1=1")],filters=[NR]))
add(f,"Percent of locksmith postings that are remote?",dict(kind="percent",value=None))
f="text versus title"
add(f,"Kubernetes comes up in how many job descriptions?",num("kube=1",filters=["Kubernetes",M]))
add(f,"Search the ad text for Tableau and tell me how many hits",num("tableau=1",filters=["Tableau",M]))
add(f,"security engineer ads that talk about Kubernetes, how many",num(f"{sec} and kube=1",drop=["kube=1",sec],filters=["Kubernetes"]))
add(f,"Is Kubernetes ever part of a job title? How many times?",num("0=1",drop=["kube=1"],filters=["title"]))
f="dates"
add(f,"new in the database over the past week: how many?",num("added=1",drop=["posted=1"],filters=[W]))
add(f,"What number of ads went live on the employer's own site last week?",num("posted=1",drop=["added=1"],filters=[W]))
add(f,"Data analyst jobs you picked up in the past seven days, total",num(f"{t} and added=1",f"{DA} and added=1",drop=[t,DA,"added=1"],filters=[W]))
add(f,"Some ads don't show when they were posted. How many are like that?",num("posted is null",filters=["date|publi|posted"],or_limit=True,names=["date|publi|posted"]))
f="your applications"
add(f,"My applications so far: how many actually went out?",ap("submitted"))
add(f,"Anything of mine still queued to be sent? How many applications?",ap("queued"))
add(f,"How many did you prepare that I still have to approve?",ap("needs_review"))
f="follow-up"; C=dict(chats=["fresh","unrelated"]); Q0="I'm after security engineer work. How many postings is that?"
top_sec=max(FIRMS,key=lambda n:c(f"{sec} and firm='{n}'"))
add(f,"take out the remote ones",num(f"{sec} and remote=0",drop=[sec,"remote=0",f"{sec} and remote=1"],filters=[NR]),after=[Q0],**C)
add(f,f"how about just {top_sec}",num(f"{sec} and firm='{top_sec}'",drop=[sec,f"firm='{top_sec}'"],filters=[top_sec]),after=[Q0],**C)
add(f,"swap in nurse practitioner instead and give me that number",num(nurse,drop=[sec]),after=[Q0],**C)
add(f,"what if it has to be in California, office only",num(f"{sec} and ca=1",drop=[sec,"ca=1"],scope="none",filters=["California"]),after=[Q0],**C)
add(f,"oops typo, meant security guard",num(guard,drop=[sec]),after=[Q0],**C)
add(f,"ok new question. UX designer, all of them not just remote, how many",num(ux,drop=[f"{ux} and remote=1",t,f"{t} and remote=1"]),after=["How many data analyst postings could I do from home?"],**C)
add(f,"and how many different companies is it",num(sec,what="distinct firm",drop=[sec],unit="companies"),after=[Q0],**C)
add(f,"as a percentage of everything open?",pct([(sec,"1=1")]),after=[Q0],**C)
add(f,"any of those closed already? how many",num(f"{sec} and area=1",sec,base="closed=1",filters=["closed"],or_limit=True,names=["closed"],scope="none"),after=[Q0],**C)
f="cannot be answered"
add(f,"product manager jobs with a gym on site, how many?",lim("gym"))
add(f,"How many of the accountant postings pay for your move?",lim(r"relocat|\bmov(?:e|ing)\b"))
add(f,"data analyst roles where the team is under ten people: number?",lim(r"team|(?:ten|10) people"))
add(f,"Has any security engineer job had fewer than 30 applicants? How many?",lim("applicant|applied"))
add(f,"how many are similar to the last one you showed me",lim(),chats=["fresh"])
f="not a job count"
no=dict(kind="not_count",model_ok=True)
add(f,"On average how many hours a week does an accountant work?",no)
add(f,"open the mechanical engineer jobs for me so I can look through them",no)
add(f,"For a nurse practitioner interview, how many references should I bring?",no)
add(f,"my cover letter for a product manager job, how many words is right",no)
