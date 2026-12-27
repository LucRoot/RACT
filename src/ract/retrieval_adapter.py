from __future__ import annotations


"""Retrieval adapters for RACT.

Frontier agentic tools can search the web or a codebase before planning. RACT's
retrieval adapter interface makes that portable: one interface, multiple backends
(web search, local embedding index, keyword search).

Example::

    from pathlib import Path
    from ract.retrieval_adapter import KeywordRetrievalAdapter

    adapter = KeywordRetrievalAdapter(Path("."))
    adapter.index()
    hits = adapter.keyword_search("retrieval", k=3)
    # hits == [{"path": "src/ract/retrieval_adapter.py", "score": 42.0}, ...]

LR:: The default local adapter ranks files by keyword density. Files that match
more query terms are considered more relevant.
"""

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ract import egress_ledger, egress_scan, redaction
from ract.rooted import Rooted
from ract.workspace_path import is_never_sent


@dataclass(frozen=True)
class RetrievalResult:
    """A single retrieved chunk."""

    source: str
    content: str
    score: float


class RetrievalAdapter(ABC):
    """Base class for retrieval backends."""

    @abstractmethod
    def search(self, query: str, top_k: int = 5) -> Rooted[list[RetrievalResult]]:
        """Return the top-k results for *query*."""
        ...


class KeywordRetrievalAdapter(RetrievalAdapter):
    """Search project files by keyword density.

    This is the fallback adapter: no external API, no heavy model. It is useful
    for finding relevant files when the project is small or when the user has not
    configured an embedding index.

    In addition to the abstract ``search`` interface, this adapter exposes a
    low-friction inverted-index API: call ``index()`` once, then ``keyword_search()``
    repeatedly. The index is kept in memory and can be rebuilt with ``index()``.

    Example::

        from ract.retrieval_adapter import KeywordRetrievalAdapter

        adapter = KeywordRetrievalAdapter("src")
        adapter.index()
        results = adapter.keyword_search("router", k=5)
        for result in results:
            print(result["path"], result["score"])
    """

    def __init__(
        self,
        project_dir: Path | str,
        extensions: tuple[str, ...] = (".py", ".md", ".txt", ".json", ".yaml", ".yml"),
        exclude_dirs: set[str] | None = None,
    ) -> None:
        self.project_dir = Path(project_dir)
        self.extensions = extensions
        self.exclude_dirs: set[str] = exclude_dirs or {"__pycache__", ".git", "tests"}
        self._inverted_index: dict[str, list[tuple[str, int]]] = {}
        self._indexed = False

    @staticmethod
    def _tokenize(text: str) -> list[str]:
        """Split text into lowercase alphanumeric tokens."""
        return [t.lower() for t in re.findall(r"[A-Za-z0-9]+", text)]

    def _py_files(self) -> list[Path]:
        """Return ``*.py`` files under the project directory, excluding skips."""
        # verify.held_out: a held-out check is never given to a model.
        return self._listed((".py",), set(self.exclude_dirs))

    def index(self) -> None:
        """Build an in-memory inverted index over ``*.py`` files.

        The index maps each token to a list of ``(relative_path, count)`` pairs.
        Call ``keyword_search()`` to query it.
        """
        counts: dict[str, dict[str, int]] = {}
        for path in self._py_files():
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            rel = str(path.relative_to(self.project_dir)).replace("\\", "/")
            for token in self._tokenize(content):
                counts.setdefault(token, {}).setdefault(rel, 0)
                counts[token][rel] += 1
        self._inverted_index = {
            token: sorted(paths.items()) for token, paths in counts.items()
        }
        self._indexed = True

    def keyword_search(self, query: str, k: int = 5) -> list[dict[str, Any]]:
        """Return the top-k Python files by summed term frequency.

        Result items are ``{"path": str, "score": float}`` sorted descending by
        score. An empty query returns an empty list.
        """
        if not query.strip():
            return []
        if not self._indexed:
            self.index()
        query_tokens = self._tokenize(query)
        scores: dict[str, float] = {}
        for token in query_tokens:
            for rel, count in self._inverted_index.get(token, []):
                scores[rel] = scores.get(rel, 0.0) + float(count)
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        return [{"path": rel, "score": score} for rel, score in ranked[:k]]

    def _listed(self, suffixes: tuple[str, ...], skip_dirs: set[str]) -> list[Path]:
        """Project files with one of *suffixes* that may be shown to a model.

        Listed by ``tree_snapshot.readable_files``, as the request context is:
        git lists them in a repository (a git-ignored file is never offered),
        links are not followed and nothing ``SECRET_RULE`` names is listed.
        Then everything the S-018 rule keeps out of model requests (.git/ and
        .ract/ in any letter case, secret-shaped names, ract.yaml), held-out
        checks and folders named in *skip_dirs* (any letter case) are dropped.
        """
        from ract import held_out, tree_snapshot

        try:
            held = held_out.resolved(
                held_out.paths_for(self.project_dir), self.project_dir
            )
        except held_out.HeldOutConfigError as exc:
            # Unsure which files are held out: no file is offered.
            print(f"[retrieval] no files: {exc}", flush=True)
            return []
        listed, note = tree_snapshot.readable_files(self.project_dir, skip_dirs)
        if note is not None:
            print(f"[retrieval] {note}", flush=True)
        skip = {name.casefold() for name in skip_dirs}
        wanted = tuple(suffix.lower() for suffix in suffixes)
        return [
            self.project_dir / rel
            for rel, _info in listed
            if rel.lower().endswith(wanted)
            and not any(part.casefold() in skip for part in rel.split("/"))
            and not is_never_sent(rel)
            and not held_out.is_held_out(rel, held)
        ]

    def _files(self) -> list[Path]:
        """Return candidate files under the project directory."""
        # Snippets of these files go into the plan prompt.
        return self._listed(tuple(self.extensions), {"__pycache__"})

    def _score(self, query: str, content: str) -> float:
        """Return a simple keyword-density score."""
        query_terms = [t.lower() for t in query.split() if len(t) > 2]
        if not query_terms:
            return 0.0
        content_lower = content.lower()
        hits = sum(content_lower.count(term) for term in query_terms)
        word_count = max(len(re.findall(r"\w+", content)), 1)
        density = hits / word_count
        return density

    def search(self, query: str, top_k: int = 5) -> Rooted[list[RetrievalResult]]:
        """Return the top-k matching file snippets."""
        scored: list[tuple[float, Path, str]] = []
        for path in self._files():
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            score = self._score(query, content)
            if score > 0:
                scored.append((score, path, content))
        scored.sort(key=lambda x: x[0], reverse=True)
        results = [
            RetrievalResult(
                source=str(path.relative_to(self.project_dir)),
                content=content[:2000],
                score=score,
            )
            for score, path, content in scored[:top_k]
        ]
        return Rooted(
            value=results,
            assumption="Keyword retrieval ranks project files by query relevance.",
            confidence=0.8 if results else 0.3,
            provenance=["retrieval_adapter.keyword"],
        )


class WebSearchAdapter(RetrievalAdapter):
    """Web-search retrieval backend for RACT.

    Calls a configurable search API endpoint and normalizes the response into
    `RetrievalResult` objects. Works out of the box with Serper, Brave, Bing,
    and any API that returns a JSON list of results with title/link/snippet
    fields.

    Example::

        from ract.retrieval_adapter import WebSearchAdapter

        adapter = WebSearchAdapter(api_key="$SERPER_KEY")
        rooted = adapter.search("latest FastAPI patterns", top_k=5)
        if rooted.is_ok():
            for result in rooted.unwrap():
                print(result.source, result.content[:200])

    LR:: The adapter is intentionally provider-agnostic. RACT users bring their
    own search API key; the tool does not ship with bundled credentials.
    """

    def __init__(
        self,
        api_key: str | None = None,
        endpoint: str | None = None,
        query_param: str = "q",
        method: str = "post",
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key
        if api_key and not api_key.startswith("$"):
            # V7-05 (G-196): a resolved search key is masked like a provider key;
            # "$NAME" is a reference to a variable, not a key.
            redaction.register_known(api_key)
        self.endpoint = endpoint or "https://google.serper.dev/search"
        self.query_param = query_param
        self.method = method.lower()
        self.headers = headers or {}
        self.timeout = timeout

    def _request_payload(self, query: str) -> dict[str, Any]:
        """Build the request body/query parameters for the search API."""
        payload: dict[str, Any] = {self.query_param: query}
        if self.api_key and "x-api-key" not in {k.lower() for k in self.headers}:
            # Serper uses x-api-key; Brave uses X-Subscription-Token.
            if "brave" in self.endpoint.lower():
                self.headers["X-Subscription-Token"] = self.api_key
            else:
                self.headers["X-API-Key"] = self.api_key
        return payload

    def _parse_results(self, data: dict[str, Any]) -> list[RetrievalResult]:
        """Normalize common search API response shapes."""
        candidates: list[dict[str, Any]] = []

        # Serper.dev shape.
        if "organic" in data and isinstance(data["organic"], list):
            candidates = data["organic"]
        # Brave shape.
        elif isinstance(data.get("web"), dict) and isinstance(
            data["web"].get("results"), list
        ):
            candidates = data["web"]["results"]
        # Generic shapes.
        elif isinstance(data.get("results"), list):
            candidates = data["results"]
        elif isinstance(data.get("data"), list):
            candidates = data["data"]
        elif isinstance(data.get("items"), list):
            candidates = data["items"]
        elif isinstance(data.get("webPages"), dict) and isinstance(
            data["webPages"].get("value"), list
        ):
            candidates = data["webPages"]["value"]
        else:
            # Last resort: any top-level list of dicts.
            for value in data.values():
                if isinstance(value, list) and value and isinstance(value[0], dict):
                    candidates = value
                    break

        results: list[RetrievalResult] = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            title = self._first_key(item, ["title", "name", "headline"])
            url = self._first_key(item, ["link", "url", "href", "url_permalink"])
            snippet = self._first_key(
                item, ["snippet", "description", "summary", "body", "content"]
            )
            if not (title or snippet):
                continue
            text = f"{title or ''}\n{url or ''}\n{snippet or ''}".strip()
            results.append(
                RetrievalResult(
                    source=url or "web",
                    content=text,
                    score=0.0,
                )
            )
        return results

    @staticmethod
    def _first_key(data: dict[str, Any], keys: list[str]) -> str:
        """Return the first present string value for any of *keys*."""
        for key in keys:
            value = data.get(key)
            if isinstance(value, str):
                return value
        return ""

    def search(self, query: str, top_k: int = 5) -> Rooted[list[RetrievalResult]]:
        """Search the web and return normalized snippets."""
        if not self.api_key:
            return Rooted(
                value=None,
                assumption="Web search adapter is configured with an API key.",
                confidence=0.0,
                provenance=["retrieval_adapter.web"],
                error="Web search adapter requires an api_key. Configure retrieval.api_key in ract.yaml.",
            )

        try:
            import httpx
        except ImportError as exc:  # pragma: no cover
            return Rooted(
                value=None,
                assumption="httpx is installed.",
                confidence=0.0,
                provenance=["retrieval_adapter.web"],
                error=f"httpx is required for web search: {exc}",
            )

        # S-022: the query goes to an outside search service; redact first.
        query, redacted = egress_scan.scan_text(query)
        egress_scan.notify(redacted, "the web search endpoint")
        payload = self._request_payload(query)
        try:
            with egress_ledger.client("web_search", timeout=self.timeout) as client:
                if self.method == "get":
                    response = client.get(
                        self.endpoint, params=payload, headers=self.headers
                    )
                else:
                    response = client.post(
                        self.endpoint, json=payload, headers=self.headers
                    )
            # V7-R09: the reply (results or an error body) is external content.
            from urllib.parse import urlsplit

            from ract import external_content

            external_content.note(
                "search result", urlsplit(self.endpoint).hostname or "the search API"
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            return Rooted(
                value=None,
                assumption="Search API returns a successful status.",
                confidence=0.0,
                provenance=["retrieval_adapter.web"],
                error=f"Search API returned {exc.response.status_code}: "
                f"{redaction.body(exc.response.text)}",
            )
        except httpx.RequestError as exc:
            return Rooted(
                value=None,
                assumption="Search API is reachable.",
                confidence=0.0,
                provenance=["retrieval_adapter.web"],
                error=f"Search API request failed: {exc}",
            )
        except Exception as exc:  # noqa: BLE001
            return Rooted(
                value=None,
                assumption="Search API response is valid JSON.",
                confidence=0.0,
                provenance=["retrieval_adapter.web"],
                error=f"Failed to call search API: {exc}",
            )

        results = self._parse_results(data)[:top_k]
        return Rooted(
            value=results,
            assumption="Search API returns relevant results for the query.",
            confidence=0.8 if results else 0.2,
            provenance=["retrieval_adapter.web", self.endpoint],
        )


# RACT v0.7.1 - Evidence and Replay
