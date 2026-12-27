from __future__ import annotations

import random
import re

_SPINTAX_PATTERN = re.compile(r"\{([^{}]+)\}")


def resolve_spintax(text: str) -> str:
    """
    يفك صيغة Spintax حتى لو كانت متداخلة، مثل:
    "{أهلاً|مرحباً} بكم في {قناتنا|جروبنا}"
    """
    if not text or "{" not in text or "}" not in text:
        return text

    result = text
    # نكرر حتى تختفي الأقواس المتداخلة (بحد أقصى 10 مستويات أمان)
    for _ in range(10):
        match = _SPINTAX_PATTERN.search(result)
        if not match:
            break
        def _pick(m: re.Match[str]) -> str:
            options = m.group(1).split("|")
            return random.choice(options) if options else ""
        result = _SPINTAX_PATTERN.sub(_pick, result)
    return result
