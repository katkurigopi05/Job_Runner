"""Reduce an Excalidraw scene to plain text for an AI review of a whiteboard.

What survives: each shape's kind and its label, free-standing text, and which
shapes the arrows and lines connect (with an arrow's own label). What never
does: images and their `files` data, freehand strokes, coordinates, colours
and every other property. The result is capped in size, cut at a line's end.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: The most characters of board text sent with one review.
MAX_SCENE_TEXT_CHARS = 6_000
#: The most characters kept from one label.
MAX_LABEL_CHARS = 200
#: The most elements read from one scene; the rest are ignored.
MAX_SCENE_ELEMENTS = 2_000

CONNECTOR_TYPES = frozenset({"arrow", "line"})
#: The only element types rendered. Anything else (images, freehand strokes,
#: embeds, unknown strings, non-string values) is skipped unread.
RENDERED_TYPES = frozenset({"rectangle", "ellipse", "diamond", "frame", "text", *CONNECTOR_TYPES})
EMPTY_BOARD = "(the board is empty)"


def _clean(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if len(text) > MAX_LABEL_CHARS:
        return text[: MAX_LABEL_CHARS - 1].rstrip() + "…"
    return text


def _is_rendered_type(kind: object) -> bool:
    return isinstance(kind, str) and kind in RENDERED_TYPES


def _live_elements(scene: Mapping[str, Any]) -> list[dict[str, Any]]:
    elements = scene.get("elements")
    if not isinstance(elements, list):
        return []
    return [
        element
        for element in elements[:MAX_SCENE_ELEMENTS]
        if isinstance(element, dict)
        and not element.get("isDeleted")
        and _is_rendered_type(element.get("type"))
    ]


def _labels(elements: list[dict[str, Any]]) -> tuple[dict[str, str], list[str]]:
    """Labels by container id, and the text that sits on the board alone."""
    labels: dict[str, str] = {}
    loose: list[str] = []
    for element in elements:
        if element.get("type") != "text":
            continue
        text = _clean(element.get("text"))
        if not text:
            continue
        container = element.get("containerId")
        if isinstance(container, str) and container:
            labels[container] = text
        else:
            loose.append(text)
    return labels, loose


def _bound_id(binding: object) -> str | None:
    if isinstance(binding, dict):
        target = binding.get("elementId")
        if isinstance(target, str) and target:
            return target
    return None


def _shape_names(elements: list[dict[str, Any]], labels: dict[str, str]) -> dict[str, str]:
    names: dict[str, str] = {}
    unlabeled = 0
    for element in elements:
        kind = element.get("type")
        element_id = element.get("id")
        if kind in CONNECTOR_TYPES or kind == "text" or not isinstance(element_id, str):
            continue
        label = labels.get(element_id)
        if label:
            names[element_id] = f'{kind} "{label}"'
        else:
            unlabeled += 1
            names[element_id] = f"unlabeled {kind} #{unlabeled}"
    return names


def _connections(
    elements: list[dict[str, Any]], names: dict[str, str], labels: dict[str, str]
) -> list[str]:
    lines: list[str] = []
    for element in elements:
        if element.get("type") not in CONNECTOR_TYPES:
            continue
        start = _bound_id(element.get("startBinding"))
        end = _bound_id(element.get("endBinding"))
        label = labels.get(str(element.get("id")), "")
        if start is None and end is None and not label:
            continue
        arrow = "->" if element.get("type") == "arrow" else "--"
        line = (
            f"- {names.get(start or '', '(nothing)')} {arrow} {names.get(end or '', '(nothing)')}"
        )
        lines.append(f'{line}: "{label}"' if label else line)
    return lines


def _notice(dropped: int) -> str:
    return f"[{dropped} more lines not sent]"


def _capped(lines: list[str]) -> str:
    """The lines, cut so the text and any truncation notice fit the budget."""
    whole = "\n".join(lines)
    if len(whole) <= MAX_SCENE_TEXT_CHARS:
        return whole
    # Room for the longest notice this scene could need, and its newline.
    budget = MAX_SCENE_TEXT_CHARS - len(_notice(len(lines))) - 1
    kept: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > budget:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join([*kept, _notice(len(lines) - len(kept))])


def scene_to_text(scene: Mapping[str, Any]) -> str:
    """The board as text: shapes, loose text and connections. Never an image."""
    elements = _live_elements(scene)
    labels, loose = _labels(elements)
    names = _shape_names(elements, labels)
    connections = _connections(elements, names, labels)
    lines: list[str] = []
    if names:
        lines += ["Shapes:", *(f"- {name}" for name in names.values())]
    if loose:
        lines += ["Text on the board:", *(f'- "{text}"' for text in loose)]
    if connections:
        lines += ["Connections:", *connections]
    return _capped(lines) if lines else EMPTY_BOARD


def scene_labels(scene: Mapping[str, Any]) -> list[str]:
    """Every label `scene_to_text` exports, in its order, before formatting.

    §2.2 reads these one by one: a protected label alone ("salary_expectation")
    is a field name, and the quotes and bullets around it hide that. A label
    that is not sent (its container is missing, or the size cap cut it) is
    left out; each exported label appears in the text inside quotes.
    """
    exported = scene_to_text(scene)
    labels, loose = _labels(_live_elements(scene))
    positions = [(exported.find(f'"{text}"'), text) for text in [*labels.values(), *loose]]
    return [text for position, text in sorted(positions) if position >= 0]
