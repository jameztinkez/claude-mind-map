import pytest

from mindmap.graphdata import Filters, build_graph, entity_detail, load_snapshot

CHAT = "cc:12345678-aaaa-bbbb-cccc-000000000001"


@pytest.fixture
def ids(repo):
    repo.ensure_chat(CHAT, "claude-code")
    repo.record(CHAT, [
        {"label": "Kubernetes", "type": "technology", "url": "https://kubernetes.io"},
        {"label": "k8s", "type": "technology", "summary": "Container orchestration"},
        {"label": "kube", "type": "technology"},
        {"label": "payments-service", "type": "service"},
    ], [{"source": "payments-service", "target": "k8s", "relation": "runs on"}])
    return {n: repo.find_node(n)["id"] for n in ("Kubernetes", "k8s", "kube", "payments-service")}


def test_merge_and_choose_primary(repo, ids):
    k, k8s, kube = ids["Kubernetes"], ids["k8s"], ids["kube"]
    assert repo.merge_nodes(k, k8s) == k
    # Blank summary filled from the alias; its URL kept.
    row = repo._node(k)
    assert row["summary"] == "Container orchestration" and row["url"] == "https://kubernetes.io"
    # Merging a node that is itself an alias target moves its whole group, kept flat.
    repo.merge_nodes(kube, k)
    assert repo.resolve(k) == kube and repo.resolve(k8s) == kube
    assert {repo._node(i)["alias_of"] for i in (k, k8s)} == {kube}
    with pytest.raises(ValueError):
        repo.merge_nodes(k8s, kube)

    # Choose which name the group shows.
    repo.set_primary(k)
    assert repo._node(k)["alias_of"] is None
    assert repo._node(kube)["alias_of"] == k and repo._node(k8s)["alias_of"] == k

    s = load_snapshot(repo.conn)
    g = build_graph(s, Filters())
    labels = {n["label"] for n in g["nodes"] if n["kind"] == "entity"}
    assert "Kubernetes" in labels and "k8s" not in labels and "kube" not in labels
    # The relationship recorded against k8s now shows on Kubernetes.
    assert any(l["kind"] == "relation" and l["target"] == f"n:{k}" for l in g["links"])
    assert sorted(entity_detail(s, k)["aliases"]) == ["k8s", "kube"]

    # Split one back out.
    repo.split_alias(k8s)
    assert repo.resolve(k8s) == k8s
    with pytest.raises(ValueError):
        repo.split_alias(k8s)


def test_add_and_remove_relation(repo, ids):
    k, svc, k8s = ids["Kubernetes"], ids["payments-service"], ids["k8s"]
    assert repo.add_relation(svc, k, "Deployed On")
    assert not repo.add_relation(svc, k, "deployed on")          # already there
    s = load_snapshot(repo.conn)
    rels = entity_detail(s, svc)["relations"]
    assert {"direction": "out", "relation": "deployed on", "label": "Kubernetes", "type": "technology",
            "id": k} in rels
    with pytest.raises(ValueError):
        repo.add_relation(svc, svc, "is")
    with pytest.raises(ValueError):
        repo.add_relation(svc, k, "  ")
    token = "ghp_" + "A1b2C3d4E5" * 4
    with pytest.raises(ValueError):
        repo.add_relation(svc, k, token)

    # Removing works across aliases: the 'runs on' edge was recorded against k8s.
    repo.merge_nodes(k, k8s)
    assert repo.remove_relation(svc, k, "runs on") == 1
    assert repo.remove_relation(svc, k, "deployed on") == 1
    assert repo.conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 0


def test_merge_tool(repo, ids, monkeypatch):
    import mindmap.server as srv
    monkeypatch.setattr(srv, "_repo", repo)
    assert srv.merge_nodes("Kubernetes", "kube") == {"shown_as": "Kubernetes", "aliases": ["kube"]}
    with pytest.raises(Exception):
        srv.merge_nodes("Kubernetes", "nope")


def test_set_chat_url(repo):
    from mindmap.repo import canonical_chat_url
    u = "0F0F0F0F-1111-2222-3333-444444444444"
    assert canonical_chat_url(f" https://claude.ai/chat/{u}/?ref=share#top ") == f"https://claude.ai/chat/{u.lower()}"
    assert canonical_chat_url(f"claude://claude.ai/chat/{u}") == f"https://claude.ai/chat/{u.lower()}"
    for bad in ("https://evil.example/chat/" + u, "https://claude.ai/chat/not-a-uuid", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            canonical_chat_url(bad)

    desk = "desk:aaaaaaaa-0000-0000-0000-000000000001"
    repo.ensure_chat(desk, "claude-desktop", title="Fabric tools", resolved=False)
    assert repo.set_chat_url(desk, f"https://claude.ai/chat/{u}") == f"https://claude.ai/chat/{u.lower()}"
    chat = repo.get_chat(desk)
    assert chat["resolved"] and chat["url"] == f"https://claude.ai/chat/{u.lower()}"

    # The same link can't go on a second chat, and Claude Code sessions don't take links.
    other = "desk:aaaaaaaa-0000-0000-0000-000000000002"
    repo.ensure_chat(other, "claude-desktop", resolved=False)
    with pytest.raises(ValueError, match="already belongs"):
        repo.set_chat_url(other, f"https://claude.ai/chat/{u}")
    repo.ensure_chat(CHAT, "claude-code")
    with pytest.raises(ValueError):
        repo.set_chat_url(CHAT, f"https://claude.ai/chat/{u}")


def test_recording_with_url_reuses_linked_chat(repo, monkeypatch):
    import mindmap.server as srv
    monkeypatch.setattr(srv, "_repo", repo)
    monkeypatch.setattr(srv, "current_session", lambda: None)
    u = "0f0f0f0f-1111-2222-3333-444444444444"
    desk = "desk:aaaaaaaa-0000-0000-0000-000000000001"
    repo.ensure_chat(desk, "claude-desktop", resolved=False)
    repo.set_chat_url(desk, f"https://claude.ai/chat/{u}")
    import asyncio, json
    res = asyncio.run(srv.server.call_tool("record", {"entities": [{"label": "OneLake", "type": "service"}],
                                                      "chat_url": f"https://claude.ai/chat/{u}"}))
    out = res.structured_content if getattr(res, "structured_content", None) else json.loads(res.content[0].text)
    out = out.get("result", out)
    assert out["chat_id"] == desk
    assert repo.get_chat(f"ai:{u}") is None


def test_jira_link_rule_learned_and_applied(repo):
    repo.ensure_chat(CHAT, "claude-code")
    repo.record(CHAT, [{"label": "PAY-7", "type": "jira"}, {"label": "UTF-8", "type": "topic"}])
    assert repo.find_node("PAY-7")["url"] is None
    res = repo.record(CHAT, [{"label": "PAY-12", "type": "jira", "url": "https://acme.atlassian.net/browse/PAY-12"}])
    # The earlier key in the same project got its link; unrelated key-shaped labels didn't.
    assert repo.find_node("PAY-7")["url"] == "https://acme.atlassian.net/browse/PAY-7"
    assert repo.find_node("UTF-8")["url"] is None
    # New keys in the project get it automatically.
    repo.record(CHAT, [{"label": "PAY-99", "type": "jira"}])
    assert repo.find_node("PAY-99")["url"] == "https://acme.atlassian.net/browse/PAY-99"
    assert "missing_links" not in res.as_dict()


def test_missing_links_and_set_node_url(repo):
    repo.ensure_chat(CHAT, "claude-code")
    res = repo.record(CHAT, [{"label": "Fabric Lakehouse docs", "type": "doc"},
                             {"label": "Retry decision", "type": "decision"}])
    d = res.as_dict()
    assert d["missing_links"] == ["Fabric Lakehouse docs"] and "Don't guess" in d["missing_links_hint"]
    nid = repo.find_node("Fabric Lakehouse docs")["id"]
    assert repo.set_node_url(nid, "https://learn.microsoft.com/fabric/data-engineering/lakehouse-overview?x=1")
    assert repo.find_node("Fabric Lakehouse docs")["url"].startswith("https://learn.microsoft.com/")
    with pytest.raises(ValueError):
        repo.set_node_url(nid, "javascript:alert(1)")
    with pytest.raises(ValueError):
        repo.set_node_url(nid, "https://user:pass@example.com/x")
    assert repo.set_node_url(nid, "") is None
    assert repo.find_node("Fabric Lakehouse docs")["url"] is None
    # Links set on an alias go to the shown node.
    repo.record(CHAT, [{"label": "Lakehouse docs", "type": "doc"}])
    alias = repo.find_node("Lakehouse docs")["id"]
    repo.merge_nodes(nid, alias)
    repo.set_node_url(alias, "https://learn.microsoft.com/fabric/")
    assert repo.find_node("Fabric Lakehouse docs")["url"] == "https://learn.microsoft.com/fabric/"


def test_trim_node_keeps_it_from_former_neighbours_only(repo):
    other_chat = "cc:22222222-0000-0000-0000-000000000000"
    repo.ensure_chat(CHAT, "claude-code")
    repo.ensure_chat(other_chat, "claude-code")
    repo.record(CHAT, [{"label": "Noise", "type": "topic"}, {"label": "Keep", "type": "topic"},
                       {"label": "noise thing", "type": "topic"}, {"label": "Elsewhere", "type": "topic"}],
                [{"source": "Noise", "target": "Keep", "relation": "mentions"}])
    noise = repo.find_node("Noise")["id"]
    repo.merge_nodes(noise, repo.find_node("noise thing")["id"])
    removed = repo.trim_node(repo.find_node("noise thing")["id"])   # an alias trims its whole group
    assert set(removed) == {"Noise", "noise thing"}
    assert repo.find_node("Noise") is None and repo.find_node("Keep") is not None
    assert repo.conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 0
    assert repo.get_chat(CHAT) is not None
    kept = repo.trimmed()
    assert [t["label"] for t in kept] == ["Noise", "noise thing"]
    assert kept[0]["nodes"] == ["Keep"] and len(kept[0]["chats"]) == 1

    # Same chat: not recorded again (directly or as a relationship end).
    res = repo.record(CHAT, [{"label": "noise", "type": "topic"}],
                      [{"source": "Elsewhere", "target": "Noise", "relation": "about"}])
    assert repo.find_node("Noise") is None and res.relations == 0
    assert any("trimmed" in n for n in res.notes)

    # Another chat: it can come back and link to something new, but not to Keep.
    res = repo.record(other_chat, [{"label": "Noise", "type": "topic"}],
                      [{"source": "Noise", "target": "Elsewhere", "relation": "about"},
                       {"source": "Keep", "target": "noise thing", "relation": "mentions"}])
    assert repo.find_node("Noise") is not None
    assert res.relations == 1 and any("trimmed away from 'Keep'" in n for n in res.notes)
    assert repo.find_node("noise thing") is None   # the blocked relationship created nothing
    # The app's add-relationship path isn't blocked: that's the user's own choice.

    assert repo.untrim("Noise") and not repo.untrim("Noise")
    res = repo.record(other_chat, [], [{"source": "Noise", "target": "Keep", "relation": "mentions"}])
    assert res.relations == 1


def test_trim_without_block(repo):
    repo.ensure_chat(CHAT, "claude-code")
    repo.record(CHAT, [{"label": "Temp", "type": "topic"}])
    repo.trim_node(repo.find_node("Temp")["id"], block=False)
    assert repo.trimmed() == []
    repo.record(CHAT, [{"label": "Temp", "type": "topic"}])
    assert repo.find_node("Temp") is not None
