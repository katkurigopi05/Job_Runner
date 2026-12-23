"""Read the system-design prompt bank."""

from pathlib import Path

from pydantic import TypeAdapter

from packages.interview.coding.contracts import DesignPrompt

DESIGN_PROMPTS_PATH = Path(__file__).resolve().parents[3] / "seeds" / "design_prompts.json"
_PROMPTS = TypeAdapter(list[DesignPrompt])


def load_design_prompts() -> list[DesignPrompt]:
    try:
        content = DESIGN_PROMPTS_PATH.read_bytes()
    except FileNotFoundError:
        return []
    return _PROMPTS.validate_json(content)
