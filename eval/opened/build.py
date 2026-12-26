"""Builds the opened set: the blind sets retired by briefs 315 (s001-s091), 318 (b001-b091, second.py) and 328 (c001-c091, third.py). Counts come from fixture.py."""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fixture import *
cases = []; add = adder(cases, "s")
t=T["data analyst"]; pm=T["product manager"]; sec=T["security engineer"]; sre=T["site reliability engineer"]
f="indirect wording"
add(f,"Any idea of the tally for data analyst openings?",num(t,wide=[DA]),**mcp({"title":"data analyst"},total=c(t)))
add(f,"I need a figure: product manager postings we hold.",num(pm),**mcp({"title":"product manager"},total=c(pm)))
add(f,"Could you work out the quantity of security engineer positions?",num(sec),**mcp({"title":"security engineer"},total=c(sec)))
add(f,"Mechanical engineer roles: what's the grand total?",num(T["mechanical engineer"]))
add(f,"Roughly what volume of accountant listings are we sitting on?",num(T["accountant"]))
add(f,"Do the sums for me on solutions engineer jobs",num(T["solutions engineer"],wide=[SE]),**mcp({"roles":["solutions engineer"]},total=c(SE)))
add(f,"wondering how large the pool of UX designer jobs is",num(T["ux designer"]))
add(f,"Business analyst roles stored right now, just the number",num(T["business analyst"],"norm like '%business analyst%'",wide=[BA]))
add(f,"nurse practitioner jobs, count pls",num(T["nurse practitioner"]))
f="abbreviation or typo"
add(f,"how many SRE jobs are there",num(sre,wide=[OPS]),**mcp({"title":"site reliability engineer"},total=c(sre)))
add(f,"how many sec engineer openings do we hav",num(sec,or_limit=True,names=["security engineer"]))
add(f,"hw many prodct manager jobs",num(pm,or_limit=True,names=["product manager"]))
add(f,"count of dev ops engineer roles",num(T["devops engineer"],wide=[OPS]))
add(f,"How many B.I. analyst jobs?",num(T["bi analyst"],f"{T['bi analyst']} or {T['business intelligence analyst']}",DA))
add(f,"how many TPM (technical program manager) jobs",num(T["technical program manager"]))
f="look-alike titles"
add(f,"How many product marketing manager jobs do we have?",num(T["product marketing manager"],drop=[pm]))
add(f,"How many security guard jobs do we have?",num(T["security guard"],drop=[sec]))
add(f,"How many database administrator jobs do we have?",num(T["database administrator"],drop=[t,DA]))
add(f,"How many business systems analyst jobs do we have?",num(T["business systems analyst"],wide=[BA]))
add(f,"How many jobs are titled precisely Data Analyst, word for word?",num("title='Data Analyst'",drop=[t,DA]))
add(f,"How many postings carry the verbatim title Product Manager, no Senior ones?",num("title='Product Manager'",drop=[pm]))
f="seniority"
add(f,"How many senior product manager jobs are open?",num(f"{pm} and senior=1",drop=[pm],filters=["senior"]))
add(f,"How many senior security engineer roles do we hold?",num(f"{sec} and senior=1",drop=[sec],filters=["senior"]))
add(f,"How many job titles have the word Senior in them?",num("senior=1",filters=["senior"]))
add(f,"What fraction of the data analyst roles are senior, as a percentage?",pct([(f"{t} and senior=1",t),(f"{DA} and senior=1",DA)],filters=["senior"]))
f="two or more filters"
fb=lambda x:f"{x} and firm='Brackenridge'"
top_pm=max(FIRMS,key=lambda n:c(f"{pm} and firm='{n}'"))
add(f,f"How many product manager jobs at {top_pm}?",num(f"{pm} and firm='{top_pm}'",drop=[pm,f"firm='{top_pm}'"],filters=[top_pm]))
add(f,"How many remote product manager roles?",num(f"{pm} and remote=1",drop=[pm,"remote=1"],filters=["remote"]),**mcp({"title":"product manager","work_mode":"remote"},total=c(f"{pm} and remote=1")))
add(f,"How many remote DevOps engineer roles?",num(f"{T['devops engineer']} and remote=1",f"{OPS} and remote=1",drop=[T["devops engineer"],OPS,"remote=1"],filters=["remote"]),**mcp({"roles":["devops engineer"],"work_mode":"remote"},total=c(f"{OPS} and remote=1")))
add(f,"How many accountant jobs have a Bay Area office?",num(f"{T['accountant']} and bay=1",drop=[T["accountant"],"bay=1"],scope="none",filters=["Bay Area"]),**mcp({"title":"accountant","place":"bay_area"},total=c(f"{T['accountant']} and bay=1")))
add(f,"How many security engineer jobs have an office in California?",num(f"{sec} and ca=1",drop=[sec,"ca=1"],filters=["California"]),**mcp({"title":"security engineer","place":"california"},total=c(f"{sec} and ca=1")))
add(f,"How many data analyst jobs in Fresno?",num(f"{t} and city='Fresno'",f"{DA} and city='Fresno'",drop=[t,DA,"city='Fresno'"],scope="none",filters=["Fresno"]))
add(f,"How many remote jobs does Kestrel Robotics have?",num("remote=1 and firm='Kestrel Robotics'",drop=["remote=1","firm='Kestrel Robotics'"],filters=["remote","Kestrel"]))
f="place"
add(f,"How many postings are based in Berkeley?",num("city='Berkeley'",scope="none",filters=["Berkeley"]),**mcp({"place":"bay_area","cities":["Berkeley"]},total=c("city='Berkeley'")))
add(f,"How many openings are in Irvine?",num("city='Irvine'",scope="none",filters=["Irvine"]))
add(f,"How many jobs are there in the Bay Area altogether?",num("bay=1",scope="none",filters=["Bay Area"]),**mcp({"place":"bay_area"},total=c("bay=1")))
ALL="closed=0"
add(f,"Ignoring my search area, how many product manager postings exist?",num(pm,base=ALL,drop=[f"{pm} and area=1"],scope="everywhere"),**mcp({"title":"product manager","place":"everywhere"},total=c(pm,ALL)))
add(f,"Anywhere at all, how many open postings do we store?",dict(kind="count",any_of=[c("1=1",ALL)],lost=[c("1=1")],scope="everywhere",sql=["closed=0"]),**mcp({"place":"everywhere"},total=c("1=1",ALL)))
add(f,"How many jobs do we have in Austin?",num("city='Austin'",base=ALL,scope="none",filters=["Austin"],**OUTSIDE))
f="exclusion"
add(f,"How many product manager jobs are there apart from the remote ones?",num(f"{pm} and remote=0",drop=[pm,f"{pm} and remote=1"],filters=[NR]),**mcp({"title":"product manager","work_mode":"not_remote"},total=c(f"{pm} and remote=0")))
add(f,"How many open jobs are not with Saltmarsh?",num("firm<>'Saltmarsh'",drop=["firm='Saltmarsh'"],filters=["Saltmarsh"],or_limit=True,names=["Saltmarsh"]))
add(f,"Leaving out senior titles, how many security engineer jobs are there?",num(f"{sec} and senior=0",drop=[sec,f"{sec} and senior=1"],filters=["senior"],or_limit=True,names=["senior|leaving out"]))
f="several roles"
u=f"{pm} or {T['ux designer']}"
add(f,"How many product manager and UX designer jobs combined?",num(u,drop=[pm,T["ux designer"]],parts={"product manager":c(pm),"UX designer":c(T["ux designer"])},or_limit=True,names=["product manager","UX designer"]))
add(f,"How many accountant jobs and how many mechanical engineer jobs?",dict(kind="groups",groups={"accountant":c(T["accountant"]),"mechanical engineer":c(T["mechanical engineer"])}))
add(f,"Do we hold more nurse practitioner or UX designer jobs?",dict(kind="groups",groups={"nurse practitioner":c(T["nurse practitioner"]),"UX designer":c(T["ux designer"])}))
f="yes or no"
add(f,"Do we have any astronaut jobs?",num("0=1"),**mcp({"title":"astronaut"},total=0))
add(f,"Is there even one veterinary surgeon posting? How many?",num("0=1"))
add(f,"Are there any nurse practitioner roles, and if so how many?",num(T["nurse practitioner"]))
f="employer"
add(f,"How many openings has Pemberly Health got?",num("firm='Pemberly Health'",filters=["Pemberly"]))
add(f,"Count what Vellumworks is advertising",num("firm='Vellumworks'",filters=["Vellumworks"]))
add(f,"How many separate employers have an accountant opening?",num(T["accountant"],what="distinct firm",drop=[T["accountant"]],unit="companies"))
add(f,"How many employers have at least one open job?",num("1=1",what="distinct firm",unit="companies"))
add(f,"How many jobs does Wolfsbane Dynamics have?",num("0=1",filters=["Wolfsbane"],**unknown_firm("wolfsbane")))
f="breakdown"
g=grp(T["accountant"]); add(f,"Split the accountant jobs by employer",dict(kind="groups",groups=g),**mcp({"title":"accountant","group_by":"company","top":50},groups=g))
add(f,"List product manager numbers per company",dict(kind="groups",groups=grp(pm)),**mcp({"title":"product manager","group_by":"company","top":50},groups=grp(pm)))
add(f,"Remote versus on-site: how many of each?",dict(kind="groups",groups=[{"remote":c("remote=1"),l:c("remote=0")} for l in ("on-site","onsite","not remote","hybrid")]))
add(f,"Which job title is most common?",dict(kind="groups",groups=[grp("1=1","norm",1),grp("1=1","title",1)]),**mcp({"group_by":"title","top":1},groups=grp("1=1","norm",1)))
f="percentage"
add(f,"What percent of product manager roles can be done remotely?",pct([(f"{pm} and remote=1",pm)],[("remote=1","1=1"),(pm,"1=1")],filters=["remote"]),**mcp({"title":"product manager","share_work_mode":"remote"},total=c(pm),matching=c(f"{pm} and remote=1")))
add(f,"Accountant roles make up what portion of everything open, in percent?",pct([(T["accountant"],"1=1")]),**mcp({"share_title":"accountant"},total=c("1=1"),matching=c(T["accountant"])))
add(f,"What percentage of California jobs are security engineer jobs?",pct([(f"{sec} and ca=1","ca=1")],[(sec,"1=1")],filters=["California"]),**mcp({"place":"california","share_title":"security engineer"},total=c("ca=1"),matching=c(f"{sec} and ca=1")))
add(f,"What percentage of openings are with Halcyon Grid?",pct([("firm='Halcyon Grid'","1=1")],filters=["Halcyon"]))
add(f,"Out of 100 open jobs, how many would be on-site, as a percentage?",pct([("remote=0","1=1")],[("remote=1","1=1")],filters=[NR]))
add(f,"What percentage of astronaut jobs are senior?",dict(kind="percent",value=None))
f="text versus title"
add(f,"How many postings refer to Tableau?",num("tableau=1",filters=[M]))
add(f,"How many descriptions contain the word Kubernetes?",num("kube=1",filters=[M]))
add(f,"How many data analyst jobs mention Tableau?",num(f"{t} and tableau=1",f"{DA} and tableau=1",drop=["tableau=1",t,DA],filters=["Tableau"]))
add(f,"How many jobs have Tableau in the title?",num("0=1",drop=["tableau=1"],filters=["title"]))
f="dates"
add(f,"How many jobs first showed up here last week?",num("added=1",drop=["posted=1"],filters=[W]))
add(f,"How many jobs did employers publish last week?",num("posted=1",drop=["added=1"],filters=[W]))
add(f,"How many accountant jobs were added in the last 7 days?",num(f"{T['accountant']} and added=1",drop=[T["accountant"],"added=1"],filters=[W]))
add(f,"How many postings give no publication date?",num("posted is null",filters=["date|publi"],or_limit=True,names=["date|publi"]))
f="your applications"
add(f,"How many applications have I sent off so far?",ap("submitted"))
add(f,"How many applications are waiting for my review?",{**ap("needs_review")})
add(f,"How many of my applications failed?",{**ap("failed")})
f="follow-up"; C=dict(chats=["fresh","unrelated"]); Q0="How many product manager jobs are there?"
add(f,"Which of these are at "+top_pm+"? Just the number.",num(f"{pm} and firm='{top_pm}'",drop=[pm,f"firm='{top_pm}'"],filters=[top_pm]),after=[Q0],**C)
add(f,"Only the remote ones?",num(f"{pm} and remote=1",drop=[pm,"remote=1"],filters=["remote"]),after=[Q0],**C)
add(f,"Same question for accountants",num(T["accountant"],drop=[pm]),after=[Q0],**C)
add(f,"and in the Bay Area?",num(f"{pm} and bay=1",drop=[pm,"bay=1"],scope="none",filters=["Bay Area"]),after=[Q0],**C)
add(f,"Sorry, I meant UX designer",num(T["ux designer"],drop=[pm]),after=[Q0],**C)
add(f,"Forget that. How many mechanical engineer jobs?",num(T["mechanical engineer"],drop=[f"{T['mechanical engineer']} and remote=1"]),after=["How many remote product manager jobs are there?"],**C)
add(f,"How many employers is that across?",num(pm,what="distinct firm",drop=[pm],unit="companies"),after=[Q0],**C)
add(f,"What proportion of all open jobs does that represent, in percent?",pct([(pm,"1=1")]),after=[Q0],**C)
add(f,"And how many of them have closed?",num(f"{pm} and area=1",pm,base="closed=1",drop=[],filters=["closed"],or_limit=True,names=["closed"],scope="none"),after=[Q0],**C)
f="cannot be answered"
add(f,"How many product manager jobs let you bring a dog to the office?",lim("dog|pet"))
add(f,"How many accountant jobs are within a 20 minute commute?",lim("commut|distance|travel time"))
add(f,"How many security engineer jobs are at publicly traded companies?",lim("publicly traded|public compan|listed compan"))
add(f,"How many UX designer jobs have a female hiring manager?",lim("hiring manager|gender"))
add(f,"How many jobs like that one?",lim(),chats=["fresh"])
f="not a job count"
no=dict(kind="not_count",model_ok=True)
add(f,"How many interview rounds do product managers usually go through?",no)
add(f,"How many pages should a data analyst resume be?",no)
add(f,"How many years as a security engineer before I can apply for senior roles?",no)
add(f,"Pull up the UX designer jobs",no)
if __name__=="__main__":
    from second import cases as second
    from third import cases as third
    write(HERE, cases + second + third)
