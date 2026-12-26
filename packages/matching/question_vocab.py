"""The words and phrases a question about postings is made of.

Data for `question_words.read`: which words name postings, which ask nothing,
which mean a place, a state or a date, and how each is written.
"""

from __future__ import annotations

import re

from packages.matching.roles import ROLE_ALIASES
from packages.matching.stats_schema import GroupBy

POSTINGS = r"(?:jobs?|postings?|positions?|openings?|roles?|listings?|vacanc(?:y|ies)|reqs?|gigs?)"
COMPANIES = r"(?:companies|company|employers?|organi[sz]ations?|firms?)"
PERIOD = (
    r"today|yesterday|this week|last week|this month|last month"
    r"|(?:in |within |over |during )?(?:the )?(?:last|past) "
    r"(?:[1-9][0-9]{0,2} (?:days?|weeks?)|week|month|24 hours)"
    r"|since (?:yesterday|last week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|(?:in |during )(?:january|february|march|april|may|june|july|august|september|october"
    r"|november|december)"
)

#: The app finding a posting, and the employer publishing it: two different dates.
SEEN_VERB = (
    r"(?:first |newly )?(?:added|seen|found|discovered|crawled|scraped|imported|collected"
    r"|fetched|first showed up|picked up|came in|come in|showed up|arrived|appeared|new)"
)
POSTED_VERB = (
    r"(?:newly )?(?:posted|published|advertised|listed|went up|put up|released"
    r"|went live|gone live)"
)


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: Words that ask nothing by themselves. "Not", "my" and "new" are absent on
#: purpose: each changes the answer, so one left unread has to stop the count.
FILLER = words(
    """
    office offices a an the of on for as are is be been being was were there here that which
    who what whats do does did have has had got get we our us you your i me to please can
    could would will tell give show say know want need just exactly currently now right
    moment at all any total overall together exist existing out so then ok okay hey hi and
    or with many much number count job work type kind its their they thanks thank great cool
    nice yes roughly speaking approximately about around instead kinds types sort sorts
    gotten idea sitting collected gathered like look looks looking i'd i'm wonder wondering
    curious interested check quick question actually basically really even still far wise
    between available listed stand stands standing situation pool hold holding holds store
    storing keep keeping carry carrying grand large big size figure figures sums sum numbers
    altogether represent represents meant mean one ones first per if amount come comes
    totals tally headcount them ask asking today's how curiosity pick choose wanted anything
    something u
    """
)
#: Left over once the part they led to has been read.
JOINING = words("in at from by it")
#: How several jobs asked about together are to be added up.
TOGETHER = words("both each combined together versus vs")
#: What an employer does with a posting: read only once employers are the subject.
HIRING = words(
    """
    hiring hire hires recruiting looking seeking advertising advertise offering offer
    posting post listing list wanting across
    """
)
#: Counted things that are not postings. "How many years of experience" is not a count of jobs.
OTHER_UNITS = re.compile(
    rf"\bhow (?:many|much) (?:(?!{POSTINGS}\b)\w+ ){{0,2}}?"
    r"(?:years?|yrs|experience|skills?|people|applicants?"
    r"|candidates?|employees|hours?|days?|weeks?|months?|rounds?|interviews?|applications?"
    r"|resumes?|cvs?|times?|money|salary|pay|dollars|offers?|projects?|questions?|messages?"
    r"|emails?|tasks?|workers?|boards?|tokens?|chunks?|vectors?)\b"
    # Advice, not a count: "how many jobs should I apply to".
    r"|\bshould (?:i|we)\b"
    r"|\bhow many (?:good|great|decent|suitable|relevant|interesting|matching) "
)
TITLE_NOUNS = words(
    """
    engineer developer manager analyst scientist designer architect administrator admin
    nurse technician consultant specialist coordinator director assistant associate
    representative recruiter writer accountant programmer tester lead officer clerk
    supervisor researcher strategist trainer teacher therapist driver planner buyer
    advisor adviser operator counsel attorney controller auditor editor producer
    executive agent artist mechanic electrician physician pharmacist chef cashier
    bookkeeper statistician economist
    """
)
#: Two spellings of one word, for a title or an exclusion.
SPELLINGS: tuple[tuple[str, str], ...] = (
    ("ml", "machine learning"),
    ("sde", "software development engineer"),
    ("swe", "software engineer"),
    ("sre", "site reliability engineer"),
    ("mle", "machine learning engineer"),
    ("frontend", "front end"),
    ("backend", "back end"),
    ("fullstack", "full stack"),
)

#: "Seven days" is 7 days.
_NUMBERS = "one two three four five six seven eight nine ten eleven twelve".split()  # noqa: SIM905
COUNTED_TIME = tuple(
    (rf"{word}(?= (?:days?|weeks?|months?|hours?)\b)", str(number))
    for number, word in enumerate(_NUMBERS, 1)
)
SHORTHAND = (
    *COUNTED_TIME,
    (r"what's|whats", "what is"),
    (r"how's", "how is"),
    (r"where's", "where is"),
    (r"there's", "there is"),
    (r"(\w+)'ve", r"\1 have"),
    (r"(\w+)'re", r"\1 are"),
    (r"(\w+)n't", r"\1 not"),
    (r"(\w+)'s", r"\1's"),
    (r"howmany", "how many"),
    (r"eng|engr|engg", "engineer"),
    (r"engs|engrs", "engineers"),
    (r"dev ops", "devops"),
    (r"gimme", "give me"),
    (r"pls|plz", "please"),
    (r"4 me", "for me"),
    (r"tot", "total"),
    (r"how many percent", "what percent"),
    (r"dev", "developer"),
    (r"sec engineer", "security engineer"),
    (r"devs", "developers"),
    (r"mgr", "manager"),
    (r"mgrs", "managers"),
    (r"jbs|jobz", "jobs"),
    (r"nyc", "new york city"),
    (r"#|no\.|num|nr", "number"),
    (r"%|pct", "percent"),
    (
        r"(?<!of )(?:some|any|every)thing(?= (?:open|live|active|available|posted|listed)\b)",
        "jobs",
    ),
    (r"remote (to|or|and|vs|versus) (?:the |in )?office", r"remote \1 on site"),
    (r"(?:just|only)(?= (?:the |a )?(?:number|count|total|tally) of\b)", ""),
    (r"r(?= (?:open|there|available|still|hiring|we|they|you)\b)", "are"),
    (r"plz|pls", "please"),
    (r"&|(?<!\+)\+", "and"),
)
#: What a misspelled word may be corrected to. Six letters or more, so that
#: "county" is never read as "count", and closed, so a name is never touched.
CORRECTABLE = frozenset(
    word
    for word in {
        *(word for aliases in ROLE_ALIASES.values() for alias in aliases for word in alias.split()),
        *(noun for noun in TITLE_NOUNS),
        *words(
            """
            database number postings positions openings listings vacancies companies company
            employers california percentage engineers developers analysts scientists
            """
        ),
    }
    if len(word) >= 6
)


#: Rungs people type by name. "Senior" asks for titles that say senior; the
#: ladder's senior rung also holds staff, which is a different question.
RANKS = {
    "senior": "senior|sr",
    "staff": "staff",
    "lead": "lead",
    "principal": "principal",
    "distinguished": "distinguished",
}
RANK = r"(senior|sr|staff|lead|principal|distinguished)(?: level)?(?: ones?)?"
#: State codes that are not also a word or a city's short name.
CODES = words("tx ny nj wa nc fl ga il va az mn ut")
NOT_A_JOB = words(
    """
    other over under after never ever either former later newer older better higher lower
    summer winter offer order number computer server docker answer whether together
    employer employers december november october september center quarter whenever rather
    """
)
#: Words that hold a question together. A guessed title never contains one.
STRUCTURE = words(
    """
    of by in on at to from for with without vs versus than per each more most lots plenty
    break broken down split spread group grouped added posted seen contain contains containing
    titles title description descriptions mention mentions word words combined together
    and or plus not no since before after between across among list show rank
    """
)
#: Words of the role table that are a field rather than a job: "software jobs".
FIELDS = (
    frozenset(
        word for aliases in ROLE_ALIASES.values() for alias in aliases for word in alias.split()
    )
    - TITLE_NOUNS
    - words("of end stack side process deployed deployment technical staff member")
)
#: Half of a role's name, said for the whole of it.
SHORT_ROLES = {
    "front end": "frontend_engineer",
    "frontend": "frontend_engineer",
    "back end": "backend_engineer",
    "backend": "backend_engineer",
    "full stack": "fullstack_engineer",
    "fullstack": "fullstack_engineer",
}
#: What only the owner can judge. "Good jobs" is not a title.
OPINION = words(
    """
    good great best better decent nice suitable relevant interesting matching easy hard top
    worst bad fun cool perfect right wrong other different same such real fake main
    """
)
#: A word that turns the phrase round it into something other than its subject.
CONTROL = words(
    """
    not no non never without except more less fewer than over under above below least most
    before after since until between if my mine new newer newest recent recently best better
    or either only hybrid like similar applied apply visa sponsor sponsors sponsorship sponsored
    citizen citizens citizenship
    clearance pay pays paying salary salaries usd filter filters
    """
)
#: Said of a time no window here reads. The search would look for "monday" in the text.
DATES = words(
    """
    between older newer before after ago monday tuesday wednesday thursday friday saturday
    sunday january february march april june july august september october november december
    today yesterday day days week weeks month months year years
    """
)
#: Ways to split postings that no count here can.
UNGROUPED = re.compile(
    r"\b(?:by|per|for each|in each) (?:the )?(cit(?:y|ies)|states?|locations?|places?|days?|weeks?"
    r"|months?|salar(?:y|ies)|levels?|seniority|skills?)\b"
)
USES = (
    r"^(?:(?:that|which|to|also|and|really|all|do|does|you) )*"
    r"(?:(?:need|needs|needing|require|requires|requiring|required|use|uses|using|involve"
    r"|involves|involving|ask for|asks for|asking for|look for|call for|know|knowing|list|lists"
    r"|with|mention|mentions|mentioning|include|includes|including|offer|offers|offering|experience"
    r"|knowledge|skills?|in|of|have|has|having|the|a|an) )+"
)

STORED = (
    r"(?:stored |held |kept |sitting )?(?:in|on|from|inside|within|across) "
    r"(?:our|my|the|your|this) (?:local |own )?"
    r"(?:db|database|data base|system|app|tracker|records?|index|corpus)",
    r"(?:in|from) (?:db|database|data base)(?= \||$| (?:are|is|that|do|we|right|currently)\b)",
    r"on (?:file|record)",
    r"(?:our|the|my|your) (?:db|database|data base|system|app) (?:has|holds|contains|have)",
    r"(?:that )?(?:we|you) (?:are tracking|track|have (?:got )?stored|know (?:of|about))",
    r"stored|on the books",
    r"(?:part |piece |slice )?(?:of|on|in) (?:the|our|my|your|this) (?:job )?list",
    r"(?:does|do|did|would) (?:our|my|the|your|this) (?:local )?"
    r"(?:db|database|data base|system|app) "
    r"(?:hold|have|contain|list|show|know (?:of|about)|store|include|keep)",
)
WHOLE = r"(?:whole|entire|full|complete)"
EVERYWHERE = (
    r"(?:no|without (?:a|any)) (?:location|place|area|geographic\w*) "
    r"(?:limits?|filters?|restrictions?|constraints?|preferences?)(?: whatsoever| at all)?",
    rf"(?:in|across|over) (?:our|my|the|your) {WHOLE} (?:db|database|data base)",
    r"(?:and |, )?(?:not just|not only|including|even|also|and) "
    r"(?:(?:the )?(?:ones|those|jobs) )?(?:in |within |inside )?"
    r"(?:outside )?(?:of )?my (?:search )?area(?: too| as well)?",
    r"(?:ignoring|without|regardless of|no matter) (?:my |the |any )?(?:search area|location"
    r"|place|area)(?: filter| limit| rule)?",
    r"(?:in |across |at |from )?(?:all|any|every) (?:locations?|places?|countr(?:y|ies))",
    r"(?:everywhere|anywhere)(?! (?:in|within|inside|near|around)\b)"
    r"|worldwide|globally|(?:all )?(?:around|over|across) the world",
    r"(?:in )?the (?:whole|entire) world",
    r"(?:do not |not )(?:stop|stay) (?:at|in|inside|within) my (?:search )?area",
)
OUTSIDE = r"(?:that are |are )?outside (?:of )?(?:my|our|the) (?:search )?area"
UNSTATED = (
    r"(?:with |have |having |has |without |do not |does not |that )*"
    r"(?:no |a |any |an |state |list |give |say |name |mention |stated |listed |unknown |missing "
    r"|unstated |blank |empty )+(?:location|place|city)(?: (?:stated|listed|given|at all))?"
)
MY_AREA = r"(?:in|within|inside) (?:my|our|the) (?:search )?area"
ANY_STATE = (
    r"(?:both )?(?:open (?:and|or) closed|closed (?:and|or) open)(?: ones)?",
    r"(?:including|counting|plus|and also) (?:the )?(?:closed|expired|archived)(?: ones)?",
    r"open (?:or|and) not(?: open)?|(?:or|and) not open|ever",
)
CLOSED = r"(?:already |now )?(?:closed|expired|archived)(?: ones)?|no longer open"
OPEN = (
    r"(?:still |currently )?(?<!went )(?<!gone )"
    r"(?:open|active|live|available)(?: ones| today| right now| now)?"
)
REMOTE = (
    r"(?:can be |may be |be )?(?:done |worked )?(?:fully |100% )?remote(?:ly)?"
    r"|(?:(?:work|do|done|working|doing) )?(?:it )?from home|wfh"
)
#: "On site reliability engineer" is a job, not a work mode.
NOT_REMOTE = (
    r"(?:not|non) remote|(?:on site(?! reliability)|onsite|in office|office only|office based"
    r"|in person)(?: or hybrid| and hybrid)?"
    r"|hybrid (?:or|and) (?:on site|onsite)"
)
#: The owner wants the number and not the postings, which narrows nothing.
NOT_THE_LIST = (
    rf"\b(?:and )?not the (?:whole |full )?(?:list|names|{POSTINGS})"
    r"(?: (?:itself|themselves))?(?= \||$)"
    r"|\bi do not (?:need|want|have) (?:you )?to (?:see|read|list|open|show) "
    r"(?:them|those|the list)(?: all)?(?= \||$)"
)
#: "Openings I could go for today" are the open ones: "go" is no skill there, and today no date.
FOR_ME_TO_TAKE = (
    r"\b(?:that |which )?(?:(?:i|we) (?:can|could|might|should|may)|(?:can|could) (?:i|we)) "
    r"(?:still |just |actually )?"
    r"(?:go for|apply (?:to|for)|try for)(?: (?:today|now|right now|this minute))?(?= \||$)"
)
#: Said to take a work mode off, not to set one.
ANY_MODE = (
    r"(?:not|and not) (?:just|only) (?:the )?(?:remote|on site|onsite)(?: ones| jobs)?"
    r"|remote or (?:on site|onsite|in office)|(?:on site|onsite|in office) or remote"
    r"|remote or not|(?:in )?any work mode"
)
#: "Every kind of job" is every job.
EVERY_KIND = rf"\b(?:every|all|any) (?:kinds?|types?|sorts?) of (?={POSTINGS}\b)"
EXCEPT = (
    r"(?:but )?(?:excluding|exclude|except(?: for)?|without|not counting|not including"
    r"|leaving out|minus|other than|apart from|aside from|besides|but not)"
)
COUNT_OP = (
    r"how many|how much(?! of)|(?:are|is) any"
    r"|(?:are|is) there(?: any| many| a| an| lots of| plenty of| enough| some| several)?"
    r"|do we (?:have|hold|store|keep)(?: any| a| an)?|have we got(?: any| a| an)?"
    r"|does [^| ]+(?: [^| ]+)? have any"
    r"|(?:the )?(?:(?:total|overall|full|exact|current|combined) )?"
    r"(?:number|count|tally|sum|total|quantity|volume|amount|size|figure|supply|inventory"
    r"|stock|headcount)"
    r"(?: number| count)?(?: of| for)?(?: (?:the )?(?:list|pool|pile|set|supply) of)?"
    r"|how (?:big|large) (?:is |are )?(?:the |our )?"
    r"(?:list|pool|pile|set|supply|number|count) (?:of|for)"
    r"|(?:tally|add|sum|count)(?: up)?|pool"
    r"|(?:do|run|crunch) the (?:sums|numbers|maths?)"
)
IN_TITLE = r"in (?:the|their|its|a) (?:job )?titles?"
IN_TEXT = r"in (?:the|their|its|a) (?:job )?(?:descriptions?|text|body)"
#: Jobs compared with one shown before: never a description of the jobs asked about.
ALIKE = (
    r"(?:(?:is |are )?(?:like|similar to|resembling|comparable to))"
    r" (?:that|this|it|those|these|them|the (?:last|first|previous|other) one)(?: one)?"
    r"(?: you (?:just )?(?:showed|gave|sent|listed)(?: me)?)?"
)
BACK = (
    r"(?:spread|split|shared) (?:over|across|between|among)(?= (?:how many\b|\|))",
    r"(?:of|among|from|out of) (?:those|these|them|that|it)(?: (?:jobs|postings|ones|results))?",
    r"(?:those|these|them|they|it|which ones|the ones|ones)"
    r"(?: (?:jobs|postings|ones|count|number|total))?",
    r"that(?: (?:jobs?|count|number|total))?(?= \||$)",
    r"(?:is|are) (?:that|this|those|these|they)(?= across\b| (?:in all|altogether)\b)",
    r"(?:the )?same (?:thing |question |count )?(?:for|but|with)",
)
GROUPS = {
    "company": GroupBy.COMPANY,
    "companies": GroupBy.COMPANY,
    "employer": GroupBy.COMPANY,
    "employers": GroupBy.COMPANY,
    "role": GroupBy.ROLE,
    "roles": GroupBy.ROLE,
    "title": GroupBy.TITLE,
    "titles": GroupBy.TITLE,
}
GROUPED = (
    r"(?:(?:broken|break|split|spread|divided|distributed|group(?:ed)?|breakdown(?: of)?) "
    r"(?:it |that |this |them |those |\| )*(?:down |up |out )?)?"
    r"(?:by|per|at each|for each|in each|across(?: all)?|among) (?:the )?(?:job )?"
    r"(company|companies|employers?|roles?|titles?)"
)
