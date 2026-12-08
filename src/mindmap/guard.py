"""Secret guard: keeps tokens, keys and passwords out of the graph.

Every value written to the database passes through here. A value that looks
like it contains a secret is rejected outright (never redacted and stored),
and the caller records only *that* it was rejected, never the value itself.

The checks lean towards false positives: losing a keyword is cheap, storing a
credential is not.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MAX_LABEL = 120
MAX_TYPE = 40
MAX_RELATION = 60
MAX_TITLE = 200
MAX_SUMMARY = 500
MAX_URL = 2000


class Rejected(ValueError):
    """A value was refused. ``reason`` is safe to log; the value is not kept."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# Well-known credential formats. Matched anywhere in a value.
_KNOWN = [
    ("anthropic/openai key", r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{16,}"),
    ("stripe key", r"\b(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}"),
    ("github token", r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    ("gitlab token", r"\bglpat-[A-Za-z0-9_\-]{16,}"),
    ("slack token", r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),
    ("aws access key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("google api key", r"\bAIza[0-9A-Za-z_\-]{30,}"),
    ("atlassian token", r"\bATATT[A-Za-z0-9_\-=]{20,}"),
    ("npm token", r"\bnpm_[A-Za-z0-9]{30,}"),
    ("pypi token", r"\bpypi-[A-Za-z0-9_\-]{30,}"),
    ("huggingface token", r"\bhf_[A-Za-z0-9]{30,}"),
    ("sendgrid key", r"\bSG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}"),
    ("jwt", r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("bearer credential", r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9_\-\.=+/]{12,}"),
    ("azure connection string", r"(?i)\b(?:AccountKey|SharedAccessKey|SharedAccessSignature)\s*="),
    ("url with credentials", r"(?i)\b[a-z][a-z0-9+.\-]*://[^/\s:@]+:[^/\s@]+@"),
    (
        "credential assignment",
        r"(?i)\b(?:password|passwd|pwd|passphrase|client[_\-]?secret|api[_\-]?key|apikey|"
        r"access[_\-]?key|private[_\-]?key)\s*[:=]\s*\S{4,}",
    ),
    (
        "credential assignment",
        r"(?i)\b(?:token|secret|access[_\-]?token|auth[_\-]?token|refresh[_\-]?token|bearer[_\-]?token)"
        r"(?:\s*=\s*\S{4,}|\s*:\s*(?=\S*\d)\S{8,})",
    ),
]

# Hosts whose URL *paths* are themselves credentials.
_SECRET_PATH_HOSTS = re.compile(
    r"(?i)^(?:hooks\.slack\.com|discord(?:app)?\.com|outlook\.office\.com|"
    r"[a-z0-9\-]+\.webhook\.office\.com|api\.telegram\.org)$"
)
_KNOWN_RE = [(name, re.compile(rx)) for name, rx in _KNOWN]

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_TOKENISH_RE = re.compile(r"^[A-Za-z0-9+/_=\-.]+$")
_SPLIT_RE = re.compile(r"[\s,;()\[\]{}<>\"'`|]+")

# Types for which a full 40-character git SHA is an acceptable label.
COMMIT_TYPES = {"commit", "sha", "git-commit", "git commit", "changeset"}


def _entropy(s: str) -> float:
    counts = Counter(s)
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def _token_reason(word: str, *, allow_full_sha: bool = False) -> str | None:
    """Why a single whitespace-free word looks like a secret, or None."""
    w = word.strip(".:!?")
    if len(w) < 16:
        return None
    if _UUID_RE.match(w):
        # UUIDs are used as API keys by some services; never a useful keyword.
        return "uuid-like value"
    if _HEX_RE.match(w):
        if len(w) <= 12:
            return None  # short git SHA
        if len(w) == 40 and allow_full_sha:
            return None
        if len(w) >= 24:
            return "long hex string"
        return None
    if not _TOKENISH_RE.match(w):
        return None
    if len(w) < 20:
        return None
    has_digit = any(c.isdigit() for c in w)
    has_upper = any(c.isupper() for c in w)
    has_lower = any(c.islower() for c in w)
    ent = _entropy(w)
    # Mixed case + digits + high entropy: base64/base62 style tokens.
    if has_digit and has_upper and has_lower and ent >= 3.5:
        return "high-entropy token"
    # Lowercase/uppercase alnum keys with lots of digits and no word structure.
    if has_digit and "/" not in w and "." not in w:
        digit_ratio = sum(c.isdigit() for c in w) / len(w)
        if len(w) >= 24 and digit_ratio >= 0.2 and ent >= 3.8:
            return "high-entropy token"
    return None


def secret_reason(text: str, *, allow_full_sha: bool = False, entropy: bool = True) -> str | None:
    """Return why ``text`` looks like it contains a secret, or None if clean.

    ``entropy=False`` checks only the well-known credential formats.
    """
    for name, rx in _KNOWN_RE:
        if rx.search(text):
            return name
    if not entropy:
        return None
    for word in _SPLIT_RE.split(text):
        if not word:
            continue
        reason = _token_reason(word, allow_full_sha=allow_full_sha)
        if reason:
            return reason
    return None


def _clean_text(value: str | None, field: str, max_len: int, *, allow_full_sha: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise Rejected(f"{field}: not a string")
    v = " ".join(value.split())
    if not v:
        return None
    if len(v) > max_len:
        raise Rejected(f"{field}: longer than {max_len} characters")
    reason = secret_reason(v, allow_full_sha=allow_full_sha)
    if reason:
        raise Rejected(f"{field}: looks like a secret ({reason})")
    return v


def clean_label(label: str, entity_type: str | None = None) -> str:
    allow_sha = (entity_type or "").strip().lower() in COMMIT_TYPES
    v = _clean_text(label, "label", MAX_LABEL, allow_full_sha=allow_sha)
    if not v:
        raise Rejected("label: empty")
    return v


def clean_type(value: str) -> str:
    v = _clean_text(value, "type", MAX_TYPE)
    if not v:
        raise Rejected("type: empty")
    return v.lower()


def clean_relation(value: str) -> str:
    v = _clean_text(value, "relation", MAX_RELATION)
    if not v:
        raise Rejected("relation: empty")
    return v.lower()


def clean_title(value: str | None) -> str | None:
    return _clean_text(value, "title", MAX_TITLE)


def clean_summary(value: str | None) -> str | None:
    return _clean_text(value, "summary", MAX_SUMMARY)


def clean_model(value: str | None) -> str | None:
    v = _clean_text(value, "model", 80)
    if v and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@/\-\[\]]*", v):
        raise Rejected("model: unexpected characters")
    return v


# Query parameter names that commonly carry credentials or session state.
_SENSITIVE_PARAM = re.compile(
    r"(?i)^(?:.*token.*|.*secret.*|.*passw.*|.*pwd.*|.*api[_\-]?key.*|key|apikey|sig|signature|"
    r"x-amz-.*|x-goog-.*|credential.*|auth.*|code|state|session.*|sid|ticket|jwt|assertion|"
    r"se|sp|sv|sr|st|skoid|sktid|ske|sks|skv|spr|srt|ss|nonce|otp|hash)$"
)


def clean_url(url: str | None) -> str | None:
    """Return a safe version of ``url``, or raise Rejected.

    * only http(s)
    * no user:password@ in the authority
    * query parameters with sensitive names or secret-looking values are removed
    * fragments containing ``=`` (e.g. ``#access_token=...``) are removed
    """
    if url is None:
        return None
    if not isinstance(url, str):
        raise Rejected("url: not a string")
    url = url.strip()
    if not url:
        return None
    if len(url) > MAX_URL:
        raise Rejected("url: too long")
    if any(c.isspace() for c in url):
        raise Rejected("url: contains whitespace")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise Rejected("url: could not be parsed") from None
    if parts.scheme.lower() not in {"http", "https"}:
        raise Rejected("url: only http and https links are allowed")
    if not parts.hostname:
        raise Rejected("url: missing host")
    if parts.username or parts.password or "@" in parts.netloc:
        raise Rejected("url: contains credentials")

    if _SECRET_PATH_HOSTS.match(parts.hostname) or "/webhook" in parts.path.lower():
        raise Rejected("url: webhook URLs carry their secret in the path")
    # Paths hold many legitimate opaque ids (doc ids, commit SHAs), so only the
    # well-known credential formats are checked here; queries get the full check.
    path_reason = secret_reason(parts.path.replace("/", " "), entropy=False)
    if path_reason:
        raise Rejected(f"url: path looks like it contains a secret ({path_reason})")

    kept = []
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        if _SENSITIVE_PARAM.match(name):
            continue
        if secret_reason(value) or secret_reason(name):
            continue
        kept.append((name, value))
    query = urlencode(kept)

    fragment = parts.fragment
    if fragment and ("=" in fragment or secret_reason(fragment)):
        fragment = ""

    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, query, fragment))


@dataclass
class Rejection:
    """A record of something the guard refused (safe to return to Claude)."""

    where: str
    reason: str

    def as_dict(self) -> dict:
        return {"where": self.where, "reason": self.reason}
