# Claude Mind Map

A local knowledge graph of your work with Claude. While a conversation is going on, Claude records topics, tickets, repositories, decisions and the relationships between them through a local MCP server. A Streamlit app (coming in phase 3) shows them as a 3D mind map.

See [DESIGN.md](DESIGN.md) for the full design.

## Status

- **Phase 1** (done): storage, secret guard and the MCP server.
- **Phase 2** (done): the Claude Code plugin, with the skill, the `/mind-map:record` command and session hooks.
- Still to come: the Streamlit UI, importers, alias merging and Claude Desktop chat.

## Install the plugin

This repository is both a plugin and a local plugin marketplace.

```bash
claude plugin marketplace add /Users/james/git/mine/claude-mind-map
```

```bash
claude plugin install mind-map@claude-mind-map
```

Then start a new session.

**Requirements**
- macOS or Linux.
- `python3` on your PATH. The hooks use only the standard library.
- Python 3.11 or later somewhere on the machine for the MCP server. Set `MINDMAP_PYTHON` to point at it if it isn't found automatically.

On first start, the server creates a private virtualenv in `~/.claude-mind-map/venv`, which takes about 5 seconds. The SessionStart hook also prepares it in the background.

**The plugin contains:**

| Part | What it does |
|---|---|
| MCP server `mind-map` | Provides the `record`, `search`, `related`, `summarise_chat` and `status` tools |
| Skill `mind-map` | Tells Claude when and how to record, how to choose labels and types, how to use URLs and relationships, and that secrets are never recorded |
| `/mind-map:record` | Reviews the conversation so far and records it |
| SessionStart hook | Maps the Claude Code process to its session id, logs the session and reminds Claude the mind map is active |
| SessionEnd hook | Marks the session and its chat as ended |

**How the session is detected:** the hooks and the MCP server both walk up their process tree to the Claude Code process. The SessionStart hook writes `~/.claude-mind-map/sessions/<claude pid>.json`, and the server reads it. This keeps the session id correct after `/clear` and `/resume`. If the file is missing, the server falls back to `CLAUDE_CODE_SESSION_ID`.

## Claude Desktop chat

Claude Code plugins don't load in Claude Desktop's Chat tab. To use the mind map there, register the same server in `~/Library/Application Support/Claude/claude_desktop_config.json`, then fully quit and reopen Claude:

```json
{
  "mcpServers": {
    "mind-map": {
      "command": "/opt/homebrew/bin/python3",
      "args": ["/Users/james/git/mine/claude-mind-map/scripts/launch.py", "mcp"],
      "env": {
        "MINDMAP_SOURCE": "claude-desktop",
        "MINDMAP_PYTHON": "/opt/homebrew/bin/python3"
      }
    }
  }
}
```

- **Use absolute paths.** The desktop app starts servers with a minimal PATH.
- **How chats are tracked:** each Chat conversation gets a `desk:` chat id on its first `record` call, and Claude passes it back on later calls.
- **Links come later:** those chats stay unresolved, with no link, until the claude.ai export importer (phase 4) matches them to their `claude.ai/chat/...` URLs.
- **No automatic reminder:** Chat has no hooks, so Claude relies on the server's instructions. For better recording, you can upload `skills/mind-map` as a custom skill in Claude's settings.

## Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest
```

## MCP tools

| Tool | Purpose |
|---|---|
| `record` | Add entities and relationships for this conversation |
| `search` | Find existing entities so they get reused |
| `related` | Show past chats and linked entities for an entity |
| `summarise_chat` | Set a summary and title for this conversation |
| `status` | Show the database path, the detected session and counts |

The data lives in `~/.claude-mind-map/graph.db`. Set `MINDMAP_HOME` or `MINDMAP_DB` to use a different location.
