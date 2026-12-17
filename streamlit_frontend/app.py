from __future__ import annotations

import os
import re
from datetime import date

import requests
import streamlit as st


DEFAULT_API_URL = "https://blog-generator-chi-sepia.vercel.app"


def setting(name: str, default: str = "") -> str:
    """Read Streamlit Community Cloud secrets, with environment fallback locally."""
    try:
        value = st.secrets.get(name)
        if value:
            return str(value)
    except (AttributeError, FileNotFoundError):
        pass
    return os.getenv(name, default)


API_BASE = setting("BLOG_API_URL", DEFAULT_API_URL).rstrip("/")


def api_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {st.session_state['access_token']}"}


def error_detail(response: requests.Response) -> str:
    try:
        payload = response.json()
        return str(payload.get("detail", payload))
    except (ValueError, AttributeError):
        return response.text[:500] or f"HTTP {response.status_code}"


def fetch_blog(blog_id: str) -> dict:
    response = requests.get(f"{API_BASE}/blogs/{blog_id}", headers=api_headers(), timeout=30)
    response.raise_for_status()
    return response.json()


st.set_page_config(page_title="Blog Writing Agent", page_icon="✍️", layout="wide")

if "access_token" not in st.session_state:
    st.title("Blog Writing Agent")
    st.caption("Sign in to the FlyRank API to generate and save blogs.")
    mode = st.radio("Account", ["Log in", "Create account"], horizontal=True)
    with st.form("auth_form"):
        email = st.text_input("Email")
        password = st.text_input("Password (10–72 characters)", type="password")
        submitted = st.form_submit_button(mode, type="primary")
    if submitted:
        endpoint = "register" if mode == "Create account" else "login"
        try:
            response = requests.post(
                f"{API_BASE}/auth/{endpoint}",
                json={"email": email.strip(), "password": password},
                timeout=20,
            )
            if response.ok:
                st.session_state["access_token"] = response.json()["access_token"]
                st.rerun()
            st.error(error_detail(response))
        except requests.RequestException as exc:
            st.error(f"Cannot reach the blog API at {API_BASE}: {exc}")
    st.stop()

st.title("Blog Writing Agent")
st.caption(f"Connected to the FlyRank API · {API_BASE}")
if st.button("Log out"):
    st.session_state.pop("access_token", None)
    st.session_state.pop("selected_blog", None)
    st.rerun()

with st.sidebar:
    st.header("Generate New Blog")
    topic = st.text_area("Topic", height=110, placeholder="What should the blog cover?")
    as_of = st.date_input("As-of date", value=date.today())
    generate = st.button("🚀 Generate Blog", type="primary", use_container_width=True)
    st.divider()
    st.subheader("Past blogs · MongoDB Atlas")
    try:
        history_response = requests.get(f"{API_BASE}/blogs", headers=api_headers(), timeout=20)
        if history_response.status_code == 401:
            st.session_state.pop("access_token", None)
            st.rerun()
        history_response.raise_for_status()
        saved_blogs = history_response.json().get("items", [])
    except requests.RequestException as exc:
        saved_blogs = []
        st.caption(f"Could not load history: {exc}")

    if saved_blogs:
        labels = {
            f"{blog.get('title') or blog.get('topic') or 'Blog'} · {blog['id']}": blog["id"]
            for blog in saved_blogs
        }
        selected_label = st.selectbox("Saved blogs", list(labels))
        if st.button("Load selected blog", use_container_width=True):
            try:
                st.session_state["selected_blog"] = fetch_blog(labels[selected_label])
                st.rerun()
            except requests.RequestException as exc:
                st.error(f"Could not fetch this saved blog: {exc}")
    else:
        st.caption("No saved blogs yet.")

if generate:
    if len(topic.strip()) < 3:
        st.warning("Enter a topic with at least 3 characters.")
    else:
        try:
            with st.status("Generating through the backend and saving to Atlas…", expanded=True) as status:
                response = requests.post(
                    f"{API_BASE}/blogs",
                    headers=api_headers(),
                    json={"topic": topic.strip(), "as_of": as_of.isoformat()},
                    timeout=(15, 600),
                )
                if response.status_code == 401:
                    st.session_state.pop("access_token", None)
                    st.error("Your session expired. Please sign in again.")
                    st.stop()
                if not response.ok:
                    raise RuntimeError(error_detail(response))
                created = response.json()
                # Fetch the persisted record back from MongoDB, as the portal's source of truth.
                persisted = fetch_blog(created["id"])
                st.session_state["selected_blog"] = persisted
                status.update(label="Blog generated and loaded from MongoDB Atlas", state="complete", expanded=False)
        except requests.Timeout:
            st.error("The request timed out. The backend may still be generating; refresh Past blogs before retrying.")
        except (requests.RequestException, RuntimeError) as exc:
            st.error(f"Blog generation failed: {exc}")

blog = st.session_state.get("selected_blog")
if blog:
    title = blog.get("title") or blog.get("topic") or "Generated blog"
    markdown = blog.get("markdown", "")
    tabs = st.tabs(["📝 Markdown Preview", "ℹ️ Blog details"])
    with tabs[0]:
        st.subheader(title)
        if markdown:
            st.markdown(markdown)
            slug = re.sub(r"[^a-z0-9_-]+", "_", title.lower()).strip("_") or "blog"
            st.download_button(
                "⬇️ Download Markdown", markdown, file_name=f"{slug}.md", mime="text/markdown"
            )
            try:
                pdf = requests.get(
                    f"{API_BASE}/blogs/{blog['id']}/report.pdf",
                    headers=api_headers(), timeout=60,
                )
                if pdf.ok:
                    st.download_button(
                        "📄 Download Blog Report (PDF)", pdf.content,
                        file_name=f"{slug}.pdf", mime="application/pdf",
                    )
                else:
                    st.warning(f"PDF report unavailable: {error_detail(pdf)}")
            except requests.RequestException as exc:
                st.warning(f"PDF report unavailable: {exc}")
        else:
            st.warning("This saved record has no Markdown content.")
    with tabs[1]:
        st.write("**Topic:**", blog.get("topic", ""))
        st.write("**Created:**", blog.get("created_at", ""))
        st.write("**Saved blog ID:**", blog.get("id", ""))
else:
    st.info("Enter a topic and click **Generate Blog**, or load a saved blog from the sidebar.")
