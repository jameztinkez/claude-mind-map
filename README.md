# Claude Mind Map

A local knowledge graph of your work with Claude. While a conversation is going on, Claude records topics, tickets, repositories, decisions and the relationships between them through a local MCP server. A Streamlit app shows them as a 3D or 2D mind map, styled like a starship console.

See [DESIGN.md](DESIGN.md) for the full design.

## Status

- **Phase 1** (done): storage, secret guard and the MCP server.
- **Phase 2** (done): the Claude Code plugin, with the skill, the `/mind-map:record` command and session hooks.
- **Phase 3** (done): the Streamlit 3D mind map.
- **Phase 4** (done): backfill from past Claude Code sessions and the claude.ai export.
- **Phase 5**: alias merging, relationship editing and chat↔chat similarity are in the app.
- Still to come: tuning for Claude Desktop chat.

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

Ask Claude to **open the mind map** in any session (or run `/mind-map:open`). It starts the app if it isn't running and opens your browser at http://localhost:8501, bound to localhost only. If that port is busy, it picks the next free one. Ask Claude to close it, run `/mind-map:close`, or press **Quit** in the app's sidebar: that stops the server and shows an "offline" screen. Browsers only let a page close tabs that a script opened, so you may need to close the tab yourself. The first run installs Streamlit into the private virtualenv, which takes about a minute.

From a terminal: `python3 scripts/launch.py app [port]`.

- **3D or 2D:** the **3D** and **2D** buttons on the console frame switch views. 2D is a flat canvas you can pan and zoom. Node size grows with the number of mentions, and chats are peach capsules or cubes.
- **Clusters:** clicking a node focuses its cluster (the nodes connected to it). Every unconnected cluster leaves the screen until you press **Exit cluster**, press Esc or click the background.
  - Zoomed out, the arrow keys move the view around the map (hold Shift to move further). Inside a cluster, they step through clusters, largest first: ←/→ one at a time, ↑/↓ ten at a time. The ‹ › « » buttons on the bottom bar step through clusters from either view. The side panel shows which cluster you're on, e.g. "2/14".
- **Colour** shows a type family: orange for work items, blue for systems and code, rose for topics and decisions, grey for other types. Only three hues stay distinguishable across all pairs on the black console background (checked with the dataviz palette validator). The console's own frame colours are decoration only. Labels, the legend, tooltips and the table view show each node's exact type.
- **Clicking a node** also highlights its neighbours and opens its details: summary, link, aliases, relationships and conversations. ⌘/Ctrl-click opens the node's URL directly.
- **Links:** the info panel on the right collects a node's web links: its own, its related nodes' and the claude.ai pages of its conversations. Click one to open it in a new tab.
- **Opening conversations in Claude Desktop:** each conversation has an **Open in Claude Desktop** link.
  - claude.ai chats and web Code sessions use `claude://claude.ai/...`.
  - Local Claude Code sessions use `claude://resume?session=<id>`, which opens the session in Desktop's Code tab and imports it first if needed.
  - Chats that exist on claude.ai also get an **Open on claude.ai** link.
- **Full screen:** the **Full screen** button on the console bar hides the sidebar and page header and puts the browser into full screen. Where the browser refuses, the same layout still fills the window. The map always sizes itself to the screen space left below it.
- **Table:** the **Table** button on the console bar swaps the map for a sortable table of the same entities, with clickable links. Clicking a row shows its details, and **Map** switches back.
- **Refresh:** the **Refresh** button on the console bar loads anything Claude has recorded since the page opened. Nodes already on screen keep their places.
- **Links:** open **Edit link, aliases & relationships** in a node's info panel to add, change or remove its web link. Claude adds links as it records (JIRA, PRs, docs pages it read) and can fix one with the `set_link` tool. Once one JIRA key in a project has a link, the project's other keys get one too. A Claude Desktop chat with no link has a box where you paste its claude.ai address.
- **Titles:** with **Labels: Auto**, a zoomed-out map shows only each cluster's central node's title; inside a cluster, every node shows its title. Zoomed out, clusters are laid out in rows, largest first, with no more side by side than their titles fit across the screen. A title that would overlap a bigger cluster's title is hidden until you zoom in or move the view.
- **Trimming:** to delete a node, open **Edit link, aliases & relationships** in its info panel and use **Trim**. To delete several at once, use **Trim nodes** in the sidebar; it shows each node's mention count, so noise is easy to spot. Trimming deletes the node, its aliases, mentions and relationships, and keeps the chats. It can't be undone. By default, Claude won't reconnect a trimmed node to what it was linked to: its related entities and the chats that mentioned it. It can still be recorded again with anything else, since a new connection may be valid. The sidebar's **Kept apart** list shows each block, and **Allow back** removes it. You can also ask Claude to trim something, using the `trim_node` tool.
- **Similar chats:** a chat's info panel lists the chats most like it, with a score and the entities they share; click one to go to it. On the map, lilac links join each chat to its closest chats (hover for the score and why). Turn them off with **Similar chat links** in the sidebar. Claude can find them too with the `similar_chats` tool.
- **Aliases and relationships:** open **Edit link, aliases & relationships** in a node's info panel.
  - **Merge another node into this one** makes a duplicate (e.g. `k8s` into `Kubernetes`) an alias. You choose which name the map shows, and the merged node's chats and relationships move across.
  - Each alias has **Show this name** (make it the displayed name) and **Split off** (make it a separate node again).
  - **Add a relationship with** picks another node, the direction and a phrase. You can reuse an existing phrase or type a new one. Each relationship also has a remove button.
  - You can also ask Claude, e.g. "merge k8s into Kubernetes" (the `merge_nodes` tool) or "record that payments-service depends on PROJ-77".
- **Filters:** source, type, project, model, date range and minimum mentions. You can also search, and hide chats (entities discussed together are then linked directly).
- **Works offline:** the graph library is bundled locally in `src/mindmap/app/component/vendor.js`. To rebuild it, run `npm install && npm run build` in `tools/vendor`.

## Backfilling past conversations

In Claude Code, run:

```text
/mind-map:backfill                      # past Claude Code sessions, 10 at a time
/mind-map:backfill ~/Downloads/data-2026-12-08.zip 20   # a claude.ai export, 20 at a time
```

1. **Queue:** the import tool creates chat records with each conversation's real title, dates, models and link: a `claude --resume` command for Claude Code sessions, or a `claude.ai/chat/<uuid>` URL for exported chats. It queues them for Claude.
   - It skips sessions that were already recorded live, very short ones and the current session.
2. **Record:** Claude reads one digest at a time and records entities, relationships and a summary into that chat, just as it would live. Each digest is the conversation's text, trimmed to about 12k characters (the start and end are kept). Anything that looks like a secret is redacted first. Claude marks trivial chats as skipped.
3. **Run it again** to continue. The queue remembers what's done.

**Desktop chats get linked too:** importing a claude.ai export also links Desktop chats that were recorded live without a link. It matches them to their export conversation by time, using the titles to break ties, and gives them a `claude.ai/chat/...` URL.

**Getting the export:** on claude.ai, go to Settings → Privacy → Export data. You'll get a download link by email. Pass the `.zip` as it is, or the `conversations.json` inside it.

**Privacy:** the queue stores only a reference to the source file, never transcript text. Digests are built on demand and are never saved.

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
- **No automatic reminder:** Chat has no hooks, so Claude relies on the server's instructions. For better recording, upload the skill as a custom skill in Claude's settings (Capabilities → Skills). Build the zip with:
  ```bash
  cd skills && zip -r ../dist/mind-map-skill.zip mind-map
  ```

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
