"""
n8n webhook bridge for MoneyPrinterTurbo.

Accepts webhook jobs from n8n, queues them, forwards generation requests to the
MPT API, polls for completion, and posts an optional callback URL when done.

Secrets must come from environment variables — never hard-code credentials.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from contextlib import asynccontextmanager
from enum import Enum
from typing import Any, Optional

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, HttpUrl

MPT_API_BASE = os.getenv("MPT_API_BASE", "http://127.0.0.1:8080").rstrip("/")
BRIDGE_SHARED_SECRET = os.getenv("N8N_BRIDGE_SHARED_SECRET", "")
DEFAULT_CALLBACK_TIMEOUT = float(os.getenv("N8N_CALLBACK_TIMEOUT_SECONDS", "15"))
POLL_INTERVAL_SECONDS = float(os.getenv("MPT_POLL_INTERVAL_SECONDS", "3"))
POLL_TIMEOUT_SECONDS = float(os.getenv("MPT_POLL_TIMEOUT_SECONDS", "900"))
PRESET_PATH = os.getenv(
    "PEARL_OS_PRESET_PATH",
    os.path.join(os.path.dirname(__file__), "..", "presets", "pearl_os.json"),
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await _ensure_worker()
    yield


app = FastAPI(
    title="MoneyPrinterTurbo n8n Bridge",
    version="1.0.0",
    description="Webhook bridge that queues MPT video jobs for n8n workflows.",
    lifespan=lifespan,
)


class JobStatus(str, Enum):
    queued = "queued"
    submitted = "submitted"
    polling = "polling"
    completed = "completed"
    failed = "failed"
    callback_failed = "callback_failed"


class GenerateRequest(BaseModel):
    video_subject: str = Field(..., min_length=1, max_length=500)
    video_script: str = ""
    preset: str = Field(default="pearl_os", description="Named preset to merge")
    callback_url: Optional[HttpUrl] = None
    overrides: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class JobRecord(BaseModel):
    job_id: str
    status: JobStatus
    created_at: float
    updated_at: float
    request: dict[str, Any]
    mpt_task_id: Optional[str] = None
    result: Optional[dict[str, Any]] = None
    error: Optional[str] = None
    callback_url: Optional[str] = None
    callback_status: Optional[int] = None


# In-memory job queue suitable for single-node integration deployments.
_jobs: dict[str, JobRecord] = {}
_queue: asyncio.Queue[str] = asyncio.Queue()
_worker_started = False


def _require_auth(authorization: Optional[str], x_bridge_token: Optional[str]) -> None:
    if not BRIDGE_SHARED_SECRET:
        # Auth disabled only when no secret is configured (local/dev).
        return
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    elif x_bridge_token:
        token = x_bridge_token.strip()
    if token != BRIDGE_SHARED_SECRET:
        raise HTTPException(status_code=401, detail="unauthorized")


def load_preset(name: str) -> dict[str, Any]:
    import json
    from pathlib import Path

    preset_file = Path(PRESET_PATH)
    if name != "pearl_os":
        alt = preset_file.parent / f"{name}.json"
        if alt.exists():
            preset_file = alt
    if not preset_file.exists():
        raise HTTPException(status_code=404, detail=f"preset not found: {name}")
    with preset_file.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    params = data.get("video_params") or data.get("params") or data
    if not isinstance(params, dict):
        raise HTTPException(status_code=500, detail="invalid preset format")
    return params


def build_mpt_payload(body: GenerateRequest) -> dict[str, Any]:
    preset_params = load_preset(body.preset)
    payload = {**preset_params}
    payload["video_subject"] = body.video_subject
    if body.video_script:
        payload["video_script"] = body.video_script
    # Apply caller overrides last (except protected keys).
    protected = {"video_subject"}
    for key, value in body.overrides.items():
        if key in protected:
            continue
        payload[key] = value
    return payload


async def _ensure_worker() -> None:
    global _worker_started
    if _worker_started:
        return
    _worker_started = True
    asyncio.create_task(_job_worker())


async def _job_worker() -> None:
    while True:
        job_id = await _queue.get()
        try:
            await _process_job(job_id)
        except Exception as exc:  # noqa: BLE001 - keep worker alive
            job = _jobs.get(job_id)
            if job:
                job.status = JobStatus.failed
                job.error = str(exc)
                job.updated_at = time.time()
        finally:
            _queue.task_done()


async def _process_job(job_id: str) -> None:
    job = _jobs[job_id]
    payload = build_mpt_payload(GenerateRequest(**job.request))

    async with httpx.AsyncClient(timeout=60.0) as client:
        job.status = JobStatus.submitted
        job.updated_at = time.time()
        create_resp = await client.post(f"{MPT_API_BASE}/api/v1/videos", json=payload)
        if create_resp.status_code >= 400:
            job.status = JobStatus.failed
            job.error = f"mpt create failed: {create_resp.status_code} {create_resp.text}"
            job.updated_at = time.time()
            await _maybe_callback(job)
            return

        create_data = create_resp.json()
        task_id = (create_data.get("data") or {}).get("task_id")
        if not task_id:
            job.status = JobStatus.failed
            job.error = "mpt create response missing task_id"
            job.updated_at = time.time()
            await _maybe_callback(job)
            return

        job.mpt_task_id = task_id
        job.status = JobStatus.polling
        job.updated_at = time.time()

        deadline = time.time() + POLL_TIMEOUT_SECONDS
        while time.time() < deadline:
            status_resp = await client.get(f"{MPT_API_BASE}/api/v1/tasks/{task_id}")
            if status_resp.status_code >= 400:
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
                continue
            status_data = status_resp.json().get("data") or {}
            state = status_data.get("state")
            # MPT uses numeric states; 1 commonly means complete in TaskQueryResponse examples.
            if state == 1 or status_data.get("progress") == 100:
                job.status = JobStatus.completed
                job.result = status_data
                job.updated_at = time.time()
                await _maybe_callback(job)
                return
            if status_data.get("failed_stage") or status_data.get("error"):
                job.status = JobStatus.failed
                job.error = str(status_data.get("error") or status_data.get("failed_stage"))
                job.result = status_data
                job.updated_at = time.time()
                await _maybe_callback(job)
                return
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

        job.status = JobStatus.failed
        job.error = "timed out waiting for MPT task"
        job.updated_at = time.time()
        await _maybe_callback(job)


async def _maybe_callback(job: JobRecord) -> None:
    if not job.callback_url:
        return
    body = {
        "job_id": job.job_id,
        "status": job.status.value,
        "mpt_task_id": job.mpt_task_id,
        "result": job.result,
        "error": job.error,
        "metadata": (job.request or {}).get("metadata") or {},
    }
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_CALLBACK_TIMEOUT) as client:
            resp = await client.post(str(job.callback_url), json=body)
            job.callback_status = resp.status_code
            if resp.status_code >= 400 and job.status == JobStatus.completed:
                job.status = JobStatus.callback_failed
                job.error = f"callback failed: HTTP {resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        if job.status == JobStatus.completed:
            job.status = JobStatus.callback_failed
        job.error = f"callback error: {exc}"
    finally:
        job.updated_at = time.time()


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "mpt-n8n-bridge",
        "queued": _queue.qsize(),
        "jobs": len(_jobs),
        "mpt_api_base": MPT_API_BASE,
        "auth_required": bool(BRIDGE_SHARED_SECRET),
    }


@app.post("/webhook/generate")
async def webhook_generate(
    body: GenerateRequest,
    authorization: Optional[str] = Header(default=None),
    x_bridge_token: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    _require_auth(authorization, x_bridge_token)
    await _ensure_worker()

    job_id = str(uuid.uuid4())
    now = time.time()
    record = JobRecord(
        job_id=job_id,
        status=JobStatus.queued,
        created_at=now,
        updated_at=now,
        request=body.model_dump(mode="json"),
        callback_url=str(body.callback_url) if body.callback_url else None,
    )
    _jobs[job_id] = record
    await _queue.put(job_id)
    return {
        "status": 200,
        "message": "queued",
        "data": {"job_id": job_id, "status": record.status.value},
    }


@app.get("/jobs/{job_id}")
async def get_job(
    job_id: str,
    authorization: Optional[str] = Header(default=None),
    x_bridge_token: Optional[str] = Header(default=None),
) -> dict[str, Any]:
    _require_auth(authorization, x_bridge_token)
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="job not found")
    return {"status": 200, "message": "success", "data": job.model_dump(mode="json")}


@app.get("/presets/{name}")
async def get_preset(name: str) -> dict[str, Any]:
    params = load_preset(name)
    return {"status": 200, "message": "success", "data": {"name": name, "params": params}}
