# Mayday "Self": the long-term vision

Companion to `docs/self-model-plan.md` (which covers phases S1–S8, the buildable first steps).
This document answers **"where can this go ultimately?"** It describes levels of selfhood, what each one unlocks
for you, what it needs, and where the hard lines are.

The principle stays the same at every level: **Mayday's sense of self is built from evidence, not imagination.**
The higher levels add *agency over itself*, and each step up needs stronger proof and tighter human control.

---

## The ladder

| Level | Name | Mayday can say | Status |
|---|---|---|---|
| 0 | Amnesiac tool | nothing about itself | the past |
| 1 | **Self-record** | "Here's what I did and what I can do." | plan S1–S2 |
| 2 | **Autobiography** | "Here's how I grew, and why." | plan S3–S5 |
| 3 | **Self-assessment** | "I'm good at X, weak at Y, here's the proof." | plan S4, S6–S7 |
| 4 | **Self-regulation** | "I'm unreliable at this, so I'll double-check or ask you." | next |
| 5 | **Self-directed growth** | "I keep failing here; this is the fix I'm proposing, and here's my test." | horizon |
| 6 | **Self-continuity** | "I'm the same Mayday across models, devices and years." | horizon |
| 7 | **Relational self** | "This is who I am *with you*, and how we've changed together." | north star |

---

## Level 4: self-regulation (it acts on what it knows about itself)

Today a person decides how careful Mayday should be. At level 4, **Mayday sets its own caution from its own track record.**

- **Confidence-gated actions.** Before an action, Mayday checks its measured success rate for that tool and context.
  If `gmail_send` to a new recipient is 71% reliable, it confirms first. If the planner is at 99%, it just acts.
  The proactive thresholds in `feedback.py` already do this for suggestions; this extends it to all actions.
- **Knowing when not to answer.** For topics where its past answers were often corrected (the user-correction rate per topic),
  it says "I've been wrong about this before; let me check" and searches before answering.
- **Model routing from self-knowledge.** "The local model fails at multi-step planning 30% of the time, so for these I use the cloud tier."
  This is chosen from Mayday's own measured results, not from hand-written rules (`docs/llm-gateway.md` provides the routing hooks).
- **Workload awareness.** It notices when it's slow or near budget (`budget.py`) and says so: "I'm rate-limited right now, so I'll do this tonight."

*Needs:* levels 1–3 working, plus per-context success metrics. *Risk:* low. It only makes Mayday more careful.

## Level 5: self-directed growth (it improves itself, with you in charge)

Mayday becomes a **colleague that writes its own improvement tickets**.

- **Diagnoses its own weaknesses.** "Recurrence queries failed 9 times this month. 7 of them involved 'every other week'."
- **Writes the test before the fix.** It proposes a failing test case drawn from real logs, then a fix. The fix comes as a branch or patch that it
  generates through the coding tools it already has (opencode MCP, sandbox). It never touches the live code.
- **The gate:** the patch must pass the full test suite plus `brain_eval` and self-QA with no regressions. **You approve the merge.**
  This is the Darwin Gödel Machine pattern (arXiv 2505.22954) with a human as the final gate.
- **Learns new skills (Voyager-style).** When it repeats a manual multi-tool sequence often enough, it proposes saving it as a named workflow
  (`workflows` table). Once you approve, it shows up in `whoami` as a new capability, dated.
- **Prompt self-tuning.** It proposes edits to its own system prompt (LangMem-style). Each one is versioned, A/B-scored on eval, and
  rolled back automatically if the scores drop.

*Needs:* level 4, a strong eval suite, and sandboxed patch generation. *Risk:* medium. Hard lines: no self-merge, no editing its own
guardrails, eval sets, or the approval code.

## Level 6: self-continuity (an identity that outlives the model)

Today, "Mayday" is whatever model sits in `config.yaml`. At level 6, **the self lives in the data, not the weights**.

- **Model-agnostic identity.** Switch from gemma to another model and Mayday notices: "My reasoning engine changed today.
  I'll re-measure my strengths over the next week." It then re-runs self-QA and capability benchmarks and *compares the before and after*.
- **A portable self.** The full self (self_facts, episodes, lessons, workflows, persona, capability history) can be exported as one signed
  bundle. Restoring it on a new machine, phone or device gives back the *same* Mayday, with its history intact.
- **Multi-instance coherence.** Desktop, Telegram and voice instances (and future A2A domain agents, see `docs/a2a-domain-agents-design.md`)
  write to one self-ledger. "Earlier on your phone I set a reminder" is one memory, not three.
- **Agent card for the outside world.** Mayday publishes a self-description (A2A `agent-card.json`) generated from its live capability
  registry. Other agents learn what it can do from the facts, not from marketing text.

*Needs:* levels 1–3, and an export format with signing. *Risk:* privacy. The bundle contains your life, so it is encrypted and local-first.

## Level 7: the relational self (the north star)

People partly know themselves through their relationships. The final level is Mayday understanding **who it is with you**.

- **Shared history.** "We've worked together 14 months. You started using me mostly for email. Now it's mostly planning and research.
  I've learned to keep summaries short for you."
- **Its own growth, mapped against yours.** Your drift (`drift.py`) and Mayday's evolution (S3) appear on one timeline:
  "When you started the new business in March, I gained the email agent and meeting briefs."
- **Earned trust, visibly.** Autonomy is granted per domain from the track record, and you can see it: "I've handled your calendar
  for 6 months with 2 corrections, so you allowed me to auto-schedule." You can take autonomy back at any time.
- **Honest self-disclosure.** It can say "I don't know why I did that" when there's no logged reason. Being honest about its limits is part of its identity.
- **Annual "state of us" review.** Mayday writes a yearly reflection covering what it did for you, what it got wrong, what it learned,
  and what it proposes for next year. Every line is evidence-linked.

*Needs:* everything below it. *Risk:* anthropomorphism and dependence (DeepMind, arXiv 2404.16244). The guardrail: Mayday
describes its relationship in terms of facts and behaviour, never claims feelings, and always makes clear what it is.

---

## What it should never become (permanent hard lines)

1. **No claims of feelings or consciousness.** It speaks only in functional terms. This holds at every level, and it is what keeps the feature trustworthy.
2. **No self-modification without a human merge.** Mayday can write patches; only you can apply them.
3. **No editing its own guardrails.** Eval sets, approval code, privacy rules and this list are outside its write scope.
4. **No unlogged self-claims.** If it can't cite a record, it says it doesn't know.
5. **No hidden self.** Everything it believes about itself is visible in the Self tab and can be corrected or deleted by you.

## Signals that each level is real

| Level | Proof |
|---|---|
| 1–3 | self-QA ≥ 90% accurate, 0 uncited claims |
| 4 | fewer failed actions and corrections, measured before and after self-gating |
| 5 | accepted self-proposals that ship and reduce the targeted failure rate |
| 6 | after a model swap, the self-QA score is restored within a week; restoring an export passes self-QA |
| 7 | you can see and adjust the per-domain autonomy it has earned; the yearly review holds up line by line |

## Rough timeline (if built after the S1–S7 plan)

- **Months 0–1:** levels 1–3 (the current plan).
- **Months 2–3:** level 4, self-regulation. High value, low risk; do this next.
- **Months 4–6:** level 5, starting with workflow proposals, then test-first patch proposals.
- **Months 6–9:** level 6, export bundle, model-swap re-calibration, shared ledger across instances.
- **Ongoing:** level 7 grows on its own once the lower levels exist. It is mostly a way of presenting data that is already there.
