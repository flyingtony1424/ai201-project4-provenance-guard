# Provenance Guard — Planning

## 1. Detection Signals

Provenance Guard combines two independent, complementary signals: one purely
statistical (fast, local, deterministic) and one semantic (model-based,
richer but slower and non-deterministic). Neither signal is trusted alone —
the point of combining them is that their blind spots don't overlap much.

### Signal 1 — Burstiness (sentence-length variance)

- **What it measures:** the coefficient of variation (stdev / mean) of
  sentence length (in words) across the submitted text.
- **Why it differs between human and AI writing:** human writers naturally
  mix short, punchy sentences with long, winding ones — burstiness. LLMs are
  trained to produce smooth, consistently-paced text and default to a
  narrow band of moderate sentence lengths unless explicitly prompted
  otherwise.
- **Output shape:** raw CV is computed, then inverted and normalized to a
  `0–1` **AI-likelihood** score via `burstiness_score = 1 / (1 + CV)`
  clamped to `[0, 1]` — low variance (uniform sentences) pushes the score
  toward 1 (AI-like); high variance pushes it toward 0 (human-like).
- **Blind spots:**
  - Needs several sentences to produce a stable variance estimate; on very
    short inputs (1–2 sentences) the metric is noise, not signal.
  - A human with a naturally uniform style (technical writing, legal
    writing, minimalist prose, poetry) looks AI-like to this signal.
  - An AI model explicitly prompted to "vary your sentence length" defeats
    it trivially.
  - Says nothing about meaning, factual content, or vocabulary — purely
    structural.

### Signal 2 — Groq LLM Judge (zero-shot semantic classifier)

- **What it measures:** a Groq-hosted LLM is prompted to act as a detector,
  reading the full text and returning a structured judgment: a `0–1`
  probability that the text is AI-generated, plus a one-sentence rationale
  (e.g., "generic transition phrases, no personal specificity").
- **Why it differs between human and AI writing:** the judge model has seen
  enormous amounts of both human and AI text during training and implicitly
  encodes subtle distributional tells (hedging patterns, transition-word
  overuse, artificially balanced arguments, generic phrasing) that a single
  hand-coded statistic can't capture.
- **Output shape:** `llm_score` (`0–1` float) + `rationale` (short string),
  parsed from a JSON response the prompt forces the model to return.
- **Blind spots:**
  - Non-deterministic — the same text can score differently across calls.
  - Prompt-sensitive and adversarially gameable (a user can append
    instructions trying to influence the judge).
  - The judge is itself a model with biases: it is known to over-flag
    non-native-English phrasing and simplified vocabulary as "AI-like."
  - It's an opinion, not a proof — there is no ground-truth label backing
    it.
  - External dependency: adds latency, cost, and a failure mode (API
    down/timeout) that Signal 1 doesn't have.

### Combining into a confidence score

```
combined_score = clamp(0.35 * burstiness_score + 0.65 * llm_score, 0, 1)
```

The LLM judge is weighted higher because it captures more nuance than a
single structural heuristic, but burstiness still meaningfully moves the
needle — both so no single opaque model dominates the outcome, and so the
system has a graceful fallback: **if the Groq call fails or times out,
`combined_score` falls back to `burstiness_score` alone**, and the response
is explicitly flagged as degraded (`degraded: true`, see §2) rather than
silently presented as a full-confidence result.

## 2. Uncertainty Representation

A confidence score is **not** a statistical guarantee of AI authorship — it
is a weighted agreement score between two heuristic signals, and it is
surfaced to users as such. `0.6` means "the two signals lean, on weighted
average, 60% of the way toward the AI-generated end of the scale," not
"there's a 60% chance in a rigorous statistical sense."

Thresholds on `combined_score` (`0–1`, higher = more AI-like):

| Range | Tier |
|---|---|
| `>= 0.70` | Likely AI-Generated |
| `0.30 – 0.69` | Uncertain / Mixed Signals |
| `< 0.30` | Likely Human-Written |

The band is intentionally wide (0.30–0.69, not a hairline flip at 0.5) so
that borderline, genuinely ambiguous cases land in "Uncertain" instead of
being forced into a confident-sounding label they don't deserve. See §5
false-positive walkthrough below.

If Signal 2 is unavailable, the response includes `"degraded": true` and
the label copy appends a note that the assessment is based on a single,
weaker signal (see §3).

## 3. Transparency Label Design

Exact label text returned to the user (`{score}` is `combined_score`
formatted as a percentage):

**High-confidence AI (`>= 0.70`):**
> "Likely AI-Generated (confidence: {score}%). Both of our automated
> signals — writing-pattern regularity and a language-model review —
> indicate this text closely resembles AI-generated writing. This is an
> automated assessment, not a certainty. If you believe this is incorrect,
> you can appeal this result."

**Uncertain (`0.30 – 0.69`):**
> "Uncertain — Mixed Signals (confidence: {score}%). Our signals disagree
> or fall in a middle range, and we cannot confidently classify this text
> as AI-generated or human-written. Treat this result as inconclusive."

**High-confidence human (`< 0.30`):**
> "Likely Human-Written (confidence: {score}%). Our automated signals found
> writing patterns consistent with human authorship — natural variation in
> sentence structure and no strong AI markers detected. This is an
> automated assessment and may still be wrong."

**Degraded-signal suffix** (appended to any of the above when the Groq call
failed): "Note: our language-model signal was unavailable for this check,
so this assessment relies on a single, weaker signal — treat it with extra
caution."

## 4. Appeals Workflow

- **Who can appeal:** anyone holding a `submission_id` (the original
  submitter/creator is the expected caller; the system does not require
  proof of authorship to *start* an appeal — that burden sits with the
  human reviewer, not the intake endpoint).
- **What they provide:** `submission_id` (required), `reason` (required
  free-text explanation), `appellant_name` (optional).
- **What the system does on receipt:**
  1. Verifies the submission exists and does not already have a pending
     appeal (one active appeal per submission).
  2. Flips the submission's `status` from `final` to `appeal_pending`.
  3. Appends an `appeal_submitted` entry to the audit log
     (`submission_id`, `appeal_id`, `reason`, `appellant_name`, timestamp).
  4. Returns `{appeal_id, status: "pending", submission_id}`.
- **What a human reviewer sees in the appeal queue (`GET /appeals`):** for
  each pending appeal — the original submitted text, the label and
  `combined_score` that was assigned, the per-signal breakdown
  (`burstiness_score`, `llm_score`, `rationale`), the appellant's reason,
  and the submission timestamp. This is the minimum a reviewer needs to
  make an informed override decision without re-running detection
  themselves.
- **Resolution (`POST /appeals/<id>/resolve`):** a reviewer submits
  `decision` (`upheld` | `overturned`) and `reviewer_notes`. This updates
  the submission status to `appeal_upheld` or `appeal_overturned` and
  appends an `appeal_resolved` audit entry. This keeps a full, append-only
  trail from original label → appeal → human decision.

## 5. Anticipated Edge Cases

1. **Very short submissions** (a sentence or two, e.g. a tweet-length
   input). Burstiness needs multiple sentences to produce a stable
   variance estimate; with 1–2 sentences the coefficient of variation is
   either undefined or pure noise. Handling: below a minimum sentence
   count, `burstiness_score` is not computed at all — the combined score
   falls back to `llm_score` alone with a `low_text_volume: true` flag, and
   the label always caps at "Uncertain" regardless of score, since neither
   signal is reliable at this length.

2. **Poetry or minimalist prose with heavy repetition and simple
   vocabulary.** Repetitive structure lowers sentence-length variance
   (reads as AI-like to Signal 1), and plain vocabulary reads as "generic
   phrasing" to the LLM judge (reads as AI-like to Signal 2) — both signals
   fail in the *same* direction here, which is exactly the kind of
   correlated blind spot the two-signal design is supposed to avoid but
   doesn't fully solve. This is a known false-positive class the label
   copy and appeals workflow exist to catch, not something the signals
   themselves can fix.

3. **Non-native-English or translated writing.** Both signals are
   implicitly calibrated on native-English patterns. Non-native phrasing
   often has different natural sentence-length variance and reads as
   "generic" to the LLM judge, producing a disproportionately higher
   false-positive rate for non-native speakers. This is a fairness
   concern, not just an accuracy one, and is a primary reason the appeal
   path must be low-friction rather than a rare escape hatch.

### False-positive walkthrough (informs the design above)

A human writer with a plain, uniform style (e.g., a non-native English
speaker) submits a short essay. Burstiness sees low sentence-length
variance → `burstiness_score ≈ 0.75`. The Groq judge also flags "generic
phrasing" → `llm_score ≈ 0.63`. Combined:
`0.35*0.75 + 0.65*0.63 ≈ 0.68` — this lands in the **Uncertain** band (just
under the 0.70 cutoff), not "Likely AI-Generated," specifically *because*
the band is wide rather than a hairline split at 0.5. The label reads
"Uncertain — Mixed Signals" and explicitly invites an appeal. The writer
appeals with `reason: "I wrote this myself; English is my second
language."` The submission flips to `appeal_pending`, and a reviewer
opening `GET /appeals` sees the full signal breakdown and reason,
recognizes the pattern, and resolves the appeal as `overturned`. The audit
log now shows the full arc: automated label → appeal → human override —
nothing is silently corrected off the record.

## Architecture

### Submission flow

```
Client
  │  POST /submit  { text }
  ▼
Flask App  (flask-limiter rate limit)
  │  raw text
  ▼
Signal 1: Burstiness Analyzer ─────────► burstiness_score  (0–1)
  │
  ▼
Signal 2: Groq LLM Judge ──────────────► llm_score (0–1) + rationale
  │        (falls back to burstiness-only if Groq call fails)
  ▼
Confidence Scorer (weighted combine) ──► combined_score (0–1)
  │
  ▼
Label Generator (threshold mapping) ───► label text + tier
  │
  ▼
Audit Log  (append: submission_id, scores, label, timestamp)
  │
  ▼
Response ──► { submission_id, label, confidence, signal_breakdown }
```

### Appeal flow

```
Client
  │  POST /appeal  { submission_id, reason }
  ▼
Flask App
  │
  ▼
Appeal Handler ── verify submission exists, no duplicate pending appeal
  │
  ▼
Status Update  (submission.status: final ─► appeal_pending)
  │
  ▼
Audit Log  (append: appeal_submitted event)
  │
  ▼
Response ──► { appeal_id, status: "pending", submission_id }

                              ⋮  (separate reviewer actor)

Reviewer  ── GET /appeals ──► Appeal Queue View
                               (text, scores, rationale, reason)
Reviewer  ── POST /appeals/<id>/resolve  { decision, reviewer_notes }
              │
              ▼
          Status Update (appeal_upheld / appeal_overturned)
              │
              ▼
          Audit Log (append: appeal_resolved event)
              │
              ▼
          Response ──► updated appeal + submission status
```

**Narrative:** a submission's raw text flows through both detection signals
independently, gets combined into a single confidence score, mapped to one
of three transparency labels, and permanently recorded in the audit log
before the label is returned to the caller. An appeal never re-runs
detection — it only changes the submission's status and adds to the audit
trail, keeping the automated result and the human review layered but
separate: the reviewer's queue surfaces exactly what the automated system
saw so a person, not another heuristic, makes the final call.

## API Surface

| Endpoint | Method | Body | Returns |
|---|---|---|---|
| `/submit` | POST | `{text, author_id?}` | `{submission_id, label, confidence, signal_breakdown, degraded?, created_at}` |
| `/submission/<id>` | GET | — | full submission record incl. label, confidence, status |
| `/appeal` | POST | `{submission_id, reason, appellant_name?}` | `{appeal_id, status: "pending", submission_id}` |
| `/appeals` | GET | `?status=pending\|resolved` | list of appeal summaries for reviewer queue |
| `/appeals/<id>/resolve` | POST | `{decision: "upheld"\|"overturned", reviewer_notes}` | updated appeal + submission status |

## AI Tool Plan

**M3 — submission endpoint + Signal 1 (burstiness):**
- *Spec sections provided:* §1 Signal 1 definition + the submission-flow
  diagram.
- *What I'll ask for:* a Flask app skeleton with the `POST /submit` route,
  request validation, `flask-limiter` wired in, plus a standalone
  `burstiness_score(text) -> float` function.
- *Verification:* unit-test `burstiness_score` directly against three
  hand-picked inputs — a uniform AI-like paragraph, a varied human-like
  paragraph, and a single-sentence edge case — confirming output is in
  `[0, 1]` and moves in the expected direction, *before* wiring it into the
  endpoint.

**M4 — Signal 2 + confidence scoring:**
- *Spec sections provided:* §1 (both signals) + §2 Uncertainty
  Representation + the submission-flow diagram.
- *What I'll ask for:* a `groq_judge_score(text) -> (float, str)` function
  that calls the Groq API with a structured-output prompt and handles
  timeouts/errors, plus a `combine_scores(burstiness, llm) -> float`
  function implementing the weighted formula and fallback behavior from
  §1/§2.
- *Verification:* run both signals against a clearly-AI sample (raw LLM
  output) and a clearly-human sample (a personal blog excerpt) and confirm
  the scores diverge meaningfully (AI sample `> 0.7`, human sample
  `< 0.3`); confirm `combine_scores` clamps to `[0, 1]` and falls back
  correctly when the Groq call is simulated as failing.

**M5 — production layer (labels + appeals):**
- *Spec sections provided:* §3 Transparency Label Design + §4 Appeals
  Workflow + both diagrams.
- *What I'll ask for:* a `label_for_score(confidence, degraded) -> str`
  function returning the exact label text from §3, plus the `POST
  /appeal`, `GET /appeals`, and `POST /appeals/<id>/resolve` endpoints
  including status updates and audit-log writes.
- *Verification:* feed `combine_scores` values spanning all three bands
  (e.g., `0.1`, `0.5`, `0.9`) and confirm the returned label text matches
  the §3 variants exactly; submit a test submission, then POST an appeal
  against it, and confirm the submission's status flips to
  `appeal_pending` and the audit log gains a matching `appeal_submitted`
  entry.
