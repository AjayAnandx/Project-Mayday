import json

from backend.core.openui_builder import chart_from_chartjs

from backend.core.research_store import get_research_store
from backend.core.report_generator import (
    generate_report as _generate_report,
    generate_chart as _generate_chart,
    generate_combined_report as _generate_combined_report,
    source_labels,
)
from backend.dspy import get_bridge
from backend.dspy.report_builder import build_dspy_report, build_dspy_combined_report


def _resolve_synthesis(synthesis: bool | None) -> bool:
    """Decide whether to use DSPy synthesis. None → read the config/bridge flag."""
    if synthesis is None:
        return get_bridge().module_enabled("research_synthesis")
    return bool(synthesis)


def add_research_note(topic: str, content: str, filename: str = "", file_name: str = "", force: bool = False) -> str:
    if not filename and file_name:
        filename = file_name
    if not filename:
        filename = "notes.md"
    store = get_research_store()
    result = store.add_research_note(topic, filename, content, force=force)
    if "error" in result:
        return f"Error: {result['error']}"
    return (
        f"Research note saved to **{result['filename']}** for '{topic}' "
        f"({result['size']} chars). Path: `{result['path']}`"
    )


def list_research_notes(topic: str) -> str:
    store = get_research_store()
    notes = store.list_research_notes(topic)
    if not notes:
        return f"No research notes found for '{topic}'."
    lines = [f"Research notes for '{topic}' ({len(notes)}):"]
    for n in notes:
        lines.append(f"  - **{n['filename']}** ({n['size']} chars, updated {n['updated_at'][:16]})")
    return "\n".join(lines)


def promote_research_to_project(topic: str, name: str | None = None) -> str:
    store = get_research_store()
    result = store.promote_to_project(topic, name)
    if "error" in result:
        return f"Error: {result['error']}"
    copied = result.get("copied", {})
    return (
        f"Promoted research **'{topic}'** to project **'{result['project']}'** "
        f"(id: {result['project_id']}). "
        f"Copied {len(copied.get('notes', []))} notes and {len(copied.get('outputs', []))} outputs "
        f"to `{result['folder']}`. Research record archived as completed with a `promoted_to` "
        f"link in the knowledge graph. Use `resume_project(name=\"{result['project']}\")` to work on it."
    )


def search_research(query: str) -> str:
    from backend.core.research_index import get_research_index
    results = get_research_index().search(query, limit=10)
    if not results:
        return f"No research found for: {query}"
    lines = [f"Research matches for '{query}' ({len(results)}):"]
    for r in results:
        kind = r["kind"]
        if kind == "topic":
            label = r["topic"]
        elif r.get("filename"):
            label = f"{r['topic']} / {r['filename']}"
        elif kind == "claim":
            label = f"{r['topic']} ({r.get('claim_status', '')}, confidence {r.get('confidence', 0):.2f})"
        elif kind == "source":
            label = f"{r['topic']} / {r.get('title') or r.get('url', '')}"
        else:
            label = r["topic"]
        lines.append(f"  - [{kind}] {label}")
        if r.get("snippet"):
            lines.append(f"    {r['snippet'][:150]}")
    return "\n".join(lines)


def create_research(topic: str, type: str = "market", depth: int = 2, questions: list[str] | None = None) -> str:
    store = get_research_store()
    result = store.create_research(topic, type, depth, questions)
    if "error" in result:
        return f"Error: {result['error']}"
    tasks_summary = ", ".join(f"'{t['title']}'" for t in result.get("tasks", []))
    return (
        f"Created research project **'{result['topic']}'** (type: {result['type']}, depth: {result['depth']}). "
        f"Auto-created {result.get('task_count', 0)} tasks: {tasks_summary}. "
        f"Resume with `resume_research(topic=\"{result['topic']}\")`."
    )


def resume_research(topic: str) -> str:
    store = get_research_store()
    project = store.resume_research(topic)
    if not project:
        existing = store.list_projects()
        topics = [p["topic"] for p in existing]
        if topics:
            return f"Research '{topic}' not found. Available projects: {', '.join(topics)}"
        return f"Research '{topic}' not found. No research projects exist yet."
    dp_count = len(project.get("data_points", []))
    ent_count = len(project.get("entities", []))
    fin_count = len(project.get("findings", []))
    tasks = project.get("tasks", [])
    task_summary = ", ".join(f"{t['title']} ({t['status']})" for t in tasks)
    summary = project.get("summary", "")
    lines = [
        f"**Research: {project['topic']}** ({project['type']}, status: {project['status']})",
        f"Data points: {dp_count}, Entities: {ent_count}, Findings: {fin_count}",
        f"Tasks: {task_summary}",
    ]
    if summary:
        lines.append(f"Summary: {summary[:300]}")
    if project.get("research_questions"):
        lines.append("Questions: " + "; ".join(project["research_questions"]))
    if dp_count > 0:
        lines.append("Data Points:")
        for dp in project["data_points"]:
            unit_str = f" {dp.get('unit', '')}" if dp.get('unit') else ""
            sources_str = f" [src: {', '.join(source_labels(dp['sources'], 2))}]" if dp.get('sources') else ""
            lines.append(f"  - {dp['label']}: {dp['value']}{unit_str} ({dp.get('confidence', 'medium')}){sources_str}")
    if ent_count > 0:
        lines.append("Entities:")
        for ent in project["entities"]:
            lines.append(f"  - {ent['name']} ({ent.get('type', 'unknown')}, relevance: {ent.get('relevance', 0.5):.2f})")
    if fin_count > 0:
        lines.append("Findings:")
        for fin in project["findings"]:
            lines.append(f"  - {fin['content'][:200]}")
    return "\n".join(lines)


def list_research(status: str | None = None) -> str:
    store = get_research_store()
    projects = store.list_projects(status)
    if not projects:
        if status:
            return f"No research projects with status '{status}'."
        return "No research projects yet."
    lines = [f"Research projects ({len(projects)} total):"]
    for p in projects:
        lines.append(
            f"  - **{p['topic']}** ({p['type']}, {p['status']}) "
            f"— {p['data_point_count']} dp, {p['entity_count']} ent, {p['finding_count']} fin, "
            f"{p['task_count']} tasks [updated {p['updated_at'][:10]}]"
        )
    return "\n".join(lines)


def update_research_status(topic: str, status: str) -> str:
    store = get_research_store()
    result = store.update_status(topic, status)
    if result is None:
        return f"Research '{topic}' not found."
    if "error" in result:
        return f"Error: {result['error']}"
    return f"Research '{topic}' status updated to **{status}**."


def add_data_point(topic: str, label: str, value: str, unit: str | None = None,
                   confidence: str | None = None, sources: list[str] | None = None) -> str:
    store = get_research_store()
    result = store.add_data_point(topic, label, value, unit, confidence, sources)
    if "error" in result:
        return f"Error: {result['error']}"
    unit_str = f" {unit}" if unit else ""
    return (
        f"Data point added (**{result['id']}**): '{label}' = {value}{unit_str} "
        f"(confidence: {result.get('confidence', 'medium')})"
    )


def add_entity(topic: str, name: str, type: str = "company",
               description: str | None = None, relevance: float | None = None,
               sources: list[str] | None = None) -> str:
    store = get_research_store()
    result = store.add_entity(topic, name, type, description, relevance, sources)
    if "error" in result:
        return f"Error: {result['error']}"
    parts = [f"Entity added (**{result['id']}**): '{name}' ({type})"]
    if description:
        parts.append(f" — {description[:100]}")
    return "".join(parts)


def add_finding(topic: str, content: str, confidence: str | None = None,
                sources: list[str] | None = None) -> str:
    store = get_research_store()
    result = store.add_finding(topic, content, confidence, sources)
    if "error" in result:
        return f"Error: {result['error']}"
    return f"Finding added (**{result['id']}**). Confidence: {result.get('confidence', 'medium')}"


def list_research_outputs(topic: str) -> str:
    store = get_research_store()
    outputs = store.list_outputs(topic)
    if isinstance(outputs, dict) and "error" in outputs:
        return f"Error: {outputs['error']}"
    if not outputs:
        return f"No charts generated yet for '{topic}'. Call generate_chart(topic) first."

    # list_outputs also returns report and data files, which have no chart fields.
    charts = [o for o in outputs if o.get("kind", "chart") == "chart" and o.get("chart_type")]
    others = [o for o in outputs if o not in charts]

    lines = [f"Outputs for '{topic}' ({len(charts)} charts, {len(others)} other files):"]
    for o in charts:
        lines.append(f"  - {o['chart_type']} chart ({o.get('data_points', '?')} points) [generated {o.get('created_at', '?')}]")
    for o in others:
        lines.append(f"  - {o.get('kind', 'file')}: {o.get('filename', '')} — {o.get('relative_url', '')}")

    payload: dict = {"message": "\n".join(lines),
                     "charts": [{k: v for k, v in c.items() if k != "chart_json"} for c in charts],
                     "outputs": others}
    # Re-show the newest chart inline, plus download cards for reports/data files.
    from backend.core import openui_builder as ob
    spec = ob.Spec()
    kids = []
    latest = charts[0] if charts else None
    if latest and latest.get("chart_json"):
        title = f"{topic} — {latest['chart_type']} chart"
        kids.append(spec.chart(*ob.chart_args(latest["chart_json"], title)))
        if latest.get("png_path"):
            payload["file_path"] = latest["png_path"]
    for o in others[:6]:
        if o.get("relative_url"):
            fmt = (o.get("filename") or "").rsplit(".", 1)[-1] or "file"
            kids.append(spec.download(o.get("filename") or o.get("kind", "file"), o["relative_url"], fmt))
    if kids:
        payload["ui"] = ob.payload(spec, kids, f"{topic} outputs", payload["message"])
    return json.dumps(payload)


def generate_report(topic: str, format: str = "md", synthesis: bool | None = None) -> str:
    if _resolve_synthesis(synthesis):
        result = build_dspy_report(topic, format)
    else:
        result = _generate_report(topic, format)
    if "error" in result:
        return f"Error: {result['error']}"
    lines = [f"Report generated in **{result['format']}** format."]
    lines.append(f"Path: `{result['path']}`")
    if result.get("content_length"):
        lines.append(f"Content: ~{result['content_length']} characters")
    if result.get("pdf_path"):
        lines.append(f"PDF: `{result['pdf_path']}` ({result.get('pdf_size', 0)} bytes)")
    if result.get("pdf_warning"):
        lines.append(f"Note: {result['pdf_warning']}")
    lines.append(f"Data points: {result.get('data_point_count', 0)}, Entities: {result.get('entity_count', 0)}, Findings: {result.get('finding_count', 0)}")
    if result.get("synthesis"):
        lines.append("Synthesis: DSPy store-faithful summary + answered questions included.")
    return "\n".join(lines)


def generate_combined_report(topics: list[str] | None = None, title: str = "Combined Research Report", format: str = "md", synthesis: bool | None = None) -> str:
    if _resolve_synthesis(synthesis):
        result = build_dspy_combined_report(topics, title, format)
    else:
        result = _generate_combined_report(topics, title, format)
    if "error" in result:
        return f"Error: {result['error']}"
    lines = [f"**Combined research report** generated — {result['topic_count']} topics."]
    lines.append(f"Format: {result['format']}")
    lines.append(f"Path: `{result['path']}`")
    if result.get("content_length"):
        lines.append(f"Content: ~{result['content_length']} characters")
    if result.get("pdf_path"):
        lines.append(f"PDF: `{result['pdf_path']}` ({result.get('pdf_size', 0)} bytes)")
    lines.append(f"Data points: {result.get('data_point_count', 0)}, Entities: {result.get('entity_count', 0)}, Findings: {result.get('finding_count', 0)}")
    return "\n".join(lines)


async def research_agent(topic: str, max_hops: int | None = None, auto_report: bool = True, mcp_manager=None) -> str:
    """Module B (Mode A): run a bounded multi-hop research loop over an existing topic.

    Disabled-safe: if the DSPy ``research_agent`` flag is off, returns a clear message
    instead of running. Otherwise dispatches existing research tools through dispatch_call.
    """
    from backend.dspy import research_agent as agent_mod
    from backend.assistant.function_registry import dispatch_call as _dispatch

    if not get_bridge().module_enabled("research_agent"):
        return (
            "DSPy research agent is disabled (set dspy.enabled=true and dspy.research_agent=true "
            "in config.yaml to enable). Use the individual research tools instead."
        )

    async def _dispatch_wrapped(name: str, args: dict):
        return await _dispatch(name, args, mcp_manager)

    return await agent_mod.run_research_agent(
        topic, max_hops=max_hops, auto_report=auto_report, dispatch=_dispatch_wrapped
    )


def fan_hypothesis(topic: str, hypotheses: list[str], parent_task_id: str | None = None) -> str:
    store = get_research_store()
    result = store.fan_hypothesis(topic, parent_task_id, hypotheses)
    if "error" in result:
        return f"Error: {result['error']}"
    lines = [f"Branched **{len(result['tasks'])}** hypothesis tasks under parent **'{result['parent']}'** in '{topic}':"]
    for t in result["tasks"]:
        lines.append(f"  - **{t['title']}** (id: {t['id']})")
    lines.append("Next: set one hypothesis to in_progress via update_research_task_status, then descend onto winner and freeze losers.")
    return "\n".join(lines)


def update_research_task_status(topic: str, task_id: str, status: str, result: str | None = None) -> str:
    store = get_research_store()
    res = store.update_task_status(topic, task_id, status, result or "")
    if "error" in res:
        return f"Error: {res['error']}"
    note = res.get("note", "")
    msg = f"Task **'{res['title']}'** in '{topic}' now **{res['status']}** (frozen={res.get('frozen', False)}, run_count={res.get('run_count',0)})"
    if note:
        msg += f"\nNote: {note}"
    return msg


def freeze_research_task(topic: str, task_id: str) -> str:
    store = get_research_store()
    res = store.freeze_task(topic, task_id)
    if "error" in res:
        return f"Error: {res['error']}"
    return f"Task **'{res['title']}'** frozen — now immutable (winner answered). Siblings remain pending but can be frozen explicitly."


def list_research_tasks(topic: str, status: str | None = None) -> str:
    store = get_research_store()
    result = store.list_tasks(topic, status)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if not result:
        return f"No tasks found for '{topic}'" + (f" with status {status}" if status else "")
    lines = [f"Tasks for '{topic}' ({len(result)} total):"]
    for t in result:
        frozen = " [FROZEN]" if t.get("frozen") else ""
        hyp = f" hypothesis='{t.get('hypothesis')}'" if t.get("hypothesis") else ""
        parent = f" parent={t.get('parent_task_id','')[:8]}" if t.get("parent_task_id") else ""
        lines.append(f"  - **{t['title']}** ({t['status']}{frozen}) id:{t['id']}{hyp}{parent} run={t.get('run_count',0)}")
    return "\n".join(lines)


def generate_chart(topic: str, chart_type: str = "auto", metric: str | None = None) -> str:
    result = _generate_chart(topic, chart_type, metric)
    if "error" in result:
        return f"Error: {result['error']}"
    payload = {
        "message": f"**{result['chart_type'].title()} chart** generated from {result['data_points']} data points "
                   "(shown inline in the chat).",
        "ui": chart_from_chartjs(result.get("chart_json") or {}, f"{topic} — {result['chart_type'].title()} chart"),
    }
    if result.get("png_path"):
        payload["file_path"] = result["png_path"]  # Telegram sends it as a photo
    return json.dumps(payload)
