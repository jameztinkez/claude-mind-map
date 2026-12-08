import asyncio
import json

import pytest

import mindmap.server as srv
from mindmap.repo import Repo

SID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.fixture
def server_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDMAP_HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/work/proj")
    r = Repo(tmp_path / "graph.db")
    monkeypatch.setattr(srv, "_repo", r)
    yield r
    r.close()


def call(name, **args):
    result = asyncio.run(srv.server.call_tool(name, args))
    if getattr(result, "structured_content", None) is not None:
        data = result.structured_content
        return data.get("result", data)
    return json.loads(result.content[0].text)


def test_tools_listed():
    names = {t.name for t in asyncio.run(srv.server.list_tools())}
    assert names == {"record", "search", "related", "summarise_chat", "status", "import_claude_code",
                     "import_claude_ai", "next_import", "finish_import", "import_status",
                     "open_mind_map", "close_mind_map", "merge_nodes", "set_link", "similar_chats", "trim_node"}


def test_claude_code_session_from_env(server_repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    out = call("record", entities=[{"label": "PROJ-9", "type": "jira"}], model="claude-opus-5-5",
               chat_title="Fix login")
    assert out["chat_id"] == f"cc:{SID}"
    chat = server_repo.get_chat(f"cc:{SID}")
    assert chat["source"] == "claude-code"
    assert chat["resume_cmd"] == f"cd /work/proj && claude --resume {SID}"
    assert chat["models"] == ["claude-opus-5-5"]
    assert chat["title"] == "Fix login"
    assert call("status")["claude_code_session"] == SID


def test_session_file_overrides_env(server_repo, monkeypatch, tmp_path):
    import mindmap.session as session
    monkeypatch.setattr(session, "find_claude_pid", lambda: 4242)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    new_sid = "ffffffff-1111-2222-3333-444444444444"
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "4242.json").write_text(
        json.dumps({"session_id": new_sid, "cwd": "/other"}))
    out = call("record", entities=[{"label": "X", "type": "topic"}])
    assert out["chat_id"] == f"cc:{new_sid}"


def test_desktop_chat_gets_id_and_reuses_it(server_repo):
    out = call("record", entities=[{"label": "Holiday plan", "type": "topic"}])
    cid = out["chat_id"]
    assert cid.startswith("desk:")
    chat = server_repo.get_chat(cid)
    assert chat["source"] == "claude-desktop" and chat["resolved"] is False
    out2 = call("record", entities=[{"label": "Flights", "type": "topic"}], chat_id=cid)
    assert out2["chat_id"] == cid
    assert server_repo.stats()["chats"] == 1


def test_bad_chat_id_errors(server_repo):
    with pytest.raises(Exception):
        call("record", entities=[], chat_id="../../x")


def test_search_related_summary(server_repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    call("record", entities=[{"label": "PROJ-1", "type": "jira"}, {"label": "Billing", "type": "topic"}],
         relations=[{"source": "PROJ-1", "target": "Billing", "relation": "part of"}])
    assert call("search", query="proj")["matches"][0]["label"] == "PROJ-1"
    rel = call("related", label="Billing")
    assert rel["found"] and rel["relations"][0]["label"] == "PROJ-1"
    assert call("related", label="Bilin")["found"] is False
    out = call("summarise_chat", summary="Planned billing work for PROJ-1", title="Billing plan")
    assert out["rejected"] == []
    assert server_repo.get_chat(f"cc:{SID}")["summary"] == "Planned billing work for PROJ-1"


def test_secret_rejected_via_tool(server_repo, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    token = "ghp_" + "A1b2C3d4E5" * 4
    out = call("record", entities=[{"label": token, "type": "topic"}], chat_title=f"use {token}")
    assert out["created"] == []
    assert {r["where"] for r in out["rejected"]} == {"chat.title", "entities[0]"}


def test_chat_url_links_chat(server_repo):
    url = "https://claude.ai/code/session_016zfw7QEG195fw3JjosEL15"
    out = call("record", entities=[{"label": "Pixel 9", "type": "device"}], chat_url=url)
    assert out["chat_id"] == "ai:016zfw7QEG195fw3JjosEL15"
    chat = server_repo.get_chat(out["chat_id"])
    assert chat["url"] == url and chat["resolved"] and chat["source"] == "claude-ai"

    uuid_url = "https://claude.ai/chat/123e4567-e89b-12d3-a456-426614174000"
    assert call("record", entities=[], chat_url=uuid_url)["chat_id"] == "ai:123e4567-e89b-12d3-a456-426614174000"


def test_chat_url_resolves_desktop_chat(server_repo):
    cid = call("record", entities=[{"label": "A", "type": "topic"}])["chat_id"]
    assert server_repo.get_chat(cid)["resolved"] is False
    url = "https://claude.ai/chat/123e4567-e89b-12d3-a456-426614174000"
    call("summarise_chat", summary="Did a thing", chat_id=cid, chat_url=url)
    chat = server_repo.get_chat(cid)
    assert chat["resolved"] is True and chat["url"] == url


@pytest.mark.parametrize("url", ["https://evil.example/chat/x", "https://claude.ai/settings",
                                 "http://claude.ai/chat/123e4567-e89b-12d3-a456-426614174000"])
def test_bad_chat_url(server_repo, url):
    with pytest.raises(Exception):
        call("record", entities=[], chat_url=url)
