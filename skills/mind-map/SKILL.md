---
name: mind-map
description: Record and recall the user's work in their local mind map (knowledge graph). Use throughout any conversation in which tickets, topics, repositories, PRs, services, decisions or bugs come up, so they are recorded with the mind-map `record` tool; and whenever the user asks about past work ("what did we do on PROJ-123?", "have we looked at this before?", "which chats touched the billing service?"), use `related` and `search`.
---

# Mind map

The user keeps a local knowledge graph of their work with Claude. You decide
what goes in it, from the conversation's context. The graph is only as good as
what you record, so record as you go rather than only at the end.

Tools (from the `mind-map` MCP server): `record`, `search`, `related`,
`similar_chats`, `set_link`, `trim_node`, `summarise_chat`, `status`.

Use `trim_node` only when the user asks to trim or remove something from the
map. A trimmed entity can come back, but not reconnected to what it was linked
to when trimmed. If `record` notes a skip because the user trimmed it, accept
that; don't try to restore the link under another name.

## When to record

Call `record` when something worth finding again comes up, such as:

- a ticket or reference (JIRA key, GitHub issue or PR, incident number, ADR);
- a repository, service, library, document or dataset that is being worked on;
- a decision that was made, a bug that was found or fixed, or a design that was settled;
- the main topics of the conversation.

Several small calls through a conversation are better than one at the end.
Skip throwaway details: individual files that were opened, shell commands,
generic words such as "code" or "fix".

## Choosing labels

- Use the canonical name: `PROJ-123`, not "the ticket". Use `payments-service`, not "the payments thing".
- Topics: two to four words in title case, such as `OAuth Login` or `Invoice Export`.
- **Search first.** Before creating a label you have not used in this conversation,
  call `search`. Reuse the existing label exactly, even if you would have worded it
  differently. Check the `similar` list too.
- The user merges duplicates in the app (or asks you to: use `merge_nodes`, keeping the name they want shown). Avoid near-duplicates, but don't worry
  about the odd one.

## Choosing types

You choose the type. Keep the set small and consistent, because each type gets
its own colour. Prefer these:

`topic`, `jira`, `issue`, `pr`, `repo`, `service`, `library`, `doc`, `decision`,
`bug`, `incident`, `person`, `team`, `commit`, `environment`

Create a new type only when none of these fit. Use `search` with a `type` to see
what already exists.

## URLs

Links are what make the map useful later: the user clicks a node to get back to
the ticket, PR or page. Give every entity that lives somewhere on the web its
`url` whenever this conversation showed or used it:

- **Tickets:** the JIRA browse URL from the JIRA tools' results, or one the user
  pasted. After one key in a project has its link, the server fills in the
  project's other keys automatically.
- **Code:** PR, issue and repo URLs from `gh` or git remotes.
- **Documentation:** every page you read, fetched, searched or cited, e.g. a
  Microsoft Learn, vendor or Confluence page. Link the entity to the page that
  explains it best.
- **Products, libraries and tools:** their official page, if one came up.

The `record` result lists `missing_links`: linkable entities still without a
link. If you know any of them from this conversation, add them with `set_link`
(it doesn't count a new mention). Also use `set_link` to correct a wrong link.

Never guess a URL or build one from a pattern you haven't seen work in this
conversation. Links must be plain `http(s)`.

## Relationships

Add `relations` when the conversation makes the connection clear. Use short verb
phrases from the source's point of view:

`implements`, `fixes`, `blocks`, `depends on`, `part of`, `relates to`,
`replaces`, `decided for`, `caused by`, `documents`, `owned by`

Use a `weight` above 1 (up to 10) for strong, central links.

## Conversation details

- Pass `model` (your model id) on your first `record` call.
- Pass a short `chat_title` once the conversation's purpose is clear.
- Near the end, or once the outcome is clear, call `summarise_chat` with one or two
  sentences on what was done or decided.
- In Claude Code the conversation is detected for you. Anywhere else, the first
  call returns a `chat_id`: pass it on every later call.
- If you know this conversation's own claude.ai link (`https://claude.ai/chat/<id>`
  or `https://claude.ai/code/session_<id>`), pass it as `chat_url`. Then the chat
  can be reopened from the mind map.
- Only ever write through these tools. Never open `~/.claude-mind-map/graph.db`
  directly, for example from a VM or a script. It can corrupt the database, and
  it skips the secret guard. If the tools aren't available, tell the user.

## Recalling past work

When the user asks about earlier work, call `related` with the entity's label.
It returns linked entities, past conversations (with a `url` or a `resume_cmd`
to reopen them) and entities often discussed alongside it. Use `search` when you
don't know the exact label.

When the user asks whether they've discussed something like the current
conversation before, call `similar_chats` (in Claude Code it defaults to this
session; elsewhere pass the `chat_id`). It ranks past chats by the entities they
share, with a score from 0 to 1 and links to reopen them. Mention a strong match
(roughly 0.3 or more) when it would save the user repeating earlier work.

## Never record secrets

Never put tokens, API keys, passwords, connection strings, signed URLs or
personal credentials in any label, summary, title or URL. The server rejects
them and reports what it rejected. If that happens, rephrase without the secret.
Don't retry the same value.

## Opening the app

When the user asks to open, show or launch their mind map, call `open_mind_map`
and give them the URL it returns. Call `close_mind_map` when they ask to close or
stop it. Never start the app with shell commands.
