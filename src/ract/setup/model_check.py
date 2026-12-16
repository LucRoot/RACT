"""Setup's check of the model id: a provider that does not know it.

LR:: A new user who picked a cloud preset could hit a model id the provider
no longer serves and see only a raw HTTP error. This module words that case
in plain terms and, once, asks the provider's model list for the nearest id.
It never changes the model by itself: a person confirms, or nothing changes.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

NEXT_STEP = "run `ract setup --reconfigure` or edit `model:` in ract.yaml"

_STATUS = re.compile(r"HTTP (\d{3})")
_MARKERS = re.compile(r"model_not_found|not_found_error", re.I)
_MISSING = re.compile(
    r"does not exist|not found|unknown model|no such model|not supported", re.I
)


def _plain(text: str) -> str:
    from ract.session_events import safe_text

    return safe_text(text)


def unknown_model_message(model: str) -> str:
    return f"the provider does not know the model `{_plain(model)}`"


def is_unknown_model(error: str, model: str) -> bool:
    """True when *error* says the provider has no model called *model*.

    A 404 with a model_not_found or not_found_error code, or one that names
    the model as missing, or a 400 that names the model.
    """
    found = _STATUS.search(error)
    if found is None:
        return False
    status = int(found.group(1))
    if status == 404:
        return bool(_MARKERS.search(error)) or bool(
            model and model in error and _MISSING.search(error)
        )
    if status == 400:
        return bool(model) and model in error
    return False


def nearest_id(model: str, ids: list[str]) -> str | None:
    """The listed id most like *model*, or None when the list is empty."""
    if not ids:
        return None
    ranked = sorted(
        ids,
        key=lambda one: -difflib.SequenceMatcher(None, model, one).ratio(),
    )
    return ranked[0]


def list_ids(settings: dict[str, Any]) -> list[str] | None:
    """The model ids the provider lists (one ``GET <url>/models``), or None.

    Reuses the capability probe's request. A failure of any kind gives None:
    this is an offer, and setup goes on without it.
    """
    from ract.providers.capability_probe import read_models_listing
    from ract.providers.openai_provider import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider(dict(settings, max_retries=1))
    try:
        listing = read_models_listing(provider)
    except Exception as exc:  # noqa: BLE001 - an offer, never a failure
        print(f"[setup] model list not read: {type(exc).__name__}", flush=True)
        return None
    finally:
        provider.close()
    entries = listing.get("data") if isinstance(listing, dict) else None
    ids = [
        entry["id"]
        for entry in entries or []
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]
    return ids or None
