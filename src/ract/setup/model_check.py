"""Setup's check of the model id: a provider that does not know it.

LR:: A new user who picked a cloud preset could hit a model id the provider
no longer serves and see only a raw HTTP error. This module words that case
in plain terms and, once, asks the provider's model list for the nearest id.
It never changes the model by itself: a person confirms, or nothing changes.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any

NEXT_STEP = "run `ract setup --reconfigure` or edit `model:` in ract.yaml"

_STATUS = re.compile(r"HTTP (\d{3})")
_MARKERS = re.compile(r"model_not_found|invalid_model|not_found", re.I)
_MISSING = re.compile(r"does not exist|not found|unknown model|no such model", re.I)
# Ids of models that are not chat models; never offered as a replacement.
_NOT_CHAT = (
    "embed",
    "tts",
    "whisper",
    "image",
    "dall-e",
    "moderation",
    "audio",
    "transcribe",
)
CUTOFF = 0.6
MAX_ID = 200


def _plain(text: str) -> str:
    from ract.session_events import safe_text

    return safe_text(text)


def unknown_model_message(model: str) -> str:
    return f"the provider does not know the model `{_plain(model)}`"


def is_unknown_model(error: str, model: str) -> bool:
    """True when *error* says the provider has no model called *model*.

    A 404 or 400 that names the model and says it does not exist: an error
    code such as model_not_found, or wording such as "does not exist". The
    model must be in the text: a wrong URL path or a proxy can answer 404
    with not_found_error, and a 400 can name the model for another reason
    (a limit, an unsupported setting).
    """
    found = _STATUS.search(error)
    if found is None or int(found.group(1)) not in {400, 404}:
        return False
    if not model or model not in error:
        return False
    return bool(_MARKERS.search(error) or _MISSING.search(error))


def usable_id(one: str) -> bool:
    """True for an id that is plain text: no space, control or hidden character."""
    if not one or len(one) > MAX_ID:
        return False
    return all(not ch.isspace() and unicodedata.category(ch)[0] != "C" for ch in one)


def nearest_id(model: str, ids: list[str]) -> str | None:
    """The listed chat id most like *model*, or None when none is close enough."""
    chat = [
        one
        for one in ids
        if usable_id(one) and not any(word in one.lower() for word in _NOT_CHAT)
    ]
    close = difflib.get_close_matches(model, chat, n=1, cutoff=CUTOFF)
    return close[0] if close else None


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
