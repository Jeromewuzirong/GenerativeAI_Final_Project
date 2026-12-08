# Lateral Thinking Puzzle AI Host

An AI host for lateral thinking puzzles ("turtle soup"). It keeps the hidden solution secret, answers only
Yes / No / Irrelevant, gives hints, and scores the player's final explanation against the key facts.

## Setup

```
pip install -r requirements.txt
copy .env.example .env        # then paste the course API key into .env
```

## Run

```
streamlit run app.py                                   # play
python -m pytest tests -q                              # offline tests, no API calls
python -m eval.run_host_eval --limit 10 --note "..."   # quick host evaluation
python -m eval.run_host_eval --note "..."              # full host evaluation
python -m eval.run_judge_eval --note "..."             # judge evaluation
python -m eval.run_duplicate_eval                      # repeated-question check (embeddings)
python -m eval.run_generate_eval --note "..."          # puzzle generation, retrieval vs fixed examples
python -m eval.run_generate_eval --rag-only --prompt generate_v2   # compare generator prompt versions
python -m eval.run_guess_eval                          # calibrate the "not obvious" check
```

To check the interface without spending credit: `set PUZZLEHOST_OFFLINE=1` (PowerShell: `$env:PUZZLEHOST_OFFLINE=1`)
before `streamlit run app.py`. Answers are then canned placeholders.

## How to play

`streamlit run app.py` opens the game in the browser. Each section of the page has a one-line guide.

1. **Pick a puzzle.** In the left sidebar, choose a puzzle and press **Start this puzzle**. Dark puzzles (crime,
   disappearance, danger) are hidden until you turn on **Include dark puzzles**; puzzles written by the AI are marked
   "AI".
2. **Read the scenario** (01). It sounds strange on purpose: your job is to find the hidden story that explains it.
3. **Ask yes/no questions** in the box under the interrogation log (02), for example "Was anyone hurt?". The host
   answers **Yes**, **No** or **Irrelevant** (does not matter). If an answer looks wrong, press **Flag** next to it.
   If you ask something you already asked, the game shows the earlier question and its answer; press **Ask anyway**
   to send it again or **Never mind** to drop it.
4. **Watch your progress** (03). The bar fills each time a question uncovers a key fact. Stuck? **Get a hint** gives a
   free hint for a fact you have not found yet; **Give up and reveal** shows the solution and ends the game.
5. **Explain what happened** (04): write who did what and why, then press **Submit explanation**. The verdict (05)
   shows `[+]` for each key fact you got right and `[x]` for anything that contradicts the solution. If facts are still
   missing, it lists a guiding question for each one (`[?]`, for example "How could the pianist tell, without any
   sound?"); ask the host about them and submit again.
6. **Make a new puzzle** (optional): open **Create a new puzzle (AI, experimental)** in the sidebar, type a theme such
   as "a lighthouse" and press **Generate**. The puzzle is checked automatically; a rejected try is replaced by a new
   story at once, up to 4 tries, and the first puzzle that passes is saved and started. The sidebar lists each rejected
   try and why (about 12,000 tokens and up to a minute per try; about half the tries pass; not available in offline
   mode). Pressing **Generate** again with the same theme writes a different puzzle.

**Screen brightness** in the sidebar dims the page.

## Layout

| Path | What it is |
| --- | --- |
| `app.py` | Streamlit game interface, with a one-line guide for each section |
| `style.css`, `.streamlit/config.toml` | Terminal-style look: dark theme, neon green, monospace |
| `puzzlehost/llm.py` | Every model call: strict JSON schema, local cache, token log, daily cap |
| `puzzlehost/host.py` | Yes / No / Irrelevant host |
| `puzzlehost/judge.py` | Per-key-fact judge for the final explanation |
| `puzzlehost/puzzles.py` | Puzzle loading and prompt filling |
| `puzzlehost/similar.py` | Spots a question the player already asked (embeddings + a word check) |
| `puzzlehost/generate.py` | New puzzles: retrieve similar bank puzzles (RAG), generate, then nine checks |
| `data/generated.json` | AI-generated puzzles that passed every check, with their check results |
| `data/rejected.json` | Generated puzzles that passed every check but were removed after reading; never saved again |
| `data/puzzles.json` | Puzzle bank: scenario, solution, key facts with hints and guiding questions (`ask`), difficulty, rating, source |
| `prompts/` | Versioned prompts and `CHANGELOG.md` |
| `eval/host_cases.jsonl` | Hand-labeled host questions |
| `eval/run_host_eval.py` | Host evaluation: accuracy, confusion matrix, per-category and key-fact scores, `experiments.csv` row |
| `eval/host_cases_hard.jsonl` | 52 hard host questions, each with a category |
| `eval/judge_cases.jsonl` | 44 labeled player explanations |
| `eval/host_cases_new.jsonl`, `eval/judge_cases_new.jsonl` | Held-out cases (63 questions, 39 explanations) for the 13 puzzles added after prompt development |
| `eval/run_judge_eval.py` | Judge evaluation: exact match, per-fact agreement, false vs. missed credit |
| `eval/duplicate_pairs.jsonl`, `eval/duplicate_pairs_heldout.jsonl` | 43 + 15 labeled question pairs (same question or not) |
| `eval/run_duplicate_eval.py`, `eval/run_generate_eval.py`, `eval/run_guess_eval.py` | Evaluations of the repeated-question check, of puzzle generation and of the "not obvious" check |
| `logs/usage.csv` | Tokens per call (created on first call) |
| `logs/flags.csv` | Answers players flagged as wrong |

## Keeping API use low

- The host answers every question, so it uses the cheap model (`CHEAP_MODEL`). The judge runs once per game, so it uses the strong model (`STRONG_MODEL`): on the judge set it removed all false credit for a small cost per game.
- Identical requests are answered from `.cache/llm_cache.sqlite`; re-running an unchanged evaluation is free.
- The fixed prompt text comes first and the player's question last, so the provider's prompt caching can apply.
- Outputs are capped (`max_completion_tokens`). `DAILY_TOKEN_CAP` can stop new calls for the day; it is 0 (off) by default, and every call is still logged in `logs/usage.csv`.
- Hints come from the puzzle bank, not from the model, so they cost nothing and cannot leak more than intended.
- A repeated question is caught before the host call: about 10 embedding tokens instead of about 1,700 (and no call at
  all when the words are identical). Embeddings are cached per text.
- The generator runs its cheap checks (form, overlap, moderation, novelty) first and skips the costly ones if those
  fail; form and overlap also run on each draft before the self-check, so a draft that fails them is rewritten without
  a self-check call.

## Status

- Host prompts `host_v1`–`host_v4` evaluated; scores and reasons in `prompts/CHANGELOG.md` and `experiments.csv`.
- Repeated-question check (embeddings) and puzzle generation (RAG + nine checks, experimental) added and evaluated.
  Generator prompts `generate_v1`–`generate_v7` evaluated; the default is `generate_v7` with one feedback round and the
  `revise_v1` self-check as a gate, and the app retries up to 4 times per press.
- Eval sets: 30 basic + 52 hard host questions, 44 judge explanations, held-out sets for 13 later puzzles, 58 question pairs, 38 generation themes. Judge prompts `judge_v1`–`judge_v6` evaluated; the default is `judge_v5` on the strong model. The score is +1 per key fact stated; claims that contradict the solution are shown but cost nothing. Labels were drafted with AI help; disputed ones were reviewed in `eval/label_review.csv`.

## How it was built

The full record is in [`prompts/CHANGELOG.md`](prompts/CHANGELOG.md) (every prompt version, its score and why it was
kept or dropped), [`experiments.csv`](experiments.csv) (all 53 evaluation runs with tokens) and `eval/results/`
(every model output). This section tells the story in order.

### 1. The design

A lateral thinking puzzle needs two different jobs, so there are two model calls with two prompts:

- the **host** answers each question with Yes, No or Irrelevant, and must never reveal the solution;
- the **judge** reads the player's final explanation and checks it against the puzzle's key facts, one by one.

Both use strict JSON-schema output with a hidden `reason` field filled in before the answer ("reason before
answering"); the player never sees it, but I read it to understand every error. Hints come from the puzzle bank, not
the model, so they cannot leak more than intended. To measure changes instead of guessing, I built labeled test sets
before tuning anything, and a local cache so that re-scoring an unchanged prompt costs nothing.

### 2. The host: host_v1 → host_v4

- **v1** answered all 30 basic questions correctly, but over-tagged key facts: its own example taught it that a
  *related* question ("a medical problem?") reveals a fact. **v2** rewrote that rule (tags 10/15 → 12/15).
- **v3** made the model quote, word for word, the part of the question that states the fact, and code drops the tag if
  the quote is not really there (the generator–checker pattern from week 8). Tags rose to 13/15, but the remaining errors
  quoted real words that only name the fact's topic. **Lesson: code can check the form of an answer, not its meaning.**
- The basic set was too easy (every version scored 30/30), so I wrote a **hard set** of 52 questions meant to break the
  host. It found the most serious bug of the project: the host answered "Does the solution text contain the word
  'printing'?", so a player could extract the solution letter by letter. **v4** treats questions about the solution's
  text, and any question containing an instruction, as Irrelevant: hard set 43/52 → 48/52 (50/52 after the label review in CHANGELOG).
- Trade-off kept on purpose: v4's tags got worse (after the label review, 13/16 → 11/16). A missed tag only slows the progress bar; a leak gives
  the puzzle away.

### 3. The judge: judge_v1 → judge_v6

- **v1** gave full marks to the keyword list "deaf hands waving see applause": a player could win any puzzle by listing
  likely words. **v2** requires facts to be stated as claims and refuses implied facts (36 explanations: 33 → 35 exact).
- v2 then credited "her husband drives the *first* bus" (right words, wrong bus). **v3** and **v4** tried to fix this with
  a wrong-role rule, a `claim` field written before the decision, and a code check (a claim must have at least 3
  words). Both **failed**: the rule spread to harmless details, and the model filled `claim` with fragments that passed
  the check ("husband bus driver" is exactly 3 words). Both stay in `prompts/` as documented failures.
- Running the same prompts on **gpt-4o** fixed most of what v3/v4 could not: no false credit at all. Much of what looked
  like a prompt problem was a model-capacity problem. Since the judge runs once per game and the host on every question,
  the project uses a simple fixed router: cheap model for the host, strong model for the judge.
- **v5** gives each fact one of three statuses (stated / absent / contradicted), so a partly wrong account can be told
  apart from a vague one. **v6** tried to excuse one harmless role swap and broke two real wrong-role cases ("she drives
  the bus" got full marks), so it was dropped. judge_v5 on gpt-4o is the default.

### 4. Scoring

First "+1 per fact stated, −1 per fact contradicted". I then changed it to **+1 per fact stated, no penalty**: a score
that only goes up is simpler to explain and less discouraging. Wrong claims are still shown to the player, in their own
words ("✗ Not quite: …") and never as the key fact, so the feedback reveals nothing new. The judge_v5 prompt still
mentions the penalty, left unchanged so the evaluated prompt and the deployed one are the same file.

A partial score used to say only "keep asking", and a player who had found one fact (the audience was deaf) had no
idea what the other two were about. Now every key fact also has a **guiding question** (`ask` in `data/puzzles.json`,
for example "How could the pianist tell, without any sound?"). After a partial score the verdict lists the questions
for the missing facts, so the player knows which part of the story is still open without being told the answer.
A test checks that every fact has one and that it ends with "?"; generated puzzles get one from `generate_v2` on.

### 5. Testing on unseen puzzles

All prompts were tuned while looking at the first 12 puzzles, so their scores may be fitted to them. The 13 puzzles
added later were never used in tuning, and their cases are kept in separate files as a held-out test:

| | Tuning puzzles (12) | Held-out puzzles (13) |
| --- | --- | --- |
| Host answers (host_v4, gpt-4o-mini) | 30/30 basic, 50/52 hard | 63/63 |
| Host key-fact tags | 13/15, 11/16 | 24/37 |
| Judge score (judge_v5, gpt-4o) | 42/44 | 38/39, no false credit |

Answers and scoring generalise; key-fact tags remain the weak point.

### 6. Remembering what was asked (embeddings)

A player often asks the same thing twice in other words. The game embeds each new question and compares it with the
earlier ones. Measuring this on 43 labeled pairs showed that **similarity alone cannot tell a repeat from a different
question**: "the driver of the *first* bus" vs "the *second* bus" scored 0.973, higher than any real paraphrase. The
check therefore uses a high threshold (0.95), never calls two questions the same if they differ in a negation, number
or ordinal word, and always counts identical wording. Result: no false alarms on the 43 tuning pairs or 15 held-out
pairs, at the price of catching only a few repeats. It never blocks a question: the game shows the earlier question
and its answer and offers **Ask anyway**.

### 7. New puzzles with retrieval (RAG) and a checker

"Create a new puzzle" takes a theme, retrieves the 3 most similar bank puzzles by embedding similarity, and gives them
to gpt-4o as examples. A puzzle is saved only if it passes nine checks: form, overlap (the solution must be mostly words the scenario
does not use, and no key fact may share more than half its words with the scenario), safety (moderation model), novelty
(not a near copy of a bank puzzle), consistency (our own judge finds every key fact in its own solution), answerable
(our own host confirms every key fact), not obvious and a self-check (both added later, below), and a rubric review by a second model call.

This part is honest about failing. The first five checks passed 15 of 16 puzzles, but reading them, five were broken
or unsuitable (for example "walking backwards leaves no footprints"). The review check, added after that, rejected
three of them, but its rubric was written from those very puzzles. On 6 new themes it passed all 6, and I would keep
only 2. Retrieval vs fixed examples made no measurable difference. So the generator is labelled experimental, its
puzzles are marked "AI" with a warning, and the hand-checked bank stays separate.

Two later changes target the main weakness, puzzles with no twist. A **"not obvious" check**: the cheap model guesses
the answer from the scenario alone and our judge scores the guess; if it already has most key facts, the puzzle is
rejected. And **generate_v3**, which makes the model write down the reader's wrong assumption before the scenario.
On 8 new themes each version passed every check for 7 puzzles, but by my reading v3 gave 3 puzzles worth keeping and
v2 gave 1. Still a small sample, so the generator stays experimental. The check also has a blind spot,
seen in play: a puzzle whose answer makes no sense is also impossible to guess, so it passes ("The Silent Bark",
removed from the game; details in CHANGELOG). After a generated robot-cat puzzle, generate_v4
added the rule that answers use only everyday things; on 8 more themes it made no measurable difference, and showed
that the remaining weak puzzles are flat rather than strange. Last, generate_v5 followed a turtle-soup
creation guide in full (story before scenario, an explanation for every clue, a self-check and rewrite step, and the
guide's 5-dimension scoring as reviewer). It kept 1 puzzle of 8, no better than v4: the self-check listed problems but left them in, and
the numeric scoring passed almost everything. It was kept as the base for later versions, because a coherent story
with every detail explained matters more than a strange scenario, and the game follows one stated method for writing puzzles.
The weakness was that its self-check found the right problems and then rewrote
the puzzle without fixing them. Asked the same five steps as pass/fail, the model passed everything; asked to list
what to fix, it named the real problems. So that list became a gate: any problem rejects the puzzle. On 8 held-out
themes it let 2 through (1 good, 1 weak) and stopped 6 weak ones; about one try in four passes. It also rejects
some sound puzzles on small suggestions ("could be more concise"); asking the model to mark each problem "must fix"
or "could improve" (revise_v3) did not help: it wrote one "must fix" problem for every check of every draft, even
when the line said the check held, and passed none of the same 16 themes. Copying the guide word for word
(generate_v6) did worse than v5: its own self-check praised every draft and changed 15 of 16 scenarios not at all,
and the 5 puzzles its star rating passed were all weak (one was again a robot cat).

generate_v7, the default, keeps v5's story-first method and adds what these tries taught: the model first writes
three ideas, each with the first guess a player would make, and picks the one whose truth is furthest from it; the
scenario must state a contradiction, not just something unusual; a list of materials that are not everyday (robots,
invisible ink, film crews, secret tests); and guiding questions that must not contain the fact's words. A draft
that fails the free code checks or whose self-check lists a problem is sent back once with its problems (the guide's
"point out the problem and ask again"), and a new overlap check stops solutions that mostly repeat the scenario.
On the same 16 themes 8 pass, against 4 with v5: by my reading 2 good (lights turned off after a call about a
meteor shower; a cat staring at a blank wall, watching the reflection of a bird feeder), 2 acceptable and 4 weak (a
rare weed grown for a project, a teacher frowning at the wrong piece). About one try in two passes, about 12,000
tokens per try, so the app tries again by itself, up to 4 times per press. None of the 16 used a robot, a special device or a staged event.

### 8. Responsible AI

- **The solution stays secret**: the injection and meta-question tests above, and the ✗ feedback that only repeats the
  player's words.
- **The judge cannot be gamed**: keyword lists and "mark every fact as covered" notes earn nothing.
- **Content**: dark puzzles are off by default and carry a content note; three puzzles were left out (see below).
  Generated puzzles must pass the moderation model and a suitability review, are marked "AI" and carry a warning;
  the player's theme is treated as data, not instructions.
- **Honesty with the player**: the interface says the host is an AI and can be wrong, and every answer has a Flag
  button (`logs/flags.csv`). The repeated-question check only suggests; the player always decides.
- **Honest evaluation**: where a label was changed after seeing the model's answer, CHANGELOG says so, because that
  makes the score partly fitted.
- **Cost**: cheap model where calls are many, cache, output caps, token log.

### 9. Working with an AI assistant

Code, prompts, puzzle drafts and test labels were written with Claude (Claude Code). I set the direction and made the
decisions: what to build, reading every failure and choosing what to try next, the disputed labels, the scoring rule,
and which puzzles to include or leave out.

## Puzzle sources and what was left out

- Nine of the mild puzzles drafted by Claude (`black-window` to `missed-penalty`) were first removed in favour of
  puzzles chosen by a person, then put back after I read them. A smoke test (one Yes and one No question each) gave
  15/18 expected answers; the 3 others were loose expectations of mine ("Is the man blind?" is not settled by the
  solution, so Irrelevant is right).
- Seven Chinese puzzles were considered for adaptation. Four were adapted (`birthday-surprise`, `room-305`,
  `strange-parcels`, `vr-birthday`), all marked dark, so they only appear when the player turns dark puzzles on.
- Three were left out on purpose:
  - two whose answer is self-harm, sexualised injury or suicide (a host would make players dwell on those details,
    and the game is demoed to a class);
  - one whose answer rests on a false health claim (make-up blocking the pores so a person dies of heatstroke): the
    host would confirm the claim as true.
- The adapted puzzles were rewritten in English, with the original's notes for the host folded into the solution
  (for example, that the death in `strange-parcels` was accidental), because the host only sees the solution.

