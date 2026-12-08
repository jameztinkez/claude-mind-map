from datetime import date

import pytest

from mindmap.graphdata import (
    FAMILIES, Filters, build_graph, chat_detail, entity_detail, entity_table, family_of, load_snapshot,
    options,
)

CC = "cc:11111111-2222-3333-4444-555555555555"
DESK = "desk:aaaaaaaa-0000-1111-2222-333333333333"


@pytest.fixture
def snap(repo):
    repo.ensure_chat(CC, "claude-code", session_id=CC[3:], project="/w/payments", model="claude-opus-5-5",
                     title="Rate limiting")
    repo.ensure_chat(DESK, "claude-desktop", model="claude-sonnet-5-5", title="Holiday")
    repo.record(CC, [
        {"label": "PROJ-77", "type": "jira", "url": "https://acme.atlassian.net/browse/PROJ-77"},
        {"label": "payments-service", "type": "service"},
        {"label": "Rate Limiting", "type": "topic"},
        {"label": "Alice", "type": "person"},
    ], [{"source": "PROJ-77", "target": "Rate Limiting", "relation": "implements"},
        {"source": "Rate Limiting", "target": "payments-service", "relation": "part of"}])
    repo.record(CC, [{"label": "Rate Limiting", "type": "topic"}])
    repo.record(DESK, [{"label": "Flights", "type": "topic"}, {"label": "rate limits", "type": "topic"}])
    # Make "rate limits" an alias of "Rate Limiting".
    primary = repo.find_node("Rate Limiting")["id"]
    repo.conn.execute("UPDATE nodes SET alias_of = ? WHERE norm_label = 'rate limits'", (primary,))
    return load_snapshot(repo.conn)


def by_label(graph):
    return {n["label"]: n for n in graph["nodes"]}


def test_families_and_colours():
    assert family_of("jira") == "work" and family_of("service") == "systems"
    assert family_of("topic") == "ideas" and family_of("person") == "other" and family_of("new-thing") == "other"
    # Only the three all-pairs-safe hues plus neutral grey.
    assert [f["color"] for f in FAMILIES.values()] == ["#e68000", "#5b7cff", "#d05090", "#9c9c9c"]


def test_build_graph_collapses_aliases(snap):
    g = build_graph(snap, Filters())
    nodes = by_label(g)
    assert "rate limits" not in nodes
    rl = nodes["Rate Limiting"]
    assert rl["mentions"] == 3 and rl["chats"] == 2 and rl["family"] == "ideas"
    assert nodes["PROJ-77"]["url"].endswith("/PROJ-77") and nodes["PROJ-77"]["color"] == "#e68000"
    assert nodes["Rate limiting"]["kind"] == "chat"  # chat title
    kinds = {l["kind"] for l in g["links"]}
    assert kinds == {"relation", "mention", "similar"}  # both chats discuss Rate Limiting
    rel = [l for l in g["links"] if l["kind"] == "relation"]
    assert {l["label"] for l in rel} == {"implements", "part of"}


def test_filters(snap):
    g = build_graph(snap, Filters(sources={"claude-desktop"}))
    assert set(by_label(g)) == {"Flights", "Rate Limiting", "Holiday"}
    g = build_graph(snap, Filters(types={"jira"}))
    assert [n["label"] for n in g["nodes"] if n["kind"] == "entity"] == ["PROJ-77"]
    g = build_graph(snap, Filters(min_mentions=2))
    assert [n["label"] for n in g["nodes"] if n["kind"] == "entity"] == ["Rate Limiting"]
    g = build_graph(snap, Filters(models={"claude-opus-5-5"}))
    assert "Flights" not in by_label(g)
    g = build_graph(snap, Filters(projects={"/w/payments"}))
    assert "Flights" not in by_label(g)
    g = build_graph(snap, Filters(since=date(2000, 1, 1), until=date(2000, 1, 2)))
    assert g == {"nodes": [], "links": []}


def test_hide_chats_links_co_mentions(snap):
    g = build_graph(snap, Filters(show_chats=False))
    assert all(n["kind"] == "entity" for n in g["nodes"])
    co = [l for l in g["links"] if l["kind"] == "co"]
    ids = {n["id"]: n["label"] for n in g["nodes"]}
    pairs = {frozenset((ids[l["source"]], ids[l["target"]])) for l in co}
    # Explicit relationships aren't duplicated as co-mentions.
    assert frozenset(("PROJ-77", "Rate Limiting")) not in pairs
    assert frozenset(("Flights", "Rate Limiting")) in pairs


def test_details(snap):
    rl_id = next(i for i, n in snap.nodes.items() if n["label"] == "Rate Limiting")
    alias_id = next(i for i, n in snap.nodes.items() if n["label"] == "rate limits")
    d = entity_detail(snap, alias_id)  # any id in the group resolves to the primary
    assert d["id"] == rl_id and d["aliases"] == ["rate limits"] and d["mentions"] == 3
    assert {c["id"] for c in d["chats"]} == {CC, DESK}
    assert {(r["direction"], r["relation"], r["label"]) for r in d["relations"]} == {
        ("in", "implements", "PROJ-77"), ("out", "part of", "payments-service")}
    c = chat_detail(snap, CC)
    assert c["label"] == "Rate limiting" and c["entities"][0]["label"] == "Rate Limiting"
    assert entity_detail(snap, 99999) is None and chat_detail(snap, "cc:nope") is None


def test_options_and_table(snap):
    o = options(snap)
    assert o.sources == ["claude-code", "claude-desktop"]
    assert o.models == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert o.projects == ["/w/payments"]
    rows = entity_table(snap, build_graph(snap, Filters()))
    assert rows[0]["Label"] == "Rate Limiting" and rows[0]["Family"] == "Topics & decisions"


def test_chat_open_links():
    from mindmap.graphdata import chat_open_links
    u = "0f0f0f0f-1111-2222-3333-444444444444"
    assert chat_open_links({"source": "claude-code", "session_id": u}) == [
        {"label": "Open in Claude Desktop", "url": f"claude://resume?session={u}", "kind": "desktop"}]
    links = chat_open_links({"source": "claude-ai", "url": f"https://claude.ai/chat/{u}"})
    assert [l["url"] for l in links] == [f"claude://claude.ai/chat/{u}", f"https://claude.ai/chat/{u}"]
    links = chat_open_links({"source": "claude-ai", "url": "https://claude.ai/code/session_016zfw7QEG195fw3JjosEL15"})
    assert links[0]["url"] == "claude://claude.ai/code/session_016zfw7QEG195fw3JjosEL15"
    # Nothing to open: a Desktop chat without a link, or a session id that isn't a UUID.
    assert chat_open_links({"source": "claude-desktop"}) == []
    assert chat_open_links({"source": "claude-code", "session_id": "x; rm -rf /"}) == []


def test_references_collects_neighbour_and_chat_links(snap, repo):
    from mindmap.graphdata import references
    u = "0f0f0f0f-1111-2222-3333-444444444444"
    repo.ensure_chat(f"ai:{u}", "claude-ai", url=f"https://claude.ai/chat/{u}", title="Web chat")
    repo.record(f"ai:{u}", [{"label": "Rate Limiting", "type": "topic"}])
    s = load_snapshot(repo.conn)
    rid = s.primary(repo.find_node("Rate Limiting")["id"])
    refs = references(s, entity=entity_detail(s, rid))
    urls = [r["url"] for r in refs]
    assert "https://acme.atlassian.net/browse/PROJ-77" in urls          # a related entity's link
    assert f"https://claude.ai/chat/{u}" in urls                          # a conversation's web page
    assert len(urls) == len(set(urls))
    chat_refs = references(s, chat=chat_detail(s, CC))
    assert [r["url"] for r in chat_refs] == ["https://acme.atlassian.net/browse/PROJ-77"]


def test_entity_table_has_node_ids(snap):
    g = build_graph(snap, Filters())
    rows = entity_table(snap, g)
    assert all(r["id"].startswith("n:") for r in rows)
