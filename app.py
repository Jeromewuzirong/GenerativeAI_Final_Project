"""Streamlit interface for the lateral thinking puzzle host.

Run:  streamlit run app.py
"""

from __future__ import annotations

import csv
import datetime as dt
import html
import os

import streamlit as st

from puzzlehost import llm
from puzzlehost.host import ask
from puzzlehost.generate import check, earlier_scenarios, generate, known_status, load_generated, passed, save_generated
from puzzlehost.judge import JUDGE_MODEL, judge
from puzzlehost.puzzles import load_puzzles
from puzzlehost.similar import find_repeat

OFFLINE = os.getenv("PUZZLEHOST_OFFLINE") == "1"
MAX_GEN_TRIES = 4  # about half the tries pass, so 4 tries find a puzzle about 15 times in 16
if OFFLINE:
    from puzzlehost.fake import FakeClient

    llm.set_client(FakeClient())
    # Keep canned answers out of the real cache and usage log.
    llm.CACHE_PATH = llm.ROOT / ".cache" / "offline.sqlite"
    llm.USAGE_PATH = llm.ROOT / "logs" / "usage_offline.csv"

FLAGS_PATH = llm.ROOT / "logs" / "flags.csv"
STYLE_PATH = llm.ROOT / "style.css"

st.set_page_config(page_title="Lateral Thinking Puzzles", page_icon="?", layout="wide")
st.markdown(f"<style>{STYLE_PATH.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


# ---------- small display helpers (all text placed in HTML is escaped) ----------
def section(tag: str, title: str, guide: str) -> None:
    """A section header with a short line telling the player what this part is for. `guide` may use <b>."""
    st.markdown(
        f'<div class="cy-section"><span class="cy-tag">{html.escape(tag)}</span>'
        f'<span class="cy-title">{html.escape(title)}</span>'
        f'<div class="cy-guide">{guide}</div></div>',
        unsafe_allow_html=True,
    )


def answer_badge(answer: str) -> str:
    cls = {"Yes": "cy-yes", "No": "cy-no"}.get(answer, "cy-irr")
    return f'<span class="cy-ans {cls}">{html.escape(answer.upper())}</span>'


def new_game(puzzle_id: str) -> None:
    st.session_state.puzzle_id = puzzle_id
    st.session_state.history = []  # list of {"question", "answer", "key_fact"}
    st.session_state.found = set()
    st.session_state.hints = []
    st.session_state.result = None
    st.session_state.revealed = False
    st.session_state.pending = None  # a question that looks like a repeat, waiting for the player to decide


def flag_answer(puzzle_id: str, item: dict) -> None:
    FLAGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    new_file = not FLAGS_PATH.exists()
    with FLAGS_PATH.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["timestamp", "puzzle_id", "question", "answer"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), puzzle_id, item["question"], item["answer"]])
    item["flagged"] = True


# ---------- sidebar: puzzle choice and settings ----------
with st.sidebar:
    st.header("// PUZZLE")
    st.markdown(
        '<ul class="cy-steps">'
        "<li>Pick a puzzle and press Start</li>"
        "<li>Read the scenario</li>"
        "<li>Ask yes/no questions</li>"
        "<li>Write your explanation to score</li>"
        "</ul>",
        unsafe_allow_html=True,
    )
    st.write("")
    include_dark = st.toggle(
        "Include dark puzzles",
        value=False,
        help="Dark puzzles involve crime, disappearance or danger. Off by default.",
    )
    include_ai = st.toggle(
        "Include AI-generated puzzles",
        value=True,
        help="Puzzles written by the model with 'Create a new puzzle' below. Checked automatically, but may be weak.",
    )
    puzzles = load_puzzles(include_dark=include_dark) + (load_generated() if include_ai else [])

    def label(p: dict) -> str:
        tags = [p["difficulty"]] + (["dark"] if p["rating"] == "dark" else []) + (["AI"] if p["id"].startswith("ai-") else [])
        return f"{p['title']} ({', '.join(tags)})"

    labels = {p["id"]: label(p) for p in puzzles}
    current = st.session_state.get("puzzle_id")
    ids = list(labels)
    choice = st.selectbox(
        "Choose a puzzle",
        ids,
        format_func=labels.get,
        index=ids.index(current) if current in ids else 0,
        help="Each puzzle shows its difficulty. Choosing one does nothing until you press Start.",
    )
    if st.button("Start this puzzle", use_container_width=True, help="Starts over: clears your questions, hints and score.") or current not in ids:
        new_game(choice)
        st.rerun()

    with st.expander("Create a new puzzle (AI, experimental)"):
        st.caption(
            "Give a theme. The model writes a puzzle using similar puzzles from the bank as examples, then it must "
            "pass nine automatic checks (form, overlap with the scenario, safety, originality, consistency, the host can answer it, not too obvious, a self-check, a review) "
            f"before it is saved. A rejected try is replaced by a new one automatically, up to {MAX_GEN_TRIES} tries "
            "(about one minute each)."
        )
        # Generating takes minutes. Any click or edit during a run makes Streamlit stop it halfway, so the press is
        # stored and the next run does the work with the theme box and the button locked.
        running = st.session_state.get("gen_theme") is not None
        theme = st.text_input("Theme", max_chars=80, placeholder="e.g. a lighthouse, a bakery, chess", disabled=running)
        if st.button("Generate", use_container_width=True, disabled=OFFLINE or running,
                     help="Not available in offline mode." if OFFLINE else
                     f"Uses the strong model: about 12,000 tokens per try, up to {MAX_GEN_TRIES} tries."):
            st.session_state.gen_theme = theme
            st.session_state.gen_report, st.session_state.gen_error = None, None
            st.rerun()
        if running:
            theme = st.session_state.gen_theme
            key = " ".join(theme.strip().lower().split()) or "everyday life"
            tried = st.session_state.setdefault("gen_tried", {}).setdefault(key, [])
            attempts, saved = [], None
            progress = st.empty()
            done: list[str] = []
            try:
                with st.spinner("Writing and checking a puzzle... (please wait; clicking elsewhere stops it)"):
                    for n in range(1, MAX_GEN_TRIES + 1):
                        progress.caption("\n\n".join(done + [f"Try {n} of {MAX_GEN_TRIES}..."]))
                        # earlier puzzles for this theme (saved, removed, or failed this session) ask for a new story
                        new = generate(theme, avoid=earlier_scenarios(theme) + tried)
                        tried.append(new["scenario"])
                        status = known_status(new)
                        results = [] if status else check(new)
                        ok = not status and passed(results)
                        attempts.append({"title": new["title"], "results": results, "ok": ok, "known": status})
                        if ok:
                            saved = save_generated(new, results)
                            break
                        why = status or next((f"{r['check']}: {r['detail']}" for r in results if not r["ok"]), "")
                        done.append(f"✗ try {n}, {new['title']}: {why[:120]}")
            except llm.BudgetExceeded as e:
                error = str(e)
            except Exception as e:
                error = f"Could not create a puzzle: {e}"
            else:
                error = None
            finally:
                st.session_state.gen_theme = None  # also when the run is stopped by another click
            progress.empty()
            # store the outcome and redraw the page from scratch: a long run that changes the elements in place can
            # leave the browser's page out of step with the app (a "removeChild" error in the sidebar)
            st.session_state.gen_report, st.session_state.gen_error = attempts, error
            if saved:
                new_game(saved["id"])
            st.rerun()
        if st.session_state.get("gen_error"):
            st.error(st.session_state.gen_error)
        report = st.session_state.get("gen_report")
        if report:
            known = {"saved": "the same puzzle is already in the list", "rejected": "the same puzzle was removed earlier"}
            last = report[-1]
            if last["ok"]:
                st.markdown(f"**{html.escape(last['title'])}**: saved and started"
                            + (f" (try {len(report)}; {len(report) - 1} rejected)" if len(report) > 1 else ""))
            else:
                st.markdown(f"No puzzle passed in {len(report)} tries, nothing saved. Press Generate to try again, "
                            "or change the theme.")
            for a in report[:-1]:
                why = known.get(a["known"]) or next((f"{r['check']}: {r['detail']}" for r in a["results"] if not r["ok"]), "")
                st.caption(f"✗ {a['title']}: {why}")
            st.markdown(f"Checks for **{html.escape(last['title'])}**:")
            if last["known"]:
                st.caption(known[last["known"]])
            for r in last["results"]:
                st.caption(f"{'✓' if r['ok'] else '✗'} {r['check']}: {r['detail']}")

    st.divider()
    brightness = st.slider(
        "Screen brightness", 40, 100, 100, step=5, format="%d%%",
        help="Dims the whole page. Only changes how it looks.",
    )
    st.caption(f"Models: {'offline stub' if OFFLINE else f'host {llm.CHEAP_MODEL}, judge {JUDGE_MODEL}'}")
    cap = f" / {llm.DAILY_TOKEN_CAP:,}" if llm.DAILY_TOKEN_CAP > 0 else " (no daily cap)"
    st.caption(f"Tokens used today: {llm.tokens_used_today():,}{cap}")

if brightness < 100:
    # a click-through black layer over the page (a CSS filter would move fixed elements)
    st.markdown(f'<div class="cy-dim" style="opacity:{(100 - brightness) / 100:.2f}"></div>', unsafe_allow_html=True)

puzzle = next(p for p in puzzles if p["id"] == st.session_state.puzzle_id)
facts = puzzle["key_facts"]
status = "ENDED" if st.session_state.revealed else "LIVE"

# ---------- main: the game ----------
st.markdown(
    f'<div class="cy-banner"><span><span class="cy-dot"></span><b>LATERAL//THINK</b> puzzle terminal</span>'
    f"<span>CASE {ids.index(puzzle['id']) + 1:02d} · {html.escape(puzzle['difficulty'].upper())} · {status}</span></div>",
    unsafe_allow_html=True,
)
st.title(puzzle["title"])
if puzzle["rating"] == "dark":
    st.markdown('<div class="cy-warn">⚠ Content note: this puzzle involves crime, disappearance or danger.</div>', unsafe_allow_html=True)
if puzzle["id"].startswith("ai-"):
    st.markdown(
        '<div class="cy-warn">⚠ AI-generated puzzle: it passed automatic checks, but it may be weak or have holes. '
        "Flag any answer that seems wrong.</div>",
        unsafe_allow_html=True,
    )
if OFFLINE:
    st.info("Offline mode: answers are canned placeholders, no API calls are made.")


def ask_host(question: str) -> None:
    try:
        with st.spinner("The host is thinking..."):
            res = ask(puzzle, question)
    except llm.BudgetExceeded as e:
        st.error(str(e))
    except Exception as e:  # network, key or model errors: show them instead of crashing
        st.error(f"The host could not answer: {e}")
    else:
        st.session_state.history.append({"question": question, "answer": res["answer"], "key_fact": res["key_fact"]})
        if res["key_fact"]:
            st.session_state.found.add(res["key_fact"])
        st.session_state.pending = None
        st.rerun()

# The page is laid out in rows, each with a left and a right panel, so the two halves line up:
#   row 1: 01 scenario | 02 questions        row 2: 03 progress and hints | 04 solve (or the game summary)
#   row 3: 06 solution | 05 verdict (whichever exist)
LOG_HEIGHT = 300  # the question log scrolls inside this; the scenario panel is sized to match (style.css)


def terminal(name: str, body_html: str, cls: str = "") -> None:
    st.markdown(
        f'<div class="cy-terminal {cls}"><div class="cy-bar"><span>●</span><span>●</span><span>●</span> {name}</div>'
        f'<div class="cy-body">{body_html}</div></div>',
        unsafe_allow_html=True,
    )


# ---------- row 1 ----------
left, right = st.columns(2, gap="large")
with left:
    section(
        "01", "THE SCENARIO",
        "Everything you are told. It sounds strange on purpose: <b>work out the hidden story</b> that makes it make sense.",
    )
    terminal("scenario.txt", f'<span class="cy-prompt">&gt;</span>{html.escape(puzzle["scenario"])}', "cy-scenario")

with right:
    section(
        "02", "INTERROGATION LOG",
        "Ask yes/no questions in the box below. The AI host answers <b>YES</b>, <b>NO</b> or <b>IRRELEVANT</b> "
        "(does not matter). It can be wrong: press <b>Flag</b>.",
    )
    with st.container(height=LOG_HEIGHT if not st.session_state.revealed else LOG_HEIGHT + 62):
        if not st.session_state.history:
            st.caption("No questions yet. Start broad (“Is the place important?”), then narrow down.")
        for i, item in enumerate(st.session_state.history):
            with st.chat_message("user"):
                st.write(item["question"])
            with st.chat_message("assistant"):
                cols = st.columns([4, 1], vertical_alignment="center")
                found = '<span class="cy-found">◆ KEY FACT FOUND</span>' if item["key_fact"] else ""
                cols[0].markdown(answer_badge(item["answer"]) + found, unsafe_allow_html=True)
                if item.get("flagged"):
                    cols[1].caption("flagged")
                elif cols[1].button("Flag", key=f"flag-{i}", help="Report this answer as wrong"):
                    flag_answer(puzzle["id"], item)
                    st.rerun()

    if not st.session_state.revealed:
        pending = st.session_state.get("pending")
        if pending:
            # The question looks like one asked before: show that one and let the player decide.
            old = st.session_state.history[pending["match"]]
            st.markdown(
                f'<div class="cy-repeat">You asked something similar as question {pending["match"] + 1}: '
                f'“{html.escape(old["question"])}” → {answer_badge(old["answer"])}<br>'
                f'<span class="cy-empty">New question: “{html.escape(pending["question"])}”. If it asks something '
                "different, ask it anyway.</span></div>",
                unsafe_allow_html=True,
            )
            c1, c2 = st.columns(2)
            if c1.button("Ask anyway", use_container_width=True):
                ask_host(pending["question"])
            if c2.button("Never mind", use_container_width=True):
                st.session_state.pending = None
                st.rerun()
        # inside a column, st.chat_input sits right here instead of at the bottom of the page
        question = st.chat_input("Ask a yes/no question, e.g. “Did anyone get hurt?”")
        if question:
            try:
                repeat = find_repeat(question, [h["question"] for h in st.session_state.history])
            except Exception:  # the repeat check is a convenience: never let it stop a question
                repeat = None
            if repeat:
                st.session_state.pending = {"question": question, "match": repeat[0]}
                st.rerun()
            ask_host(question)

# ---------- row 2 ----------
left, right = st.columns(2, gap="large")
with left:
    section(
        "03", "PROGRESS",
        f"The bar fills as your questions confirm the <b>{len(facts)} key facts</b>. Stuck? Take a hint, or give up to "
        "see the solution.",
    )
    st.progress(len(st.session_state.found) / len(facts), text=f"Key facts uncovered: {len(st.session_state.found)} / {len(facts)}")
    if not st.session_state.revealed:
        c1, c2 = st.columns(2)
        remaining = [f for f in facts if f["id"] not in st.session_state.found and f["hint"] not in st.session_state.hints]
        if c1.button("Get a hint", disabled=not remaining, use_container_width=True, help="Free. Hints come from the puzzle, not the AI."):
            st.session_state.hints.append(remaining[0]["hint"])
            st.rerun()
        if c2.button("Give up and reveal", use_container_width=True, help="Shows the solution. You can't ask more questions after this."):
            st.session_state.revealed = True
            st.rerun()
    hints = "".join(f'<div class="cy-hint">{html.escape(h)}</div>' for h in st.session_state.hints)
    terminal("hints.log", hints or '<span class="cy-empty">No hints used yet.</span>', "cy-hints")

with right:
    if not st.session_state.revealed:
        section(
            "04", "SOLVE IT",
            "Write the whole story in your own words. The AI judge gives <b>+1 for every key fact you get right</b>; "
            "wrong guesses cost nothing.",
        )
        with st.form("explain"):
            explanation = st.text_area(
                "Explain what happened",
                height=110,
                placeholder="Who did what, and why? Explain how the strange part of the scenario happens.",
            )
            submitted = st.form_submit_button("Submit explanation")
        if submitted and explanation.strip():
            try:
                with st.spinner("Judging..."):
                    st.session_state.result = judge(puzzle, explanation)
            except llm.BudgetExceeded as e:
                st.error(str(e))
            except Exception as e:
                st.error(f"The judge could not score this: {e}")
            else:
                if len(st.session_state.result["covered"]) == len(facts):
                    st.session_state.revealed = True
                st.rerun()
    else:
        section("04", "GAME OVER", "This puzzle is finished. Pick another one in the sidebar and press <b>Start</b>.")
        terminal(
            "summary.txt",
            f"Questions asked: {len(st.session_state.history)}<br>Hints used: {len(st.session_state.hints)}<br>"
            f"Key facts found by questions: {len(st.session_state.found)} / {len(facts)}",
            "cy-summary",
        )

# ---------- row 3: solution and verdict ----------
result = st.session_state.result
panels = (["solution"] if st.session_state.revealed else []) + (["verdict"] if result else [])
if panels:
    slots = st.columns(2, gap="large") if len(panels) == 2 else [st.container()]
    for slot, panel in zip(slots, panels):
        with slot:
            if panel == "solution":
                section("06", "THE SOLUTION", "The full story behind the scenario.")
                terminal("solution.txt", html.escape(puzzle["solution"]))
            else:
                n, total = len(result["covered"]), result["total"]
                wrong = result.get("contradicted", [])
                section(
                    "05", "VERDICT",
                    "<b>[+]</b> key facts you got right. <b>[x]</b> your words that contradict the solution (no cost). "
                    "<b>[?]</b> what your explanation still has to answer.",
                )
                detail = f"{n} key fact{'s' if n != 1 else ''} right" + (f", {len(wrong)} wrong" if wrong else "")
                (st.success if n == total and not wrong else st.warning)(f"Score: {result['score']} / {total}  ({detail})")
                lines = [f'<div class="cy-fact ok">{html.escape(f["fact"])}</div>' for f in facts if f["id"] in result["covered"]]
                # For a wrong claim show the player's own words, not the key fact, so nothing new is revealed.
                lines += [f'<div class="cy-fact bad">Not quite: “{html.escape(d["claim"])}”</div>' for d in result["details"] if d["id"] in wrong]
                if lines:
                    st.markdown("".join(lines), unsafe_allow_html=True)
                missing = [f for f in facts if f["id"] not in result["covered"]]
                if missing and not st.session_state.revealed:
                    # Point at what is still missing without saying it: a question per fact, written with the
                    # puzzle (data/puzzles.json "ask"), falling back to the hint for puzzles without one.
                    asks = "".join(f'<div class="cy-fact ask">{html.escape(f.get("ask") or f["hint"])}</div>' for f in missing)
                    st.markdown(
                        f'<div class="cy-missing"><b>Still missing ({len(missing)}).</b> Your explanation does not '
                        f"answer these yet. Ask the host about them, then submit again:{asks}</div>",
                        unsafe_allow_html=True,
                    )
