# Claude Mind Map

A local knowledge graph of your work with Claude. While a conversation is going on, Claude records topics, tickets, repositories, decisions and the relationships between them through a local MCP server. A Streamlit app (coming in phase 3) shows them as a 3D mind map.

See [DESIGN.md](DESIGN.md) for the full design.

## Status

- **Phase 1** (done): storage, secret guard and the MCP server.
- **Phase 2** (done): the Claude Code plugin, with the skill, the `/mind-map:record` command and session hooks.
- **Phase 3** (done): the Streamlit 3D mind map.
- Still to come: importers, alias merging and tuning for Claude Desktop chat.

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

## The mind map app

Start it from a terminal:

```bash
python3 scripts/launch.py app
```

Or run `/mind-map:open` in Claude Code. It serves on http://localhost:8501, bound to localhost only, and opens your browser. The first run installs Streamlit into the private virtualenv. Pass a port to use a different one, e.g. `python3 scripts/launch.py app 8600`.

- **3D force graph** (with a 2D option). Node size grows with the number of mentions. Chats are white cubes.
- **Colour** shows a type family: blue for work items, orange for systems and code, green for topics and decisions, grey for other types. A network graph can put any two nodes side by side, and only three hues stay distinguishable across all pairs (checked with the dataviz palette validator). Labels, the legend, tooltips and the table view show each node's exact type.
- **Clicking a node** flies the camera to it, highlights its neighbours and opens its details: summary, link, aliases, relationships and conversations. ⌘/Ctrl-click opens the node's URL directly.
- **Opening conversations:** claude.ai chats open by URL. Claude Code sessions show their `claude --resume` command, and on macOS there's a **Resume in Terminal** button.
- **Filters:** source, type, project, model, date range and minimum mentions. You can also search, hide chats (entities discussed together are then linked directly) and switch to a table view.
- **Works offline:** the graph library is bundled locally in `src/mindmap/app/component/vendor.js`. To rebuild it, run `npm install && npm run build` in `tools/vendor`.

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
