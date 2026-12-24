"""Which words a line writes as a name."""

from __future__ import annotations

import re

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9+#]*(?:[.-][A-Za-z0-9]+)*")


def written_as_names(text: str) -> tuple[str, ...]:
    """The words of `text` with a capital in them, as written. Its first word may be a verb."""
    words = [match.group(0) for match in _NAME.finditer(text)][1:]
    return tuple(dict.fromkeys(word for word in words if any(c.isupper() for c in word)))
