"""The third blind set, retired by brief 328: cases c001-c091. build.py writes them."""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from fixture import *
cases = []; add = adder(cases, "c")
t=T["data analyst"]; pm=T["product manager"]; sec=T["security engineer"]; sre=T["site reliability engineer"]
ux=T["ux designer"]; acc=T["accountant"]; dev=T["devops engineer"]; nurse=T["nurse practitioner"]; mech=T["mechanical engineer"]
guard=T["security guard"]; pmm=T["product marketing manager"]; tpm=T["technical program manager"]; dba=T["database administrator"]
fde=T["forward deployed engineer"]; sol=T["solutions engineer"]; plat=T["platform engineer"]
ba="norm like '%business analyst%'"
top=lambda where: max(FIRMS,key=lambda n:c(f"{where} and firm='{n}'"))
f="indirect wording"
add(f,"boss wants a headcount of solutions engineer vacancies by noon, what do i write down",num(sol,wide=[SE]),**mcp({"roles":["solutions engineer"]},total=c(SE)))
add(f,"How extensive is our collection of accountant ads, as a figure? Kind regards, R.",num(acc),**mcp({"title":"accountant"},total=c(acc)))
add(f,"nurse practitioner... is it like 5 or like 50? exact pls",num(nurse),**mcp({"title":"nurse practitioner"},total=c(nurse)))
add(f,"Between you and me, reporting analyst looks thin. What's it at?",num(T["reporting analyst"],wide=[DA]))
add(f,"One sheet of paper per platform engineer ad: how many sheets?",num(plat,wide=[OPS]),**mcp({"title":"platform engineer"},total=c(plat)))
add(f,"mechanical engineer: quantity?",num(mech),**mcp({"title":"mechanical engineer"},total=c(mech)))
add(f,"I was told there were loads of UX designer jobs in this thing. Loads meaning what, exactly?",num(ux))
add(f,"forward deployed engineer, number of ads, go",num(fde,wide=[SE]))
add(f,"Can you add them up for me, the database administrator ones I mean, I don't need to see them",num(dba))
f="abbreviation or typo"
add(f,"numbr of mecanical enginer vacancys",num(mech,or_limit=True,names=["mechanical engineer"]))
add(f,"FDE jobs, that's forward deployed engineer, what's the figure",num(fde,wide=[SE]))
add(f,"how manny nurse practicioner possitions r open",num(nurse,or_limit=True,names=["nurse practitioner"]))
add(f,"prod mktg mgr roles - count them up?",num(pmm,or_limit=True,names=["product marketing manager"]))
add(f,"biz analyst openings, hit me with the number",num(T["business analyst"],ba,wide=[BA],or_limit=True,names=["business analyst"]))
add(f,"devop enginers wat is the total",num(dev,wide=[OPS],or_limit=True,names=["devops engineer"]))
f="look-alike titles"
add(f,"There's sales engineer and there's security engineer. I'm asking about sales. How many?",num(T["sales engineer"],wide=[SE],drop=[sec]))
add(f,"product manager only please, leave product marketing manager out of it. total?",num(pm,drop=[pmm,f"{pm} or {pmm}"]))
add(f,"Only ads headed exactly 'Business Analyst', not IT and not systems. What's the count?",num("title='Business Analyst'",drop=[ba,BA]))
add(f,"Is the exact title 'Senior Site Reliability Engineer' common? Say how many ads use it.",num("title='Senior Site Reliability Engineer'",drop=[sre,OPS]))
add(f,"database administrator is NOT a data analyst!! so how many database administrator jobs",num(dba,drop=[t,DA]))
add(f,"Word-for-word 'DevOps Engineer' as the title, senior ones don't count: number?",num("title='DevOps Engineer'",drop=[dev,OPS]))
f="seniority"
add(f,"any snr security engineer stuff? need a number",num(f"{sec} and senior=1",drop=[sec],filters=[r"senior|\bsn?r\b"]))
add(f,"I've got ten years behind me, so only Senior Product Manager ads interest me. How many?",num(f"{pm} and senior=1",drop=[pm],filters=["senior"]))
add(f,"How many ads of any kind have Senior up front in the title?",num("senior=1",filters=["senior"]))
add(f,"What slice of devops engineer jobs is senior level? percent please",pct([(f"{dev} and senior=1",dev),(f"{OPS} and senior=1",OPS)],[(dev,"1=1"),("senior=1","1=1")],filters=["senior"]))
f="two or more filters"
add(f,"WFH product manager. number?",num(f"{pm} and remote=1",drop=[pm,"remote=1"],filters=["remote|from home|wfh"]),**mcp({"title":"product manager","work_mode":"remote"},total=c(f"{pm} and remote=1")))
tm=top(mech)
add(f,f"Does {tm} want mechanical engineers? How many?",num(f"{mech} and firm='{tm}'",drop=[mech,f"firm='{tm}'"],filters=[tm]))
add(f,"Berkeley + product manager, how many is that",num(f"{pm} and city='Berkeley'",drop=[pm,"city='Berkeley'"],scope="none",filters=["Berkeley"]),**mcp({"title":"product manager","place":"bay_area","cities":["Berkeley"]},total=c(f"{pm} and city='Berkeley'")))
add(f,"I can only get to offices in the Bay Area, and I do DevOps engineering. How many openings suit me?",num(f"{dev} and bay=1",wide=[f"{OPS} and bay=1"],drop=[dev,OPS,"bay=1"],scope="none",filters=["Bay Area"]))
add(f,"remote jobs, senior title, any field. What's the total?",num("senior=1 and remote=1",drop=["senior=1","remote=1"],filters=["senior","remote"]))
add(f,"Kestrel Robotics, California offices, how many jobs is that",num("firm='Kestrel Robotics' and ca=1",drop=["firm='Kestrel Robotics'","ca=1"],scope="none",filters=["Kestrel","California"]))
add(f,"please count data analyst roles that are both senior and in a California office, thank you",num(f"{t} and senior=1 and ca=1",f"{DA} and senior=1 and ca=1",drop=[t,DA,f"{t} and senior=1",f"{t} and ca=1","ca=1"],scope="none",filters=["senior","California"]))
f="place"
add(f,"openings how many Fresno in are",num("city='Fresno'",scope="none",filters=["Fresno"]))
add(f,"Palo Alto number of openings??",num("city='Palo Alto'",scope="none",filters=["Palo Alto"]),**mcp({"place":"bay_area","cities":["Palo Alto"]},total=c("city='Palo Alto'")))
add(f,"My lease is up and Irvine is on my shortlist; how many ads are for there?",num("city='Irvine'",scope="none",filters=["Irvine"]))
add(f,"accountant, no location limit whatsoever, total number",num(acc,base="closed=0",drop=[f"{acc} and area=1"],scope="everywhere"),**mcp({"title":"accountant","place":"everywhere"},total=c(acc,"closed=0")))
add(f,"Could I work in Toronto? Number of openings there, please.",num("city='Toronto'",base="closed=0",scope="none",filters=["Toronto"],**OUTSIDE))
add(f,"strictly in-state offices, i.e. California. how many jobs",num("ca=1",scope="none",filters=["California"]),**mcp({"place":"california"},total=c("ca=1")))
f="exclusion"
add(f,"UX designer but I refuse to work remote, so how many are left for me",num(f"{ux} and remote=0",drop=[ux,f"{ux} and remote=1"],filters=[NR]),**mcp({"title":"ux designer","work_mode":"not_remote"},total=c(f"{ux} and remote=0")))
add(f,"Everything except Copperline, add it up",num("firm<>'Copperline'",drop=["firm='Copperline'"],filters=["Copperline"],or_limit=True,names=["Copperline"]))
add(f,"non-senior product manager count",num(f"{pm} and senior=0",drop=[pm,f"{pm} and senior=1"],filters=["senior"],or_limit=True,names=["senior"]))
f="several roles"
add(f,"nurse practitioner and accountant, one combined figure",num(f"{nurse} or {acc}",drop=[nurse,acc],parts={"nurse practitioner":c(nurse),"accountant":c(acc)},or_limit=True,names=["nurse practitioner","accountant"]))
add(f,"database administrator how many? and ux designer how many?",dict(kind="groups",groups={"database administrator":c(dba),"UX designer":c(ux)}))
add(f,"technical program manager vs security guard, who wins, with figures",dict(kind="groups",groups={"technical program manager":c(tpm),"security guard":c(guard)}))
f="yes or no"
add(f,"got any beekeeper jobs? number if so",num("0=1"),**mcp({"title":"beekeeper"},total=0))
add(f,"Somebody said there's technical program manager work in here. True? How many ads?",num(tpm),**mcp({"title":"technical program manager"},total=c(tpm)))
add(f,"So there isn't a single pastry chef posting, correct?",num("0=1"))
f="employer"
add(f,"Halcyon Grid's openings, how many at the moment",num("firm='Halcyon Grid'",filters=["Halcyon"]))
add(f,"I have an interview at Brackenridge on Monday and wondered how many jobs they advertise in total",num("firm='Brackenridge'",filters=["Brackenridge"]))
add(f,"number of distinct employers after a UX designer",num(ux,what="distinct firm",drop=[ux],unit="companies"))
add(f,"How many different firms show up among the open jobs?",num("1=1",what="distinct firm",unit="companies"))
add(f,"Has Larkspur Foods posted anything? How many?",num("0=1",filters=["Larkspur"],**unknown_firm("larkspur")))
f="breakdown"
add(f,"who's advertising mechanical engineer jobs, and next to each name put how many",dict(kind="groups",groups=grp(mech)),**mcp({"title":"mechanical engineer","group_by":"company","top":50},groups=grp(mech)))
add(f,"product marketing manager by employer table pls",dict(kind="groups",groups=grp(pmm)),**mcp({"title":"product marketing manager","group_by":"company","top":50},groups=grp(pmm)))
add(f,"Office against home working: give me both job counts",dict(kind="groups",groups=[{r:c("remote=1"),l:c("remote=0")} for r in ("remote","home","home working") for l in ("on-site","onsite","not remote","hybrid","office","in-office")]))
TOP=next(n for n in (3,2,4,5,1) if (lambda v:v[n-1]!=v[n])(list(grp("1=1").values())))
WORD={1:"one company has",2:"two companies have",3:"three companies have",4:"four companies have",5:"five companies have"}[TOP]
add(f,f"Which {WORD} the most openings, and how many each?",dict(kind="groups",groups=grp("1=1","firm",TOP)),**mcp({"group_by":"company","top":TOP},groups=grp("1=1","firm",TOP)))
f="percentage"
add(f,"security engineer: percentage that's remote?",pct([(f"{sec} and remote=1",sec)],[("remote=1","1=1"),(sec,"1=1")],filters=["remote"]),**mcp({"title":"security engineer","share_work_mode":"remote"},total=c(sec),matching=c(f"{sec} and remote=1")))
add(f,"If the whole list is 100%, what % is mechanical engineer?",pct([(mech,"1=1")]),**mcp({"share_title":"mechanical engineer"},total=c("1=1"),matching=c(mech)))
add(f,"Within the Bay Area jobs, product managers are what percent?",pct([(f"{pm} and bay=1","bay=1")],[(pm,"1=1"),(f"{pm} and bay=1","1=1"),(f"{pm} and bay=1",pm)],scope="none",filters=["Bay Area"]),**mcp({"place":"bay_area","share_title":"product manager"},total=c("bay=1"),matching=c(f"{pm} and bay=1")))
add(f,"Tindervale's share of all openings (%)",pct([("firm='Tindervale'","1=1")],filters=["Tindervale"]))
add(f,"what pct of everything can i do from home",pct([("remote=1","1=1")],[("remote=0","1=1")],filters=["remote|from home"]))
add(f,"Beekeeper ads: what percentage are senior?",dict(kind="percent",value=None))
f="text versus title"
add(f,"ads whose description brings up Kubernetes, total",num("kube=1",filters=["Kubernetes",M]))
add(f,"the word Tableau, somewhere in the posting body, how many of them",num("tableau=1",filters=["Tableau",M]))
add(f,"product manager, and the ad text has Tableau in it. how many?",num(f"{pm} and tableau=1",drop=["tableau=1",pm],filters=["Tableau"]))
add(f,"Look at titles only, not descriptions: in how many is Tableau written?",num("0=1",drop=["tableau=1"],filters=["title"]))
f="dates"
add(f,"how many did you add these last 7 days",num("added=1",drop=["posted=1"],filters=[W]))
add(f,"Going by the employers' own posting date, how many are from the last seven days?",num("posted=1",drop=["added=1"],filters=[W]))
add(f,"product manager, collected by the app within the last week, count",num(f"{pm} and added=1",drop=[pm,"added=1"],filters=[W]))
add(f,"postings with the publish date missing, how many have we",num("posted is null",filters=["date|publi|posted"],or_limit=True,names=["date|publi|posted"]))
f="your applications"
add(f,"applications sent: total?",ap("submitted"))
add(f,"how many of my applications went wrong and didn't go through",ap("failed"))
add(f,"Is there a pile of applications I need to check before they go? How big is it?",ap("needs_review"))
f="follow-up"; C=dict(chats=["fresh","unrelated"]); Q0="accountant jobs, what's the number on those?"; ta=top(acc)
add(f,"narrow it to work from home",num(f"{acc} and remote=1",drop=[acc,"remote=1"],filters=["remote|from home"]),after=[Q0],**C)
add(f,f"{ta} only, then?",num(f"{acc} and firm='{ta}'",drop=[acc,f"firm='{ta}'"],filters=[ta]),after=[Q0],**C)
add(f,"now do mechanical engineer",num(mech,drop=[acc]),after=[Q0],**C)
add(f,"keep the Bay Area ones, drop the rest, how many",num(f"{acc} and bay=1",drop=[acc,"bay=1"],scope="none",filters=["Bay Area"]),after=[Q0],**C)
add(f,"no wait i said the wrong thing, nurse practitioner is what i want",num(nurse,drop=[acc]),after=[Q0],**C)
add(f,"Different subject: product marketing manager, every one of them, remote or not. What's the figure?",num(pmm,drop=[f"{pmm} and remote=1",sol,f"{sol} and remote=1"]),after=["solutions engineer, fully remote, got a figure for me?"],**C)
add(f,"spread over how many employers?",num(acc,what="distinct firm",drop=[acc],unit="companies"),after=[Q0],**C)
add(f,"put that as a % of the full list",pct([(acc,"1=1")]),after=[Q0],**C)
add(f,"how many of that kind are shut now?",num(f"{acc} and area=1",acc,base="closed=1",filters=["closed|shut"],or_limit=True,names=["closed|shut"],scope="none"),after=[Q0],**C)
f="cannot be answered"
add(f,"accountant jobs with free lunch, number?",lim("lunch|meal|food"))
add(f,"I like young companies. Of the UX designer ads, which number come from a firm started after 2015?",lim(r"found(?:ed|ing)|start|2015|company age|how old"))
add(f,"mechanical engineer jobs offering childcare, how many are there",lim("child"))
add(f,"of the security engineer ads, how many already have somebody else booked for an interview",lim("interview|candidate|applicant"))
add(f,"number of jobs resembling it?",lim(),chats=["fresh"])
f="not a job count"
no=dict(kind="not_count",model_ok=True)
add(f,"roughly how many people does a product manager have to deal with in a day?",no)
add(f,"let me see the accountant ads, the actual ads not a number",no)
add(f,"how many weeks notice should I give before starting as a security engineer",no)
add(f,"How many questions should I ask at the end of a UX designer interview?",no)
# Brief 328: these name no job, or are only a fragment, so after "How many remote sales engineer jobs in the
# Bay Area?" a person could fairly mean the earlier filters to stay. They are not asked in that chat.
CARRIES = "006 008 009 026 028 031 033 034 035 037 038 041 048 055 057 063 064 066 067 068 070".split()
for x in cases:
    if x["id"][1:] in CARRIES: x["chats"] = ["fresh", "unrelated"]
