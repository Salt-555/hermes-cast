"""Cast dashboard API and durable ComfyUI worker."""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import shutil
import sys
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))
from cast_store import CastStore
from cast_worker import CastWorker

store = CastStore.from_env()
router = APIRouter()
worker = CastWorker(store)
adapters = worker.adapters
comfy_module = worker.comfy_module

# Desktop data URLs are for reference media, not arbitrary filesystem access.
MEDIA_DATA_MAX_BYTES = 16 * 1024 * 1024


class MediaTooLargeError(ValueError):
    pass


def media_payload(path, **extra):
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.stat().st_size > MEDIA_DATA_MAX_BYTES:
        raise MediaTooLargeError("media file is too large for a data URL")
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return ok({
        **extra,
        "contentType": content_type,
        "data_url": f"data:{content_type};base64,{encoded}",
    })


def media_error(exc):
    status = 413 if isinstance(exc, MediaTooLargeError) else 404
    return JSONResponse(status_code=status, content={"ok": False, "error": str(exc), "status": status})


def get_client():
    return worker.get_client()


def set_client(client):
    return worker.set_client(client)


def ok(data=None, **extra):
    return {"ok": True, **(data or {}), **extra}


def error(exc):
    return JSONResponse(status_code=400, content={"ok": False, "error": str(exc), "status": 400})


@router.get("/health")
def health():
    return ok(plugin="cast", version="0.1.0")


@router.get("/actors")
def actors():
    try:
        return ok({"actors": store.list_actors()})
    except Exception as exc:
        return error(exc)


@router.post("/actors")
def create_actor(payload: dict):
    try:
        return ok({"actor": store.create_actor(payload.get("name"), payload.get("description", ""), payload.get("locked_clause", ""))})
    except Exception as exc:
        return error(exc)


@router.patch("/actors/{actor_id}")
def update_actor(actor_id: str, payload: dict):
    try:
        return ok({"actor": store.update_actor(actor_id, payload)})
    except Exception as exc:
        return error(exc)


@router.post("/actors/{actor_id}/refs")
def add_actor_ref(actor_id: str, payload: dict):
    try:
        return ok({"actor": store.add_ref(actor_id, payload.get("path"), payload.get("role", "reference"), payload.get("notes", ""), asset_id=payload.get("asset_id"))})
    except Exception as exc:
        return error(exc)


@router.get("/props")
def props():
    try:
        return ok({"props": store.list_props()})
    except Exception as exc:
        return error(exc)


@router.post("/props")
def create_prop(payload: dict):
    try:
        return ok({"prop": store.add_prop(payload.get("name"), payload.get("description", ""), payload.get("path"), payload.get("kind", "image"), asset_id=payload.get("asset_id"))})
    except Exception as exc:
        return error(exc)


@router.get("/settings")
def settings():
    try:
        return ok({"settings": store.get_settings()})
    except Exception as exc:
        return error(exc)


@router.put("/settings")
def update_settings(payload: dict):
    try:
        return ok({"settings": store.update_settings(payload)})
    except Exception as exc:
        return error(exc)


@router.post("/generate")
def generate(payload: dict):
    try:
        allowed = {
            "prompt", "actor", "kind", "width", "height", "frames", "seed",
            "prop_ids", "start_frame_path", "end_frame_path",
        }
        return ok({"job": store.enqueue_generation(**{k: payload[k] for k in allowed if k in payload})})
    except Exception as exc:
        return error(exc)


@router.get("/jobs")
def jobs():
    try:
        return ok({"jobs": store.list_jobs()})
    except Exception as exc:
        return error(exc)


@router.get("/jobs/{job_id}")
def job(job_id: str):
    try:
        return ok({"job": store.get_job(job_id)})
    except Exception as exc:
        return error(exc)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    try:
        current = store.get_job(job_id)
        if current is None:
            return error("Job not found")
        retry_cancel = (
            current.get("state") == "cancelled"
            and str(current.get("error") or "").startswith("remote cancellation failed")
        )
        if current.get("state") in {"succeeded", "failed", "cancelled", "unknown"} and not retry_cancel:
            return ok({"job": current})

        expected_states = ("cancelled",) if retry_cancel else ("queued", "submitting", "running", "finalizing")
        store.update_job(
            job_id,
            "cancelled",
            expected_states=expected_states,
            finished=time.time(),
        )
        current = store.get_job(job_id)
        if current is None or current.get("state") != "cancelled":
            return ok({"job": current})

        prompt_id = current.get("comfy_prompt_id")
        if prompt_id:
            try:
                accepted = get_client().cancel(prompt_id)
                detail = "ComfyUI rejected the cancellation request" if accepted is False else None
            except Exception as exc:
                accepted = False
                detail = str(exc)
            if accepted is False:
                message = f"remote cancellation failed: {detail or 'unknown ComfyUI error'}"
                store.update_job(
                    job_id, "cancelled", expected_states=("cancelled",),
                    error=message, finished=time.time(),
                )
                return error(message)
            if retry_cancel:
                store.update_job(
                    job_id, "cancelled", expected_states=("cancelled",),
                    error=None, finished=time.time(),
                )
                current = store.get_job(job_id)
        return ok({"job": current})
    except Exception as exc:
        return error(exc)


@router.get("/assets")
def assets():
    try:
        return ok({"assets": store.list_assets()})
    except Exception as exc:
        return error(exc)


@router.post("/upload")
async def upload(
    request: Request,
    file: UploadFile = File(...),
    kind: str | None = Form(None),
    actor_id: str | None = Form(None),
    prop_name: str | None = Form(None),
    description: str | None = Form(None),
):
    try:
        # ctx.rest uploads carry only file bytes; metadata travels in the query string.
        q = request.query_params
        kind = kind or q.get("kind") or "image"
        actor_id = actor_id or q.get("actor_id") or ""
        prop_name = prop_name or q.get("prop_name") or ""
        description = description if description is not None else q.get("description", "")
        destination = store.prepare_destination(
            store.upload_dir / f"{uuid.uuid4().hex}_{re.sub(r'[^A-Za-z0-9._-]+', '_', file.filename or 'asset')}",
            store.upload_dir,
        )
        part = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
        try:
            with part.open("wb") as handle:
                shutil.copyfileobj(file.file, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(part, destination)
        finally:
            if part.exists():
                part.unlink()
        asset = store.add_asset(destination, kind=kind, name=file.filename or destination.name)
        actor = store.add_ref(actor_id, asset_id=asset["id"], role="reference") if actor_id else None
        prop = store.add_prop(prop_name, description, kind=kind, asset_id=asset["id"]) if prop_name else None
        return ok({"asset": asset, "actor": actor, "prop": prop})
    except Exception as exc:
        return error(exc)


@router.get("/media/{asset_id}/data")
def media_data(asset_id: str):
    try:
        asset = store.get_asset(asset_id)
        path = store.resolve_managed_path(asset["path"], roots=(store.data_root,))
        return media_payload(path, asset_id=asset_id)
    except Exception as exc:
        return media_error(exc)


@router.get("/refs/{ref_id}/data")
def ref_media_data(ref_id: str):
    """Serve a character reference through the authenticated desktop media bridge."""
    try:
        ref = store.get_ref(ref_id)
        if not ref.get("path"):
            raise ValueError("reference file not found")
        path = store.resolve_managed_path(
            ref["path"], roots=(store.data_root, store.source_db.parent)
        )
        return media_payload(path, ref_id=ref_id)
    except Exception as exc:
        return media_error(exc)


def process_one_queued_job(poll_interval=1.0, timeout=None):
    return worker.process_one_queued_job(poll_interval=poll_interval, timeout=timeout)


def start_worker():
    return worker.start_worker()


store.init_db()
start_worker()
