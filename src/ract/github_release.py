"""GitHub Release client for the RACT release skill."""

from __future__ import annotations


from pathlib import Path
from typing import Any


from ract import egress_ledger, egress_scan, redaction


class GitHubReleaseError(Exception):
    """Raised when a GitHub API call fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class GitHubReleaseClient:
    """Thin client for listing/creating GitHub releases and uploading assets."""

    def __init__(
        self,
        token: str,
        owner: str,
        repo: str,
        base_url: str = "https://api.github.com",
    ) -> None:
        self.token = token
        # V7-05 (G-196): the token is masked wherever text is redacted (memory only).
        redaction.register_known(token)
        self.owner = owner
        self.repo = repo
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _repo_url(self, path: str = "") -> str:
        return f"{self.base_url}/repos/{self.owner}/{self.repo}{path}"

    def list_releases(self) -> list[dict[str, Any]]:
        """Return the list of published releases for the repo."""
        with egress_ledger.client(
            "github", headers=self._headers(), timeout=30.0
        ) as client:
            response = client.get(self._repo_url("/releases"))
        if response.status_code != 200:
            raise GitHubReleaseError(
                f"Failed to list releases: {response.status_code} "
                f"{redaction.body(response.text, None)}",
                response.status_code,
            )
        return response.json()

    def create_release(
        self,
        tag: str,
        name: str,
        body: str = "",
        draft: bool = False,
        prerelease: bool = False,
        target_commitish: str | None = None,
    ) -> dict[str, Any]:
        """Create a new release and return the release dict.

        With *target_commitish*, a tag that does not exist yet is made
        on that commit instead of the default branch's tip.
        """
        # B-044: the notes go to a public page; redact before they leave.
        name, redacted_name = egress_scan.scan_text(name)
        body, redacted = egress_scan.scan_text(body)
        for kind, n in redacted_name.items():
            redacted[kind] = redacted.get(kind, 0) + n
        egress_scan.notify(redacted, "GitHub (release notes)")
        payload: dict[str, Any] = {
            "tag_name": tag,
            "name": name,
            "body": body,
            "draft": draft,
            "prerelease": prerelease,
        }
        if target_commitish:
            payload["target_commitish"] = target_commitish
        with egress_ledger.client(
            "github", headers=self._headers(), timeout=30.0
        ) as client:
            response = client.post(self._repo_url("/releases"), json=payload)
        if response.status_code not in (201, 422):
            raise GitHubReleaseError(
                f"Failed to create release: {response.status_code} "
                f"{redaction.body(response.text, None)}",
                response.status_code,
            )
        data = response.json()
        if response.status_code == 422:
            raise GitHubReleaseError(
                f"Release already exists or invalid: {data}",
                response.status_code,
            )
        return data

    def upload_asset(self, release_id: int, asset_path: str) -> dict[str, Any]:
        """Upload a file asset to an existing release."""
        path = Path(asset_path)
        if not path.is_file():
            raise GitHubReleaseError(f"Asset not found: {asset_path}")

        release = self._get_release(release_id)
        upload_url = release.get("upload_url", "")
        # upload_url looks like https://uploads.../assets{?name,label}
        if "{?name,label}" in upload_url:
            upload_url = upload_url.replace("{?name,label}", f"?name={path.name}")
        elif "?name=" not in upload_url:
            upload_url = f"{upload_url}?name={path.name}"

        data = path.read_bytes()
        try:
            found = egress_scan.target_holds_secret(data.decode("utf-8"))
        except UnicodeDecodeError:
            found = {}  # a binary asset; listed as exempt in docs/EGRESS.md
        if found:
            # A file cannot be redacted and still be the file: refuse it.
            raise GitHubReleaseError(
                f"Asset {path.name} holds secret-shaped values "
                f"({egress_scan.describe(found)}); it was not uploaded."
            )

        headers = self._headers()
        headers["Content-Type"] = "application/octet-stream"
        with egress_ledger.client("github", headers=headers, timeout=60.0) as client:
            response = client.post(upload_url, content=data)
        if response.status_code != 201:
            raise GitHubReleaseError(
                f"Failed to upload asset: {response.status_code} "
                f"{redaction.body(response.text, None)}",
                response.status_code,
            )
        return response.json()

    def tag_commit(self, tag: str) -> str | None:
        """The commit the tag names on GitHub, or None when it has no such tag.

        An annotated tag is followed to its commit (one more read). A
        reply that is not a 200 or a 404, or that does not hold a
        commit, raises GitHubReleaseError: a failed read is never taken
        to mean the tag is absent.
        """
        from urllib.parse import quote

        url = self._repo_url(f"/git/ref/tags/{quote(tag, safe='/')}")
        for _ in range(3):
            with egress_ledger.client(
                "github", headers=self._headers(), timeout=30.0
            ) as client:
                response = client.get(url)
            if response.status_code == 404 and "/git/ref/" in url:
                return None
            if response.status_code != 200:
                raise GitHubReleaseError(
                    f"Failed to read tag {tag}: {response.status_code}",
                    response.status_code,
                )
            data = response.json()
            target = data.get("object") if isinstance(data, dict) else None
            if not isinstance(target, dict):
                raise GitHubReleaseError(f"Tag {tag}: no object in the reply")
            kind, sha = target.get("type"), target.get("sha")
            if not isinstance(sha, str) or len(sha) != 40:
                raise GitHubReleaseError(f"Tag {tag}: no commit in the reply")
            if kind == "commit":
                return sha
            if kind != "tag":
                raise GitHubReleaseError(f"Tag {tag} does not name a commit")
            url = self._repo_url(f"/git/tags/{sha}")
        raise GitHubReleaseError(f"Tag {tag}: too many nested tags")

    def _get_release(self, release_id: int) -> dict[str, Any]:
        with egress_ledger.client(
            "github", headers=self._headers(), timeout=30.0
        ) as client:
            response = client.get(self._repo_url(f"/releases/{release_id}"))
        if response.status_code != 200:
            raise GitHubReleaseError(
                f"Failed to fetch release {release_id}: {response.status_code}",
                response.status_code,
            )
        return response.json()
