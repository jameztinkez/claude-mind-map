import json

import pytest

FAKE_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


def test_record_creates_and_reuses(repo, chat):
    r1 = repo.record(chat, [
        {"label": "PROJ-123", "type": "jira", "url": "https://acme.atlassian.net/browse/PROJ-123"},
        {"label": "OAuth login", "type": "topic", "summary": "Login via OAuth 2"},
    ], [{"source": "PROJ-123", "target": "OAuth login", "relation": "implements"}])
    assert r1.created == ["PROJ-123", "OAuth login"]
    assert r1.relations == 1
    assert r1.rejected == []

    r2 = repo.record(chat, [{"label": "oauth  LOGIN", "type": "feature"}])
    assert r2.created == []
    assert r2.reused == ["OAuth login"]
    assert any("already exists with type 'topic'" in n for n in r2.notes)

    count = repo.conn.execute("SELECT count FROM mentions WHERE chat_id = ? AND node_id = "
                              "(SELECT id FROM nodes WHERE label = 'OAuth login')", (chat,)).fetchone()[0]
    assert count == 2


def test_secrets_never_stored(repo, chat):
    res = repo.record(chat, [
        {"label": FAKE_TOKEN, "type": "topic"},
        {"label": "Deploy pipeline", "type": "topic", "summary": f"uses {FAKE_TOKEN}",
         "url": "https://user:pw@ci.example.com/"},
    ], [{"source": "Deploy pipeline", "target": FAKE_TOKEN, "relation": "uses"}])
    assert res.created == ["Deploy pipeline"]
    assert {r["where"] for r in res.rejected} == {
        "entities[0]", "entities[1].summary", "entities[1].url", "relations[0]"}

    # Scan every text value in the database for the token.
    for table in ("chats", "nodes", "edges", "guard_log", "mentions"):
        for row in repo.conn.execute(f"SELECT * FROM {table}"):
            for value in row:
                assert FAKE_TOKEN not in str(value)
                assert "user:pw" not in str(value)
    assert repo.stats()["guard_rejections"] == 4


def test_relation_to_unknown_label_creates_topic(repo, chat):
    res = repo.record(chat, [{"label": "Kafka", "type": "library"}],
                      [{"source": "orders-service", "target": "Kafka", "relation": "depends on"}])
    assert "orders-service" in res.created
    node = repo.find_node("orders-service")
    assert node["type"] == "topic"


def test_relation_can_reference_existing_commit_sha(repo, chat):
    sha = "e83c5163316f89bfbde7d9ab23ca2e25604af290"
    repo.record(chat, [{"label": sha, "type": "commit"}])
    res = repo.record(chat, [{"label": "Bug 7", "type": "bug"}],
                      [{"source": sha, "target": "Bug 7", "relation": "fixes"}])
    assert res.relations == 1 and res.rejected == []


def test_self_relation_skipped(repo, chat):
    res = repo.record(chat, [{"label": "A thing", "type": "topic"}],
                      [{"source": "A thing", "target": "a THING", "relation": "is"}])
    assert res.relations == 0


def test_edges_accumulate_weight(repo, chat):
    rel = [{"source": "X svc", "target": "Y svc", "relation": "calls"}]
    repo.record(chat, [], rel)
    repo.record(chat, [], rel)
    assert repo.conn.execute("SELECT weight FROM edges").fetchone()[0] == 2.0


def test_search_and_similar(repo, chat):
    repo.record(chat, [{"label": "payments-service", "type": "service", "summary": "Handles card payments"},
                       {"label": "OAuth login", "type": "topic"}])
    res = repo.search("payment")
    assert [m["label"] for m in res["matches"]] == ["payments-service"]
    assert repo.search("card")["matches"][0]["label"] == "payments-service"
    assert repo.search("OAuth logn")["similar"] == [{"label": "OAuth login", "type": "topic"}]
    assert repo.search("payments", type_="topic")["matches"] == []


def test_search_like_wildcards_escaped(repo, chat):
    repo.record(chat, [{"label": "my_service", "type": "service"}, {"label": "myXservice", "type": "service"}])
    assert [m["label"] for m in repo.search("my_service")["matches"]] == ["my_service"]


def test_related(repo, chat):
    repo.record(chat, [{"label": "PROJ-1", "type": "jira"}, {"label": "Billing", "type": "topic"},
                       {"label": "Stripe", "type": "library"}],
                [{"source": "PROJ-1", "target": "Billing", "relation": "part of"}])
    out = repo.related("proj-1")
    assert out["node"]["label"] == "PROJ-1"
    assert out["relations"] == [{"direction": "out", "relation": "part of", "label": "Billing",
                                 "type": "topic", "url": None, "weight": 1.0}]
    assert out["chats"][0]["chat_id"] == chat
    assert out["chats"][0]["resume_cmd"] is None  # set by the server, not here
    assert {c["label"] for c in out["co_mentioned"]} == {"Billing", "Stripe"}
    assert repo.related("nothing here") is None


def test_alias_resolution(repo, chat):
    repo.record(chat, [{"label": "Authentication", "type": "topic"}, {"label": "auth", "type": "topic"},
                       {"label": "SSO", "type": "topic"}],
                [{"source": "auth", "target": "SSO", "relation": "includes"}])
    primary = repo.find_node("Authentication")["id"]
    repo.conn.execute("UPDATE nodes SET alias_of = ? WHERE norm_label = 'auth'", (primary,))

    assert repo.find_node("auth")["label"] == "Authentication"
    res = repo.search("auth")
    assert [m["label"] for m in res["matches"]] == ["Authentication"]
    assert res["matches"][0]["aliases"] == ["auth"]
    rel = repo.related("Authentication")
    assert rel["relations"][0]["label"] == "SSO"
    assert rel["node"]["aliases"] == ["auth"]

    out = repo.record(chat, [{"label": "AUTH", "type": "topic"}])
    assert any("alias of 'Authentication'" in n for n in out.notes)


def test_chat_models_accumulate(repo, chat):
    repo.ensure_chat(chat, "claude-code", model="claude-sonnet-5-5")
    repo.ensure_chat(chat, "claude-code", model="claude-sonnet-5-5")
    assert json.loads(repo.conn.execute("SELECT models FROM chats").fetchone()[0]) == [
        "claude-opus-5-5", "claude-sonnet-5-5"]


def test_chat_title_with_secret_rejected(repo):
    rejected = []
    repo.ensure_chat("desk:abcdefgh-1234", "claude-desktop", title=f"debug {FAKE_TOKEN}", rejected=rejected)
    assert repo.get_chat("desk:abcdefgh-1234")["title"] is None
    assert rejected[0]["where"] == "chat.title"


def test_invalid_chat_ids(repo):
    with pytest.raises(ValueError):
        repo.ensure_chat("cc:../../etc", "claude-code")
    with pytest.raises(ValueError):
        repo.record("cc:doesnotexist1", [])


def test_db_file_permissions(repo):
    for suffix in ("", "-wal", "-shm"):
        f = repo.path.with_name(repo.path.name + suffix)
        assert oct(f.stat().st_mode & 0o777) == "0o600", suffix
    assert oct(repo.path.parent.stat().st_mode & 0o777) == "0o700"


def test_foreign_host_refused(tmp_path, monkeypatch):
    from mindmap import db
    from mindmap.repo import Repo
    path = tmp_path / "graph.db"
    Repo(path).close()
    assert (tmp_path / "graph.db.host").read_text().strip() == db._host_id()
    monkeypatch.setattr(db, "_host_id", lambda: "Linux-VM")
    with pytest.raises(db.ForeignHostError):
        Repo(path)
    monkeypatch.setenv("MINDMAP_ALLOW_FOREIGN_HOST", "1")
    Repo(path).close()
