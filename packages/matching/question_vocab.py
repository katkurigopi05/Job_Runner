"""The words and phrases a question about postings is made of.

Data for `question_words.read`: which words name postings, which ask nothing,
which mean a place, a state or a date, and how each is written.
"""

from __future__ import annotations

import re

from packages.matching.roles import ROLE_ALIASES
from packages.matching.stats_schema import GroupBy

POSTINGS = r"(?:jobs?|postings?|positions?|openings?|roles?|listings?|vacanc(?:y|ies)|reqs?)"
COMPANIES = r"(?:companies|company|employers?|organi[sz]ations?|firms?)"
PERIOD = (
    r"today|yesterday|this week|last week|this month|last month"
    r"|(?:in |within |over |during )?(?:the )?(?:last|past) "
    r"(?:[1-9][0-9]{0,2} (?:days?|weeks?)|week|month|24 hours)"
    r"|since (?:yesterday|last week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|(?:in |during )(?:january|february|march|april|may|june|july|august|september|october"
    r"|november|december)"
)


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


#: Words that ask nothing by themselves. "Not", "my" and "new" are absent on
#: purpose: each changes the answer, so one left unread has to stop the count.
FILLER = words(
    """
    a an the of on for as are is be been being was were there here that which who what whats
    do does did have has had got get we our us you your i me to please can could would will
    tell give show say know want need just exactly currently now right moment at all any
    total overall together exist existing out so then ok okay hey hi and or with many much
    number count job work type kind its their they thanks thank great cool nice yes roughly
    speaking approximately about around instead kinds types sort sorts gotten idea sitting
    collected gathered like look looks looking i'd i'm wonder wondering curious interested
    check quick question actually basically really even still far wise between available
    listed stand stands standing situation pool
    """
)
#: Left over once the part they led to has been read.
JOINING = words("in at from by it")
#: How several jobs asked about together are to be added up.
TOGETHER = words("both each combined altogether together")
#: What an employer does with a posting: read only once employers are the subject.
HIRING = words(
    """
    hiring hire hires recruiting looking seeking advertising advertise offering offer
    posting post listing list wanting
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

SHORTHAND = (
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
    (r"dev", "developer"),
    (r"devs", "developers"),
    (r"mgr", "manager"),
    (r"mgrs", "managers"),
    (r"jbs|jobz", "jobs"),
    (r"nyc", "new york city"),
    (r"#|no\.|num|nr", "number"),
    (r"%|pct", "percent"),
    (r"plz|pls", "please"),
    (r"&", "and"),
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
#: A word that turns the phrase round it into something other than its subject.
CONTROL = words(
    """
    not no non never without except more less fewer than over under above below least most
    before after since until between if my mine new newer newest recent recently best better
    or either only visa sponsor sponsors sponsorship sponsored citizen citizens citizenship
    clearance pay pays paying salary salaries usd
    """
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
    r"(?:that )?(?:we|you) (?:are tracking|track|have (?:got )?stored|know (?:of|about))",
    r"stored|on the books",
    r"(?:does|do|did|would) (?:our|my|the|your|this) (?:local )?"
    r"(?:db|database|data base|system|app) "
    r"(?:hold|have|contain|list|show|know (?:of|about)|store|include|keep)",
)
WHOLE = r"(?:whole|entire|full|complete)"
EVERYWHERE = (
    rf"(?:in|across|over) (?:our|my|the|your) {WHOLE} (?:db|database|data base)",
    r"(?:and |, )?(?:not just|not only|including|even|also|and) (?:in |those |ones |jobs )?"
    r"(?:outside )?(?:of )?my (?:search )?area(?: too| as well)?",
    r"(?:ignoring|without|regardless of|no matter) (?:my |the |any )?(?:search area|location"
    r"|place|area)(?: filter| limit| rule)?",
    r"(?:in |across |at |from )?(?:all|any|every) (?:locations?|places?|countr(?:y|ies))",
    r"everywhere|anywhere|worldwide|globally|(?:all )?(?:around|over|across) the world",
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
    r"(?:open )?(?:or|and) not(?: open)?|ever",
)
CLOSED = r"(?:already |now )?(?:closed|expired|archived)(?: ones)?|no longer open"
OPEN = (
    r"(?:still |currently )?(?<!went )(?<!gone )"
    r"(?:open|active|live|available)(?: ones| today| right now| now)?"
)
REMOTE = r"(?:fully |100% )?remote(?:ly)?|work from home|wfh"
NOT_REMOTE = (
    r"(?:not|non) remote|(?:on site|onsite|in office|in person)(?: or hybrid| and hybrid)?"
    r"|hybrid (?:or|and) (?:on site|onsite)"
)
EXCEPT = (
    r"(?:but )?(?:excluding|exclude|except(?: for)?|without|not counting|not including"
    r"|leaving out|minus|other than|apart from|but not)"
)
COUNT_OP = (
    r"how many|how much(?! of)|(?:are|is) any"
    r"|(?:are|is) there(?: any| many| a| an| lots of| plenty of| enough| some| several)?"
    r"|do we have(?: any| a| an)?|have we got(?: any| a| an)?"
    r"|does [^| ]+(?: [^| ]+)? have any"
    r"|(?:the )?(?:(?:total|overall|full|exact|current|combined) )?"
    r"(?:number|count|tally|sum|total|quantity|volume|amount|size|figure|supply|inventory"
    r"|stock|headcount)"
    r"(?: number| count)?(?: of| for)?(?: (?:the )?(?:list|pool|pile|set|supply) of)?"
    r"|how (?:big|large) is (?:the |our )?(?:list|pool|pile|set|supply|number|count) (?:of|for)"
    r"|(?:tally|add|sum|count)(?: up)?|pool"
)
IN_TITLE = r"in (?:the|their|its|a) (?:job )?titles?"
IN_TEXT = r"in (?:the|their|its|a) (?:job )?(?:descriptions?|text|body)"
BACK = (
    r"(?:of|among|from|out of) (?:those|these|them|that|it)(?: (?:jobs|postings|ones|results))?",
    r"(?:those|these|them|they|it|which ones|the ones|ones)"
    r"(?: (?:jobs|postings|ones|count|number|total))?",
    r"that(?: (?:jobs?|count|number|total))?(?= \||$)",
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
