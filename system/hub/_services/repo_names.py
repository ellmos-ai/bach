# BACH Adapter: repo_names
# SPDX-License-Identifier: MIT
"""Repository names across the move to open201miles.

These repositories move from ``ellmos-ai`` to ``open201miles``. GitHub redirects the old
address, but every check that compares a name with a live GitHub answer (API ``full_name``,
pull request URL) or with a clone's ``origin`` would refuse the other name. ``names()`` gives
the new name first and the old one as the fallback; registry keys and stored task records keep
whichever name they were written with until the registry code migrates them.
"""
from __future__ import annotations

MOVED = {
    "open201miles/mile200": "ellmos-ai/bach",
    "open201miles/201miles-adaptive-installer": "ellmos-ai/open-ocean",
    "open201miles/ocean-resources": "ellmos-ai/ocean-resources",
}


def names(repository: str) -> tuple[str, ...]:
    """New name first, then the old one; a repository outside the move has only its own name."""
    key = repository.lower()
    for new, old in MOVED.items():
        if key in (new, old):
            return (new, old)
    return (repository,)


def same(a: str, b: str) -> bool:
    """True when both ids name the same repository, before or after the move."""
    return isinstance(a, str) and isinstance(b, str) and a.lower() in names(b)
