# A6 Privacy compartments — design (for approval, Nov 27)

Status: **design only, nothing built.** Part of Proactive V4 (`plan.md`, "Recommended order for what's left", step 2). It comes before A1b (Gmail understanding) and A1 (browser pages) because those will feed health and finance material into the same suggestion pipeline.

## 1. The problem, and what exists today

Today Mayday protects **identifiers**, not **topics**. `memory/sensitivity.py` hides phone numbers, e-mail addresses and card-like digit runs from prompts. Nothing stops a *health* fact from being cited by a *work* suggestion, appearing in the morning e-mail digest, being read out by voice, or being sent to the cloud worker model.

Where topic leaks can happen in the code as it is:

| Path | Today |
|---|---|
| Suggestion evidence | `ledger.evidence_exists` accepts any fact, episode, commitment, intent, signal, Planner item or conversation id. No topic check. |
| Chat auto-context | `brain/context.py` recalls by relevance only. |
| Cloud worker model | Capture, lessons, intents, prep, curiosity, routines and follow-up reply reading all send redacted text to it (via `budget.worker`). |
| Follow-up threads | The `appointment` topic matches doctor, dentist, surgery, check-up. Replies are read by the cloud worker when `followups.cloud_worker` is on. |
| Delivery | Toast, e-mail digest ("Mayday suggests" lines and the new weekly report), Telegram push, voice. |

`facts.category` already exists but is the **kind** of fact (`fact | preference | habit | constraint | value | goal`), so compartments need a new column. `signals.sensitivity` exists but every row is `normal` (6,490 of 6,490).

## 2. The five compartments

`work`, `personal`, `health`, `finance`, `family`. Every item that can become evidence gets exactly one. When an item could be two, it gets the **more restrictive** one (order, most restrictive first: `health > finance > family > personal > work`).

## 3. How an item gets its compartment (deterministic first)

1. **Inherit** from where it came from: a Planner item uses its list/tags mapping; a commitment or fact inherits from the conversation or item it was captured from.
2. **Rules** (config `brain.compartments.rules`): keyword lists per compartment (doctor, hospital, mg, prescription → health; EMI, invoice, salary, bank, tax → finance; the Planner lists "Work", "SRM University" → work, and so on). Domain lists for browser pages are added in A1.
3. **User override** always wins and is remembered (edit in the Learned feed, which already has confirm / edit / reject).
4. **No match → `personal`**, and the item appears in a "Needs a label" queue so mistakes get fixed instead of hidden.

No model is used to classify in this version. It costs nothing, sends nothing to the cloud, and your data is small enough (10 facts, 25 candidates today) that rules plus overrides are enough to start.

## 4. The rules matrix (all in config, defaults below)

**Which evidence may inform which suggestion** (row = evidence, column = suggestion about):

| Evidence ↓ / Suggestion → | work | personal | family | health | finance |
|---|---|---|---|---|---|
| work | yes | yes | no | no | no |
| personal | yes | yes | yes | no | no |
| family | no | yes | yes | no | no |
| health | no | no | no | yes | no |
| finance | no | no | no | no | yes |

A suggestion's compartment is the most restrictive compartment among its evidence. If any evidence item may not feed it, the candidate is not delivered and is logged as a `thought` with the reason (visible in Brain → Thoughts).

**Where each compartment may appear:**

| Compartment | Toast / chip / tray | E-mail digest text | Telegram | Voice | Cloud worker model |
|---|---|---|---|---|---|
| work, personal | yes | yes | yes | yes | yes (redacted, as today) |
| family | yes | yes | yes | yes | yes (redacted) |
| health, finance | yes (local UI only) | **count only** ("2 private suggestions are waiting in Mayday") | no | no | **no, rules only** |

## 5. Where it is enforced

1. **New gate G0 in `proactive.evaluate`** (before G1): resolve the candidate's compartment from its evidence, apply the may-feed matrix and the channel table. Outcomes: `thought` (evidence not allowed), or `digest` with count-only text (channel not allowed). The full trace goes into `candidates.gates.G0`, so "Why?" can explain it.
2. **Prompt building:** one helper, `compartments.filter_for_prompt(items, purpose)`, used by `brain/context.py` and by every generator that calls a worker model. A second helper, `compartments.allow_cloud(text)`, is checked before any `budget.worker(...)` call: health or finance text gets the existing no-model fallback instead.
3. **Delivery paths:** the digest builder, Telegram push and voice `speech_text` call `compartments.channel_ok(...)`. The weekly report (`proactive_health.weekly_lines`) shows counts and learned lessons today with no compartment filter, so this phase must leave out lessons from health or finance.
4. **Chat auto-context:** health and finance facts are not injected into a chat unless your own message is about that compartment. Asking "what did the doctor say?" works; a work chat never gets it.
5. **Follow-ups:** an `appointment` thread whose subject matches the health rules reads replies with heuristics only, regardless of `followups.cloud_worker`.

## 6. Data model

- New nullable `compartment TEXT` on `facts`, `episodes`, `commitments`, `intents`, `signals`, `candidates`, `suggestions` (added with the existing `_ensure_column`). A suggestion copies its compartment at decision time so later relabelling doesn't rewrite history.
- A one-off **backfill** (`python -m backend.brain.compartments --backfill [--apply]`, dry run by default, same pattern as `repair_unseen`) labels existing rows and prints what it chose for review.
- `signals.sensitivity` is left alone: it means "redact identifiers", a different axis.

## 7. Config sketch

```yaml
brain:
  compartments:
    enabled: false            # flip to true after reviewing the backfill
    default: personal
    rules:
      health:  {keywords: [doctor, hospital, prescription, ...], planner_lists: []}
      finance: {keywords: [salary, invoice, emi, bank, tax, ...], planner_lists: []}
      work:    {planner_lists: [Work], keywords: []}
    may_feed: {...}           # the matrix above
    channels: {...}           # the table above
    cloud: {health: false, finance: false}
    pause: []                 # compartments that stop collecting new data
    retention_days: {}        # empty = keep; never deletes facts automatically
```

## 8. Settings and UI (last phase)

Brain → Privacy: per-compartment pause switch, "Needs a label" queue, a relabel action, and a small compartment tag on suggestions ("health: shown only here"). The Health view gets "blocked by compartments" counts, and the existing `privacy_leaks` metric stays the tripwire.

## 9. Build phases (each shippable, each behind `brain.compartments.enabled`)

1. **Core module** `backend/brain/compartments.py`: classifier, matrix, `resolve`, `channel_ok`, `allow_cloud`, `filter_for_prompt`. Hermetic tests.
2. **Columns + backfill script** with dry-run report.
3. **Gate G0 + delivery channels** (toast, digest, Telegram, voice). Eval: new labelled cases in `proactive.yaml` with a compartment in the context.
4. **Prompt and cloud guard** in `context.py`, capture, follow-ups, prep, curiosity, intents, routines, lessons.
5. **UI** (Privacy settings, "Needs a label", tags).

**The key test (phase 3 and 4):** a *canary* health fact ("Canary: takes 25 mg of medicine X") is seeded, then every generator runs against a fake cloud worker and every delivery path against fakes. The test fails if the canary text appears in any worker prompt, e-mail digest, Telegram payload or voice string, or in any work-compartment suggestion's evidence.

## 10. Limits and risks

- Keyword rules will miss things (a health fact phrased without a health word). Mitigations: strong default word lists, the "Needs a label" queue, user overrides that win, and the bias to the more restrictive label when two match. It cannot be perfect.
- An item wrongly labelled `personal` can still feed work and family suggestions. The queue and the backfill review are the defence.
- Compartments govern **proactive** behaviour and prompts. They do not change what you can ask Mayday directly in chat or what the chat tools can read.
- The personal Gmail account (read-only watch) is out of scope until A1b, but its health and finance mail will use these same rules ("rules only", never the cloud worker).
- The classifier fails **closed**: if it raises, the item is treated as `health` for channel and cloud decisions, so a bug makes Mayday quieter, not leakier.

## 11. Decisions I need from you

1. **Cloud rule for health and finance text:** *strict* (never sent to the cloud worker; capture and follow-up reading use rules only, so fewer health or finance facts are remembered) or *relaxed* (allowed for capture, blocked only for suggestions). **Recommended: strict.**
2. **Is `family` local-only like health and finance**, or only kept away from work suggestions? **Recommended: not local-only.**
3. **Unlabelled items default to `personal`** with a "Needs a label" queue. **Recommended: yes.**
4. **Chat auto-context excludes health and finance facts** unless your message is about them. **Recommended: yes.**
5. **Retention:** keep the config key but delete nothing automatically in this version. **Recommended: yes.**
