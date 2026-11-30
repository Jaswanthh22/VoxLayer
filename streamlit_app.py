from __future__ import annotations

import hashlib
import html
import os
import re
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from server import (
    ai_enabled,
    demo_source_ids,
    download_info,
    answer_query,
    apply_pending,
    delete_source,
    get_sheets,
    ingest_file,
    list_sources,
    load_demo_data,
    preview_source,
)


st.set_page_config(
    page_title="VoxLayer Workspace",
    page_icon="✦",
    layout="wide",
    initial_sidebar_state="expanded",
)

try:
    for secret in ("GEMINI_API_KEY", "GEMINI_MODEL"):
        if st.secrets.get(secret):
            os.environ[secret] = st.secrets[secret]
except Exception:
    pass

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Manrope:wght@400;500;600;700;800&display=swap');
    :root { --ink:#0b1014; --muted:#7c8681; --lime:#d0f758; --paper:#f5f6f0; }
    html, body, [class*="css"] { font-family: 'Manrope', sans-serif; }
    .stApp { background: var(--paper); color: var(--ink); }
    [data-testid="stSidebar"] { background:#eef1e9; border-right:1px solid rgba(11,16,20,.12); }
    [data-testid="stSidebar"] > div:first-child { padding-top:2rem; }
    h1, h2, h3 { letter-spacing:-.07em; }
    h1 { font-size:clamp(2.8rem, 6vw, 5.3rem)!important; line-height:.92!important; }
    h1 em { color:#88a819; font-style:normal; }
    .brand { font-weight:800; font-size:1.25rem; letter-spacing:-.06em; margin-bottom:2.5rem; }
    .eyebrow { color:#8a9490; font:10px 'DM Mono', monospace; text-transform:uppercase; letter-spacing:.1em; }
    .hero-copy { font-size:1rem; line-height:1.7; color:#66716d; max-width:40rem; }
    .status-pill { display:inline-block; border:1px solid #d6ddd2; border-radius:999px; padding:.35rem .6rem; color:#7a8580; font:10px 'DM Mono', monospace; }
    .answer-box { background:#fff; border:1px solid #dce3d9; border-radius:14px; padding:1.35rem; margin-top:1.2rem; box-shadow:0 14px 35px rgba(24,42,24,.05); }
    .answer-title { color:#8ba81d; font:10px 'DM Mono', monospace; text-transform:uppercase; letter-spacing:.08em; }
    .source-pill { display:inline-block; border:1px solid #d7dfd4; border-radius:999px; padding:.38rem .6rem; margin:.25rem .35rem .25rem 0; color:#6f7a74; font:10px 'DM Mono', monospace; }
    .demo-card { background:var(--ink); border-radius:14px; padding:1.2rem 1.3rem; color:var(--paper); margin:1rem 0 1.5rem; }
    .demo-card p { color:#a2aba5; font-size:.78rem; line-height:1.5; }
    .small-note { color:#8b9490; font:10px 'DM Mono', monospace; }
    div[data-testid="stMetricValue"] { font-family:'DM Mono', monospace; font-size:1.35rem; }
    div[data-testid="stFileUploader"] { border:1px dashed #b8c3b6; border-radius:12px; padding:.25rem; background:rgba(255,255,255,.3); }
    .stButton > button { border-radius:999px; border:1px solid #cbd5c9; font-size:.78rem; }
    .stButton > button[kind="primary"] { background:var(--lime); border-color:var(--lime); color:var(--ink); }
    </style>
    """,
    unsafe_allow_html=True,
)

if "processed_files" not in st.session_state:
    st.session_state.processed_files = set()
if "question_to_run" not in st.session_state:
    st.session_state.question_to_run = ""
if "last_voice_event" not in st.session_state:
    st.session_state.last_voice_event = None
if "conversation" not in st.session_state:
    st.session_state.conversation = []

voice_input = components.declare_component(
    "voxlayer_voice_input",
    path=str(Path(__file__).resolve().parent / "voice_component"),
)

def ingest_uploaded(uploaded_files) -> tuple[list[dict], list[str]]:
    results = []
    errors = []
    for uploaded_file in uploaded_files:
        content = uploaded_file.getvalue()
        digest = hashlib.sha256(content).hexdigest()
        if digest in st.session_state.processed_files:
            continue
        try:
            result = ingest_file(uploaded_file.name, content)
        except ValueError as exc:
            errors.append(f"{uploaded_file.name}: {exc}")
            continue
        st.session_state.processed_files.add(digest)
        st.session_state.scope_choice = result["id"]
        if not result["duplicate"]:
            results.append(result)
    return results, errors


def plain(text: str) -> str:
    """Escape characters Streamlit would treat as markdown, so data shows as written."""
    return re.sub(r"([\\`*_{}\[\]<>#$~|])", r"\\\1", text)


with st.sidebar:
    st.markdown('<div class="brand">✦ voxlayer</div>', unsafe_allow_html=True)
    st.markdown('<div class="eyebrow">Data workspace</div>', unsafe_allow_html=True)
    st.file_uploader(
        "Upload Excel or CSV files",
        type=["xlsx", "xlsm", "csv", "tsv"],
        accept_multiple_files=True,
        key="source_uploader",
        help="Files are indexed into the local VoxLayer data layer.",
    )
    uploaded = st.session_state.get("source_uploader") or []
    if uploaded:
        with st.spinner("Indexing files…"):
            results, upload_errors = ingest_uploaded(uploaded)
        if results:
            st.success(f"Indexed {len(results)} new file(s).")
        for upload_error in upload_errors:
            st.warning(f"Could not index this file. Check that it is a non-empty .xlsx, .xlsm, .csv, or .tsv file.\n\n{upload_error}")

    st.markdown('<div class="demo-card"><div class="eyebrow" style="color:#b1c939">Demo mode</div><p>Load a small sales, inventory, and customer dataset so you can demonstrate VoxLayer without preparing files first.</p></div>', unsafe_allow_html=True)
    st.caption("Preview · demo_sales.csv")
    st.dataframe(
        [
            {"Customer": "Acme Co.", "Revenue": 184000, "Order Date": "2026-11-04"},
            {"Customer": "Northstar", "Revenue": 143000, "Order Date": "2026-11-06"},
            {"Customer": "Fieldwork", "Revenue": 97000, "Order Date": "2026-11-08"},
        ],
        width="stretch",
        hide_index=True,
    )
    if st.button("Load demo data", type="primary", width="stretch"):
        with st.spinner("Loading demo data…"):
            demo_results = load_demo_data()
        st.session_state.scope_choice = "demo"
        st.session_state.notice = f"Loaded {len(demo_results)} demo file(s)." if demo_results else "Demo data is already loaded."
        st.rerun()
    if notice := st.session_state.pop("notice", None):
        st.success(notice)

    indexed_files = list_sources()
    st.markdown('<div class="eyebrow">Indexed files</div>', unsafe_allow_html=True)
    if indexed_files:
        for item in indexed_files:
            name_col, remove_col = st.columns([5, 1])
            name_col.caption(f"{item['filename']} · {item['sheets']} · {item['row_count']} rows")
            if remove_col.button("×", key=f"remove_{item['id']}", help=f"Remove {item['filename']} and its stored copy"):
                delete_source(item["id"])
                st.rerun()
    else:
        st.caption("No files indexed yet.")


st.markdown('<div class="eyebrow">VoxLayer intelligence · local prototype</div>', unsafe_allow_html=True)
st.markdown('<h1>Ask your business<br><em>anything.</em></h1>', unsafe_allow_html=True)
st.markdown('<p class="hero-copy">Upload your Excel files, then ask natural questions. VoxLayer combines structured query logic with retrieval so every answer stays grounded in the data you provided.</p>', unsafe_allow_html=True)

indexed_sheets = get_sheets()
status_cols = st.columns(4)
with status_cols[0]:
    st.metric("Files", len(indexed_files))
with status_cols[1]:
    st.metric("Sheets", len(indexed_sheets))
with status_cols[2]:
    st.metric("Rows", sum(sheet["row_count"] for sheet in indexed_sheets))
with status_cols[3]:
    st.markdown('<span class="status-pill">● ' + ('Gemini on · grounded' if ai_enabled() else 'Local and grounded') + '</span>', unsafe_allow_html=True)

scope_ids = None
if indexed_files:
    names = {item["id"]: item["filename"] for item in indexed_files}
    demo_ids = demo_source_ids()
    choices = ["all", *(["demo"] if demo_ids else []), *names]
    if st.session_state.get("scope_choice") not in choices:
        st.session_state.scope_choice = "all"
    choice = st.selectbox(
        "Ask about",
        choices,
        key="scope_choice",
        format_func=lambda c: {"all": "All files", "demo": "Demo data (all demo files)"}.get(c) or names[c],
    )
    scope_ids = {"all": None, "demo": demo_ids}.get(choice, [choice])
    if choice != "all":
        with st.expander("Preview", expanded=True):
            for source_id in sorted(scope_ids):
                preview = preview_source(source_id)
                if preview:
                    stored, download_name = download_info(source_id)
                    edits = len(preview["edits"])
                    st.download_button(f"Download {download_name}" + (f" ({edits} edit{'s' if edits != 1 else ''})" if edits else ""),
                                       stored.read_bytes(), file_name=download_name, key=f"download_{source_id}")
                for sheet in (preview or {}).get("sheets", []):
                    st.caption(f"{preview['filename']} · {sheet['name']} · {sheet['row_count']} rows")
                    st.dataframe([dict(zip(sheet["columns"], row)) for row in sheet["rows"]], width="stretch", hide_index=True)

st.divider()
st.markdown('<div class="eyebrow">Try a question</div>', unsafe_allow_html=True)
voice_event = voice_input(key="voice_input")
if voice_event and voice_event.get("id") != st.session_state.last_voice_event:
    st.session_state.last_voice_event = voice_event.get("id")
    st.session_state.question_to_run = voice_event.get("text", "")
quick_cols = st.columns(3)
quick_questions = [
    "Which customers drove the most revenue?",
    "Which products are running low on stock?",
    "How many customers do we have?",
]
if scope_ids and len(scope_ids) == 1:
    quick_questions = (preview_source(scope_ids[0]) or {}).get("suggestions", [])[:3] or quick_questions
for column, quick_question in zip(quick_cols, quick_questions):
    with column:
        if st.button(quick_question, width="stretch"):
            st.session_state.question_to_run = quick_question

question = st.chat_input("Ask about your uploaded data…")
if not question and st.session_state.question_to_run:
    question = st.session_state.question_to_run
    st.session_state.question_to_run = ""

pending = st.session_state.get("pending_edit")
reply = re.sub(r"[^a-z ]", "", (question or "").lower()).strip()
CONFIRM = {"yes", "yes please", "confirm", "yes confirm", "save", "save it", "apply", "do it", "go ahead", "ok", "okay"}
CANCEL = {"no", "cancel", "cancel it", "dont", "dont save", "discard", "stop", "never mind", "nevermind"}


def finish_edit(confirmed: bool) -> None:
    edit = st.session_state.pop("pending_edit", None)
    if not edit:
        return
    text = "Cancelled. Nothing was changed."
    if confirmed:
        try:
            title = apply_pending(edit["token"])["title"]
            text = f"✓ Saved: {title}." + ("" if title.startswith("Undo") else " Say “undo” to reverse it.")
        except ValueError as exc:
            text = str(exc)
    st.session_state.conversation.append({"role": "assistant", "text": text})


if pending and reply in CONFIRM | CANCEL:
    st.session_state.conversation.append({"role": "user", "text": question})
    finish_edit(reply in CONFIRM)
    st.rerun()
if question and pending:
    st.session_state.pop("pending_edit")

if question:
    if not indexed_sheets:
        st.session_state.conversation.append({"role": "user", "text": question})
        st.session_state.conversation.append({"role": "assistant", "text": "Upload files or load demo data first."})
    else:
        with st.spinner("Searching indexed business data…"):
            result = answer_query(question, scope_ids)
        st.session_state.conversation.append({"role": "user", "text": question})
        st.session_state.conversation.append({"role": "assistant", "result": result})
        if result.get("edit"):
            st.session_state.pending_edit = result["edit"]

if st.session_state.conversation:
    for message in st.session_state.conversation:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.write(message["text"])
                continue
            if "result" not in message:
                st.info(message["text"])
                continue
            result = message["result"]
            if result.get("edit"):
                edit = result["edit"]
                st.markdown('<div class="answer-title">Check this change</div>', unsafe_allow_html=True)
                st.subheader(plain(edit["title"]))
                if edit["changes"]:
                    st.dataframe([{**c, "row": str(c["row"])} for c in edit["changes"]], width="stretch", hide_index=True)
                if edit["effects"]:
                    st.caption("Formulas will also update")
                    st.dataframe(edit["effects"], width="stretch", hide_index=True)
                for note in edit["notes"]:
                    st.warning(plain(note))
                if (st.session_state.get("pending_edit") or {}).get("token") == edit["token"]:
                    st.caption(f"{plain(edit['filename'])} · not saved yet. Use the buttons, or say “confirm” or “cancel”.")
                    confirm_col, cancel_col, _ = st.columns([1, 1, 3])
                    confirm_col.button("Confirm and save", type="primary", key=f"confirm_{edit['token']}", on_click=finish_edit, args=(True,))
                    cancel_col.button("Cancel", key=f"cancel_{edit['token']}", on_click=finish_edit, args=(False,))
                continue
            summary_label = "✦ AI summary" if result.get("ai_used") else "✦ Answer · calculated from your files"
            st.markdown(f'<div class="answer-title">{summary_label}</div>', unsafe_allow_html=True)
            st.subheader(plain(result["summary"]))
            if result.get("ai_error"):
                st.warning(f"AI API unavailable: {result['ai_error']}")
            elif not result.get("ai_enabled"):
                st.info("Add GEMINI_API_KEY to enable AI answers and summaries.")
            if result["answer"] != result["summary"]:
                st.markdown('<div class="answer-title">Grounded answer</div>', unsafe_allow_html=True)
                st.markdown(plain(result["answer"]))
            st.markdown(f'<span class="small-note">{result["mode"]} · {result["latency_ms"]} ms</span>', unsafe_allow_html=True)
            if result["rows"]:
                st.dataframe(result["rows"], width="stretch", hide_index=True)
            if result["sources"]:
                st.markdown("**Sources used**")
                st.markdown("".join(f'<span class="source-pill">{html.escape(source)}</span>' for source in result["sources"]), unsafe_allow_html=True)
            for source in result.get("source_details", []):
                records = ", ".join(str(record_id) for record_id in source.get("record_ids", []))
                record_text = f" · records {records}" if records else ""
                st.caption(f"{source['filename']} → {source['sheet']} · {source.get('scope', 'source rows')}{record_text}")
else:
    st.info("Load the demo data or upload your own Excel files to begin.")

st.caption("Use the microphone to convert speech to text, or type in the question box. Gemini answers activate when GEMINI_API_KEY is configured; otherwise answers stay locally grounded.")
