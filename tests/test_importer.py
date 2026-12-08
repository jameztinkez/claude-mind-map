import json
import os
import time
import zipfile
from datetime import datetime, timezone

import pytest

from mindmap import importer

SID = "0f0f0f0f-1111-2222-3333-444444444444"
FAKE_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


def line(**kw):
    return json.dumps(kw)


def write_transcript(root, sid=SID, project="/w/payments", age_minutes=60, extra_user=True):
    d = root / "-w-payments"
    d.mkdir(parents=True, exist_ok=True)
    lines = [
        line(type="user", sessionId=sid, cwd=project, timestamp="2026-11-02T10:00:00Z",
             message={"role": "user", "content": "<system-reminder>ignore me</system-reminder>"
                                                 f"Fix PROJ-77 rate limiting, token is {FAKE_TOKEN}"}),
        line(type="assistant", sessionId=sid, timestamp="2026-11-02T10:01:00Z",
             message={"role": "assistant", "model": "claude-opus-5-5",
                      "content": [{"type": "thinking", "thinking": "secret thoughts"},
                                  {"type": "text", "text": "I'll add a sliding window limiter."},
                                  {"type": "tool_use", "name": "Edit", "input": {}}]}),
        line(type="user", sessionId=sid, timestamp="2026-11-02T10:02:00Z",
             message={"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}),
        line(type="user", sessionId=sid, isMeta=True, timestamp="2026-11-02T10:02:30Z",
             message={"role": "user", "content": "meta"}),
        line(type="assistant", sessionId=sid, isSidechain=True, timestamp="2026-11-02T10:03:00Z",
             message={"role": "assistant", "model": "claude-haiku-5-5", "content": [{"type": "text", "text": "sub"}]}),
        line(type="ai-title", sessionId=sid, aiTitle="Rate limiting"),
        line(type="custom-title", sessionId=sid, customTitle="PROJ-77 limiter"),
        "not json",
    ]
    if extra_user:
        lines.append(line(type="user", sessionId=sid, timestamp="2026-11-02T11:00:00Z",
                          message={"role": "user", "content": "Thanks, ship it"}))
    path = d / f"{sid}.jsonl"
    path.write_text("\n".join(lines) + "\n")
    old = time.time() - age_minutes * 60
    os.utime(path, (old, old))
    return path


def test_read_transcript(tmp_path):
    t = importer.read_transcript(write_transcript(tmp_path))
    assert t.title == "PROJ-77 limiter" and t.project == "/w/payments"
    assert t.models == ["claude-opus-5-5"]  # sidechain model ignored
    assert t.user_messages == 2
    assert t.started.isoformat() == "2026-11-02T10:00:00+00:00"
    assert [r for r, _ in t.messages] == ["User", "Assistant", "User"]
    digest = importer.claude_code_digest(t)
    assert "ignore me" not in digest and "secret thoughts" not in digest and "sub" not in digest.split("---")[1]
    assert FAKE_TOKEN not in digest and "[redacted]" in digest
    assert "Tools used: Edit ×1" in digest and "PROJ-77" in digest


def test_import_claude_code_queue_and_digest(repo, tmp_path):
    root = tmp_path / "projects"
    write_transcript(root)
    write_transcript(root, sid="1f1f1f1f-1111-2222-3333-444444444444", extra_user=False)  # too short
    write_transcript(root, sid="2f2f2f2f-1111-2222-3333-444444444444", age_minutes=1)     # still active
    rep = importer.import_claude_code(repo, root=root)
    assert rep == {"queued": 1, "skipped_short": 1, "skipped_active": 1}
    chat = repo.get_chat(f"cc:{SID}")
    assert chat["imported"] and chat["title"] == "PROJ-77 limiter"
    assert chat["started_at"].startswith("2026-11-02T10:00") and chat["updated_at"].startswith("2026-11-02T11:00")
    assert chat["models"] == ["claude-opus-5-5"]
    assert chat["resume_cmd"] == f"cd /w/payments && claude --resume {SID}"

    # Idempotent.
    assert importer.import_claude_code(repo, root=root)["already_queued"] == 1

    items = importer.next_items(repo)
    assert len(items) == 1 and items[0]["chat_id"] == f"cc:{SID}"
    assert "Conversation: PROJ-77 limiter" in items[0]["digest"]

    # The queue keeps no transcript text.
    row = dict(repo.conn.execute("SELECT * FROM import_queue").fetchone())
    assert "sliding" not in json.dumps(row)

    # Recording into an imported chat doesn't move its dates or add the caller's model.
    repo.ensure_chat(f"cc:{SID}", "claude-code", model="claude-sonnet-5-5")
    repo.record(f"cc:{SID}", [{"label": "PROJ-77", "type": "jira"}])
    repo.set_chat_summary(f"cc:{SID}", "Added a limiter")
    chat = repo.get_chat(f"cc:{SID}")
    assert chat["updated_at"].startswith("2026-11-02T11:00") and chat["models"] == ["claude-opus-5-5"]

    assert importer.finish(repo, f"cc:{SID}")
    assert importer.next_items(repo) == []
    assert importer.queue_status(repo) == {"claude-code-transcript": {"done": 1}}
    # Once recorded, a re-import leaves it alone.
    assert importer.import_claude_code(repo, root=root)["already_recorded"] == 1


def test_live_recorded_session_not_queued(repo, chat, tmp_path):
    root = tmp_path / "projects"
    write_transcript(root, sid=chat[3:])
    repo.record(chat, [{"label": "X", "type": "topic"}])
    assert importer.import_claude_code(repo, root=root) == {"already_recorded": 1}


def test_since_and_exclude(repo, tmp_path):
    root = tmp_path / "projects"
    write_transcript(root)
    assert importer.import_claude_code(repo, root=root, exclude_session=SID) == {"skipped_active": 1}
    since = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert importer.import_claude_code(repo, root=root, since=since) == {"skipped_old": 1}


def conv(uuid, name, created, updated, messages=2):
    msgs = [{"sender": "human" if i % 2 == 0 else "assistant", "text": f"message {i} about {name}"}
            for i in range(messages)]
    return {"uuid": uuid, "name": name, "created_at": created, "updated_at": updated, "chat_messages": msgs}


U1 = "11111111-aaaa-bbbb-cccc-000000000001"
U2 = "11111111-aaaa-bbbb-cccc-000000000002"
U3 = "11111111-aaaa-bbbb-cccc-000000000003"


@pytest.fixture
def export_zip(tmp_path):
    data = [
        conv(U1, "Holiday planning", "2026-11-05T09:00:00Z", "2026-11-05T09:40:00Z"),
        conv(U2, "Kafka consumer lag", "2026-11-06T14:00:00Z", "2026-11-06T15:00:00Z", messages=4),
        conv(U3, "Hi", "2026-11-07T08:00:00Z", "2026-11-07T08:00:10Z", messages=1),
        {"uuid": "not-a-uuid", "name": "bad"},
    ]
    path = tmp_path / "data-export.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("export/conversations.json", json.dumps(data))
        z.writestr("export/users.json", "[]")
    return path


def test_import_claude_ai_links_desktop_chats(repo, export_zip):
    # A Desktop chat recorded live during the holiday conversation, with no link.
    repo.ensure_chat("desk:aaaaaaaa-0000-0000-0000-000000000001", "claude-desktop", title="Holiday plans",
                     resolved=False, started_at="2026-11-05T09:05:00+00:00")
    repo.record("desk:aaaaaaaa-0000-0000-0000-000000000001", [{"label": "Flights", "type": "topic"}])
    rep = importer.import_claude_ai(repo, export_zip)
    assert rep == {"desktop_chats_linked": 1, "already_recorded": 1, "queued": 1, "skipped_short": 1,
                   "conversations_in_export": 3}
    desk = repo.get_chat("desk:aaaaaaaa-0000-0000-0000-000000000001")
    assert desk["resolved"] and desk["url"] == f"https://claude.ai/chat/{U1}"
    ai = repo.get_chat(f"ai:{U2}")
    assert ai["source"] == "claude-ai" and ai["url"] == f"https://claude.ai/chat/{U2}" and ai["imported"]
    assert ai["title"] == "Kafka consumer lag" and ai["started_at"].startswith("2026-11-06T14:00")

    items = importer.next_items(repo)
    assert [i["chat_id"] for i in items] == [f"ai:{U2}"]
    assert "message 3 about Kafka consumer lag" in items[0]["digest"]
    assert importer.import_claude_ai(repo, export_zip)["already_queued"] == 1


def test_ambiguous_desktop_chat_left_unlinked(repo, tmp_path):
    data = [conv(U1, "Alpha", "2026-11-05T09:00:00Z", "2026-11-05T10:00:00Z"),
            conv(U2, "Beta", "2026-11-05T09:10:00Z", "2026-11-05T10:00:00Z")]
    path = tmp_path / "conversations.json"
    path.write_text(json.dumps(data))
    repo.ensure_chat("desk:aaaaaaaa-0000-0000-0000-000000000009", "claude-desktop", title="Something else",
                     resolved=False, started_at="2026-11-05T09:20:00+00:00")
    assert importer.match_desktop_chats(repo, importer.load_export(path)) == {}


def test_load_export_rejects_other_files(tmp_path):
    p = tmp_path / "x.txt"
    p.write_text("[]")
    with pytest.raises(ValueError):
        importer.load_export(p)


def test_missing_source_is_skipped(repo, tmp_path):
    root = tmp_path / "projects"
    path = write_transcript(root)
    importer.import_claude_code(repo, root=root)
    path.unlink()
    items = importer.next_items(repo)
    assert "skipped" in items[0]["error"]
    assert importer.queue_status(repo) == {"claude-code-transcript": {"skipped": 1}}


def test_digest_budget_keeps_start_and_end():
    msgs = [("User", f"msg {i} " + "x" * 700) for i in range(60)]
    d = importer.build_digest(["Conversation: long"], msgs)
    assert len(d) < importer.DIGEST_BUDGET + 500
    assert "msg 0 " in d and "msg 59 " in d and "messages omitted" in d


def test_migration_adds_imported_column(tmp_path):
    import sqlite3
    from mindmap.db import connect
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""CREATE TABLE chats (id TEXT PRIMARY KEY, source TEXT NOT NULL, session_id TEXT,
        title TEXT, summary TEXT, url TEXT, resume_cmd TEXT, project TEXT, models TEXT NOT NULL DEFAULT '[]',
        resolved INTEGER NOT NULL DEFAULT 1, started_at TEXT NOT NULL, updated_at TEXT NOT NULL, ended_at TEXT);
        INSERT INTO chats(id, source, started_at, updated_at) VALUES ('cc:abcdefgh1', 'claude-code', 'x', 'x');""")
    old.close()
    conn = connect(path)
    assert conn.execute("SELECT imported FROM chats").fetchone()[0] == 0
    assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2"
