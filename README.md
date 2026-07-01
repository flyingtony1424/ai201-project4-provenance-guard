# Provenance Guard

Provenance Guard flags whether submitted text looks AI-generated, using two
independent signals — sentence-length burstiness (statistical) and a
Groq-hosted LLM judge (semantic) — combined into a calibrated confidence
score, mapped to a transparency label, and backed by an appeals workflow
with a full audit trail.

Full design rationale, the detection-signal breakdown, label copy, and the
submission/appeal architecture diagrams live in [planning.md](planning.md)
— that document was written before any code and drove everything below.

## Architecture

Submitted text flows through both detection signals independently →
weighted confidence score → transparency label → audit log entry →
response. An appeal never re-runs detection — it only flips the
submission's status and adds to the audit trail, so the automated result
and any human review stay layered but separate. Full ASCII diagrams for
both the submission and appeal flows are in
[planning.md § Architecture](planning.md#architecture).

## Running it

```
pip install -r requirements.txt
# put a real key in .env: GROQ_API_KEY=gsk_...
python app.py
```

Endpoints: `POST /submit`, `GET /submission/<content_id>`, `POST /appeal`,
`GET /log`.

## Example: Submission Endpoint

```
curl -s -X POST http://localhost:5000/submit \
  -H "Content-Type: application/json" \
  -d '{"text": "Artificial intelligence represents a transformative paradigm shift in modern society. It is important to note that while the benefits of AI are numerous, it is equally essential to consider the ethical implications. Furthermore, stakeholders across various sectors must collaborate to ensure responsible deployment.", "creator_id": "calib-ai"}'
```
```json
{
  "content_id": "0aeafdf3-a150-45b7-8d3b-e4386eea4fb8",
  "attribution": "likely_ai",
  "confidence": 0.7553545763918594,
  "label": "Likely AI-Generated (confidence: 76%). Both of our automated signals — writing-pattern regularity and a language-model review — indicate this text closely resembles AI-generated writing. This is an automated assessment, not a certainty. If you believe this is incorrect, you can appeal this result.",
  "signal_breakdown": {
    "burstiness_score": 0.672441646833884,
    "llm_score": 0.8,
    "llm_rationale": "The passage exhibits overly formal and generic phrasing typical of AI-generated content."
  },
  "degraded": false
}
```

Every field required by the submission-endpoint contract is here:
`content_id` (used for later appeals), `attribution`, a `confidence`
score, and full `label` text — not just a raw number.

## Detection Signals & Confidence Scoring

Two independent signals, chosen because they fail in different ways —
combining them means one signal's blind spot isn't automatically the
other's blind spot too.

**Signal 1 — Burstiness** (`signals.py: burstiness_score`)
- *What it measures:* the coefficient of variation of sentence length
  (in words) across the text, normalized to 0–1 (higher = more AI-like).
- *Why it differs human vs. AI:* humans naturally mix short and long
  sentences (bursty); LLMs default to a narrower, more uniform pacing.
- *What it misses:* says nothing about meaning or vocabulary — purely
  structural. Needs 3+ sentences to be reliable (see `MIN_SENTENCES_FOR_BURSTINESS`).
  A human with a naturally uniform style (technical writing, non-native
  English, poetry) scores AI-like on this signal alone.

**Signal 2 — Groq LLM Judge** (`signals.py: groq_judge_score`)
- *What it measures:* a Groq-hosted LLM reads the full text and returns a
  0–1 AI-probability plus a one-sentence rationale (generic phrasing,
  hedging, formulaic transitions).
- *Why it differs human vs. AI:* the model has seen enormous amounts of
  both during training and picks up on subtle distributional tells a
  hand-coded statistic can't capture.
- *What it misses:* non-deterministic, prompt-sensitive, and carries its
  own bias — it's known to flag simplified or non-native-English phrasing
  as "generic," and it's an opinion, not a proof. It's also an external
  dependency: it can time out or fail entirely.

Weighting them together (`0.35 * burstiness + 0.65 * llm`, see
`scoring.py`) means neither an opaque model nor a single hand-coded
heuristic solely decides the outcome, and if the Groq call fails the
system still produces a (flagged-as-degraded) result from burstiness alone
instead of erroring out.

**Why this scoring approach, not something else:** a single blended
number is easy to threshold into labels, but it hides *why* two signals
disagreed. That's why the API always returns `signal_breakdown` (both raw
scores + the judge's rationale) alongside the combined `confidence` — the
combination is for the label, the breakdown is for anyone who needs to
audit the decision, including a reviewer looking at an appeal.

**What I'd change for a real deployment:** the weights (0.35/0.65) and
thresholds (0.30/0.70) are reasoned defaults, not fit to labeled data —
there was no ground-truth dataset available at this scope. Before trusting
this on real submissions I'd want a labeled corpus to actually calibrate
the weights, plus a third signal that isn't correlated with the other two
(both current signals independently flag "plain, uniform writing" as
AI-like — see Known Limitations). I'd also move off `temperature=0`
single-shot judging to multiple judge calls averaged together, since a
single LLM call is one noisy sample of a non-deterministic process.

## Confidence Scoring Examples

How signals combine into a confidence score: `combine_scores()` computes
`0.35 * burstiness_score + 0.65 * llm_score` (weighted toward the semantic
signal, since it captures more nuance than a single structural heuristic),
clamped to `[0, 1]`. `attribution_for_score()` then thresholds that number:
`>= 0.70` → `likely_ai`, `< 0.30` → `likely_human`, otherwise `uncertain`.

**Validation approach:** rather than trust the formula on inspection, I
ran it (Milestone 4) against four hand-picked inputs deliberately chosen
to span the range — clearly AI, clearly human, and two borderline cases —
and checked the scores against intuition. This is also what caught the
burstiness-formula bug described in AI Usage below: the first version
didn't separate the clearly-AI and clearly-human inputs meaningfully, so
it failed this exact check and was replaced.

**High-confidence case** — clearly AI-generated text:
> "Artificial intelligence represents a transformative paradigm shift in
> modern society. It is important to note that while the benefits of AI
> are numerous, it is equally essential to consider the ethical
> implications. Furthermore, stakeholders across various sectors must
> collaborate to ensure responsible deployment."

`burstiness_score: 0.672`, `llm_score: 0.8` → **`confidence: 0.755`** →
`likely_ai`.

**Low-confidence case** — casual, clearly human writing:
> "ok so i finally tried that new ramen place downtown and honestly?
> underwhelming. the broth was fine but they put WAY too much sodium in it
> and i was thirsty for like three hours after. my friend got the spicy
> version and said it was better. probably won't go back unless someone
> drags me there"

`burstiness_score: 0.341`, `llm_score: 0.2` → **`confidence: 0.249`** →
`likely_human`. This pairs with the high-confidence case above to show the
score moving by over 0.5 between clearly different inputs, not sitting at
a constant value.

**Bonus — a genuinely uncertain case** — formal human academic writing
(monetary policy passage), included because it's the more interesting
result: `burstiness_score: 0.5` (only 2 sentences, below the
reliable-variance threshold, so burstiness stays neutral), `llm_score: 0.8`
→ **`confidence: 0.695`** → `uncertain`. This sits just *under* the 0.70
`likely_ai` cutoff despite an identical `llm_score` to the AI example above
— the wide uncertain band (0.30–0.69) is specifically what keeps a
plausible-but-human formal passage from getting a confidently wrong label.

## Transparency Labels

Exact label text returned by `label_for_score()` (`{pct}` is the
confidence as a percentage):

**High-confidence AI (`confidence >= 0.70`):**
> "Likely AI-Generated (confidence: {pct}%). Both of our automated signals
> — writing-pattern regularity and a language-model review — indicate this
> text closely resembles AI-generated writing. This is an automated
> assessment, not a certainty. If you believe this is incorrect, you can
> appeal this result."

**Uncertain (`0.30 <= confidence < 0.70`):**
> "Uncertain — Mixed Signals (confidence: {pct}%). Our signals disagree or
> fall in a middle range, and we cannot confidently classify this text as
> AI-generated or human-written. Treat this result as inconclusive."

**High-confidence human (`confidence < 0.30`):**
> "Likely Human-Written (confidence: {pct}%). Our automated signals found
> writing patterns consistent with human authorship — natural variation in
> sentence structure and no strong AI markers detected. This is an
> automated assessment and may still be wrong."

If the Groq call fails, any of the three above gets this appended:
> "Note: our language-model signal was unavailable for this check, so this
> assessment relies on a single, weaker signal — treat it with extra
> caution."

## Appeals Workflow

`POST /appeal` accepts `{content_id, creator_reasoning}`, flips that
submission's `status` to `under_review`, and logs the appeal (with the
original label/confidence still attached) to the audit trail. A second
appeal against a submission already `under_review` is rejected rather than
silently overwriting the first. Verified round-trip:

```
curl -s -X POST http://localhost:5000/appeal \
  -H "Content-Type: application/json" \
  -d '{"content_id": "9e68f261-...", "creator_reasoning": "I wrote this myself from personal experience. I am a non-native English speaker and my writing style may appear more formal than typical."}'
```
```json
{"appeal_id": "45d50e29-3093-4473-bfd2-3a409d49a277", "content_id": "9e68f261-...", "status": "under_review"}
```

`GET /submission/<content_id>` afterward confirms `status: "under_review"`
and `appeal_reasoning` populated. The reviewer-facing queue endpoint
(`GET /appeals`) and resolution endpoint
(`POST /appeals/<id>/resolve`) are designed in
[planning.md § Appeals Workflow](planning.md#4-appeals-workflow) but not
yet built — see Spec Reflection below.

## Rate Limiting

`POST /submit` is limited to **10 requests per minute / 100 per day per
client IP** (`flask-limiter`, in-memory storage). Reasoning: a person
submitting their own writing — even checking a few drafts of the same
piece — comfortably fits in single digits per minute, while 10/minute is
low enough to make a flooding script useless without meaningfully
inconveniencing real usage. The limit is keyed by IP rather than
`creator_id` specifically so a script can't dodge it by rotating creator
IDs from the same source.

Verified with 12 rapid requests against a freshly-started server (first
requests it had seen, so the whole minute-window budget was available):

```
200
200
200
200
200
200
200
200
200
200
429
429
```

The first 10 succeed, the last 2 are rejected — exactly the configured
limit.

## Audit Log

`GET /log` returns the most recent structured entries (JSON Lines on disk
in `audit_log.jsonl`), newest first. Every entry carries a `timestamp`,
`attribution`, and `confidence`; classification entries also carry both
individual signal scores, and appeal entries carry `appeal_reasoning` and
`status`. Full output from a run covering all 4 calibration submissions
plus one appeal (5 entries, exceeding the 3-entry minimum):

```json
{
  "entries": [
    {
      "content_id": "9e68f261-8ae1-44db-935c-ce26464e3094",
      "appeal_id": "45d50e29-3093-4473-bfd2-3a409d49a277",
      "creator_id": "calib-borderline-formal-human",
      "timestamp": "2026-07-01T03:19:35.787Z",
      "attribution": "uncertain",
      "confidence": 0.695,
      "status": "under_review",
      "appeal_reasoning": "I wrote this myself from personal experience. I am a non-native English speaker and my writing style may appear more formal than typical."
    },
    {
      "content_id": "f9c99e9e-991e-42f1-9e89-6cea8ae8c8ae",
      "creator_id": "calib-borderline-edited-ai",
      "timestamp": "2026-07-01T03:19:35.326Z",
      "attribution": "likely_ai",
      "confidence": 0.7682233047033631,
      "burstiness_score": 0.709209442009609,
      "llm_score": 0.8,
      "status": "classified"
    },
    {
      "content_id": "9e68f261-8ae1-44db-935c-ce26464e3094",
      "creator_id": "calib-borderline-formal-human",
      "timestamp": "2026-07-01T03:19:34.164Z",
      "attribution": "uncertain",
      "confidence": 0.695,
      "burstiness_score": 0.5,
      "llm_score": 0.8,
      "status": "classified"
    },
    {
      "content_id": "1669faef-67e1-4fb3-93dc-d20587d2aaed",
      "creator_id": "calib-human",
      "timestamp": "2026-07-01T03:19:32.995Z",
      "attribution": "likely_human",
      "confidence": 0.24940479429142526,
      "burstiness_score": 0.34115655511835785,
      "llm_score": 0.2,
      "status": "classified"
    },
    {
      "content_id": "0aeafdf3-a150-45b7-8d3b-e4386eea4fb8",
      "creator_id": "calib-ai",
      "timestamp": "2026-07-01T03:19:31.729Z",
      "attribution": "likely_ai",
      "confidence": 0.7553545763918594,
      "burstiness_score": 0.672441646833884,
      "llm_score": 0.8,
      "status": "classified"
    }
  ]
}
```

The top entry and the third entry share the same `content_id`
(`9e68f261-...`): the third entry is the original `classified` decision
(`uncertain`, confidence `0.695`, both signal scores recorded), and the
top entry is the later `appeal_submitted` record for that same
submission — the appeal is visible directly alongside its original
classification in the same log, not as a separate, disconnected record.

## Known Limitations

**Plain, uniform human writing reads as AI-generated — and this isn't
hypothetical, it happened during calibration.** The formal monetary-policy
passage used as a calibration input (see Confidence Scoring Examples)
scored `0.695`, one hair under the `likely_ai` cutoff. Both signals fail
in the *same direction* here: burstiness measures sentence-length
variance, and a naturally uniform academic or non-native-English writing
style produces low variance just like AI output does; the LLM judge
independently flags "generic phrasing" for the same plain, formal
vocabulary. Because both signals share this blind spot, combining them
doesn't cancel it out the way it does for other failure modes — a slightly
different (but equally plausible) formal human passage could easily tip
past 0.70 into a confidently wrong "Likely AI-Generated" label. This is
exactly the population the appeals workflow exists to protect.

**Short submissions can never get a confident label, including short
AI-generated ones.** Burstiness needs at least 3 sentences for the
variance estimate to mean anything (`MIN_SENTENCES_FOR_BURSTINESS` in
`signals.py`); below that, the system forces the label to `uncertain`
regardless of what the raw scores say. That's the right call for avoiding
false positives on short human text, but it's a real false-negative cost
too: a two-sentence AI-generated submission will never be flagged
`likely_ai`, no matter how obviously formulaic it is.

## Spec Reflection

**Where the spec helped:** `planning.md`'s appeals-workflow section fixed
the exact field names and status strings (`content_id`,
`creator_reasoning`, `status: "under_review"`) before any code existed.
Implementing `POST /appeal` was a direct transcription of that contract —
there was no ambiguity to resolve mid-implementation because the spec had
already made those calls.

**Where implementation diverged from the spec:** `planning.md` fixed the
signal weights (0.35/0.65) and the label thresholds (0.30/0.70), but it
didn't (and couldn't, without running real text through it) specify how
raw sentence-length coefficient-of-variation should map to a 0–1 score.
The first implementation used `1/(1+CV)`; testing it against the four
calibration inputs from Milestone 4 showed it compressed a clearly-human
sample and a clearly-AI sample to within 0.1 of each other. It was
replaced with a linear map over a calibrated CV range
(`CV_FLOOR`/`CV_CEIL` in `signals.py`), which separates the same two
samples by over 0.3. The spec correctly identified calibration as an open
design question (§2, "how will you map raw signal outputs to a calibrated
score?") — it just couldn't answer it until real inputs existed to
calibrate against. Separately, the reviewer-facing `GET /appeals` queue
and `POST /appeals/<id>/resolve` endpoint from the spec's Architecture
section were deliberately not built this milestone — Milestone 5's
checkpoint only required appeal *intake*, so full reviewer resolution was
scoped out rather than rushed.

One more concrete divergence: `planning.md` originally named the appeal
status `appeal_pending` and the appellant's field `reason`. The actual
Milestone 5 checkpoint specified `under_review` and `creator_reasoning`
instead. The code follows the milestone's concrete field names since they
came with an exact required curl round-trip to satisfy, and `planning.md`
was left as-written rather than edited after the fact — it's the record of
the original design intent, and the naming drift itself is useful
information (naming decisions made early, before a concrete contract
exists, are the ones most likely to get superseded).

## AI Usage

This project was built with Claude Code, prompted directly from sections
of `planning.md` plus the architecture diagram, per the AI Tool Plan in
that document. Two concrete instances:

1. **Burstiness scoring formula.** I directed the AI to implement
   `burstiness_score()` from `planning.md`'s Signal 1 definition (§1),
   giving it the "coefficient of variation, normalized to 0–1" spec. It
   produced `score = 1 / (1 + CV)`. Per the Milestone 4 instruction to test
   against four deliberately-chosen calibration inputs, this surfaced a
   real problem: a clearly-AI sample (CV ≈ 0.38) and a clearly-human
   sample (CV ≈ 0.61) scored 0.73 and 0.62 — only 0.1 apart, not the
   "meaningfully different" scores the checkpoint requires. I overrode it
   with a linear mapping over a calibrated range (`CV_FLOOR = 0.15`,
   `CV_CEIL = 0.85`), which separated the same two samples to 0.67 vs 0.34.
2. **Low-text-volume edge case enforcement.** `planning.md` §5 specifies
   that submissions below a minimum sentence count should be incapable of
   receiving a confident label, since burstiness is unreliable on short
   text. The generated `label_for_score()` initially only used the numeric
   thresholds and had no awareness of the `low_text_volume` flag returned
   by `burstiness_score()` — a short input could still mathematically land
   in `likely_ai` or `likely_human` if the LLM judge alone pushed the
   combined score past a threshold. I added an explicit override so
   `low_text_volume=True` forces the `uncertain` tier regardless of the
   numeric score, matching the spec's intent rather than just its
   thresholds.
