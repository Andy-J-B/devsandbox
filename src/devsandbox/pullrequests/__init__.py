"""Policy-gated pull/merge request creation for GitHub and GitLab."""

from .interfaces import PullRequestManager, PullRequestResult, PullRequestSpec, SecretResolver
from .remote import RemoteRepository, parse_remote_url
from .service import PullRequestService

__all__ = [
    "PullRequestManager",
    "PullRequestResult",
    "PullRequestService",
    "PullRequestSpec",
    "RemoteRepository",
    "SecretResolver",
    "parse_remote_url",
]
