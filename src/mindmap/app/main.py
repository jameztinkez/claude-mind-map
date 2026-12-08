"""Claude Mind Map: Streamlit UI.

Run with ``python3 scripts/launch.py app`` (binds to localhost only).
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from mindmap.config import db_path
from mindmap.db import ForeignHostError, connect
from mindmap.graphdata import (
    FAMILIES, CHAT_COLOR, SOURCE_LABELS, Filters, build_graph, chat_detail, entity_detail,
    entity_table, load_snapshot, options,
)

COMPONENT_DIR = Path(__file__).parent / "component"
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9\-]{8,64}$")

st.set_page_config(page_title="Claude Mind Map", page_icon="🧠", layout="wide")
graph_component = components.declare_component("mind_map_graph", path=str(COMPONENT_DIR))

st.markdown("""
<style>
  .block-container { padding-top: 3.6rem; padding-bottom: 1rem; }
  .legend { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 0 0 8px 0; font-size: 0.85rem; }
  .legend .item { display: flex; align-items: center; gap: 6px; }
  .legend .sw { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
  .legend .sq { border-radius: 2px; }
  .legend .types { opacity: 0.65; }
</style>
""", unsafe_allow_html=True)


# --------------------------------------------------------------------- data

def load():
    conn = connect(db_path())
    try:
        return load_snapshot(conn)
    finally:
        conn.close()


try:
    snap = load()
except ForeignHostError as e:
    st.error(str(e))
    st.stop()

opts = options(snap)
ss = st.session_state
ss.setdefault("selected", None)
ss.setdefault("last_click", None)
ss.setdefault("focus", None)


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def select(node_id: str | None, focus: bool = True) -> None:
    ss.selected = node_id
    if focus and node_id:
        ss.focus = node_id


# ------------------------------------------------------------------ sidebar

with st.sidebar:
    st.title("🧠 Mind map")
    query = st.text_input("Search", placeholder="Label, e.g. PROJ-123", key="query")

    st.subheader("Filters")
    sources = st.multiselect("Source", opts.sources, format_func=lambda s: SOURCE_LABELS.get(s, s),
                             placeholder="All sources")
    types = st.multiselect("Types", opts.types, placeholder="All types")
    projects = st.multiselect("Projects", opts.projects, format_func=lambda p: Path(p).name or p,
                              placeholder="All projects") if opts.projects else []
    models = st.multiselect("Models", opts.models, placeholder="All models") if opts.models else []
    since = until = None
    if opts.first and opts.last:
        picked = st.date_input("Active between", value=(opts.first, opts.last),
                               min_value=opts.first, max_value=opts.last)
        if isinstance(picked, (tuple, list)) and len(picked) == 2:
            since, until = picked
    min_mentions = st.slider("Minimum mentions", 1, 10, 1)

    st.subheader("View")
    show_chats = st.toggle("Show chats", value=True,
                           help="Off: entities discussed in the same chats are linked directly.")
    dims = 3 if st.radio("Layout", ["3D", "2D"], horizontal=True) == "3D" else 2
    labels = st.radio("Labels", ["top", "all", "none"], horizontal=True,
                      format_func={"top": "Top 40", "all": "All", "none": "None"}.get)
    height = st.slider("Height", 480, 1200, 720, step=40)
    if st.button("Reload data", width="stretch"):
        st.rerun()

    s = {"chats": len(snap.chats), "entities": sum(1 for i in snap.nodes if snap.primary(i) == i)}
    st.caption(f"{s['entities']} entities · {s['chats']} chats · {len(snap.edges)} relationships")
    st.caption(f"Database: `{db_path()}`")

filters = Filters(
    sources=set(sources) or None, types=set(types) or None, projects=set(projects) or None,
    models=set(models) or None, since=since, until=until, min_mentions=min_mentions,
    show_chats=show_chats,
)
graph = build_graph(snap, filters)

# Search: focus a match.
if query:
    q = query.casefold().strip()
    matches = [n for n in graph["nodes"] if q in n["label"].casefold()]
    exact = [n for n in matches if n["label"].casefold() == q]
    if exact or len(matches) == 1:
        target = (exact or matches)[0]["id"]
        if ss.get("searched") != (query, target):
            ss.searched = (query, target)
            select(target)
    elif matches:
        with st.sidebar:
            choice = st.selectbox(f"{len(matches)} matches", [n["id"] for n in matches],
                                  format_func=lambda i: next(n["label"] for n in matches if n["id"] == i),
                                  index=None, placeholder="Pick one to focus")
            if choice and ss.get("searched") != (query, choice):
                ss.searched = (query, choice)
                select(choice)
    else:
        st.sidebar.caption("No matches in the current view.")


# ------------------------------------------------------------------- legend

def legend_html() -> str:
    present = {n["family"] for n in graph["nodes"]}
    shown_types: dict[str, set[str]] = {}
    for n in graph["nodes"]:
        if n["kind"] == "entity":
            shown_types.setdefault(n["family"], set()).add(n["type"])
    items = []
    for fam, spec in FAMILIES.items():
        if fam not in present:
            continue
        t = ", ".join(sorted(shown_types.get(fam, ())))
        items.append(f'<span class="item"><span class="sw" style="background:{spec["color"]}"></span>'
                     f'{html.escape(spec["label"])} <span class="types">({html.escape(t)})</span></span>')
    if "chat" in present:
        items.append(f'<span class="item"><span class="sw sq" style="background:{CHAT_COLOR}"></span>'
                     'Chats</span>')
    return '<div class="legend">' + "".join(items) + "</div>"


# ------------------------------------------------------------- detail panel

def open_in_terminal(session_id: str, project: str | None) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("Opening Terminal is only supported on macOS")
    if not SESSION_ID_RE.match(session_id or ""):
        raise ValueError("invalid session id")
    cmd = f"claude --resume {session_id}"
    if project and os.path.isdir(project):
        cmd = f"cd {shlex.quote(project)} && {cmd}"
    applescript_cmd = cmd.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'tell application "Terminal" to do script "{applescript_cmd}"',
                    "-e", 'tell application "Terminal" to activate'], check=True, timeout=15,
                   capture_output=True)


def resume_command(chat: dict) -> str | None:
    sid = chat.get("session_id")
    if not sid or not SESSION_ID_RE.match(sid):
        return None
    project = chat.get("project")
    return f"cd {shlex.quote(project)} && claude --resume {sid}" if project else f"claude --resume {sid}"


def chat_links(chat: dict, key: str) -> None:
    if chat.get("url"):
        st.link_button("Open conversation ↗", chat["url"], width="stretch")
    cmd = resume_command(chat)
    if cmd:
        st.code(cmd, language="bash")
        if sys.platform == "darwin" and st.button("Resume in Terminal", key=f"term-{key}",
                                                  width="stretch"):
            try:
                open_in_terminal(chat["session_id"], chat.get("project"))
                st.toast("Opened in Terminal")
            except Exception as e:  # noqa: BLE001 - show any failure to the user
                st.error(f"Could not open Terminal: {e}")
    if not chat.get("url") and not cmd:
        st.caption("No link yet. It appears once the claude.ai export is imported.")


def show_entity(node_id: int) -> None:
    d = entity_detail(snap, node_id)
    if d is None:
        st.info("That entity no longer exists.")
        return
    color = FAMILIES[d["family"]]["color"]
    st.markdown(f'<span style="display:inline-block;width:10px;height:10px;border-radius:50%;'
                f'background:{color};margin-right:6px"></span>**{html.escape(d["type"])}**',
                unsafe_allow_html=True)
    st.subheader(d["label"], anchor=False)
    if d["summary"]:
        st.write(d["summary"])
    if d["url"]:
        st.link_button("Open link ↗", d["url"], width="stretch")
    if d["aliases"]:
        st.caption("Also known as: " + ", ".join(d["aliases"]))
    st.caption(f"{plural(d['mentions'], 'mention')} in {plural(len(d['chats']), 'chat')}")

    if d["relations"]:
        st.markdown("**Relationships**")
        for i, r in enumerate(d["relations"]):
            arrow = "→" if r["direction"] == "out" else "←"
            if st.button(f"{arrow} {r['relation']}: {r['label']}", key=f"rel-{i}-{r['id']}",
                         width="stretch"):
                select(f"n:{r['id']}")
                st.rerun()

    st.markdown("**Conversations**")
    for c in d["chats"]:
        title = c.get("title") or "Untitled chat"
        with st.expander(f"{title} · {SOURCE_LABELS.get(c['source'], c['source'])}"):
            if c.get("summary"):
                st.write(c["summary"])
            st.caption(f"Updated {c['updated_at'][:10]} · {plural(c['mentions'], 'mention')}"
                       + (f" · {', '.join(c['models'])}" if c.get("models") else ""))
            chat_links(c, c["id"])
            if st.button("Show this chat", key=f"chat-{c['id']}", width="stretch"):
                select(f"c:{c['id']}")
                st.rerun()


def show_chat(chat_id: str) -> None:
    c = chat_detail(snap, chat_id)
    if c is None:
        st.info("That chat no longer exists.")
        return
    st.markdown(f"**Chat · {html.escape(SOURCE_LABELS.get(c['source'], c['source']))}**")
    st.subheader(c["label"], anchor=False)
    if c.get("summary"):
        st.write(c["summary"])
    meta = [f"Started {c['started_at'][:10]}"]
    if c.get("project"):
        meta.append(Path(c["project"]).name)
    if c.get("models"):
        meta.append(", ".join(c["models"]))
    st.caption(" · ".join(meta))
    chat_links(c, c["id"])
    st.markdown("**Discussed**")
    for e in c["entities"]:
        if st.button(f"{e['label']} ({e['type']})", key=f"ent-{e['id']}", width="stretch"):
            select(f"n:{e['id']}")
            st.rerun()


# --------------------------------------------------------------------- page

st.markdown(legend_html(), unsafe_allow_html=True)
graph_col, detail_col = st.columns([3, 1], gap="medium")

with graph_col:
    payload = json.dumps(graph, separators=(",", ":"), sort_keys=True)
    clicked = graph_component(
        graph=payload,
        data_key=hashlib.sha1(payload.encode()).hexdigest(),
        dims=dims, labels=labels, height=height,
        selected=ss.selected, focus=ss.focus,
        key="graph", default=None,
    )
    if clicked and clicked.get("t") != ss.last_click:
        ss.last_click = clicked.get("t")
        select(clicked.get("selected"), focus=False)
        st.rerun()

with detail_col:
    sel = ss.selected
    if sel and sel.startswith("n:") and sel[2:].isdigit():
        show_entity(int(sel[2:]))
    elif sel and sel.startswith("c:"):
        show_chat(sel[2:])
    else:
        st.subheader("Details", anchor=False)
        st.caption("Click a node to see its conversations, links and relationships. "
                   "⌘/Ctrl-click a node to open its link directly.")

with st.expander("Table view", expanded=False):
    rows = entity_table(snap, graph)
    if rows:
        st.dataframe(rows, width="stretch", hide_index=True,
                     column_config={"URL": st.column_config.LinkColumn("URL")})
    else:
        st.caption("No entities in the current view.")
