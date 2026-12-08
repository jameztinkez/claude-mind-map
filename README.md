# Claude Mind Map

A local knowledge graph of your work with Claude. While a conversation is going on, Claude records topics, tickets, repositories, decisions and the relationships between them through a local MCP server. A Streamlit app (coming in phase 3) shows them as a 3D mind map.

See [DESIGN.md](DESIGN.md) for the full design.

## Status

Phase 1 is done: the SQLite storage, the secret guard and the MCP server. The plugin packaging, skill, hooks, UI and importers are still to come.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
```

## Trying the MCP server in Claude Code

Until the plugin is packaged, register the server by hand:

```bash
claude mcp add mind-map -- "$PWD/.venv/bin/mindmap-mcp"
```

The server provides these tools:

| Tool | Purpose |
|---|---|
| `record` | Add entities and relationships for this conversation |
| `search` | Find existing entities so they get reused |
| `related` | Show past chats and linked entities for an entity |
| `summarise_chat` | Set a summary and title for this conversation |
| `status` | Show the database path, the detected session and counts |

The data lives in `~/.claude-mind-map/graph.db`. Set `MINDMAP_HOME` or `MINDMAP_DB` to use a different location.
