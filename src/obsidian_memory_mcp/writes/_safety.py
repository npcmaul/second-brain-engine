"""Fail-closed secret detection and default trust frontmatter helpers for writes."""

from __future__ import annotations

import re

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws_access_key", re.compile(r"(?<![A-Za-z0-9_])AKIA[0-9A-Z]{16}(?![A-Za-z0-9_])")),
    (
        "github_classic_pat",
        re.compile(r"(?<![A-Za-z0-9_])ghp_[A-Za-z0-9]{36}(?![A-Za-z0-9_])"),
    ),
    (
        "github_fine_grained_pat",
        re.compile(r"(?<![A-Za-z0-9_])github_pat_[A-Za-z0-9_]{20,}"),
    ),
    (
        "api_secret_key",
        re.compile(
            r"(?<![A-Za-z0-9_])sk-(?:proj-|ant-api[0-9]*-)?[A-Za-z0-9_-]{20,}"
        ),
    ),
    ("google_api_key", re.compile(r"(?<![A-Za-z0-9_])AIza[0-9A-Za-z_-]{35}")),
    (
        "private_key_pem",
        re.compile(
            r"-----BEGIN (?:(?:RSA|OPENSSH|EC|DSA|ENCRYPTED) )?PRIVATE KEY-----"
        ),
    ),
)

_FRONTMATTER_RE = re.compile(r"\A(---\r?\n)(.*?)(\r?\n---\r?(?:\n|\Z))", re.DOTALL)
_TRUST_KEY_RE = re.compile(r"(?m)^trust\s*:")


def detect_secret_shape(content: str) -> str | None:
    """Return the matched secret category name if content matches a known secret shape."""
    for kind, pattern in _SECRET_PATTERNS:
        if pattern.search(content):
            return kind
    return None


def ensure_unreviewed_trust_default(content: str) -> str:
    """Ensure YAML frontmatter on created notes includes `trust: unreviewed` by default.

    Notes without YAML frontmatter (plain text or empty) and notes that already
    declare a top-level `trust:` field are returned unchanged.
    """
    match = _FRONTMATTER_RE.match(content)
    if match is None:
        return content

    opener, body, closer = match.group(1), match.group(2), match.group(3)
    if _TRUST_KEY_RE.search(body):
        return content

    newline = "\r\n" if "\r\n" in opener else "\n"
    suffix = content[match.end() :]
    if body:
        updated_body = f"{body}{newline}trust: unreviewed"
    else:
        updated_body = "trust: unreviewed"
    return f"{opener}{updated_body}{closer}{suffix}"
