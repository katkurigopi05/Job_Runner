from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from packages.llm import kaggle, kaggle_setup
from packages.llm.cards import CARDS, ModelCard, load_cards
from packages.llm.provider import LLMError


def test_kaggle_model_values_are_unchanged():
    qwen4 = "unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS"
    qwen38 = "unsloth/Qwen3.8-27B-GGUF:UD-Q6_K"
    qwen3 = "unsloth/Qwen3-8B-bnb-4bit"
    assert kaggle.DEFAULT_MODEL == kaggle.QWEN4_MODEL == qwen4
    assert qwen38 == kaggle.QWEN38_MODEL
    assert qwen3 == kaggle.MODEL
    assert set(CARDS) == {qwen4, qwen38, qwen3}
    assert list(kaggle.HELPERS.items()) == [
        (qwen38, "jobrunner_qwen38_complete"),
        (qwen4, "jobrunner_qwen4_complete"),
        (qwen3, "jobrunner_complete"),
    ]
    assert {
        qwen38: "Qwen3.8 27B Q6_K",
        qwen4: "Qwen4 35B-A3B UD-IQ4_XS",
        qwen3: "Qwen3 8B 4-bit",
    } == kaggle.MODEL_LABELS
    assert (qwen4, qwen38) == kaggle.LOADABLE
    assert {qwen38: 16384, qwen4: 131072, qwen3: 4096} == kaggle.CONTEXT_TOKENS
    assert {qwen38: 1024, qwen4: 4096, qwen3: 1024} == kaggle.MAX_ANSWER_TOKENS
    assert {
        qwen38: {
            "gpu_count": 2,
            "thinking": False,
            "model_sha256": "c9c206812fbe4ac7b76a729e25928b63f2ae89d37f69da7a71c20aec763cd436",
        },
        qwen4: {
            "gpu_count": 2,
            "thinking": False,
            "model_sha256": "9ac1d6d207656af457571f7acd06896f0af1a71c40cd14ea1c99d2c1d2bd1832",
            "engram_sha256": "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4",
        },
    } == kaggle.IDENTITY
    for identity in kaggle.IDENTITY.values():
        assert type(identity["gpu_count"]) is int
        assert identity["thinking"] is False
    assert {qwen38: 2, qwen4: 1} == kaggle.MIN_AGENT_SLOTS


_FOURTH_CARD = """\
id = "example/fourth"
label = "Fourth Model"
helper = "fourth_complete"
loadable = true
order = 4
context_tokens = 8192
max_answer_tokens = 512
min_slots = 1
checks_rewrites = false

[identity]
gpu_count = 1
thinking = true
model_sha256 = "{sha}"
""".replace("{sha}", "a" * 64)


_IDENTITY = _FOURTH_CARD[_FOURTH_CARD.index("[identity]") :]
_FINGERPRINT = _IDENTITY[_IDENTITY.index("model_sha256") :]


def test_loads_fourth_card(tmp_path):
    packaged_cards = Path(kaggle.__file__).with_name("cards")
    for path in packaged_cards.glob("*.toml"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    (tmp_path / "fourth.toml").write_text(_FOURTH_CARD, encoding="utf-8")
    cards = load_cards(tmp_path)
    fourth = cards.pop("example/fourth")
    assert cards == CARDS
    assert fourth == ModelCard(
        id="example/fourth",
        label="Fourth Model",
        helper="fourth_complete",
        loadable=True,
        order=4,
        context_tokens=8192,
        max_answer_tokens=512,
        min_slots=1,
        checks_rewrites=False,
        identity={"gpu_count": 1, "thinking": True, "model_sha256": "a" * 64},
    )
    with pytest.raises(FrozenInstanceError):
        fourth.label = "Changed"


@pytest.mark.parametrize(
    ("original", "replacement", "message"),
    [
        ('id = "example/fourth"\n', "", "missing field id"),
        (_IDENTITY, "", "missing field identity"),
        ("order = 4", "order = 4\nextra = 0", "unknown field extra"),
        ("thinking = true", "extra = true", r"unknown field identity\.extra"),
        ('helper = "fourth_complete"', "helper = 4", "helper must be str"),
        ("loadable = true", "loadable = 1", "loadable must be bool"),
        ("context_tokens = 8192", "context_tokens = true", "context_tokens must be int"),
        ("gpu_count = 1", "gpu_count = true", r"identity\.gpu_count must be int"),
        ("context_tokens = 8192", "context_tokens = 0", "context_tokens must be at least 1"),
        (
            "max_answer_tokens = 512",
            "max_answer_tokens = -1",
            "max_answer_tokens must be at least 1",
        ),
        ("max_answer_tokens = 512", "max_answer_tokens = 8193", "max_answer_tokens cannot exceed"),
        ("gpu_count = 1\n", "", r"a loadable model needs identity\.gpu_count"),
        (_FINGERPRINT, "", r"a loadable model needs identity\.model_sha256"),
        (_FINGERPRINT, 'model_sha256 = ""\n', r"identity\.model_sha256 must be 64"),
        ('helper = "fourth_complete"', 'helper = ""', "helper must be a name"),
        ("min_slots = 1", "min_slots = 0", "min_slots is too low"),
    ],
)
def test_rejects_invalid_card(tmp_path, original, replacement, message):
    path = tmp_path / "invalid.toml"
    path.write_text(_FOURTH_CARD.replace(original, replacement), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"invalid\.toml: {message}"):
        load_cards(tmp_path)


def test_rejects_duplicate_id(tmp_path):
    (tmp_path / "a.toml").write_text(_FOURTH_CARD, encoding="utf-8")
    (tmp_path / "b.toml").write_text(_FOURTH_CARD, encoding="utf-8")
    with pytest.raises(ValueError, match=r"b\.toml: duplicate id 'example/fourth'"):
        load_cards(tmp_path)


def test_a_copy_icloud_made_is_not_read_as_another_model(tmp_path):
    (tmp_path / "fourth.toml").write_text(_FOURTH_CARD, encoding="utf-8")
    (tmp_path / "fourth 2.toml").write_text(_FOURTH_CARD, encoding="utf-8")
    assert list(load_cards(tmp_path)) == ["example/fourth"]


async def test_a_model_with_a_card_and_no_loader_is_refused_before_anything_stops(
    monkeypatch, tmp_path
):
    """It was loaded as the 27B, and then a kernel was deleted."""
    monkeypatch.setattr(kaggle, "LOADABLE", (*kaggle.LOADABLE, "example/fourth"))
    monkeypatch.setitem(kaggle.MODEL_LABELS, "example/fourth", "Fourth Model")

    class Untouched:
        def __getattr__(self, name):
            raise AssertionError(f"setup reached the notebook: {name}")

    with pytest.raises(LLMError, match="Fourth Model has a card and no code that loads it"):
        await kaggle_setup.setup(Untouched(), Untouched(), tmp_path / "x", model="example/fourth")
