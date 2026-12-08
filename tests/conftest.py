import pytest

from mindmap.repo import Repo


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("MINDMAP_HOME", str(tmp_path))
    r = Repo(tmp_path / "graph.db")
    yield r
    r.close()


@pytest.fixture
def chat(repo):
    repo.ensure_chat("cc:11111111-2222-3333-4444-555555555555", "claude-code",
                     session_id="11111111-2222-3333-4444-555555555555", project="/tmp/proj",
                     model="claude-opus-5-5")
    return "cc:11111111-2222-3333-4444-555555555555"
