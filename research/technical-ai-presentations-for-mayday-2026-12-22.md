# AI presentation creation for Mayday: open-gamma vs alternatives

> **Date:** 2026-12-22 · **Type:** technical · **Depth:** quick
> **Assumptions:** Mayday = FastAPI + React + Ollama desktop assistant on Windows; goal = "make me a deck about X" from chat, output the user can edit; local-first preferred.
> **Method:** single-pass reads of each repo's GitHub page and docs (no code was run). Star counts and activity are snapshots from 2026-12-22.

## open-gamma: not a fit

According to its repo page, open-gamma is "a production-ready AI Chat application featuring tool usage (Google Slides, etc.)" built on Next.js 16, the Vercel AI SDK, NextAuth v5, and PostgreSQL with Drizzle [https://github.com/composio-community/open-gamma]. Its `package.json` depends on `@composio/core`, and the README requires `COMPOSIO_API_KEY`, `AUTH_CONFIG_ID`, and a PostgreSQL `DATABASE_URL`. Slides are made by calling Google Slides through Composio's cloud tools, not by a generator of its own [https://github.com/composio-community/open-gamma/blob/master/package.json]. Its only LLM providers are OpenAI, Anthropic, and Gemini, with no Ollama and no documented custom base URL. The repo has 4 commits in total (the last on 2026-02-20) and **no license file**, so legally it is all-rights-reserved [https://github.com/composio-community/open-gamma/commits]. Confidence: High that it is unsuitable; Medium on the internals, because the route source files were not opened.

This suggests open-gamma is a demo of Composio tool calling rather than a presentation engine. Mayday already has its own chat and tool calling, so open-gamma would add nothing but a second chat app, a cloud dependency, and unclear licensing.

## Presenton: the strongest ready-made engine

According to its README, Presenton is an open-source AI presentation generator that exports "fully editable PPTX" and PDF. It is built on a FastAPI backend with a Next.js frontend, and also ships as a Docker image, an Electron desktop app (including a Windows x64 installer), and an MCP endpoint at `/mcp` [https://github.com/presenton/presenton]. It supports Ollama natively through `LLM=ollama`, `OLLAMA_URL`, and `OLLAMA_MODEL`, and the docs warn that inside Docker the URL must be `host.docker.internal:11434` [https://docs.presenton.ai/hosting/providers/ollama]. Self-hosted generation is a single call: `POST /api/v1/ppt/presentation/generate` with `content`, `n_slides`, `template`, `tone`, and `export_as` (`pptx`|`pdf`). The response returns `path` and `edit_path` [https://docs.presenton.ai/api-reference/presentation/generate-a-presentation-synchronously]. It is Apache-2.0 licensed, has 12.4k stars and 3,130 commits, and had commits on 2026-12-21 [https://github.com/presenton/presenton/blob/main/LICENSE]. Confidence: High on the feature set (README and docs agree). The auth scheme is unresolved: the docs mention both an admin API key and HTTP Basic auth.

## Build-it-ourselves options

python-pptx (MIT, 3.6k stars) is a pure-Python library that writes .pptx files without needing PowerPoint [https://github.com/scanny/python-pptx]. It is not in Mayday's `requirements.txt` today. With it, Mayday's LLM would emit slide JSON and the backend would render it, which means writing and maintaining our own layouts and themes. Marp CLI (MIT) turns Markdown into PDF or HTML and ships a Windows binary. Its editable PPTX output is marked experimental and needs LibreOffice [https://github.com/marp-team/marp-cli]. Slidev (Node ≥22, Vue) and reveal.js (HTML only, no PPTX) fit a Python backend poorly [https://github.com/slidevjs/slidev], [https://github.com/hakimel/reveal.js]. Confidence: Medium, based on a single source each (their READMEs).

## Key findings

1. open-gamma is a chat demo that controls Google Slides through Composio's cloud. It has no license, no Ollama support, and 4 commits, so it should not be integrated.
2. Presenton already does what open-gamma's name suggests, locally, on our stack (FastAPI), with Ollama and editable PPTX/PDF output [https://github.com/presenton/presenton].
3. Docker 29.6.1 is installed on this machine (checked locally), so the documented `docker run` path is available right away.
4. Building from scratch with python-pptx gives full control but means owning the deck design quality, which is the hard part. Presenton already ships templates.
5. Presenton exposes both REST and MCP. Mayday's `MCPManager` could connect to it with no new code, or a single REST tool would be about 40 lines.

## Strategic recommendations

1. **Use Presenton as a local sidecar (recommended).** Run it in Docker on port 5001 with `LLM=ollama`. Add one Mayday tool, `create_presentation(topic, n_slides, template, export_as)`, that calls the sync endpoint, saves the PPTX into the documents store, and shows a card with Open and Edit (`edit_path`) links. Evidence: Presenton docs, as cited above.
2. **Feed it Mayday's context.** Before calling the endpoint, build `content` from Mayday's sources (research topics, Brain facts, planner items), so decks are about the user's real work. That context is the value Mayday adds on top of a generic generator.
3. **Add python-pptx only as a fallback** for when Docker or Presenton is down, or for fixed-format decks such as a weekly status report from planner data. Do not build a general deck engine.
4. **Skip open-gamma, Slidev, and reveal.js.**

## Risks and uncertainties

- Presenton's self-hosted auth (API key vs Basic) is unresolved, so it needs a quick live test.
- Slide quality with local Ollama models is unknown. Presenton's docs use `llama3.2:3b` as the example, and Mayday's `gemma4:31b-cloud` is cloud-proxied, so quality and latency need measuring.
- The Docker container adds roughly 1–2 GB of images plus memory use (not measured), and it must be running when the tool is called.
- Activity figures are snapshots. Presenton changes daily, so pin an image tag rather than using `latest`.

## Next steps

- Spike (½ day): run the Presenton container, generate one deck through the API with Ollama, check the PPTX in PowerPoint, and settle the auth question.
- If it works, add the plan section to `docs/plans/` and build the `create_presentation` tool plus the document card.
