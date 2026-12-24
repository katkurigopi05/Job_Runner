"""Load the packaged Kaggle model cards."""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType


@dataclass(frozen=True)
class ModelCard:
    id: str
    label: str
    helper: str
    loadable: bool
    order: int
    context_tokens: int
    max_answer_tokens: int
    min_slots: int
    identity: Mapping[str, object]


_CARD_FIELDS = {
    "id": str,
    "label": str,
    "helper": str,
    "loadable": bool,
    "order": int,
    "context_tokens": int,
    "max_answer_tokens": int,
    "min_slots": int,
    "identity": dict,
}
_IDENTITY_FIELDS = {
    "gpu_count": int,
    "thinking": bool,
    "model_sha256": str,
    "engram_sha256": str,
}


def _validate_fields(
    path: Path,
    values: dict[str, object],
    fields: Mapping[str, type[object]],
    *,
    prefix: str = "",
) -> None:
    for field, value in values.items():
        expected = fields.get(field)
        if expected is None:
            raise ValueError(f"{path}: unknown field {prefix}{field}")
        if type(value) is not expected:
            raise ValueError(f"{path}: {prefix}{field} must be {expected.__name__}")


def load_cards(folder: Path) -> dict[str, ModelCard]:
    cards: dict[str, ModelCard] = {}
    for path in sorted(folder.glob("*.toml")):
        if " " in path.stem:
            # iCloud's copy of a card ("qwen4-35b 2.toml"). Read as a second
            # model with the same id, it would stop the API from starting.
            continue
        try:
            with path.open("rb") as stream:
                values = tomllib.load(stream)
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        for field in _CARD_FIELDS:
            if field not in values:
                raise ValueError(f"{path}: missing field {field}")
        _validate_fields(path, values, _CARD_FIELDS)
        _validate_fields(path, values["identity"], _IDENTITY_FIELDS, prefix="identity.")
        values["identity"] = MappingProxyType(values["identity"])
        card = ModelCard(**values)
        if card.id in cards:
            raise ValueError(f"{path}: duplicate id {card.id!r}")
        if card.context_tokens < 1:
            raise ValueError(f"{path}: context_tokens must be at least 1")
        if card.max_answer_tokens < 1:
            raise ValueError(f"{path}: max_answer_tokens must be at least 1")
        if card.max_answer_tokens > card.context_tokens:
            raise ValueError(f"{path}: max_answer_tokens cannot exceed context_tokens")
        cards[card.id] = card
    return cards


CARDS = load_cards(Path(__file__).with_name("cards"))
