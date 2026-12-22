"""Offers stay local (contract §C): no model, MCP tool or chat ever reads them.

Two holds. The assistant refuses questions about the owner's offers in code,
before any model; and no module outside the offers feature imports the offer
tables, so no MCP tool or prompt builder can put one in front of a model.
"""

import ast
from pathlib import Path

import pytest
from httpx import AsyncClient

from apps.api.protected_questions import asks_about_an_offer, is_refused
from apps.api.routers import chat as chat_router

ROOT = Path(__file__).resolve().parents[1]

REFUSED = [
    "Should I take the Acme offer?",
    "Compare my offers",
    "comparing the Acme and Globex offers, which is better?",
    "Which offer pays more?",
    "What's in my offer letter?",
    "Is Globex's offer good?",
    "How much is my base at Acme?",
    "what is my total comp at globex",
    "Help me negotiate the Initech offer",
    "I have two offers from startups, what should I do?",
    "Should we accept this offer?",
    "Do I have a competing offer I can use?",
    "how much will I make in the first year",
    "Rank my job offers",
    "my  sign-on bonus at acme?",
    "summarize the compensation package Acme sent me",
    "Can you summarize the compensation package Acme sent me?",
    "is the Acme offer good",
    "what did they offer me",
]

ANSWERED = [
    "Which roles offer visa sponsorship?",
    "which postings offer remote work",
    "Does this posting offer remote work?",
    "Do my matches offer remote work?",
    "What does Acme offer in benefits?",
    "What compensation package does this posting list?",
    "How many of my applications reached the offer stage?",
    "Show me the offer column on my tracker",
    "Which of my applications are in California?",
    "Summarise this posting",
]


@pytest.mark.parametrize("question", REFUSED)
def test_offer_questions_are_refused(question: str) -> None:
    assert is_refused(question), question


@pytest.mark.parametrize("question", ANSWERED)
def test_questions_that_only_mention_offering_stay_answerable(question: str) -> None:
    assert not asks_about_an_offer(question), question


def test_offer_rule_is_linear_on_long_input() -> None:
    assert not asks_about_an_offer("the " * 50_000 + "posting")


@pytest.mark.parametrize(
    "message",
    [
        "summarize the compensation package Acme sent me",
        "is the Acme offer good",
        "what did they offer me",
    ],
)
async def test_chat_refuses_offer_paraphrases_before_provider_selection(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    def fail_provider(name: str):
        raise AssertionError(f"provider {name!r} should never be chosen for offer question")

    monkeypatch.setattr(chat_router, "provider_for", fail_provider)
    resp = await client.post("/chat", json={"message": message, "provider": "nonexistent"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["provider"] == "refused"
    assert body["grounded"] is False


async def test_chat_keeps_posting_remote_work_question_answerable(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    class StubProvider:
        model = "stub-model"

        async def complete(self, *args, **kwargs) -> str:
            called.append("complete")
            return "No postings mention remote work."

    monkeypatch.setattr(chat_router, "provider_for", lambda name: (StubProvider(), "stub-model"))
    resp = await client.post(
        "/chat", json={"message": "which postings offer remote work", "provider": "ollama"}
    )
    assert resp.status_code == 200
    assert resp.json()["provider"] != "refused"


#: The offers feature itself, the app that mounts its router, and the
#: owner-only deadline reminder / `.ics` export paths required by contract §C.
_ALLOWED = {
    "apps/api/routers/offers.py",
    "apps/api/routers/tracking.py",
    "packages/career/offers.py",
    "packages/tracking/reminders.py",
    "apps/api/main.py",
}
_OFFER_MODULES = {"packages.career.offers", "apps.api.routers.offers"}
_OFFER_TABLES = {"Offer", "OfferCriterion"}


def _python_files() -> list[Path]:
    return [
        path
        for top in ("apps", "packages")
        for path in (ROOT / top).rglob("*.py")
        if "node_modules" not in path.parts and "web" not in path.relative_to(ROOT).parts[:2]
    ]


def _reads_offers(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names = {alias.name for alias in node.names}
            if node.module == "packages.core.models_career" and names & (_OFFER_TABLES | {"*"}):
                return True
            if node.module in _OFFER_MODULES:
                return True
            if node.module in ("packages.career", "apps.api.routers") and "offers" in names:
                return True
        if isinstance(node, ast.Import) and any(a.name in _OFFER_MODULES for a in node.names):
            return True
    return False


def test_only_the_offers_feature_imports_offers() -> None:
    readers = {
        path.relative_to(ROOT).as_posix()
        for path in _python_files()
        if _reads_offers(ast.parse(path.read_text(encoding="utf-8")))
    }
    assert readers <= _ALLOWED, f"offers reached by {sorted(readers - _ALLOWED)}"
    assert "apps/api/routers/offers.py" in readers  # the scan sees real imports


def test_no_mcp_tool_or_prompt_builder_is_among_them() -> None:
    mcp = [p for p in _python_files() if p.relative_to(ROOT).parts[:2] == ("apps", "mcp")]
    assert mcp, "the MCP server moved; point this test at it"
    for path in mcp:
        assert not _reads_offers(ast.parse(path.read_text(encoding="utf-8"))), path
    for allowed in (
        "apps/api/routers/offers.py",
        "apps/api/routers/tracking.py",
        "packages/career/offers.py",
        "packages/tracking/reminders.py",
    ):
        source = (ROOT / allowed).read_text(encoding="utf-8")
        for forbidden in ("packages.llm", "apps.mcp", "routers.chat", "build_prompt"):
            assert forbidden not in source, (allowed, forbidden)
