import asyncio
import json

import pytest

from mindmap.graphdata import Filters, build_graph, load_snapshot
from mindmap.similarity import similar_chats, similarity_links

A = "cc:11111111-0000-0000-0000-00000000000a"
B = "cc:11111111-0000-0000-0000-00000000000b"
C = "cc:11111111-0000-0000-0000-00000000000c"
D = "cc:11111111-0000-0000-0000-00000000000d"


@pytest.fixture
def snap(repo):
    for cid, title in ((A, "Lakehouse load"), (B, "Lakehouse tuning"), (C, "Holiday"), (D, "OneLake shortcuts")):
        repo.ensure_chat(cid, "claude-code", session_id=cid[3:], title=title)
    repo.record(A, [{"label": "Fabric Lakehouse", "type": "service"}, {"label": "Delta tables", "type": "topic"},
                    {"label": "Python", "type": "topic"}],
                [{"source": "Fabric Lakehouse", "target": "OneLake", "relation": "stores in"}])
    repo.record(A, [{"label": "OneLake", "type": "service"}])
    repo.record(B, [{"label": "Fabric Lakehouse", "type": "service"}, {"label": "Delta tables", "type": "topic"},
                    {"label": "V-Order", "type": "topic"}])
    repo.record(C, [{"label": "Flights", "type": "topic"}, {"label": "Python", "type": "topic"}])
    repo.record(D, [{"label": "OneLake Shortcuts", "type": "topic"}])
    # Related to OneLake, without chat D mentioning OneLake itself.
    assert repo.add_relation(repo.find_node("OneLake Shortcuts")["id"], repo.find_node("OneLake")["id"], "part of")
    return load_snapshot(repo.conn)


def test_ranks_by_shared_entities(snap):
    rows = similar_chats(snap, A, min_score=0.01)
    assert [r["chat_id"] for r in rows][:1] == [B]
    top = rows[0]
    assert set(top["shared"]) == {"Fabric Lakehouse", "Delta tables"} and 0 < top["score"] <= 1
    # Sharing only a common topic scores lower than sharing the specific ones.
    by = {r["chat_id"]: r["score"] for r in rows}
    assert by[B] > by.get(C, 0)


def test_related_entities_link_chats_without_shared_mentions(snap):
    rows = similar_chats(snap, D, min_score=0.01)
    hit = next(r for r in rows if r["chat_id"] == A)
    assert hit["shared"] == [] and "OneLake" in hit["via_related"]


def test_unrelated_and_unknown_chats(snap):
    assert all(r["chat_id"] != C for r in similar_chats(snap, B))
    assert similar_chats(snap, "cc:99999999-0000-0000-0000-000000000000") == []


def test_score_is_symmetric_and_aliases_collapse(repo, snap):
    ab = next(r for r in similar_chats(snap, A, min_score=0) if r["chat_id"] == B)["score"]
    ba = next(r for r in similar_chats(snap, B, min_score=0) if r["chat_id"] == A)["score"]
    assert ab == ba
    # Merging V-Order into Delta tables can only bring A and B closer.
    repo.merge_nodes(repo.find_node("Delta tables")["id"], repo.find_node("V-Order")["id"])
    after = next(r for r in similar_chats(load_snapshot(repo.conn), A, min_score=0) if r["chat_id"] == B)["score"]
    assert after >= ab


def test_graph_links_and_filters(snap):
    links = similarity_links(snap, set(snap.chats))
    assert any({l["a"], l["b"]} == {A, B} for l in links)
    g = build_graph(snap, Filters())
    sim = [l for l in g["links"] if l["kind"] == "similar"]
    assert sim and all(l["source"].startswith("c:") and l["target"].startswith("c:") for l in sim)
    assert "% similar" in sim[0]["label"]
    assert not [l for l in build_graph(snap, Filters(show_similar=False))["links"] if l["kind"] == "similar"]
    assert not [l for l in build_graph(snap, Filters(show_chats=False))["links"] if l["kind"] == "similar"]
    # A filtered-out chat drops out of similarity too.
    g = build_graph(snap, Filters(sources={"claude-desktop"}))
    assert not [l for l in g["links"] if l["kind"] == "similar"]


def test_similar_chats_tool(repo, snap, monkeypatch):
    import mindmap.server as srv
    monkeypatch.setattr(srv, "_repo", repo)
    monkeypatch.setattr(srv, "current_session", lambda: None)

    def call(args):
        res = asyncio.run(srv.server.call_tool("similar_chats", args))
        out = res.structured_content if getattr(res, "structured_content", None) else json.loads(res.content[0].text)
        return out.get("result", out)

    out = call({"chat_id": A})
    assert out["found"] and out["similar"][0]["chat_id"] == B
    assert out["similar"][0]["links"][0]["url"].startswith("claude://resume?session=")
    assert call({"chat_id": "desk:00000000-0000-0000-0000-000000000000"})["found"] is False
