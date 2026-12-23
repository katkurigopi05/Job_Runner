"""Two short tables `redaction` matches with: US street endings and ordinary words."""

from __future__ import annotations

#: Each ending as it is spelled out, then as it is shortened. Any one finds the others.
_ENDINGS = """
alley aly|avenue ave av|bend bnd|boulevard blvd|circle cir|court ct|cove cv|crescent cres
crossing xing|drive dr|expressway expy|garden gdn|gardens gdns|glen gln|green grn|grove grv
heights hts|highway hwy|hill hl|hills hls|hollow holw|junction jct|knoll knl|landing lndg
lane ln|loop|manor mnr|meadow mdw|meadows mdws|mews|park|parkway pkwy|path|pike|place pl
plaza plz|point pt|ridge rdg|road rd|row|run|square sq|street st|terrace ter|trace trce
trail trl|turnpike tpke|valley vly|view vw|village vlg|vista vis|walk|way
"""
STREET_ENDINGS = tuple(_ENDINGS.replace("|", " ").split())

#: Names that are also words of a résumé or a posting. Place names are left out:
#: a résumé that says "Jordan" is more often naming its owner.
_WORDS = """
amber angel april archer art august baker ball banks barber bell best bill bishop black
bond booker bridge bridges brook brooks brown buck bush butler carpenter carter case cash
chance chandler chase christian church clay cliff cook cooper crisp cross crystal dash
dawn day dean dev drew earl early english faith farmer field fields fisher flower flowers
forest foster fox frank french frost gardener gene glass gold good grace grant gray green
guy hand hands harmony heath heather hill holiday holly holmes honor hope house hunt
hunter iris ivy jade jewel joy judge june justice king knight lane law little long love
major march mark marks marshal marshall mason max may mercy merit miles miller mills
moon moor noble norm north olive page paige park parker parks pat patience pearl penny
piper pope porter potter power powers price prince ram ray read reason rice rich ring
rivers rob robin rock root rose ruby rush rust sage sandy sharp short singer sky small
smart smith snow song sparks speed spring star steel stern stone story street strong sue
summer sun swift taylor temple trinity turner van victor violet wade walker wall walls
ward waters way weaver weeks wells west white will wise wolf wood woods worth young
"""
ORDINARY_WORDS = frozenset(_WORDS.split())
