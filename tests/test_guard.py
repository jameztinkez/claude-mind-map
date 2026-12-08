import pytest

from mindmap import guard

# Fake credentials built at runtime so this file never holds a literal secret.
FAKE = {
    "anthropic": "sk-ant-" + "api03" + "Ab1" * 10,
    "github": "ghp_" + "A1b2C3d4E5" * 4,
    "aws": "AKIA" + "ABCDEFGH12345678",
    "slack": "xoxb-" + "1234567890-abcdefghij",
    "jwt": "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTY3ODkwIn0" + ".abc123def456",
    "atlassian": "ATATT3x" + "FfGF0" * 6,
    "google": "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
    "random_b64": "Zx9Qm2Lp7Rt4Vw8Yb3Nc6Hk1Jd5Fs0Ga",
    "long_hex": "9f86d081884c7d659a2feaa0c55ad015",
    "uuid": "123e4567-e89b-12d3-a456-426614174000",
}


@pytest.mark.parametrize("name", FAKE)
def test_tokens_rejected_as_labels(name):
    with pytest.raises(guard.Rejected):
        guard.clean_label(FAKE[name], "topic")


@pytest.mark.parametrize("name", ["anthropic", "github", "jwt", "random_b64"])
def test_tokens_rejected_inside_summaries(name):
    with pytest.raises(guard.Rejected):
        guard.clean_summary(f"Configured the client with {FAKE[name]} today")


@pytest.mark.parametrize("text", [
    "password: hunter22",
    "api_key=abcd1234",
    "token=abcdef",
    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
    "postgres://admin:s3cret@db.internal:5432/app",
    "-----BEGIN RSA PRIVATE KEY-----",
    "AccountKey=abc",
])
def test_credential_patterns_rejected(text):
    with pytest.raises(guard.Rejected):
        guard.clean_summary(text)


@pytest.mark.parametrize("label,type_", [
    ("PROJ-123", "jira"),
    ("OAuth login", "topic"),
    ("payments-service", "service"),
    ("authentication-service-configuration", "topic"),
    ("src/mindmap/repo_layer2024.py", "file"),
    ("a1b2c3d", "commit"),
    ("Fixed token refresh logic", "decision"),
    ("Token: refresh logic", "topic"),
    ("claude-opus-5-5", "model"),
    ("INC0012345", "incident"),
])
def test_normal_labels_allowed(label, type_):
    assert guard.clean_label(label, type_) == label


def test_full_sha_allowed_only_for_commit_types():
    sha = "e83c5163316f89bfbde7d9ab23ca2e25604af290"
    assert guard.clean_label(sha, "commit") == sha
    with pytest.raises(guard.Rejected):
        guard.clean_label(sha, "topic")


def test_label_length_and_whitespace():
    assert guard.clean_label("  OAuth   login ") == "OAuth login"
    with pytest.raises(guard.Rejected):
        guard.clean_label("x" * 121)
    with pytest.raises(guard.Rejected):
        guard.clean_label("   ")


def test_summary_length_limit():
    with pytest.raises(guard.Rejected):
        guard.clean_summary("word " * 200)


class TestUrls:
    def test_plain_urls_kept(self):
        for url in [
            "https://acme.atlassian.net/browse/PROJ-123",
            "https://github.com/org/repo/pull/42",
            "https://github.com/org/repo/commit/e83c5163316f89bfbde7d9ab23ca2e25604af290",
            "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdEF/edit",
            "https://claude.ai/chat/123e4567-e89b-12d3-a456-426614174000",
        ]:
            assert guard.clean_url(url) == url

    def test_sensitive_query_params_stripped(self):
        url = "https://bucket.s3.amazonaws.com/f.txt?X-Amz-Signature=abc&X-Amz-Credential=xyz&page=2"
        assert guard.clean_url(url) == "https://bucket.s3.amazonaws.com/f.txt?page=2"
        assert guard.clean_url("https://x.com/a?token=abc&q=hello") == "https://x.com/a?q=hello"
        sas = "https://acct.blob.core.windows.net/c/b?sv=2022-11-02&se=2026&sp=r&sig=abc%2Bdef"
        assert guard.clean_url(sas) == "https://acct.blob.core.windows.net/c/b"

    def test_secret_values_in_query_stripped(self):
        url = f"https://x.com/a?id=42&q={FAKE['github']}"
        assert guard.clean_url(url) == "https://x.com/a?id=42"

    def test_harmless_query_kept(self):
        url = "https://acme.atlassian.net/wiki/pages/viewpage.action?pageId=12345"
        assert guard.clean_url(url) == url

    def test_token_fragment_stripped(self):
        assert guard.clean_url("https://app.com/cb#access_token=abc&x=1") == "https://app.com/cb"
        assert guard.clean_url("https://github.com/o/r/blob/main/a.py#L10") == "https://github.com/o/r/blob/main/a.py#L10"

    @pytest.mark.parametrize("url", [
        "https://user:pass@example.com/",
        "https://token@example.com/",
        "ftp://example.com/file",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://hooks.slack.com/services/T000/B000/XXXXXXXX",
        "https://discord.com/api/webhooks/123/abc",
        "https://example.com/a b",
        "not a url",
    ])
    def test_rejected(self, url):
        with pytest.raises(guard.Rejected):
            guard.clean_url(url)

    def test_known_secret_in_path_rejected(self):
        with pytest.raises(guard.Rejected):
            guard.clean_url(f"https://example.com/keys/{FAKE['github']}")
