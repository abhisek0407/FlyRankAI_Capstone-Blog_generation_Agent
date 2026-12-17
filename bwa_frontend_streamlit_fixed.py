from __future__ import annotations

import json
import os
import re
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional, List, Iterator, Tuple

import pandas as pd
import requests
import streamlit as st
from storage import get_blog, list_blogs, save_blog
from security import read_token

# -----------------------------
# Import your compiled LangGraph app
# -----------------------------
from bwa_backend_streamlit_fixed import app


# -----------------------------
# Helpers
# -----------------------------
def safe_slug(title: str) -> str:
    s = title.strip().lower()
    s = re.sub(r"[^a-z0-9 _-]+", "", s)
    s = re.sub(r"\s+", "_", s).strip("_")
    return s or "blog"


def bundle_zip(md_text: str, md_filename: str, images_dir: Path) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr(md_filename, md_text.encode("utf-8"))

        if images_dir.exists() and images_dir.is_dir():
            for p in images_dir.rglob("*"):
                if p.is_file():
                    z.write(p, arcname=str(p))
    return buf.getvalue()


def images_zip(images_dir: Path) -> Optional[bytes]:
    if not images_dir.exists() or not images_dir.is_dir():
        return None
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in images_dir.rglob("*"):
            if p.is_file():
                z.write(p, arcname=str(p))
    return buf.getvalue()


def try_stream(graph_app, inputs: Dict[str, Any]) -> Iterator[Tuple[str, Any]]:
    """
    Stream graph progress and return the final state from the SAME run
    (no second invoke). Yields ("updates", payload) per node, then ("final", state).
    """
    final_state: Optional[Dict[str, Any]] = None
    for mode, payload in graph_app.stream(inputs, stream_mode=["updates", "values"]):
        if mode == "updates":
            yield ("updates", payload)
        elif mode == "values":
            final_state = payload  # last "values" chunk = full final state
    yield ("final", final_state or {})


def extract_latest_state(current_state: Dict[str, Any], step_payload: Any) -> Dict[str, Any]:
    if isinstance(step_payload, dict):
        if len(step_payload) == 1 and isinstance(next(iter(step_payload.values())), dict):
            inner = next(iter(step_payload.values()))
            current_state.update(inner)
        else:
            current_state.update(step_payload)
    return current_state


# -----------------------------
# Markdown renderer that supports local images
# -----------------------------
_MD_IMG_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<src>[^)]+)\)")
_CAPTION_LINE_RE = re.compile(r"^\*(?P<cap>.+)\*$")


def _resolve_image_path(src: str) -> Path:
    src = src.strip().lstrip("./")
    return Path(src).resolve()


def render_markdown_with_local_images(md: str):
    matches = list(_MD_IMG_RE.finditer(md))
    if not matches:
        st.markdown(md, unsafe_allow_html=False)
        return

    parts: List[Tuple[str, str]] = []
    last = 0
    for m in matches:
        before = md[last : m.start()]
        if before:
            parts.append(("md", before))

        alt = (m.group("alt") or "").strip()
        src = (m.group("src") or "").strip()
        parts.append(("img", f"{alt}|||{src}"))
        last = m.end()

    tail = md[last:]
    if tail:
        parts.append(("md", tail))

    i = 0
    while i < len(parts):
        kind, payload = parts[i]

        if kind == "md":
            st.markdown(payload, unsafe_allow_html=False)
            i += 1
            continue

        alt, src = payload.split("|||", 1)

        caption = None
        if i + 1 < len(parts) and parts[i + 1][0] == "md":
            nxt = parts[i + 1][1].lstrip()
            if nxt.strip():
                first_line = nxt.splitlines()[0].strip()
                mcap = _CAPTION_LINE_RE.match(first_line)
                if mcap:
                    caption = mcap.group("cap").strip()
                    rest = "\n".join(nxt.splitlines()[1:])
                    parts[i + 1] = ("md", rest)

        if src.startswith("http://") or src.startswith("https://"):
            st.image(src, caption=caption or (alt or None), use_container_width=True)
        else:
            img_path = _resolve_image_path(src)
            if img_path.exists():
                st.image(str(img_path), caption=caption or (alt or None), use_container_width=True)
            else:
                st.warning(f"Image not found: `{src}` (looked for `{img_path}`)")

        i += 1


def extract_title_from_md(md: str, fallback: str) -> str:
    """Use the first H1 heading as the display title when available."""
    for line in md.splitlines():
        if line.startswith("# "):
            return line[2:].strip() or fallback
    return fallback


# -----------------------------
# Streamlit UI
# -----------------------------
st.set_page_config(page_title="LangGraph Blog Writer", layout="wide")

API_BASE = os.getenv("BLOG_API_URL", "http://127.0.0.1:8000").rstrip("/")

if "access_token" not in st.session_state:
    st.title("Blog Writing Agent - Sign in")
    mode = st.radio("Account", ["Log in", "Create account"], horizontal=True)
    with st.form("auth_form"):
        email = st.text_input("Email")
        password = st.text_input("Password (at least 10 characters)", type="password")
        submitted = st.form_submit_button(mode, type="primary")
    if submitted:
        endpoint = "register" if mode == "Create account" else "login"
        try:
            response = requests.post(f"{API_BASE}/auth/{endpoint}", json={"email": email, "password": password}, timeout=10)
            if response.ok:
                st.session_state["access_token"] = response.json()["access_token"]
                st.rerun()
            else:
                st.error(response.json().get("detail", "Authentication failed"))
        except requests.RequestException:
            st.error(f"Cannot reach the API at {API_BASE}. Start it with: uvicorn api:app --reload")
    st.stop()

st.title("Blog Writing Agent")
st.caption(f"Signed in. API: {API_BASE}")
if st.button("Log out"):
    st.session_state.pop("access_token", None)
    st.rerun()

with st.sidebar:
    st.header("Generate New Blog")
    topic = st.text_area(
        "Topic",
        height=120,
    )
    as_of = st.date_input("As-of date", value=date.today())
    run_btn = st.button("🚀 Generate Blog", type="primary")

    st.caption("MongoDB Atlas history")
    try:
        claims = read_token(st.session_state["access_token"])
        saved_blogs = list_blogs(claims["sub"], limit=50)
        if saved_blogs:
            saved_labels = {f"{item.get('title', 'Blog')} · {item['id']}": item['id'] for item in saved_blogs}
            saved_label = st.selectbox("Saved blogs", list(saved_labels), key="saved_blog_choice")
            if st.button("Load saved blog"):
                saved = get_blog(claims["sub"], saved_labels[saved_label])
                if saved:
                    st.session_state["last_out"] = {
                        "plan": saved.get("plan"), "evidence": saved.get("evidence", []),
                        "image_specs": saved.get("image_specs", []), "final": saved.get("markdown", ""),
                    }
                    st.session_state["last_blog_id"] = saved["id"]
                    st.rerun()
        else:
            st.caption("No saved blogs in Atlas yet.")
    except Exception as db_exc:
        st.caption(f"Atlas history unavailable: {type(db_exc).__name__}")

    

# Keep your topic input as-is; optionally prefill for next run after loading a blog
if "topic_prefill" in st.session_state and isinstance(st.session_state["topic_prefill"], str):
    # Do not mutate widgets; just keep as a hint.
    pass

# Storage for latest run
if "last_out" not in st.session_state:
    st.session_state["last_out"] = None

# Layout
tab_plan, tab_evidence, tab_preview, tab_images, tab_logs = st.tabs(
    ["🧩 Plan", "🔎 Evidence", "📝 Markdown Preview", "🖼️ Images", "🧾 Logs"]
)

logs: List[str] = []


def log(msg: str):
    logs.append(msg)


if run_btn:
    if not topic.strip():
        st.warning("Please enter a topic.")
        st.stop()

    inputs: Dict[str, Any] = {
        "topic": topic.strip(),
        "mode": "",
        "needs_research": False,
        "queries": [],
        "evidence": [],
        "plan": None,
        "as_of": as_of.isoformat(),
        "recency_days": 7,
        "sections": [],
        "merged_md": "",
        "md_with_placeholders": "",
        "image_specs": [],
        "final": "",
    }

    st.session_state["last_out"] = None
    st.session_state.pop("last_blog_id", None)
    status = st.status("Running graph…", expanded=True)
    progress_area = st.empty()

    current_state: Dict[str, Any] = {}
    last_node = None

    try:
        for kind, payload in try_stream(app, inputs):
            if kind in ("updates", "values"):
                node_name = None
                if isinstance(payload, dict) and len(payload) == 1 and isinstance(next(iter(payload.values())), dict):
                    node_name = next(iter(payload.keys()))
                if node_name and node_name != last_node:
                    status.write(f"➡️ Node: `{node_name}`")
                    last_node = node_name

                current_state = extract_latest_state(current_state, payload)

                summary = {
                    "mode": current_state.get("mode"),
                    "needs_research": current_state.get("needs_research"),
                    "queries": current_state.get("queries", [])[:5] if isinstance(current_state.get("queries"), list) else [],
                    "evidence_count": len(current_state.get("evidence", []) or []),
                    "tasks": len((current_state.get("plan") or {}).get("tasks", [])) if isinstance(current_state.get("plan"), dict) else None,
                    "images": len(current_state.get("image_specs", []) or []),
                    "sections_done": len(current_state.get("sections", []) or []),
                }
                progress_area.json(summary)

                log(f"[{kind}] {json.dumps(payload, default=str)[:1200]}")

            elif kind == "final":
                out = payload
                status.update(label="✅ Generated; saving to MongoDB Atlas…", state="running", expanded=True)
                try:
                    claims = read_token(st.session_state["access_token"])
                    plan = out.get("plan")
                    plan_data = plan.model_dump() if hasattr(plan, "model_dump") else plan
                    title = plan_data.get("blog_title", topic.strip()) if isinstance(plan_data, dict) else topic.strip()
                    evidence_data = [
                        item.model_dump() if hasattr(item, "model_dump") else item
                        for item in (out.get("evidence", []) or [])
                    ]
                    blog_id = save_blog(
                        claims["sub"], topic.strip(), out.get("final", ""), title, plan_data,
                        evidence_data, out.get("image_specs", []),
                    )
                    saved_blog = get_blog(claims["sub"], blog_id)
                    if not saved_blog:
                        raise RuntimeError("MongoDB insert succeeded, but the saved blog could not be fetched back.")
                    st.session_state["last_blog_id"] = saved_blog["id"]
                    st.session_state["last_out"] = {
                        "plan": saved_blog.get("plan"),
                        "evidence": saved_blog.get("evidence", []),
                        "image_specs": saved_blog.get("image_specs", []),
                        "final": saved_blog.get("markdown", ""),
                    }
                    status.update(label="✅ Saved to MongoDB Atlas", state="complete", expanded=False)
                    log("[database] saved blog and fetched it back from MongoDB Atlas")
                except Exception as db_exc:
                    status.update(label="❌ MongoDB save/fetch failed", state="error", expanded=True)
                    st.error(f"Blog generated, but MongoDB save/fetch failed: {db_exc}")
                    log(f"[database error] {type(db_exc).__name__}: {db_exc}")
                log("[final] received final state")
    except Exception as exc:
        status.update(label="❌ Failed", state="error", expanded=True)
        error_message = f"{type(exc).__name__}: {exc}"
        st.error(error_message)
        st.caption("The run stopped before producing a blog. Check the Logs tab for details, then retry.")
        log(f"[error] {error_message}")

# Render last result (if any)
out = st.session_state.get("last_out")
if out:
    # --- Plan tab ---
    with tab_plan:
        st.subheader("Plan")
        plan_obj = out.get("plan")
        if not plan_obj:
            st.info("No plan found in output.")
        else:
            if hasattr(plan_obj, "model_dump"):
                plan_dict = plan_obj.model_dump()
            elif isinstance(plan_obj, dict):
                plan_dict = plan_obj
            else:
                plan_dict = json.loads(json.dumps(plan_obj, default=str))

            st.write("**Title:**", plan_dict.get("blog_title"))
            cols = st.columns(3)
            cols[0].write("**Audience:** " + str(plan_dict.get("audience")))
            cols[1].write("**Tone:** " + str(plan_dict.get("tone")))
            cols[2].write("**Blog kind:** " + str(plan_dict.get("blog_kind", "")))

            tasks = plan_dict.get("tasks", [])
            if tasks:
                df = pd.DataFrame(
                    [
                        {
                            "id": t.get("id"),
                            "title": t.get("title"),
                            "target_words": t.get("target_words"),
                            "requires_research": t.get("requires_research"),
                            "requires_citations": t.get("requires_citations"),
                            "requires_code": t.get("requires_code"),
                            "tags": ", ".join(t.get("tags") or []),
                        }
                        for t in tasks
                    ]
                ).sort_values("id")
                st.dataframe(df, use_container_width=True, hide_index=True)

                with st.expander("Task details"):
                    st.json(tasks)

    # --- Evidence tab ---
    with tab_evidence:
        st.subheader("Evidence")
        evidence = out.get("evidence") or []
        if not evidence:
            st.info("No evidence returned (maybe closed_book mode or no Tavily key/results).")
        else:
            rows = []
            for e in evidence:
                if hasattr(e, "model_dump"):
                    e = e.model_dump()
                rows.append(
                    {
                        "title": e.get("title"),
                        "published_at": e.get("published_at"),
                        "source": e.get("source"),
                        "url": e.get("url"),
                    }
                )
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    # --- Preview tab ---
    with tab_preview:
        st.subheader("Markdown Preview")
        final_md = out.get("final") or ""
        if not final_md:
            st.warning("No final markdown found.")
        else:
            render_markdown_with_local_images(final_md)

            plan_obj = out.get("plan")
            if hasattr(plan_obj, "blog_title"):
                blog_title = plan_obj.blog_title
            elif isinstance(plan_obj, dict):
                blog_title = plan_obj.get("blog_title", "blog")
            else:
                # fallback: parse from markdown title
                blog_title = extract_title_from_md(final_md, "blog")

            md_filename = f"{safe_slug(blog_title)}.md"
            st.download_button(
                "⬇️ Download Markdown",
                data=final_md.encode("utf-8"),
                file_name=md_filename,
                mime="text/markdown",
            )

            saved_blog_id = st.session_state.get("last_blog_id")
            if saved_blog_id:
                try:
                    pdf_response = requests.get(
                        f"{API_BASE}/blogs/{saved_blog_id}/report.pdf",
                        headers={"Authorization": f"Bearer {st.session_state['access_token']}"}, timeout=30,
                    )
                    if pdf_response.ok:
                        st.download_button(
                            "📄 Download Blog Report (PDF)", data=pdf_response.content,
                            file_name=f"{safe_slug(blog_title)}.pdf", mime="application/pdf",
                        )
                    else:
                        st.caption("PDF report is temporarily unavailable from the API.")
                except requests.RequestException:
                    st.caption("PDF report is temporarily unavailable from the API.")

            bundle = bundle_zip(final_md, md_filename, Path("images"))
            st.download_button(
                "📦 Download Bundle (MD + images)",
                data=bundle,
                file_name=f"{safe_slug(blog_title)}_bundle.zip",
                mime="application/zip",
            )

    # --- Images tab ---
    with tab_images:
        st.subheader("Images")
        specs = out.get("image_specs") or []
        images_dir = Path("images")

        if not specs and not images_dir.exists():
            st.info("No images generated for this blog.")
        else:
            if specs:
                st.write("**Image plan:**")
                st.json(specs)

            if images_dir.exists():
                files = [p for p in images_dir.iterdir() if p.is_file()]
                if not files:
                    st.warning("images/ exists but is empty.")
                else:
                    for p in sorted(files):
                        st.image(str(p), caption=p.name, use_container_width=True)

                z = images_zip(images_dir)
                if z:
                    st.download_button(
                        "⬇️ Download Images (zip)",
                        data=z,
                        file_name="images.zip",
                        mime="application/zip",
                    )

    # --- Logs tab ---
    with tab_logs:
        st.subheader("Logs")
        if "logs" not in st.session_state:
            st.session_state["logs"] = []
        if logs:
            st.session_state["logs"].extend(logs)

        st.text_area("Event log", value="\n\n".join(st.session_state["logs"][-80:]), height=520)
else:
    st.info("Enter a topic and click **Generate Blog**.")