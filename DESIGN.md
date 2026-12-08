# Claude Mind Map — Design

A local-only knowledge graph of work done with Claude. Claude records the keywords, entities and relationships in each conversation as the conversation happens. A Streamlit app shows them as a colour-coded 3D mind map, with clickable links back to the conversations and to external systems such as JIRA.

## Principles

1. **Claude decides the content.** Claude chooses keywords, entity types, relationships and URLs from the conversation, because it has the context: for example, it knows the JIRA base URL when it is using the JIRA MCP server. Nothing is hard-coded, apart from a safety filter.
2. **Everything stays local.** One database file, a Streamlit app bound to `localhost`, and no outbound calls from the app.
3. **No secrets, ever.** Tokens, keys and passwords are never stored as nodes, labels, edges or URL parameters. The server enforces this; it is not left to the prompt.
4. **No raw transcripts.** The database holds keywords, short summaries and links only.
5. **All models.** Conversations are captured whichever Claude model was used. The model is stored as metadata and can be used as a filter.

## Components (one plugin)

| Piece | Role |
|---|---|
| **MCP server** (`mind-map`, stdio, Python) | Tools Claude calls during a conversation, for writing and querying. The same server is registered in Claude Code and in Claude Desktop chat. |
| **Skill** | Tells Claude when and how to record: what makes a good keyword, how to pick types, linking and URLs, and the secrets rule. |
| **Hooks** | `SessionStart` maps the Claude Code process to its session id (so the MCP server can find it, even after `/clear`), logs the session and adds a short reminder to Claude's context. `SessionEnd` marks the session and its chat as ended. All sessions are kept in a `sessions` table, so the importer can find ones that were never recorded. |
| **Importers** | Backfill from `~/.claude/projects/*/*.jsonl` and from the claude.ai data export. Chats are created with their real metadata and queued. Claude then works through the queue in a session (`/mind-map:backfill`), reading digests built on demand with secrets redacted, and records the keywords itself. No separate API key or headless login is needed. |
| **Streamlit app** | 3D or 2D graph, filters, search, a detail panel, alias management. |

## Capture by conversation type

| Source | Live capture | Conversation ID | Link target |
|---|---|---|---|
| Claude Code (CLI and desktop Code tab) | MCP tools | `CLAUDE_CODE_SESSION_ID` env var (still to verify that the MCP server inherits it) | `claude --resume <id>` from the project directory. The app can launch it locally. A desktop deep link is to be investigated. |
| Claude Desktop chat | MCP tools (local MCP in `claude_desktop_config.json`) | Not visible to Claude, so the chat is stored as *unresolved* with a title and time | `https://claude.ai/chat/<uuid>`, filled in when the export is imported |
| claude.ai in a browser | None (a browser cannot reach a local MCP server) | From the export | `https://claude.ai/chat/<uuid>` |

The claude.ai export (`conversations.json`) is used in two ways: to backfill history, and to reconcile unresolved Desktop chats to their URLs by matching title and time.

## MCP tools (first draft)

- `record(chat, entities[], relations[])`: adds or updates nodes and edges for the current conversation.
  - `entities`: `{label, type, url?, summary?}`. `type` is free text chosen by Claude, for example `topic`, `jira`, `repo`, `pr`, `service`, `decision`, `bug`, `library`.
  - `relations`: `{from, to, relation, weight?}`, for example `PROJ-123 —implements→ OAuth login`.
- `search(query, type?)`: finds existing nodes, so Claude reuses `OAuth login` instead of creating `oauth-login-flow`.
- `related(label, depth?)`: past chats and entities linked to something. This gives Claude long-term memory.
- `summarise_chat(summary, title?)`: a one-line summary of the conversation.

## Storage

**SQLite with NetworkX**, at `~/.claude-mind-map/graph.db` in WAL mode, so the hook, the MCP server and Streamlit can use it at the same time. The database sits behind a small repository layer so it can be replaced later.

Alternatives considered:
- **Neo4j**: a JVM server is too much to run for a personal tool.
- **Embedded graph databases**: the options are less stable and add a dependency.
- At this scale (thousands of nodes) SQLite with NetworkX handles similarity, clustering and shortest paths in memory.

```
chats(id, source, title, url, resume_cmd, project, models, started_at, ended_at, summary, resolved)
nodes(id, label, type, url, summary, alias_of NULL, created_at, updated_at)
mentions(chat_id, node_id, weight, first_seen)        -- chat ↔ keyword
edges(src_node, dst_node, relation, weight, chat_id)  -- keyword ↔ keyword (Claude-decided)
```

- Chat↔chat similarity is calculated from shared mentions (`similarity.py`). Each chat is a vector of the entities it mentions, weighted by `(1 + log count) × idf`, so rarer entities count more. The score is 0.6 × the cosine of those vectors plus 0.4 × the cosine of vectors expanded to related entities at 0.35 of their weight. Pairs below 0.10 aren't called similar, and the map links each chat to at most its 3 closest chats.
- Aliases: `alias_of` points at the primary node. Queries and the UI resolve to the primary.

## Secret guard (server-side, applied to every write)

A write is rejected or cleaned when it contains:
- **Known token prefixes**: `sk-`, `ghp_`, `gho_`, `xox[bp]-`, `AKIA`, `AIza`, and JWTs (`eyJ…`).
- **Credentials as text**: `Bearer …`, and `password=` / `secret=` / `token=` patterns.
- **High-entropy strings**: long strings with a mixed character set.
- **Sensitive URL parts**:
  - only `http`/`https` links are accepted, and any URL with credentials in its authority (`user:pass@`) is rejected;
  - query parameters with sensitive names (`token`, `sig`, `X-Amz-*`, `code`, …) or secret-looking values are removed, and harmless ones such as `pageId` are kept;
  - fragments containing `=` (such as `#access_token=…`) are removed;
  - webhook URLs (Slack, Discord, Teams), which carry their secret in the path, are rejected.
- **Identifiers that could be keys**: UUIDs and hex strings of 24 or more characters are rejected as labels. A full 40-character git SHA is allowed only for `commit`-type entities.
- **Size limits**: labels can be at most 120 characters and summaries 500, which keeps transcript text out.

Rejected writes are dropped and counted, never stored.

## Single-host database

SQLite WAL coordinates through shared memory (`-shm`), and that doesn't work across a VM folder mount. A sidecar file, `graph.db.host`, records which OS owns the database, and any other OS is refused before SQLite opens it. All writes go through the MCP server. This guards against cases like a cloud chat writing through a Linux VM.

## Streamlit UI

- **Graph**: [3d-force-graph](https://github.com/vasturiano/3d-force-graph) embedded as a component, with a 2D toggle.
- **Colour**: by entity type, from a palette. New types Claude creates get colours automatically, and you can override them.
- **Size**: by number of mentions.
- **Chats**: shown as a distinct node shape.
- **Clicking**:
  - an entity opens a detail panel with its linked chats and its URL;
  - a chat opens the conversation (a claude.ai URL, or a resume command for Claude Code).
- **Filters**: source, project, model, type, date range, search.
- **Aliases**: select two or more nodes, choose the primary, and merge them. This can be undone.

## Build phases

1. ✅ **Core**: schema, repository layer, secret guard, and the MCP server with `record` and `search`. Verify the session ID is available.
2. ✅ **Skill and hook**: packaged as a plugin; try it out in real Claude Code sessions.
3. ✅ **Streamlit app**: 3D graph, colours, click-through, filters.
4. ✅ **Importers**: backfill Claude Code transcripts, the claude.ai export, and reconciliation. Accept both `claude.ai/chat/<uuid>` and `claude.ai/code/session_<id>` links; record tools already take a `chat_url`.
5. ✅ **Aliases and similarity**: the merge UI, relationship editing and chat↔chat similarity.
6. 🟡 **Claude Desktop chat** (server registered; skill tuning still to do): register the MCP server there and tune the skill for chat use.
