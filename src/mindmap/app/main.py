"""Claude Mind Map: Streamlit UI.

Run with ``python3 scripts/launch.py app`` (binds to localhost only).
"""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from mindmap import appctl
from mindmap.config import db_path
from mindmap.db import ForeignHostError, connect
from mindmap.repo import Repo
from mindmap.similarity import similar_chats
from mindmap.graphdata import (
    FAMILIES, CHAT_COLOR, SOURCE_LABELS, Filters, build_graph, chat_detail, chat_open_links, entity_detail,
    entity_table, load_snapshot, options, references,
)

COMPONENT_DIR = Path(__file__).parent / "component"

st.set_page_config(page_title="Claude Mind Map", page_icon="🧠", layout="wide")
graph_component = components.declare_component("mind_map_graph", path=str(COMPONENT_DIR))

st.markdown("""
<style>
  :root { --c-orange: #ff9900; --c-peach: #ffcc99; --c-lilac: #cc99cc; --c-violet: #9999ff;
          --c-sky: #99ccff; --c-tan: #ffcc66; --c-red: #cc6666; --ink: #f7e3c4; --ink-2: #c9a678;
          --console-font: "Antonio", "Oswald", "Avenir Next Condensed", "Arial Narrow", "Helvetica Neue", sans-serif; }
  .stApp, .stApp p, .stApp label, .stApp li, .stApp button, .stApp input, .stApp summary,
  .stApp [data-testid="stMarkdownContainer"], .stApp [data-testid="stCaptionContainer"] {
    font-family: var(--console-font) !important; font-stretch: condensed; letter-spacing: .03em; }
  .stApp h1, .stApp h2, .stApp h3 { font-family: var(--console-font) !important; text-transform: uppercase;
    letter-spacing: .08em; color: var(--c-orange) !important; font-weight: 500; }
  header[data-testid="stHeader"] { background: #000; }
  .block-container { padding-top: 3.2rem; padding-bottom: 1rem; }

  /* Buttons become console pills */
  .stApp .stButton button, .stApp .stLinkButton a, .stApp .stDownloadButton button {
    border-radius: 999px; border: 0; background: var(--c-violet); color: #000 !important;
    text-transform: uppercase; letter-spacing: .08em; font-weight: 500; justify-content: flex-end; }
  .stApp .stButton button p, .stApp .stLinkButton a p { color: #000 !important; }
  .stApp .stButton button:hover, .stApp .stLinkButton a:hover { filter: brightness(1.15); color: #000 !important; }
  .stApp .stLinkButton a { background: var(--c-orange); }
  .st-key-quit button { background: var(--c-red) !important; }
  .st-key-reload button { background: var(--c-sky) !important; }

  /* Sidebar as a console rail */
  section[data-testid="stSidebar"] { background: #000; border-right: 0; }
  section[data-testid="stSidebar"] > div { border-left: 22px solid var(--c-lilac);
    border-top-left-radius: 0; }
  section[data-testid="stSidebar"] h3 { background: var(--c-orange); color: #000 !important;
    padding: 2px 12px; border-radius: 0 999px 999px 0; font-size: 1rem; margin-left: -1rem; }
  .stApp [data-baseweb="input"], .stApp [data-baseweb="select"] > div { border-radius: 4px; }
  [data-testid="stExpander"] details { border: 0; border-left: 6px solid var(--c-peach); border-radius: 0; }
  [data-testid="stExpander"] summary { text-transform: uppercase; letter-spacing: .06em; }
  .stApp code { color: var(--c-tan); }

  /* Header bar */
  .lcars-head { display: flex; align-items: stretch; gap: 6px; height: 34px; margin: 0 0 10px 0; }
  .lcars-head .cap { width: 34px; background: var(--c-orange); border-radius: 999px 0 0 999px; }
  .lcars-head .seg { background: var(--c-peach); width: 60px; }
  .lcars-head .grow { flex: 1; background: var(--c-lilac); }
  .lcars-head .end { width: 34px; background: var(--c-violet); border-radius: 0 999px 999px 0; }
  .lcars-head .title { color: var(--c-orange); font-family: var(--console-font); font-size: 28px; line-height: 34px;
    text-transform: uppercase; letter-spacing: .12em; padding: 0 8px; white-space: nowrap; }
  .lcars-head .stardate { color: var(--ink-2); font-family: var(--console-font); font-size: 13px; line-height: 34px;
    letter-spacing: .1em; padding: 0 8px; white-space: nowrap; }

  .legend { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 0 0 8px 0; font-size: 0.85rem;
            text-transform: uppercase; letter-spacing: .06em; }
  .legend .item { display: flex; align-items: center; gap: 6px; }
  .legend .sw { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
  .legend .sw.line { width: 16px; height: 3px; border-radius: 2px; vertical-align: middle; }
  .legend .sq { width: 16px; border-radius: 999px; }
  .legend .types { color: var(--ink-2); text-transform: none; letter-spacing: .02em; }
  .panel-head { background: var(--c-tan); color: #000; padding: 2px 12px; border-radius: 999px 0 0 999px;
    text-transform: uppercase; letter-spacing: .1em; font-family: var(--console-font); text-align: right;
    margin-bottom: 8px; }
  /* Full screen (toggled by the graph's Full screen button) */
  .mm-fs header[data-testid="stHeader"] { display: none; }
  .mm-fs section[data-testid="stSidebar"], .mm-fs [data-testid="stSidebarCollapsedControl"] { display: none; }
  .mm-fs .block-container { padding-top: 0.6rem; }

  /* The info panel scrolls on its own, so the map stays in view */
  .st-key-detail { max-height: calc(100vh - 150px); overflow-y: auto; overflow-x: hidden; padding-right: 6px; }
  .mm-fs .st-key-detail { max-height: calc(100vh - 110px); }
  .st-key-detail::-webkit-scrollbar { width: 8px; }
  .st-key-detail::-webkit-scrollbar-thumb { background: var(--c-lilac); border-radius: 8px; }

  /* Reference links in the info panel */
  .refs { display: flex; flex-direction: column; gap: 4px; margin: 2px 0 10px 0; }
  .refs a { display: block; text-decoration: none; padding: 4px 10px; border-left: 6px solid var(--c-sky);
            background: #0d0a07; border-radius: 0 12px 12px 0; color: var(--c-sky) !important; }
  .refs a:hover { background: #1b2430; }
  .refs a .t { display: block; text-transform: uppercase; letter-spacing: .05em; }
  .refs a .n { display: block; color: var(--ink-2); font-size: .78rem; word-break: break-all; }
  .refs a.desk { border-left-color: var(--c-orange); color: var(--c-orange) !important; }
  .offline { position: fixed; inset: 0; background: #000; z-index: 999999; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 12px; font-family: var(--console-font); text-transform: uppercase; }
  .offline .big { color: var(--c-orange); font-size: 42px; letter-spacing: .2em; }
  .offline .small { color: var(--ink-2); letter-spacing: .12em; }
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
ss.setdefault("dims", 3)
ss.setdefault("view", "map")
if ss.get("toast"):
    st.toast(ss.pop("toast"))
ss.setdefault("quitting", False)

if ss.quitting:
    st.markdown('<div class="offline"><div class="big">Mind map offline</div>'
                '<div class="small">The app has stopped · you can close this tab</div>'
                '<div class="small">Ask Claude to open the mind map to start it again</div></div>',
                unsafe_allow_html=True)
    # Browsers only let a page close tabs that a script opened; try anyway.
    components.html("<script>setTimeout(() => { try { window.top.close(); } catch (e) {} }, 150);</script>",
                    height=0)
    appctl.quit_self()
    st.stop()


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def select(node_id: str | None, focus: bool = True) -> None:
    ss.selected = node_id
    if focus and node_id:
        ss.focus = node_id


# ------------------------------------------------------------------ sidebar

with st.sidebar:
    st.title("Mind map")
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
    show_similar = st.toggle("Similar chat links", value=True, disabled=not show_chats,
                             help="Join each chat to its closest chats by the entities they share. "
                                  "Hover a link to see how similar and why.")
    labels = st.radio("Labels", ["top", "all", "none"], horizontal=True,
                      format_func={"top": "Auto", "all": "All", "none": "None"}.get,
                      help="Auto: zoomed out, only each cluster's central node has a title; "
                           "inside a cluster, every node has one.")
    trim_slot = st.container()   # filled at the end of the script, once trim_panel is defined
    if st.button("Quit", width="stretch", key="quit",
                 help="Stop the mind map server and close this tab"):
        ss.quitting = True
        st.rerun()

    s = {"chats": len(snap.chats), "entities": sum(1 for i in snap.nodes if snap.primary(i) == i)}
    st.caption(f"{s['entities']} entities · {s['chats']} chats · {len(snap.edges)} relationships")
    st.caption(f"Database: `{db_path()}`")

filters = Filters(
    sources=set(sources) or None, types=set(types) or None, projects=set(projects) or None,
    models=set(models) or None, since=since, until=until, min_mentions=min_mentions,
    show_chats=show_chats, show_similar=show_similar,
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
    if any(l["kind"] == "similar" for l in graph["links"]):
        items.append('<span class="item"><span class="sw line" style="background:#cc99cc"></span>'
                     'Similar chats</span>')
    return '<div class="legend">' + "".join(items) + "</div>"


# ------------------------------------------------------------- detail panel

def link_list(links: list[dict]) -> str:
    """Clickable links as console rows. URLs are https:// or claude:// (built here, never stored)."""
    rows = []
    for link in links:
        url = link["url"]
        if not url.startswith(("https://", "http://", "claude://")):
            continue
        desk = url.startswith("claude://")
        target = "" if desk else ' target="_blank" rel="noopener noreferrer"'
        note = link.get("note") or ("Claude Desktop" if desk else url.split("://", 1)[1])
        rows.append(f'<a class="{"desk" if desk else ""}" href="{html.escape(url, quote=True)}"{target}>'
                    f'<span class="t">{html.escape(link["label"])}</span>'
                    f'<span class="n">{html.escape(note)}</span></a>')
    return '<div class="refs">' + "".join(rows) + "</div>"


def chat_links(chat: dict, where: str) -> None:
    links = chat_open_links(chat)
    if links:
        st.markdown(link_list([{**l, "note": "Claude Desktop" if l["kind"] == "desktop" else "claude.ai website"}
                               for l in links]), unsafe_allow_html=True)
        return
    st.caption("The map doesn't know this chat's address yet, so it can't open it. Paste the chat's "
               "link below: open the chat on claude.ai in your browser and copy the address bar. "
               "(Importing your claude.ai export with /mind-map:backfill also adds it.)")
    with st.form(key=f"link-{where}-{chat['id']}", border=False):
        url = st.text_input("Chat link", placeholder="https://claude.ai/chat/…", label_visibility="collapsed")
        if st.form_submit_button("Save link", width="stretch", icon=":material/link:"):
            apply_edit(lambda r: r.set_chat_url(chat["id"], url), "Link saved · the chat can be opened now")


def show_references(refs: list[dict]) -> None:
    if refs:
        st.markdown(f"**Links** ({len(refs)})")
        st.markdown(link_list(refs), unsafe_allow_html=True)


# ------------------------------------------------------------------ editing

def apply_edit(action, done: str, select_after: str | None = None) -> None:
    """Run one change against the database, then reload so the map shows it."""
    repo = Repo(db_path())
    try:
        action(repo)
    except ValueError as e:
        st.error(str(e))
        return
    finally:
        repo.close()
    ss.toast = done
    if select_after:
        select(select_after)
    st.rerun()


def node_choice_label(nid: int) -> str:
    n = snap.nodes[nid]
    return f"{n['label']} ({n['type']})"


def edit_entity(d: dict) -> None:
    pid = d["id"]
    label = d["label"]
    others = sorted((nid for nid in snap.nodes if snap.primary(nid) == nid and nid != pid),
                    key=lambda nid: snap.nodes[nid]["label"].casefold())
    alias_ids = sorted((nid for nid in snap.nodes if nid != pid and snap.primary(nid) == pid),
                       key=lambda nid: snap.nodes[nid]["label"].casefold())

    with st.expander("Edit link, aliases & relationships", icon=":material/edit:",
                     expanded=bool(ss.get("edit_open") == pid)):
        # --- Link
        st.markdown('<div class="panel-head">Link</div>', unsafe_allow_html=True)
        with st.form(key=f"node-link-{pid}", border=False):
            url = st.text_input("Web link", value=d["url"] or "", placeholder="https://…",
                                label_visibility="collapsed")
            c1, c2 = st.columns(2)
            save = c1.form_submit_button("Save link", width="stretch", icon=":material/link:")
            clear = c2.form_submit_button("Remove", width="stretch", disabled=not d["url"])
            if save:
                ss.edit_open = pid
                apply_edit(lambda r: r.set_node_url(pid, url), "Link saved")
            if clear:
                ss.edit_open = pid
                apply_edit(lambda r: r.set_node_url(pid, None), "Link removed")

        # --- Aliases
        st.markdown('<div class="panel-head">Aliases</div>', unsafe_allow_html=True)
        if alias_ids:
            for nid in alias_ids:
                alias = snap.nodes[nid]["label"]
                st.caption(f"Also known as **{alias}**")
                c1, c2 = st.columns(2)
                if c1.button("Show this name", key=f"prim-{nid}", width="stretch",
                             help=f"Show '{alias}' on the map instead of '{label}'"):
                    apply_edit(lambda r: r.set_primary(nid), f"Now shown as {alias}", f"n:{nid}")
                if c2.button("Split off", key=f"split-{nid}", width="stretch",
                             help=f"Make '{alias}' a separate node again"):
                    apply_edit(lambda r: r.split_alias(nid), f"{alias} is a separate node again")
        else:
            st.caption("No aliases yet.")
        other = st.selectbox("Merge another node into this one", others, index=None,
                             format_func=node_choice_label, placeholder="Pick the duplicate…",
                             key=f"merge-pick-{pid}")
        if other is not None:
            other_label = snap.nodes[other]["label"]
            show = st.radio("Name to show", [pid, other], horizontal=True, key=f"merge-name-{pid}-{other}",
                            format_func=lambda nid: snap.nodes[nid]["label"])
            if st.button(f"Merge {other_label} into {label}", key=f"merge-go-{pid}", width="stretch"):
                def merge(r, other=other, show=show):
                    r.merge_nodes(pid, other)
                    if show != pid:
                        r.set_primary(show)
                apply_edit(merge, f"Merged · shown as {snap.nodes[show]['label']}", f"n:{show}")

        # --- Relationships
        st.markdown('<div class="panel-head">Relationships</div>', unsafe_allow_html=True)
        for i, r in enumerate(d["relations"]):
            arrow = "→" if r["direction"] == "out" else "←"
            if st.button(f"Remove {arrow} {r['relation']}: {r['label']}", key=f"rm-{pid}-{i}-{r['id']}",
                         width="stretch", icon=":material/close:"):
                src, dst = (pid, r["id"]) if r["direction"] == "out" else (r["id"], pid)
                apply_edit(lambda repo: repo.remove_relation(src, dst, r["relation"]),
                           f"Removed '{r['relation']}'")
        target = st.selectbox("Add a relationship with", others, index=None, format_func=node_choice_label,
                              placeholder="Pick a node…", key=f"rel-pick-{pid}")
        if target is not None:
            tlabel = snap.nodes[target]["label"]
            direction = st.radio("Direction", ["out", "in"], horizontal=True, key=f"rel-dir-{pid}",
                                 format_func={"out": f"{label} → {tlabel}", "in": f"{tlabel} → {label}"}.get)
            phrases = sorted({e[2] for e in snap.edges})
            relation = st.selectbox("Relationship", phrases, index=None, accept_new_options=True,
                                    placeholder="e.g. depends on, part of, fixes", key=f"rel-text-{pid}")
            if st.button("Add relationship", key=f"rel-go-{pid}", width="stretch", disabled=not relation):
                src, dst = (pid, target) if direction == "out" else (target, pid)

                def add(repo, src=src, dst=dst, relation=relation):
                    if not repo.add_relation(src, dst, relation):
                        raise ValueError("that relationship is already there")
                apply_edit(add, f"Added '{relation.strip().lower()}'")

        # --- Trim
        st.markdown('<div class="panel-head">Trim</div>', unsafe_allow_html=True)
        names = [label] + [snap.nodes[a]["label"] for a in alias_ids]
        st.caption("Delete this node" + (f" and its aliases ({', '.join(names[1:])})" if alias_ids else "")
                   + ", with its mentions and relationships. Chats stay. This can't be undone.")
        block = st.checkbox("Don't let Claude reconnect it to what it's linked to now", value=True,
                            key=f"trim-block-{pid}",
                            help="Claude can still record it again with other entities or in other chats.")
        sure = st.checkbox(f"Yes, trim {label}", key=f"trim-sure-{pid}")
        if st.button("Trim node", key=f"trim-go-{pid}", width="stretch", type="primary",
                     icon=":material/content_cut:", disabled=not sure):
            ss.selected = None
            apply_edit(lambda r: r.trim_node(pid, block=block), f"Trimmed {label}")


def trim_panel() -> None:
    """Sidebar: trim several nodes at once, and let trimmed labels be recorded again."""
    with st.expander("Trim nodes", icon=":material/content_cut:"):
        st.caption("Delete nodes with their mentions and relationships. Chats stay. Can't be undone.")
        ids = sorted((nid for nid in snap.nodes if snap.primary(nid) == nid),
                     key=lambda nid: snap.nodes[nid]["label"].casefold())
        mention_counts: dict[int, int] = {}
        for _cid, nid, count in snap.mentions:
            if nid in snap.nodes:
                pid = snap.primary(nid)
                mention_counts[pid] = mention_counts.get(pid, 0) + count
        picked = st.multiselect("Nodes to trim", ids, key="trim-many",
                                format_func=lambda nid: f"{snap.nodes[nid]['label']} ({snap.nodes[nid]['type']}, "
                                                        f"{mention_counts.get(nid, 0)}×)",
                                placeholder="Pick nodes")
        block = st.checkbox("Don't let Claude reconnect them to what they're linked to now", value=True,
                            key="trim-many-block",
                            help="Claude can still record them again with other entities or in other chats.")
        sure = st.checkbox(f"Yes, trim {len(picked)} node{'s' if len(picked) != 1 else ''}",
                           key="trim-many-sure", disabled=not picked)
        if st.button("Trim", key="trim-many-go", width="stretch", type="primary",
                     disabled=not (picked and sure)):
            if ss.get("selected") in {f"n:{nid}" for nid in picked}:
                ss.selected = None
            n = len(picked)

            def trim_all(r, picked=list(picked)):
                for nid in picked:
                    r.trim_node(nid, block=block)
            ss.pop("trim-many", None)
            apply_edit(trim_all, f"Trimmed {n} node{'s' if n != 1 else ''}")

        blocked = Repo(db_path())
        try:
            kept = blocked.trimmed()
        finally:
            blocked.close()
        if kept:
            st.markdown('<div class="panel-head">Kept apart</div>', unsafe_allow_html=True)
            st.caption("Claude won't reconnect these to what they were linked to when trimmed. "
                       "They can still come back with anything else.")
            for t in kept:
                lbl = t["label"]
                parts = []
                if t["nodes"]:
                    parts.append("from " + ", ".join(t["nodes"][:4]) + (f" +{len(t['nodes']) - 4}" if len(t["nodes"]) > 4 else ""))
                if t["chats"]:
                    parts.append(f"{len(t['chats'])} chat{'s' if len(t['chats']) != 1 else ''}")
                st.caption(f"**{lbl}**: " + " · ".join(parts))
                if st.button(f"Allow {lbl} back", key=f"untrim-{lbl}", width="stretch"):
                    apply_edit(lambda r, lbl=lbl: r.untrim(lbl), f"{lbl} can reconnect")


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
    show_references(references(snap, entity=d))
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
            chat_links(c, f"n{d['id']}")
            if st.button("Show this chat", key=f"chat-{c['id']}", width="stretch"):
                select(f"c:{c['id']}")
                st.rerun()

    edit_entity(d)


def show_similar_chats(chat_id: str) -> None:
    rows = similar_chats(snap, chat_id, limit=5)
    st.markdown('<div class="panel-head">Similar chats</div>', unsafe_allow_html=True)
    if not rows:
        st.caption("No other chat shares enough with this one yet.")
        return
    for r in rows:
        why = r["shared"][:3] or r["via_related"][:3]
        lead = "Shared: " if r["shared"] else "Linked through: "
        if st.button(f"{r['title']} · {round(r['score'] * 100)}%", key=f"sim-{chat_id}-{r['chat_id']}",
                     width="stretch", icon=":material/forum:",
                     help=lead + ", ".join(why) if why else None):
            select(f"c:{r['chat_id']}")
            st.rerun()
        if why:
            st.caption(lead + ", ".join(why))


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
    chat_links(c, "panel")
    show_references(references(snap, chat=c))
    show_similar_chats(chat_id)
    st.markdown("**Discussed**")
    for e in c["entities"]:
        if st.button(f"{e['label']} ({e['type']})", key=f"ent-{e['id']}", width="stretch"):
            select(f"n:{e['id']}")
            st.rerun()


# --------------------------------------------------------------------- page

from datetime import date as _date  # noqa: E402

_today = _date.today()
stardate = f"{_today.year}.{_today.timetuple().tm_yday:03d}"
st.markdown('<div class="lcars-head"><div class="cap"></div><div class="title">Claude mind map</div>'
            '<div class="seg"></div><div class="grow"></div>'
            f'<div class="stardate">Stardate {stardate}</div><div class="end"></div></div>',
            unsafe_allow_html=True)
st.markdown(legend_html(), unsafe_allow_html=True)
graph_col, detail_col = st.columns([3, 1], gap="medium")

with graph_col:
    payload = json.dumps(graph, separators=(",", ":"), sort_keys=True)
    table = json.dumps(entity_table(snap, graph), separators=(",", ":"))
    clicked = graph_component(
        graph=payload,
        data_key=hashlib.sha1(payload.encode()).hexdigest(),
        table=table, table_key=hashlib.sha1(table.encode()).hexdigest(), view=ss.view,
        refreshed=ss.get("refreshed"),
        refreshed_note=f"{sum(1 for n in graph['nodes'] if n['kind'] == 'entity')} entities · "
                       f"{sum(1 for n in graph['nodes'] if n['kind'] == 'chat')} chats",
        dims=ss.dims, labels=labels, height=720,
        selected=ss.selected, focus=ss.focus,
        key="graph", default=None,
    )
    if clicked and clicked.get("t") != ss.last_click:
        ss.last_click = clicked.get("t")
        # Each value carries the graph's whole state (selection and view), not just the latest event.
        if clicked.get("dims") in (2, 3):
            ss.dims = clicked["dims"]                 # the graph has already switched
        if clicked.get("view") in ("map", "table"):
            ss.view = clicked["view"]
        if clicked.get("event") == "refresh":
            # This run already reloaded the database; rerun once more so the graph shows the note.
            ss.refreshed = clicked["t"]
            st.rerun()
        if clicked.get("selected") != ss.selected:
            select(clicked.get("selected"), focus=False)
            st.rerun()

with detail_col, st.container(key="detail"):
    sel = ss.selected
    if sel and sel.startswith("n:") and sel[2:].isdigit():
        show_entity(int(sel[2:]))
    elif sel and sel.startswith("c:"):
        show_chat(sel[2:])
    else:
        st.markdown('<div class="panel-head">Details</div>', unsafe_allow_html=True)
        st.caption("Click a node, or a row in the table, to see its links, relationships and "
                   "conversations. ⌘/Ctrl-click a node to open its link directly.")

with trim_slot:
    trim_panel()
