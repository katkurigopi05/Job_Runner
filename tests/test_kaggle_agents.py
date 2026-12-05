from __future__ import annotations

import json
from concurrent.futures import Future
from uuid import uuid4

from scripts import kaggle_qwen38_helper as helper


class Engine:
    def __init__(self, size: int) -> None:
        self.size = size
        self.closed = False

    def n_ctx(self) -> int:
        return self.size

    def tokenize(self, prompt: bytes, **_options) -> list[int]:
        return [1] * len(prompt)

    def close(self) -> None:
        self.closed = True


class Tokenizer:
    def apply_chat_template(self, messages, **_options) -> str:
        return "".join(message["content"] for message in messages)


class ManualPool:
    def submit(self, _fn, *_args) -> Future:
        return Future()


def payload(role: str, size: int) -> str:
    return json.dumps(
        dict(
            role=role, model=helper.MODEL, max_tokens=24, temperature=0, system="", user="a" * size
        )
    )


def test_contexts_are_independent_and_a_waiting_rewrite_can_get_a_replica(monkeypatch) -> None:
    now = 0.0
    monkeypatch.setattr(helper, "monotonic", lambda: now)
    monkeypatch.setattr(helper, "_has_headroom", lambda _size: True)
    monkeypatch.setattr(helper, "_new_context", lambda _base, size: Engine(size))
    pool = helper.Agents(Engine(helper.CONTEXT_TOKENS), Tokenizer())
    pool.pool = ManualPool()
    first, second, chat = (str(uuid4()) for _ in range(3))

    assert json.loads(pool.submit(first, payload("resume", 60)))["status"] == "pending"
    assert [slot.engine.n_ctx() for slot in pool.rewrites] == [1024]
    assert json.loads(pool.submit(second, payload("resume", 1500)))["status"] == "pending"
    assert pool.requests[second].future is None
    assert json.loads(pool.submit(chat, payload("assistant", 100)))["status"] == "pending"
    assert pool.chat.request is pool.requests[chat]

    now = helper.SCALE_DELAY + 0.01
    assert json.loads(pool.poll(second))["status"] == "pending"
    assert [slot.engine.n_ctx() for slot in pool.rewrites] == [1024, 2048]
    assert pool.rewrites[0].request is pool.requests[first]
    assert pool.rewrites[1].request is pool.requests[second]


def test_rewrite_capacity_does_not_use_the_reserved_chat_slot(monkeypatch) -> None:
    monkeypatch.setattr(helper, "_has_headroom", lambda _size: False)
    pool = helper.Agents(Engine(helper.CONTEXT_TOKENS), Tokenizer())
    pool.pool = ManualPool()
    assert json.loads(pool.submit(str(uuid4()), payload("resume", 60)))["status"] == "capacity"
    assert pool.rewrites == [] and pool.chat.request is None
    assert (
        json.loads(pool.submit(str(uuid4()), payload("assistant", helper.CONTEXT_TOKENS)))["status"]
        == "too_long"
    )
    assert pool.chat.request is None
