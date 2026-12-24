"""The dashboard chooses between Qwen3.8 27B and Qwen4 35B-A3B (owner, 2026-12-07).

Kaggle calls answer with the model chosen there and saved once it was ready.
A different model being loaded is never a reason to use it: the chosen one is
reported not ready instead. No test opens a network connection.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from apps.api.errors import register_error_handlers
from apps.api.middleware import LocalhostOnlyMiddleware
from apps.api.routers import kaggle as api
from packages.llm import kaggle, kaggle_choice, kaggle_qwen4, kaggle_setup
from packages.llm.kaggle_connection import save_connection
from packages.llm.provider import LLMError
from scripts import kaggle_qwen4_helper as helper4_module
from tests.test_kaggle_setup import SAVED, SERVER, FakeSession

QWEN4 = kaggle.QWEN4_MODEL
QWEN27 = kaggle.QWEN38_MODEL


def report(model: str, **changes) -> dict:
    return {
        "state": "ready",
        "protocol": 1,
        "model": model,
        "helper": kaggle.HELPERS[model],
        "context_tokens": kaggle.CONTEXT_TOKENS[model],
        "gpu_count": 2,
        "thinking": False,
        "model_sha256": kaggle.QWEN4_SHA256 if model == QWEN4 else kaggle.QWEN38_SHA256,
        **({"engram_sha256": kaggle.QWEN4_ENGRAM_SHA256} if model == QWEN4 else {}),
        "agent_slots": 1 if model == QWEN4 else 3,
        **({"helper_revision": helper4_module.HELPER_REVISION} if model == QWEN4 else {}),
        **changes,
    }


def provider(model: str | None = None) -> kaggle.KaggleProvider:
    return kaggle.KaggleProvider(
        connection=kaggle.Connection(server_url=SecretStr(SERVER), kernel_id=SAVED),
        model=model,
    )


# --- the saved choice -------------------------------------------------------


def test_without_a_saved_choice_the_default_is_qwen4():
    """Owner, 2026-12-08, after the 500-question benchmark; 27B is still a choice."""
    assert kaggle.DEFAULT_MODEL == QWEN4
    assert kaggle_choice.read_choice() == QWEN4
    assert provider()._preferred_model == QWEN4


def test_a_saved_choice_is_read_back_and_kept_private(tmp_path):
    path = tmp_path / "choice.json"
    kaggle_choice.save_choice(QWEN4, path)
    assert kaggle_choice.read_choice(path) == QWEN4
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("model", [kaggle.MODEL, "someone/else", ""])
def test_only_a_dashboard_model_can_be_saved(tmp_path, model):
    with pytest.raises(LLMError):
        kaggle_choice.save_choice(model, tmp_path / "choice.json")


@pytest.mark.parametrize("content", ["not json", '{"model": "someone/else"}', '{"model": 4}'])
def test_an_unreadable_choice_is_the_default(tmp_path, content):
    path = tmp_path / "choice.json"
    path.write_text(content)
    assert kaggle_choice.read_choice(path) == kaggle.DEFAULT_MODEL


# --- the provider answers with the chosen model only ------------------------


async def test_chosen_qwen4_answers_when_its_helper_is_ready(monkeypatch):
    kaggle_choice.save_choice(QWEN4)
    chosen = provider()
    monkeypatch.setattr(chosen, "_exchange", AsyncMock(return_value={"helpers": [report(QWEN4)]}))
    status = await chosen.health()
    assert status.state == "ready" and status.model == chosen.model == QWEN4
    assert status.context_tokens == 131072 and status.agent_slots == 1
    assert status.helper_revision == helper4_module.HELPER_REVISION
    assert kaggle.MODEL_LABELS[QWEN4] in status.detail


@pytest.mark.parametrize(("chosen", "loaded"), [(QWEN4, QWEN27), (QWEN27, QWEN4)])
async def test_the_other_loaded_model_is_never_used(monkeypatch, chosen, loaded):
    kaggle_choice.save_choice(chosen)
    selected = provider()
    exchange = AsyncMock(return_value={"helpers": [report(loaded)]})
    monkeypatch.setattr(selected, "_exchange", exchange)
    status = await selected.health()
    assert status.state == "model_not_ready" and status.model is None
    assert kaggle.MODEL_LABELS[chosen] in status.detail
    with pytest.raises(LLMError, match="never switches"):
        await selected.complete("PRIVATE SYSTEM", "PRIVATE USER")
    assert all("PRIVATE" not in call.args[0] for call in exchange.call_args_list)


@pytest.mark.parametrize(
    "changes",
    [
        {"engram_sha256": "wrong"},
        {"engram_sha256": None},
        {"model_sha256": kaggle.QWEN38_SHA256},
        {"context_tokens": 4096},
        {"gpu_count": 1},
        {"thinking": True},
        {"agent_slots": 0},
    ],
)
async def test_unpinned_qwen4_never_receives_a_prompt(monkeypatch, changes):
    selected = provider(QWEN4)
    exchange = AsyncMock(return_value={"helpers": [report(QWEN4, **changes)]})
    monkeypatch.setattr(selected, "_exchange", exchange)
    with pytest.raises(LLMError):
        await selected.complete("PRIVATE SYSTEM", "PRIVATE USER")
    assert all("PRIVATE" not in call.args[0] for call in exchange.call_args_list)


async def test_qwen4_uses_the_queue_and_labels_the_answer(monkeypatch):
    selected = provider(QWEN4)
    calls = []

    async def exchange(expression, **kwargs):
        calls.append(expression)
        if "jobrunner_health" in expression:
            return {"helpers": [report(QWEN4)]}
        return {"model": QWEN4, "status": "ok", "text": "answer", "prompt_tokens": 9}

    monkeypatch.setattr(selected, "_exchange", exchange)
    assert await selected.complete("system", "user") == "answer"
    assert calls[1].startswith("jobrunner_qwen4_complete.submit(")
    assert selected.last_usage == {"prompt_tokens": 9}


# --- setup: stage, release the other model, start, save the choice ----------


@pytest.fixture
def saved_file(tmp_path):
    path = tmp_path / "storage" / "kaggle-connection.json"
    save_connection(kaggle.Connection(server_url=SecretStr(SERVER), kernel_id=SAVED), path)
    return path


def fake_kernel(monkeypatch, session, *, fail: str | None = None):
    """Kernels: {"qwen38_model", "qwen4_model", "helper27", "helper4", "busy_model"}."""
    events: list[str] = []

    async def probe(connection):
        k = session.state[connection.kernel_id]
        server = any(v.get("qwen4_model") for v in session.state.values())
        return {
            "model": False,
            "helper": bool(k.get("helper27") or k.get("helper4")),
            "qwen38_model": bool(k.get("qwen38_model")),
            "qwen4_model": server,
            "model_busy": bool(k.get("busy_model")),
        }

    class Provider:
        def __init__(self, *, connection, model=None):
            self.connection, self.model = connection, model

        async def health(self):
            k = session.state[self.connection.kernel_id]
            server = any(v.get("qwen4_model") for v in session.state.values())
            ready = (
                k.get("helper4") and server
                if self.model == QWEN4
                else k.get("helper27") and k.get("qwen38_model")
            )
            return SimpleNamespace(
                state="ready" if ready else "model_not_ready",
                model=self.model if ready else None,
                detail="Ready" if ready else "Not ready",
                agent_slots=(qwen4_slots(k) if self.model == QWEN4 else 3) if ready else 0,
                helper_revision=(
                    helper4_module.HELPER_REVISION
                    if ready and self.model == QWEN4 and k.get("helper4") is True
                    else 0
                    if k.get("helper4") == "old-revision"
                    else None
                ),
            )

    def qwen4_slots(k) -> int:
        """This checkout's helper reports its slots; "old" is one installed before #417."""
        return 1 if k.get("helper4") == "old" else helper4_module.SERVER_SLOTS

    def gpu_free() -> bool:
        return not any(
            v.get("qwen38_model") or v.get("qwen4_model") for v in session.state.values()
        )

    async def step(connection, code, name, timeout, say):
        k = session.state[connection.kernel_id]
        if code == kaggle_qwen4.fetch_cell():
            events.append("fetch4")
            if fail == "fetch":
                raise LLMError("Downloading failed")
        elif code == kaggle_qwen4.release_27b_cell():
            events.append("release27")
            k.update(qwen38_model=False, helper27=False)
        elif code == kaggle_qwen4.release_qwen4_cell():
            events.append("release4")
            for v in session.state.values():
                v.update(qwen4_model=False, helper4=False)
        elif code == kaggle_qwen4.start_cell():
            assert gpu_free() or k.get("qwen4_model"), "27B must be released first"
            events.append("start4")
            if fail == "start":
                raise LLMError("Starting failed")
            k["qwen4_model"] = True
        elif code == kaggle_setup.qwen4_helper_cell():
            events.append("helper4")
            k["helper4"] = True
        elif "load_qwen38.py" in code:
            assert gpu_free(), "Qwen4 must be stopped first"
            events.append("load27")
            k["qwen38_model"] = True
        elif "jobrunner_qwen38_complete = install" in code:
            events.append("helper27")
            k["helper27"] = True
        else:
            pytest.fail(f"Unexpected cell for {name}")

    monkeypatch.setattr(kaggle_setup, "probe", probe)
    monkeypatch.setattr(kaggle_setup, "KaggleProvider", Provider)
    monkeypatch.setattr(kaggle_setup, "_step", step)
    return events


@pytest.fixture(autouse=True)
def synthetic_dataset(monkeypatch):
    from packages.core.config import get_settings

    monkeypatch.setattr(
        get_settings(), "kaggle_qwen27_dataset", "example-dev/qwen38-27b-q6-private/versions/1"
    )


async def load(session, saved_file, model):
    return await kaggle_setup.setup(
        session, kaggle.read_connection(saved_file), saved_file, say=lambda line: None, model=model
    )


async def test_switching_to_qwen4_stages_files_before_releasing_27b(saved_file, monkeypatch):
    session = FakeSession({SAVED: {"qwen38_model": True, "helper27": True}})
    events = fake_kernel(monkeypatch, session)
    assert await load(session, saved_file, QWEN4) == "ready"
    assert events == ["fetch4", "release27", "start4", "helper4"]
    assert kaggle_choice.read_choice() == QWEN4
    assert session.started == session.deleted == []


async def test_a_ready_qwen4_is_left_alone(saved_file, monkeypatch):
    session = FakeSession({SAVED: {"qwen4_model": True, "helper4": True}})
    events = fake_kernel(monkeypatch, session)
    assert await load(session, saved_file, QWEN4) == "ready"
    assert events == []


@pytest.mark.parametrize("old_helper", ["old", "unversioned", "old-revision"])
async def test_a_ready_qwen4_with_an_older_helper_is_started_again(
    saved_file, monkeypatch, old_helper
):
    session = FakeSession({SAVED: {"qwen4_model": True, "helper4": old_helper}})
    events = fake_kernel(monkeypatch, session)
    assert await load(session, saved_file, QWEN4) == "ready"
    assert events == ["fetch4", "start4", "helper4"]
    assert session.state[SAVED]["helper4"] is True


async def test_switching_to_27b_stops_qwen4_first(saved_file, monkeypatch):
    kaggle_choice.save_choice(QWEN4)
    session = FakeSession({SAVED: {"qwen4_model": True, "helper4": True}})
    events = fake_kernel(monkeypatch, session)
    assert await load(session, saved_file, QWEN27) == "ready"
    assert events == ["release4", "load27", "helper27"]
    assert kaggle_choice.read_choice() == QWEN27


async def test_a_ready_choice_is_reused_without_loading(saved_file, monkeypatch):
    session = FakeSession({SAVED: {"qwen4_model": True, "helper4": True}})
    events = fake_kernel(monkeypatch, session)
    assert await load(session, saved_file, QWEN4) == "ready"
    assert events == []
    assert kaggle_choice.read_choice() == QWEN4


async def test_a_server_without_the_helper_is_restarted_through_the_start_cell(
    saved_file, monkeypatch
):
    """The test server ran at 4,096; the start cell decides whether it can be reused."""
    session = FakeSession({SAVED: {"qwen4_model": True}})
    events = fake_kernel(monkeypatch, session)
    assert await load(session, saved_file, QWEN4) == "ready"
    assert events == ["fetch4", "start4", "helper4"]


async def test_a_model_answering_a_request_is_not_replaced(saved_file, monkeypatch):
    kaggle_choice.save_choice(QWEN27)
    session = FakeSession({SAVED: {"qwen38_model": True, "helper27": True, "busy_model": True}})
    events = fake_kernel(monkeypatch, session)
    with pytest.raises(kaggle_setup.SetupRefused, match="still answering"):
        await load(session, saved_file, QWEN4)
    assert events == []
    assert kaggle_choice.read_choice() == QWEN27


@pytest.mark.parametrize("fail", ["fetch", "start"])
async def test_a_failed_switch_keeps_the_saved_choice_and_link(saved_file, monkeypatch, fail):
    kaggle_choice.save_choice(QWEN27)
    session = FakeSession({SAVED: {"qwen38_model": True, "helper27": True}})
    fake_kernel(monkeypatch, session, fail=fail)
    before = saved_file.read_bytes()
    with pytest.raises(LLMError):
        await load(session, saved_file, QWEN4)
    assert kaggle_choice.read_choice() == QWEN27
    assert saved_file.read_bytes() == before


async def test_a_failed_download_leaves_27b_loaded(saved_file, monkeypatch):
    session = FakeSession({SAVED: {"qwen38_model": True, "helper27": True}})
    events = fake_kernel(monkeypatch, session, fail="fetch")
    with pytest.raises(LLMError):
        await load(session, saved_file, QWEN4)
    assert events == ["fetch4"]
    assert session.state[SAVED]["qwen38_model"]


def test_known_runtime_failures_are_shown_and_others_are_not():
    known = kaggle_qwen4.KNOWN_FAILURES[0]
    assert kaggle_setup.known_failure([f"RuntimeError: {known}"]) == known
    assert kaggle_setup.known_failure([f"RuntimeError: {SERVER}"]) is None
    assert kaggle_setup.known_failure([f"RuntimeError: {known} {SERVER}"]) is None


# --- the dashboard's API ------------------------------------------------------


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    path = tmp_path / "connection.json"
    save_connection(kaggle.Connection(server_url=SecretStr(SERVER), kernel_id=UUID(int=1)), path)
    monkeypatch.setattr(api, "connection_path", lambda: path)
    monkeypatch.setattr(
        api, "run_entry_test", AsyncMock(side_effect=TimeoutError("Synthetic timeout"))
    )
    monkeypatch.setattr(api, "_setup_task", None)
    monkeypatch.setattr(api, "_setup_status", api.SetupStatus())
    monkeypatch.setattr(api.kaggle_setup, "Session", lambda url: url)
    monkeypatch.setattr(
        api.KaggleProvider,
        "health",
        AsyncMock(return_value=kaggle.KaggleStatus(state="ready", detail="Ready")),
    )
    app = FastAPI()
    app.add_middleware(LocalhostOnlyMiddleware)
    register_error_handlers(app)
    app.include_router(api.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        yield client
    if api._setup_task is not None:
        await asyncio.wait_for(api._setup_task, timeout=5)


async def test_models_lists_both_choices_the_saved_one_and_the_default(dashboard):
    kaggle_choice.save_choice(QWEN27)
    body = (await dashboard.get("/chat/kaggle/models")).json()
    assert body["chosen"] == QWEN27
    assert body["default"] == QWEN4
    assert [row["id"] for row in body["models"]] == [QWEN4, QWEN27]
    assert [row["context_tokens"] for row in body["models"]] == [131072, 16384]
    assert body["models"][0]["label"] == kaggle.MODEL_LABELS[QWEN4]


@pytest.mark.parametrize(
    ("saved", "sent", "expected"),
    [(None, {"model": QWEN27}, QWEN27), (None, None, QWEN4), (QWEN27, None, QWEN27)],
)
async def test_setup_loads_the_requested_model(dashboard, monkeypatch, saved, sent, expected):
    """Named, then the saved choice, then the default."""
    if saved:
        kaggle_choice.save_choice(saved)
    setup = AsyncMock(return_value="ready")
    monkeypatch.setattr(api.kaggle_setup, "setup", setup)
    response = await dashboard.post("/chat/kaggle/setup", json=sent)
    assert response.status_code == 202
    await asyncio.wait_for(api._setup_task, timeout=5)
    assert setup.call_args.kwargs["model"] == expected


@pytest.mark.parametrize("model", [kaggle.MODEL, "someone/else"])
async def test_setup_refuses_a_model_the_dashboard_cannot_load(dashboard, monkeypatch, model):
    setup = AsyncMock()
    monkeypatch.setattr(api.kaggle_setup, "setup", setup)
    response = await dashboard.post("/chat/kaggle/setup", json={"model": model})
    assert response.status_code in {400, 422}
    setup.assert_not_called()


async def test_a_refusal_is_shown_and_a_failure_names_the_model(dashboard, monkeypatch):
    refusal = kaggle_setup.SetupRefused("The loaded Kaggle model is still answering a request.")
    monkeypatch.setattr(api.kaggle_setup, "setup", AsyncMock(side_effect=refusal))
    await dashboard.post("/chat/kaggle/setup", json={"model": QWEN4})
    await asyncio.wait_for(api._setup_task, timeout=5)
    assert (await dashboard.get("/chat/kaggle/setup")).json()["error"] == str(refusal)

    monkeypatch.setattr(api.kaggle_setup, "setup", AsyncMock(side_effect=RuntimeError(SERVER)))
    await dashboard.post("/chat/kaggle/setup", json={"model": QWEN4})
    await asyncio.wait_for(api._setup_task, timeout=5)
    error = (await dashboard.get("/chat/kaggle/setup")).json()["error"]
    assert "Qwen4 35B-A3B" in error and "Internet" in error
    assert "synthetic-credential" not in error


@pytest.mark.parametrize(("saved", "expected"), [(None, QWEN4), (QWEN27, QWEN27)])
async def test_setup_with_no_model_named_loads_the_saved_choice_or_the_default(
    saved_file, monkeypatch, saved, expected
):
    """`make kaggle-setup` names no model."""
    if saved:
        kaggle_choice.save_choice(saved)
    loaded = {
        QWEN4: {"qwen4_model": True, "helper4": True},
        QWEN27: {"qwen38_model": True, "helper27": True},
    }
    session = FakeSession({SAVED: loaded[expected]})
    events = fake_kernel(monkeypatch, session)
    state = await kaggle_setup.setup(
        session, kaggle.read_connection(saved_file), saved_file, say=lambda line: None
    )
    assert state == "ready"
    assert events == []
    assert kaggle_choice.read_choice() == expected
