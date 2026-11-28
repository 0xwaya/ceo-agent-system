"""Wayalabs session identity.

A session starts with Wayalabs as the principal. The wake-up mission is the
studio identity in session_identity.txt, not a client-company scenario.
Specialist names are owner labels for roles that already exist in the graph.
Nothing here dispatches those roles.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

PRINCIPAL = "wayalabs"
_IDENTITY_PATH = Path(__file__).with_name("session_identity.txt")


def _load_session_identity() -> str:
    """Load the studio identity returned on wake-up. No other text is added."""
    text = _IDENTITY_PATH.read_text(encoding="utf-8")
    if text.endswith("\n"):
        text = text[:-1]
    if not text:
        raise ValueError("Wayalabs session identity is missing")
    return text


MISSION = _load_session_identity()

# Owner labels only. Values name existing graph roles and the artifact/test
# surfaces. This package does not import or run them.
SPECIALISTS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "research_lead": ("researcher",),
        "builder": ("engineer", "software_eng"),
        "reviewer": ("security", "cfo"),
        "docs_qa": ("artifacts", "tests"),
    }
)


@dataclass(frozen=True)
class Session:
    """One wake-up. The principal is Wayalabs and there is no client company."""

    principal: str
    mission: str
    scenario_kind: str
    specialists: Mapping[str, tuple[str, ...]]
    client_company: str | None = None

    @property
    def is_client_company(self) -> bool:
        return self.client_company is not None


def wake_up() -> Session:
    """Open a session whose principal is Wayalabs."""
    return Session(
        principal=PRINCIPAL,
        mission=MISSION,
        scenario_kind="wayalabs",
        specialists=SPECIALISTS,
        client_company=None,
    )


def require_owner(owner: str) -> str:
    """Reject anything that is not one of the four specialist labels."""
    if owner not in SPECIALISTS:
        raise ValueError("Owner must be a Wayalabs specialist label")
    return owner


def require_principal(principal: str) -> str:
    """Tasks belong to Wayalabs. A client company is not a principal here."""
    if principal != PRINCIPAL:
        raise ValueError("The principal is Wayalabs, not a client company")
    return principal
