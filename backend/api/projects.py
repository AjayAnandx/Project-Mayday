from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional

from backend.core.project_store import get_project_store

router = APIRouter(prefix="/api/projects", tags=["projects"])


class ProjectCreate(BaseModel):
    name: str


class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    status: Optional[str] = None


class DataPointAdd(BaseModel):
    label: str
    value: str
    unit: Optional[str] = None
    confidence: Optional[str] = None
    sources: list[str] = []


class ChartGenerate(BaseModel):
    chart_type: str = "auto"
    metric: Optional[str] = None


@router.get("")
def list_projects(status: str = ""):
    store = get_project_store()
    return store.list_projects(status=status or None)


@router.get("/{project_id}")
def get_project(project_id: str):
    store = get_project_store()
    project = store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.post("", status_code=201)
def create_project(body: ProjectCreate):
    store = get_project_store()
    result = store.create_project(body.name)
    if "error" in result:
        raise HTTPException(status_code=409, detail=result["error"])
    return result


@router.put("/{project_id}")
def update_project(project_id: str, body: ProjectUpdate):
    store = get_project_store()
    if body.status is not None:
        valid = ("active", "paused", "scrapped")
        if body.status not in valid:
            raise HTTPException(status_code=400, detail=f"Status must be one of {valid}")
        project = store.update_project_status(project_id, body.status)
    elif body.name is not None:
        project = store.update_project_name(project_id, body.name)
    else:
        project = store.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.delete("/{project_id}")
def delete_project(project_id: str):
    store = get_project_store()
    project = store.soft_delete(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": True, "project": project}


@router.post("/{project_id}/data-points", status_code=201)
def add_data_point(project_id: str, body: DataPointAdd):
    store = get_project_store()
    result = store.add_data_point(project_id, body.label, body.value, body.unit, body.confidence, body.sources)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/{project_id}/data-points")
def list_data_points(project_id: str):
    store = get_project_store()
    if not store.get_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    return store.list_data_points(project_id)


@router.get("/{project_id}/outputs")
def list_project_outputs(project_id: str):
    store = get_project_store()
    result = store.list_outputs(project_id)
    if isinstance(result, dict) and "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.post("/{project_id}/generate-chart")
def generate_chart(project_id: str, body: ChartGenerate):
    from backend.core.report_generator import generate_project_chart as _gen
    result = _gen(project_id, body.chart_type, body.metric)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


# ── Claude Code builds (supervisor) ──────────────────────────────────────────
def _build_dir(project: dict):
    from backend.core.project_runner import PROJECTS_DIR
    return PROJECTS_DIR / project.get("folder", "")


@router.get("/builds/all")
def list_builds():
    """Every project that has a Claude Code build, newest first."""
    from backend.core import claude_supervisor as sup
    out = []
    for p in get_project_store().list_projects():
        d = _build_dir(p)
        st = sup.load_state(d) if p.get("folder") else None
        if st:
            out.append({"project_id": p["id"], "name": p["name"], "running": sup.is_running(d), **st})
    return sorted(out, key=lambda b: b.get("updated_at", ""), reverse=True)


@router.post("/{project_id}/build/{action}")
def build_action(project_id: str, action: str):
    from backend.functions import claude_code_functions as ccf
    p = get_project_store().get_project(project_id)
    if not p:
        raise HTTPException(404, "Project not found")
    fns = {"approve": ccf.cc_approve_plan, "pause": ccf.cc_pause, "resume": ccf.cc_resume, "stop": ccf.cc_stop,
           "skip": lambda name: ccf.cc_resume(name, skip_blocked=True)}
    if action not in fns:
        raise HTTPException(400, f"action must be one of {sorted(fns)}")
    return {"message": fns[action](p["name"])}

