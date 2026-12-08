---
description: Open the mind map app (Streamlit, localhost only)
argument-hint: "[port]"
---

Call the mind-map `open_mind_map` tool (pass the port if one is given in: $ARGUMENTS). It starts the app if it isn't already running and opens it in the user's browser.

Tell the user the URL it returns. If it says the app is still starting, explain that the first run installs Streamlit, which takes about a minute, and the browser opens by itself when it's ready. The app binds to localhost only, and its Quit button (or `close_mind_map`) stops it.
