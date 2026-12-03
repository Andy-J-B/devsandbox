"""Parse git remote URLs into provider coordinates.

Remote URLs are project-spec input and therefore untrusted.  Parsing is
deliberately conservative: only well-formed ``http(s)``/``ssh``/``git`` URLs and
``git@host:path`` scp-style URLs are accepted, path segments must be plain, and
provider detection only recognises GitHub/GitLab hosts.  Self-hosted instances
must be configured explicitly; an unknown host never receives a token.
"""

from __future__ import annotations

import re
from typing import Literal, cast
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel

ProviderKind = Literal["github", "gitlab"]

_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?(?P<host>[^:/\s]+):(?P<path>[^\s]+)$")
_ALLOWED_SCHEMES = {"http", "https", "ssh", "git"}


class RemoteRepository(BaseModel):
    """A parsed remote repository (host plus its slash-separated path)."""

    host: str
    path: str
    port: int | None = None

    @property
    def owner(self) -> str:
        """Return the first path segment (GitHub owner or GitLab namespace root)."""
        return self.path.split("/", 1)[0]

    @property
    def host_with_port(self) -> str:
        """Return the host with an explicit non-default port when present."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port is None else f"{host}:{self.port}"


def parse_remote_url(url: str | None) -> RemoteRepository | None:
    """Parse ``url`` into a :class:`RemoteRepository`, or ``None`` if unsafe/invalid."""
    if not url:
        return None
    value = url.strip()
    if not value or any(character.isspace() for character in value):
        return None

    host: str | None = None
    port: int | None = None
    raw_path: str | None = None
    if "://" in value:
        parts = urlsplit(value)
        if parts.scheme not in _ALLOWED_SCHEMES:
            return None
        if not parts.hostname:
            return None
        if parts.password or (parts.scheme in {"http", "https"} and parts.username):
            # Credentials belong in the host secret store, never in a spec URL
            # that may be persisted or shown in a report.  SSH URLs normally
            # carry the standard ``git@`` user, which is not a credential.
            return None
        host = parts.hostname.lower()
        try:
            port = parts.port
        except ValueError:
            return None
        raw_path = parts.path
    else:
        match = _SCP_RE.match(value)
        if match is None:
            return None
        host = match.group("host").lower()
        raw_path = match.group("path")

    path = unquote(raw_path or "").strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    segments = path.split("/")
    if not segments or any(segment in {"", ".", ".."} for segment in segments):
        return None
    return RemoteRepository(host=host, path="/".join(segments), port=port)


def detect_provider(configured: str, host: str) -> ProviderKind | None:
    """Resolve the configured provider, detecting only official cloud hosts.

    Self-hosted GitHub Enterprise and GitLab instances must set
    ``pull_requests.provider`` explicitly; auto-detection never guesses from a
    substring, so a hostile remote host cannot receive the operator's token.
    """
    if configured in {"github", "gitlab"}:
        return cast(ProviderKind, configured)
    if host == "github.com" or host.endswith(".github.com"):
        return "github"
    if host == "gitlab.com" or host.endswith(".gitlab.com"):
        return "gitlab"
    return None


def default_api_base(provider: ProviderKind, remote: RemoteRepository) -> str | None:
    """Return the cloud API root, or ``None`` for a self-hosted remote.

    A project spec controls ``repo.url``, so deriving an API host from an
    arbitrary remote would let a hostile spec receive the operator's PR token.
    Self-hosted instances must set ``pull_requests.api_base`` explicitly.
    """
    if provider == "github" and _is_official(remote.host, "github.com"):
        return "https://api.github.com"
    if provider == "gitlab" and _is_official(remote.host, "gitlab.com"):
        return "https://gitlab.com/api/v4"
    return None


def _is_official(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")
