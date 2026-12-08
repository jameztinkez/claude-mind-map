---
description: Backfill the mind map from past Claude Code sessions or a claude.ai export
argument-hint: "[path to claude.ai export .zip] [number of chats, default 10]"
---

Backfill the user's mind map from past conversations, following the mind-map skill. Arguments: $ARGUMENTS

1. **Queue**:
   - If the arguments include a path to a claude.ai export (`.zip` or `conversations.json`), call `import_claude_ai` with it.
   - Otherwise call `import_claude_code`.
   - Report the counts briefly.
2. **Record**: work through up to N conversations (a number in the arguments, default 10). Call `next_import` with a limit of 3, then for each item:
   - read its digest and decide which entities and relationships are worth remembering, as you would live. `search` first, so existing labels are reused. Add URLs only when they appear in the digest;
   - call `record` with `chat_id` set to the item's `chat_id`. Don't pass `model`, because it wasn't your conversation;
   - call `summarise_chat` with the same `chat_id` and one or two sentences;
   - call `finish_import` with that `chat_id`. If the conversation had nothing worth keeping (a one-off question, a test), use `skipped: true` instead of recording it.
3. **Stop** after N conversations or when the queue is empty. Report what you recorded and how many are still pending, so the user can run `/mind-map:backfill` again.

Never record secrets from a digest, even ones that slipped past redaction.
