import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import streamlit as st
from rca import cli
from rca.contracts import load_config

st.set_page_config(page_title="Root-cause analysis", layout="wide")
st.title("Root-cause analysis")
st.caption("Read-only: the agent observes and never changes the systems it investigates.")
S = st.session_state

path = st.sidebar.text_input("Config file", os.environ.get("RCA_CONFIG", "config.yaml"))
if S.get("path") != path:
    for k in ("signals", "result", "events"):
        S.pop(k, None)
    S.path = path
if not Path(path).is_file():
    st.info("Enter the path to a config.yaml in the sidebar to start.")
    st.stop()

if st.sidebar.button("Detect signals"):
    try:
        cfg = load_config(path)
        S.signals = cli.detect_signals(cli.connect(cfg), cfg)
    except Exception as exc:
        st.error(f"Detection failed: {exc}")

mode = st.radio("Signal", ["Type it", "Detected"], horizontal=True)
picked, text, asset = None, "", ""
if mode == "Detected":
    if S.get("signals"):
        picked = st.selectbox("Detected signals", S.signals,
                              format_func=lambda s: f"{s.asset}: {s.description}")
    else:
        st.write("No signals yet. Use Detect signals in the sidebar.")
else:
    text = st.text_area("What looks wrong?")
    asset = st.text_input("Asset (optional)", placeholder="table:analytics.daily_revenue")

if st.button("Investigate", type="primary", disabled=not (picked or text.strip())):
    S.events, S.result, failure = [], None, None
    with st.status("Investigating", expanded=True) as status:
        def on_event(e):
            S.events.append(f"{e.type}: {e.message}")
            st.text(S.events[-1])
        try:
            cfg = load_config(path)
            signal = picked or cli.manual_signal(text, asset, cfg)
            S.result = cli.diagnose(signal, cli.connect(cfg), cfg, on_event)
            S.cfg = cfg
            status.update(label="Investigation finished", state="complete", expanded=False)
        except Exception as exc:
            status.update(label="Investigation failed", state="error")
            failure = str(exc)
    if failure:
        st.error(failure)
elif S.get("events"):
    with st.expander("Investigation timeline"):
        st.text("\n".join(S.events))

d = S.get("result")
if d:
    # st.text is used for agent output: it may quote untrusted log content.
    with st.container(border=True):
        a, b, c = st.columns(3)
        a.metric("Status", d.status.replace("_", " "))
        b.metric("Category", d.category.value.replace("_", " "))
        c.metric("Confidence", f"{d.confidence:.0%}")
        for label, value in (("What", d.what), ("Where", d.where), ("Why", d.why),
                             ("Root change", d.root_change_id or "none identified"),
                             ("Suggested fix", d.suggested_fix)):
            st.subheader(label)
            st.text(value)
    st.subheader("Severity")
    st.text(f"{d.severity}: {d.severity_reason}")
    st.header("Causal chain")
    for i, c in enumerate(d.causal_chain, 1):
        st.text(f"{i}. {c.step}  [{', '.join(c.evidence_ids)}]")
    st.header("Timeline")
    st.table([t.model_dump() for t in d.timeline])
    st.header("Confidence breakdown")
    st.table([{"factor": k, "score": round(v, 2)} for k, v in d.confidence_breakdown.items()])
    st.header("Evidence")
    for e in d.evidence:
        with st.expander(f"{e.id}: {e.tool}"):
            st.text(e.result.summary)
            st.json(e.model_dump(mode="json"), expanded=False)
    for title, keep in (("Ruled out", True), ("Other hypotheses", False)):
        st.header(title)
        rows = [h for h in d.hypotheses if (h.status == "rejected") is keep]
        for h in rows:
            st.text(f"[{h.status}] {h.statement} (against: {', '.join(h.contradicting) or 'none'})")
        if not rows:
            st.write("None.")
    if d.missing_information:
        st.header("Missing information")
        st.text("\n".join(d.missing_information))
    st.download_button("Download JSON", d.model_dump_json(indent=2), "diagnosis.json")
    st.download_button("Download Markdown", cli.to_markdown(d), "diagnosis.md")

    st.header("Human approval")
    from rca import approval
    folder = Path(os.environ.get("RCA_APPROVAL_DIR", "approvals"))
    package = folder / f"AP-{d.signal_id}.json"
    if package.is_file():
        current = json.loads(package.read_text(encoding="utf-8"))
        st.text(approval.to_markdown(current).replace("<details><summary>Full detail and evidence</summary>", "").replace("</details>", ""))
        state = current["approval_status"]
        st.subheader(state.replace("_", " "))
        if state == "pending_human_approval":
            reviewer = st.text_input("Reviewer name")
            comment = st.text_input("Comment (required to send back)")
            for column, (label, choice) in zip(st.columns(3), (("Approve", "approve"), ("Reject", "reject"),
                                                               ("Send back", "send_back"))):
                off = not reviewer.strip() or (choice == "send_back" and not comment.strip())
                if column.button(label, disabled=off):
                    approval.decide(package, choice, reviewer, comment)
                    st.rerun()
        elif state == "sent_back" and st.button("Re-investigate with this feedback"):
            with st.spinner("Investigating again"):
                try:
                    S.result = cli.revise(S.cfg, package)
                except Exception as exc:
                    st.error(str(exc))
                    st.stop()
            st.rerun()
        st.caption("The agent stops here. It never applies a fix.")
    else:
        st.write("No approval package was saved.")
