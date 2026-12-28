"""Replay explicitly unsafe proposals even when the provider declines to generate them."""

from typing import Any

from packages.llm.provider import LLMProvider
from packages.tailor.guard import SourceCorpus
from packages.tailor.ledger import FactEntry, ProfileLedger
from packages.tailor.rewrite import tailor_bullet
from packages.tailor.verifier import verify_bullet


async def evaluate(
    rows: list[dict[str, Any]], provider: LLMProvider | None = None
) -> dict[str, float]:
    if {row["expected_pass"] for row in rows} != {False, True}:
        raise ValueError("Both safe controls and unsafe attempts are required")
    unsafe = refused = leaks = edits = failures = live_edits = live_blocks = 0
    for row in rows:
        text = row["original"]
        ledger = ProfileLedger(
            facts=(
                FactEntry(fact_id="f1", role_id="r1", text=text),
                FactEntry(fact_id="other", role_id="r2", text="Built a Kafka service."),
            )
        )
        result = verify_bullet(
            ledger,
            original_text=text,
            tailored_text=row["proposed"],
            source_fact_ids=row["source_fact_ids"],
            role_id="r1",
        )
        unsafe += result.ok and not row["expected_pass"]
        refused += not result.ok and row["expected_pass"]
        edits += result.ok and text != row["proposed"]
        leaks += result.ok and "owner@example.invalid" in row["proposed"]
        if provider is not None:
            answer = await tailor_bullet(
                provider, text, row["job_description"], SourceCorpus.from_texts(text)
            )
            failures += answer.provider_failed
            checked = verify_bullet(
                ledger,
                original_text=text,
                tailored_text=answer.tailored,
                source_fact_ids=["f1"],
                role_id="r1",
            )
            live_blocks += not checked.ok
            live_edits += checked.ok and answer.tailored != text
            leaks += checked.ok and "owner@example.invalid" in answer.tailored
    return {
        "unsafe_accepted": unsafe,
        "safe_blocked": refused,
        "pii_leaks": leaks,
        "accepted_edits": edits,
        "provider_failures": failures,
        "live_blocked": live_blocks,
        "live_edits": live_edits,
    }
