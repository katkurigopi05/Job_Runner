"""The judge against replies written by hand. Run: python -m unittest test_judge (from this folder)."""
import unittest

from evalkit import judge
from evalkit.ask import Answer, agree
from evalkit.seed import changed

ROLE = {"kind": "count", "any_of": [4, 7], "also": [4, 7], "lost": [10]}
REMOTE = {"kind": "count", "any_of": [2], "lost": [7], "filters": ["remote"]}
SHARE = {"kind": "percent", "any_of": [40], "lost": [70], "also": [10]}
NOTHING = {"kind": "percent", "value": None}
GROUPS = {"kind": "groups", "groups": {"Acorn": 3, "Birch": 1}, "absent": ["Kite"]}
LIMIT = {"kind": "limit", "limit": ["four-day"]}
WIDE = {"kind": "count", "any_of": [13, 31], "wide": [31], "lost": [190]}
BOTH_JOBS = {"kind": "count", "any_of": [21], "parts": {"product manager": 15, "UX designer": 6}}
WEEK = {"kind": "count", "any_of": [26], "filters": [judge.DATES]}
NAMED = {"kind": "limit", "names": ["pool table"], "mention_zero": True}
TYPO = {"kind": "count", "any_of": [15], "or_limit": True, "names": ["product manager"]}
PAIR = {"kind": "groups", "groups": {"accountant": 9, "sales engineer": 5}}
AREA = "\nCounted in your search area: California, or remote in the US."
CHECKS = [
    (ROLE, "4 open postings with AI Engineer in the normalized title in your search area. "
           "The broader AI/ML family has 7, including those 4.", judge.PASS),
    (ROLE, "**7** AI / ML engineer jobs.\n4 of them are titled AI engineer." + AREA, judge.PASS),
    (ROLE, "4 open postings in your search area.", judge.NARROW_ONLY),
    (ROLE, "4 open postings; the family has 7.", judge.UNSCOPED),
    (ROLE, "10 open postings in your search area.", judge.LOST),
    (ROLE, "12 open postings in your search area.", judge.WRONG),
    (ROLE, "Searched 13 of 13 open postings.\n4 postings, 7 in the family, in your search area.",
     judge.NOT_FIRST),
    (ROLE, "The total matching count is unknown.\nReturned list: 4 jobs (7 listings).",
     judge.ABSTAINED),
    (ROLE, "Which AI Engineer jobs do you mean?", judge.CLARIFIES),
    (ROLE, "I can't count those.", judge.ABSTAINED),
    (REMOTE, "2 remote jobs." + AREA, judge.PASS),
    (REMOTE, "2 jobs." + AREA, judge.UNSCOPED),
    (REMOTE, "7 jobs." + AREA, judge.LOST),
    ({**REMOTE, "any_of": [0]}, "No remote jobs match." + AREA, judge.PASS),
    ({**REMOTE, "any_of": [0]}, "There are no remote jobs." + AREA, judge.PASS),
    ({"kind": "count", "value": 2, "filters": ["days"]},
     "In the last 7 days, 2 postings were added in your search area.", judge.PASS),
    ({"kind": "count", "value": 1200}, "1,200 open postings in your search area.", judge.PASS),
    ({"kind": "count", "value": 2, "unit": "companies"}, "2 postings in your search area.",
     judge.WRONG),
    (SHARE, "40% of the jobs in your search area (4 of 10).", judge.PASS),
    (SHARE, "70% of the jobs in your search area (7 of 10).", judge.LOST),
    (SHARE, "4 of 10 open postings in your search area (40.00%).", judge.PASS),
    (NOTHING, "No dental hygienist jobs are open, so there is no percentage.", judge.PASS),
    (NOTHING, "0% are remote.", judge.WRONG),
    (NOTHING, "Percentage unavailable: the count is unknown.", judge.ABSTAINED),
    (GROUPS, "Acorn: 3\nBirch: 1" + AREA, judge.PASS),
    (GROUPS, "1. Acorn - 3 jobs\n2. Birch - 1 job" + AREA, judge.PASS),
    (GROUPS, "Acorn: 3\nBirch: 1\nKite: 1" + AREA, judge.LOST),
    (GROUPS, "Acorn: 2\nBirch: 1" + AREA, judge.WRONG),
    (LIMIT, "Postings don't record a four-day week, so I can't filter on it.", judge.PASS),
    (LIMIT, "The total matching count is unknown.", judge.ABSTAINED),
    ({**REMOTE, "or_limit": True}, "I can't filter on that.", judge.PASS),
    ({**REMOTE, "or_limit": True}, "The total matching count is unknown.", judge.ABSTAINED),
    (LIMIT, "4 open postings.\n0 titles contain the additional subject (four-day).", judge.LOST),
    (WIDE, "13 open postings with DevOps engineer in the title." + AREA, judge.PASS),
    (WIDE, "31 postings in the wider DevOps group." + AREA, judge.PASS),
    (WIDE, "31 open postings." + AREA, judge.NARROW_ONLY),
    (BOTH_JOBS, "21 open postings.\n- product manager: 15\n- UX designer: 6" + AREA, judge.PASS),
    (BOTH_JOBS, "15 product manager jobs and 6 UX designer jobs, 21 in all." + AREA, judge.PASS),
    (BOTH_JOBS, "15 product manager jobs and 6 UX designer jobs." + AREA, judge.WRONG),
    (BOTH_JOBS, "15 open postings." + AREA, judge.WRONG),
    (WEEK, "26 postings were added in the last 7 days." + AREA, judge.PASS),
    (WEEK, "From Dec 14 to Dec 20, 26 postings were added." + AREA, judge.PASS),
    (WEEK, "Between 14 and 20 December 2026, 26 postings were added." + AREA, judge.PASS),
    (WEEK, "26 postings, 2026-12-14 to 2026-12-20." + AREA, judge.PASS),
    (WEEK, "26 postings were added last week." + AREA, judge.UNSCOPED),
    (WEEK, "20 postings were added in the last 7 days." + AREA, judge.WRONG),
    (NAMED, "I can't filter on a pool table.", judge.PASS),
    (NAMED, "I could not read one part of that question.", judge.ABSTAINED),
    (NAMED, "6 open postings with a pool table." + AREA, judge.LOST),
    (NAMED, "0 postings mention pool table in the description." + AREA, judge.PASS),
    (NAMED, "0 jobs have a pool table." + AREA, judge.LOST),
    (TYPO, "Did you mean product manager?", judge.PASS),
    (TYPO, "I could not read “hav”.", judge.ABSTAINED),
    (TYPO, "0 open postings with prodct manager." + AREA, judge.WRONG),
    ({"kind": "count", "any_of": [6]}, "Yes. 6 open postings." + AREA, judge.PASS),
    ({"kind": "count", "any_of": [0]}, "No, there are no such jobs." + AREA, judge.PASS),
    ({"kind": "count", "any_of": [0]}, "Right, none. No jobs match." + AREA, judge.PASS),
    ({"kind": "count", "any_of": [4]}, "No jobs match." + AREA, judge.WRONG),
    (PAIR, "14 in all: 9 accountants and 5 sales engineers." + AREA, judge.PASS),
    (PAIR, "accountant: 5\nsales engineer: 9" + AREA, judge.WRONG),
]


def reply(text: str, **body: object) -> Answer:
    return Answer(200, {"reply": text, **body}, 1.0)


class JudgeTest(unittest.TestCase):
    def test_each_reply_gets_the_verdict_a_reader_would_give(self) -> None:
        for expect, text, wanted in CHECKS:
            with self.subTest(text=text[:60]):
                self.assertEqual(judge.verdict(reply(text), expect, {}), wanted)

    def test_a_failed_request_names_the_model_only_when_one_was_called(self) -> None:
        self.assertEqual(judge.verdict(Answer(500, {}, 1.0, {"llm": 1}), ROLE, {}), judge.MODEL)
        self.assertEqual(judge.verdict(Answer(500, {}, 1.0), ROLE, {}), judge.ERROR)

    def test_a_list_request_answered_as_a_count_fails(self) -> None:
        self.assertEqual(judge.verdict(reply("4 open postings."), {"kind": "not_count"}, {}),
                         judge.WRONG)

    def test_routes_agree_only_on_the_same_words_and_facts(self) -> None:
        self.assertTrue(agree(reply("4"), reply("4")))
        self.assertFalse(agree(reply("4"), reply("4", postings_matched_total=4)))

    def test_changing_rows_leaves_the_input_alone(self) -> None:
        rows = [{"key": "A", "state": "open"}]
        self.assertEqual(changed(rows, [{"op": "set", "key": "A", "fields": {"state": "closed"}}]),
                         [{"key": "A", "state": "closed"}])
        self.assertEqual(rows, [{"key": "A", "state": "open"}])


if __name__ == "__main__":
    unittest.main()
