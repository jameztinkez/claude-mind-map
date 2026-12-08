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
