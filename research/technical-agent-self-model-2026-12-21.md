---
topic: "Self-model / self-awareness layer for a personal AI assistant (Mayday)"
type: "technical"
goals: "How can Mayday know its own evolution (code, tools, features), its own actions, its capabilities and limits, and reflect on itself — and what is real vs illusion?"
date: "2026-12-21"
methodology: "Parallel web research via 3 sub-agents (academic memory/reflection, production frameworks, introspection limits) plus a read of Mayday's existing brain modules. Citations inline. Confidence: High / Medium / Low."
---

# Research Report — An Agent That Knows Itself (Mayday "Self" layer)

> **Type:** technical + academic | **Date:** 2026-12-21 | **Constraints:** local-first, Python/FastAPI, SQLite brain.db, Ollama models
>
> **Assumptions:** "feel himself" is interpreted functionally: a grounded self-model (what I am, what I can do, how I changed, what I did, how well it went), not phenomenal consciousness. Output feeds `docs/self-model-plan.md`.

---

## 1. Limits of LLM self-knowledge (what is real vs illusion)

Anthropic's concept-injection study found that Claude models can sometimes detect concepts planted in their own activations. The authors call this "a limited, functional form of introspective awareness" that is "highly unreliable and limited in scope", and they made no claim about subjective experience [Anthropic / arXiv 2601.01828](https://arxiv.org/abs/2601.01828v1) (accessed 2026-12-21, confidence: High, Primary). Sources disagree on the date: the blog places the work in late 2025, while arXiv lists January 2026. Outside coverage also notes it was not peer reviewed [InfoWorld](https://www.infoworld.com/article/4083720/anthropic-experiments-with-ai-introspection.html) (confidence: Medium, Established). Binder et al. showed models predict their own behaviour better than another model trained on that behaviour, but only on simple tasks [arXiv 2410.13787](https://arxiv.org/abs/2410.13787) (confidence: Medium, Primary; not fetched this session).

Calibration is partial. Large models are reasonably calibrated on P(True) and P(IK), but the effect degrades off-distribution [Kadavath et al., arXiv 2207.05221](https://arxiv.org/abs/2207.05221) (confidence: Medium, Primary; not fetched). Confidence stated in words tends to be overconfident, and agreement across several sampled answers is often better [Xiong et al., arXiv 2306.13063](https://arxiv.org/abs/2306.13063) (confidence: Medium, Primary; not fetched).

Self-explanations are frequently made up after the fact. Biased prompts changed answers, yet chain-of-thought almost never mentioned the bias [Turpin et al., arXiv 2305.04388](https://arxiv.org/abs/2305.04388) (confidence: High, Primary). Reasoning models admitted using a hint they had used only 25% (Claude 3.7 Sonnet) and 39% (DeepSeek R1) of the time [Anthropic, arXiv 2505.05410](https://arxiv.org/abs/2505.05410) (confidence: High, Primary). DeepMind warns that human-like assistants create unwarranted trust and emotional dependence, and it recommends being open about what the system is [arXiv 2404.16244](https://arxiv.org/abs/2404.16244) (confidence: Medium, Established; not fetched).

This suggests a hard design rule. Self-claims about *what happened* and *what I can do* must be read from logs and the live registry. Uncertainty may use model signals, shown as coarse labels. "Feelings" should be phrased functionally ("this failed 3 times this week"). No sources were found on HCI studies of felt-emotion claims, or on "knowing when to ask".

## 2. Academic foundations: autobiographical memory and reflection

Generative Agents introduced a *memory stream*: timestamped natural-language observations, each with a 1–10 importance score assigned by the LLM. Retrieval ranks by recency, importance and relevance. Once summed importance passes a threshold, the agent writes *reflections* that cite the observations behind them, and ablations showed each component adds believability [Park et al., arXiv 2304.03442](https://arxiv.org/abs/2304.03442) (accessed 2026-12-21, confidence: High, Primary). Reflexion stores short verbal self-critiques after failures and prepends them to later attempts [Shinn et al., arXiv 2303.11366](https://arxiv.org/abs/2303.11366) (confidence: Medium, Primary; figures recalled, not fetched). ExpeL keeps a list of natural-language insights that are added, upvoted, downvoted and edited as evidence arrives [Zhao et al., arXiv 2308.10144](https://arxiv.org/abs/2308.10144) (confidence: Medium, Primary). Mayday's `backend/brain/lessons.py` already implements Reflexion and ExpeL for *mistakes*.

Voyager treats capability as a growing library of verified skills, each added only after self-verification. It reports 3.3x more unique items than prior methods [Wang et al., arXiv 2305.16291](https://arxiv.org/abs/2305.16291) (confidence: High, Primary). This suggests a dated capability registry whose diff answers "what can I do now that I couldn't in June?" MemGPT keeps a small, self-editable persona/user block always in context and pages the rest of the history in on demand [Packer et al., arXiv 2310.08560](https://arxiv.org/abs/2310.08560) (confidence: Medium, Primary). A-MEM rewrites old notes as new evidence arrives [Xu et al., arXiv 2502.12110](https://arxiv.org/abs/2502.12110) (confidence: Medium, Primary). For self-history this conflicts with preserving the record, so versioned supersession is the safer choice. Mayday's `facts` table already supersedes rather than overwrites.

Pink et al. argue that long-term agents need episodic memory with five properties: long-term storage, explicit reasoning over memories, single-shot learning, instance-specific records, and context (when, where, why) [arXiv 2502.06975](https://arxiv.org/abs/2502.06975) (confidence: High, Primary). The self-evolving-agents survey organises the field by what evolves (model, memory, tools, architecture), when it evolves and how [arXiv 2507.21046](https://arxiv.org/abs/2507.21046) (confidence: High, Established). Its author metadata differs between versions, so cite it by ID. No sources were found that measure an agent's accuracy at answering questions about its own history. Mayday would need its own benchmark.

## 3. Production frameworks and patterns

In Letta (formerly MemGPT), memory "blocks" are prepended to the prompt. The "persona" block holds the agent's self-concept, and the agent edits its blocks through memory tools [Letta docs](https://docs.letta.com/guides/core-concepts/memory/memory-blocks/index.md), [Letta blog](https://letta.com/blog/memory-blocks) (accessed 2026-12-21, confidence: High, Primary). Sleep-time agents share those blocks and consolidate them while the main agent is idle [PyPI letta-nightly](https://pypi.org/project/letta-nightly/0.15.1.dev20251206104101/) (confidence: Medium, Primary; the API varies by release). Claude Code combines human-written CLAUDE.md files with auto memory that it writes itself, and only the first 200 lines or 25KB of the memory index load at startup. The docs stress that this memory is context, not enforcement [Claude Code docs](https://code.claude.com/docs/en/memory) (confidence: High, Primary). Anthropic's API memory tool is file-based, and the developer must block any path outside `/memories` [Claude platform docs](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool) (confidence: High, Primary). OpenAI's help page says ChatGPT's auto-summary is "not a complete list" [OpenAI help](https://help.openai.com/en/articles/8590148-memory-faq) (confidence: Medium, Primary). The lesson is not to present a generated self-summary as a complete record.

Graphiti/Zep edges are bi-temporal: `valid_at`/`invalid_at` for when a fact was true in the world, and `created_at`/`expired_at` for when the system knew it. Contradicted edges are invalidated rather than deleted [Zep, arXiv 2501.13956](https://arxiv.org/abs/2501.13956) (confidence: High, Primary). This is the best-matched model for questions like "what could I do last March?" LangMem stores procedural memory as prompt updates that an optimizer proposes from feedback [LangChain blog](https://blog.langchain.com/langmem-sdk-launch) (confidence: High, Primary). Sources conflict on Mem0: an early design let an LLM choose UPDATE or DELETE, but a later code review reports add-only extraction [zby review](https://zby.github.io/commonplace/agent-memory-systems/reviews/mem0/) (confidence: Medium, Established). The OpenTelemetry GenAI agent-span conventions (`invoke_agent`, `gen_ai.request.model`, `gen_ai.conversation.id`) are still marked Development [OpenTelemetry](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-agent-spans/index.md) (confidence: High, Primary). A2A agent cards are self-describing JSON manifests, but sources disagree on the discovery path (`agent-card.json` in v1.0 vs `agent.json` earlier) [specification.website](https://specification.website/spec/agent-readiness/a2a-agent-cards/) (confidence: Medium, Established).

The Darwin Gödel Machine accepts a rewrite of its own code only when measured benchmark performance improves, and it runs sandboxed with human oversight [arXiv 2505.22954](https://arxiv.org/abs/2505.22954) (confidence: High, Primary). A later study reports that SICA stalled on repeated errors [arXiv 2510.21614](https://arxiv.org/pdf/2510.21614v2) (confidence: Medium, Primary). No sources were found for a production assistant that reads its own git log or changelog to explain itself. This appears to be open ground.

## 4. What Mayday already has (internal audit, 2026-12-21)

Mayday has a strong model of the **user** and an audit trail of its **actions**, but no model of **itself**. The user model covers `reflection.py` (nightly episodes, weekly user persona with evidence), `drift.py` (changes in the user's rhythm and beliefs) and `facts` with supersession. The action audit covers `ledger.py` (candidates, suggestions, actions with validated "why"), `tools.py` `tool_log`, `budget.py` `worker_calls`, `state.py` `state_log`, `proactive_health.py` (measured proactive quality), `lessons.py` (Reflexion/ExpeL from mistakes), `why.py` (plain-language evidence) and the per-month operation log. Missing: a self-persona, daily self-episodes ("what I did"), a capability registry with history, awareness of its own code changes (git + `docs/status-log.md`), and a self-QA benchmark.

## Key Findings

The strongest finding concerns introspection. A model's own report of its internal state is real but narrow and unreliable, and its explanations of its own reasoning are often made up after the fact. Hint-acknowledgement rates were 25–39% [arXiv 2505.05410](https://arxiv.org/abs/2505.05410), and CoT explanations ignored the biases that drove the answers [arXiv 2305.04388](https://arxiv.org/abs/2305.04388). This suggests Mayday's "sense of self" must be built from records, not from asking the LLM how it feels.

Second, the literature converges on a five-part stack: (1) an append-only, importance-scored action stream, (2) reflections that cite evidence, (3) lessons and insights with votes, (4) a dated capability library, and (5) a small, always-loaded self block. The sources are Generative Agents, Reflexion/ExpeL, Voyager and MemGPT [2304.03442](https://arxiv.org/abs/2304.03442), [2308.10144](https://arxiv.org/abs/2308.10144), [2305.16291](https://arxiv.org/abs/2305.16291), [2310.08560](https://arxiv.org/abs/2310.08560). Mayday already has parts 1–3 pointed at the user. The pattern indicates the cheapest path is to point them at itself.

Third, bi-temporal facts [Zep](https://arxiv.org/abs/2501.13956) and versioned supersession (rather than A-MEM-style in-place rewrites) are what make "how I changed" answerable.

Fourth, capability diffs from the registry, in the style of A2A agent cards, plus git and status-log parsing can turn evolution into data automatically. No prior production example was found, so this is a novel but low-risk idea (confidence: Low that it has been done before; High that it is feasible).

Fifth, self-modification of code is only safe when gated on measured evaluations [DGM](https://arxiv.org/abs/2505.22954). Mayday should read its own code history, not write to it.

## Strategic Recommendations

1. **Build a grounded self-ledger first.** Self-episodes, a capability registry with diffs, and code-change awareness give the biggest "knows itself" effect with no new LLM risk. Evidence: Pink et al., Voyager, Zep.
2. **Add an always-loaded "self block"** (≤1.5k chars), regenerated by the existing nightly/weekly reflection with cited evidence. Evidence: Letta, Generative Agents.
3. **Enforce a citation rule for self-claims.** Every factual self-statement must cite a log row, reusing `ledger.validate_why`. Evidence: Turpin, Chen et al.
4. **Measure it.** Build a self-QA benchmark scored against `tool_log`, git and the registry. No sources were found that offer one.
5. **Defer self-modification.** At most, allow proposals that a person approves, and only behind `brain_eval` gates. Evidence: DGM, SICA.

## Risks and Uncertainties

Several arXiv figures (Reflexion, ExpeL, Kadavath, Xiong, A-MEM) were recalled rather than fetched, so they are Medium confidence. Sources conflict on the date of the introspection paper, on Mem0's current behaviour and on the A2A discovery path. No sources were found on self-history QA accuracy or on HCI studies of assistants claiming feelings. One risk is anthropomorphism: a "feels itself" framing can mislead the user, which is why the recommendations phrase inner states functionally.

## Next Steps

Implementation plan: [docs/self-model-plan.md](../docs/self-model-plan.md). Before publishing, verify the Medium-confidence figures against the abstracts.
