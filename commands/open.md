---
description: Open the mind map app (Streamlit, localhost only)
---

Start the mind map UI for the user. Run this command in the background with the Bash tool (`run_in_background: true`), because it keeps running:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/launch.py" app $ARGUMENTS
```

The first run installs Streamlit into the plugin's private virtualenv, which takes about a minute. When it is ready, tell the user the app is at http://localhost:8501 (or the port they passed). It opens in their browser automatically. It binds to localhost only.
