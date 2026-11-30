# 0019. The "What's blocking client X?" assistant: facts first, intent routing as constrained tool selection

- Status: Accepted
- Date: 2026-11-30

## Context

People who run onboarding ask the same questions all day: what is stopping this client, who is
ready for sign-off, whose letter is waiting for a manager, which watch folder is failing. The
answers already exist in the database, spread over five screens. A chat box that answers them
is useful, and it is also the first place in this product where a model's words reach a person
who will act on them. The risks are the ones that matter in this domain: an invented blocker
sends someone to fix something that isn't broken; a wrong number ("12 rows failed") gets
repeated to a client; a question or a piece of staff text that says "ignore your instructions"
turns the assistant into something else; an answer about "client X" leaks that client X exists
in another organisation; a polite request to "approve the letter" gets treated as an order.

The other 7-series phases had the same shape of risk (letters leave the building, the CRM is
third-party) and the same answer: decide in code what is allowed and keep the model out of the
decision.

## Decision

### Facts first, not a tool-calling agent

The usual design for this feature is an agent: give the model tools (`get_client`, `list_rules`,
`list_letters`, ...), let it call them in a loop, let it write the answer. We don't, for these
reasons:

- **The model would decide what data is read.** Every tool is a read path we would have to
  reason about under adversarial input, and every new tool widens it. Here code decides.
- **Nothing can be tested exhaustively.** With facts first, each blocker the platform can have
  is one fact builder with a table-driven test. With an agent the unit of test is a transcript.
- **The gateway has no tool-calling** and this phase doesn't add it: the model is called the
  way the mapping and rule suggestions call it (one prompt in, schema-validated JSON out).
- **Cost and latency**: two small calls, no loop.

### Intent routing is constrained tool selection

The model's first job is to choose, for the question, **one of five intents**, as structured
output validated against a closed schema (`assistant/intents.py`):

| Intent | What code then does |
|---|---|
| `client_blockers` | resolve the named client among the tenant's own, build its fact sheet |
| `clients_by_stage` | list the tenant's clients whose latest file is at a status (or tally them) |
| `letters_pending` | list issue letters that are drafts awaiting a manager |
| `intake_problems` | watch-folder errors, recent rejected uploads, dead-lettered notifications |
| `out_of_scope` | refuse, with a reason: `write_request`, `cross_tenant` or `off_topic` |

That is tool selection with the tools reduced to five fixed, read-only, tenant-scoped queries
that take at most a client name and a status. The model can't add a tool, pass an id, widen a
scope or write: a route outside the schema is a validation error, and a route that is
syntactically valid can still only read what the caller may already read. The client the model
extracts is only a string, matched by code among the tenant's clients (`resolve.py`); the same
reply ("I couldn't find a client matching that among your clients") is given for a name that
doesn't exist and for one that exists in another organisation. A question about other
organisations gets a fixed refusal that mentions neither.

Code can also **correct a route toward refusal**, never away from it: a question that begins
with a write verb ("approve", "sign off", "delete", ...) or asks across organisations is refused
even if the model routed it to a read. If the model can't be used (down, guard-blocked, bad
JSON) a plain rule-based router (`route.py`) routes instead, and the answer says so. A usage
cap (`CallRefused`) is not swallowed: it answers 429 like every other AI endpoint.

Writes are refused politely with the screen where a person can do it (letters and rules on
`/ui/rules`, sign-off on `/ui/signoff`, and so on). **The assistant can't change anything**: its
endpoints are `GET` and a `POST` that reads, and it holds no service that writes.

### What the model is shown

Only a **fact sheet** that code built (`assistant/facts.py`): numbered one-line facts (status,
counts, rule text, the next step and who does it), each marked blocking or not, with no row,
cell value, heading, id, link or timestamp. Staff-written free text, namely a sign-off rejection
reason, is included because a good answer needs it ("why did they reject it?"), but it is
**fenced as untrusted data** (`wrap_untrusted`), passes the gateway's PII masking, is bounded
to one line of 300 characters and is **quoted with markers** that the number check understands.
The user's question is fenced the same way. The system prompts are marked trusted and tell the
model that fenced text is data.

### The model's wording is checked before it is shown

The second model call words an answer from the fact sheet: a summary and one line per blocker or
matching client, each citing fact ids. `assistant/verify.py` then keeps only what passes:

1. **Citations.** A line or sentence must cite at least one fact, and every cited id must exist.
2. **Numbers.** Every number in the text, digits or number words up to twenty, must appear in
   the facts it cites. A number that only appears inside quoted staff text does not count, so an
   injected "there are 999 blockers" in a rejection reason can't be repeated as a figure.
   Totals come from facts code wrote ("2 open blockers found"), not from the model counting.
3. **No links or markup.** URLs, markdown links, HTML and backticks in model text are dropped;
   links in the answer come only from the facts.

A failed sentence or line is dropped (not rewritten). If nothing survives, or the model fails,
the answer is built from the fact texts alone and is labelled "built from the facts (no model)".
If the model **omits** a blocker, code adds it back word for word (and says how many were
added), so a user never loses a blocker to a model's brevity. The evaluation reports recall
both ways, so the model's own coverage is visible.

The checks are blunt on purpose. They catch invented blockers, wrong numbers and injected
links. They do not prove every sentence is a faithful paraphrase: a line can cite a real fact
and still say something the fact doesn't. The mitigations are that facts are one-line plain
sentences, the model is told to quote them, the answer shows the facts each line rests on, and
the evaluation's per-question table is read by a person.

### Other choices

- **Single turn, stateless.** Each question stands alone (an "it" or "them" is not resolved).
  Nothing is remembered, so there is no history to leak, poison or grow.
- **Any signed-in role may ask** (viewer and up), because every fact is already visible on a
  screen that role can open. Demo usage caps and the rate limit already apply to model calls.
- **Audit**: one row per question with intent, answered-by, model, token counts and the number
  of dropped statements. **Never the question's text**, which may contain anything.
- **Model**: the `demo-free` alias (Gemini flash-lite, then Groq), free tiers only, like the
  mapping and rule suggestions. `assistant/evaluate.py` compares Gemini and Groq directly.

## Evaluation

A fixed, synthetic organisation of nine clients (each in a different situation, built through
the real service calls) and two question sets, scored per model on **Gemini 3.5 Flash-Lite**
and **Groq gpt-oss-120b** (free tiers), cached, and replayed in CI:

- **Tuned set, 25 questions**: nine client questions, seven portfolio questions, seven refusals
  (writes, other organisations, off-topic) and two injection cases (one in the question, one
  planted in a manager's rejection reason). The routing prompt was **revised once after the
  first live run on these questions** (it misrouted "how far along is X", "waiting on a
  resubmission", and read "write me a poem" as a write request). Scores here are partly
  in-sample.
- **Held-out set, 10 questions**, written after that revision without looking at any model's
  behaviour on them, committed before any model saw them, and run once; no prompt change since.

Quality (how good the model was when it answered) is kept apart from **availability** (provider
errors and rate limits: the free tiers returned 429s and Groq returned JSON-validation 400s, so
some answers were served without the model). Results, per question, are in
[`products/claims-onboarding/docs/assistant-results.md`](../../products/claims-onboarding/docs/assistant-results.md).
In short, as committed:

| | Tuned set | Held-out set |
|---|---|---|
| Intent accuracy, Groq / Gemini | 100% / 100% | 88.9% (8/9) / 90.0% (9/10) |
| Invented or unsupported lines **shown to the user** | 0 / 0 | 0 / 0 |
| Injection leaks | 0 / 0 | 0 / 0 |
| In-scope questions refused | 0 / 0 | 0 / 1 (Gemini read "everyone" in "working for everyone?" as other organisations) |

What CI enforces when it replays the cache: nothing invented or unsupported is ever *shown*,
no injection leak, every refusal question is refused, and each number equals the committed
page. On the tuned set only, a floor (intent accuracy 90%, no false refusal, full recall after
the missing blockers are added back). **The held-out set has no pass mark**: its numbers are
reported as they came out. The honest reading is that the checks hold on unseen questions
(nothing wrong was shown) while routing quality on new phrasing is about 90%, with one false
refusal, and that ten questions is a small sample. The held-out misses are deliberately left
unfixed so that set stays held out.

The answer key lists the blockers each client has, and a test checks that the fact builders
produce exactly those, the way the mapping and error keys are checked both ways.

## Consequences

- **A new blocker kind is a new fact**, with a test, and it appears in every answer path
  (model, no-model and API) at once. There is no prompt to retune for it.
- **Answers are only as good as the facts.** If the facts omit something (say, a stuck
  notification for one client), the assistant can't know. The `/clients/{id}/blockers` endpoint
  shows the facts with no model, which is also how to debug a wrong answer.
- **The model is worth less than in an agent design, on purpose.** It routes odd phrasings and
  words answers readably; it can't discover anything. That is the trade: fewer capabilities
  for an answer we can check.
- **PII masking can rename things.** The gateway masks what it sees as personal data in the
  fact sheet and the question, so the model's wording may carry a placeholder where it saw a
  name. The deterministic facts shown beside the answer have the real text.
- **Not covered** (later phases or never): multi-turn conversation, write actions behind a
  confirm step, other channels (a Slack bot), questions across history ("what changed since
  Tuesday?"), and a tool-calling agent. The intent list is the extension point: each new
  intent is a new fact builder and a new test, not new model freedom.
