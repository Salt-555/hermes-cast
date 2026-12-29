"""Native Hermes tools for Cast."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))
from cast_store import CastStore
from cast_worker import CastWorker

store = CastStore.from_env()
_worker = None


def _get_worker():
    global _worker
    if _worker is None or _worker.store is not store:
        _worker = CastWorker(store)
    return _worker


def _result(value):
    return json.dumps(value, default=str)


def _error(exc):
    return _result({"ok": False, "error": str(exc)})


def handle_cast_list(args: dict, **kwargs: Any) -> str:
    try:
        store.init_db()
        return _result({
            "ok": True,
            "actors": store.list_actors(),
            "props": store.list_props(),
            "settings": store.get_settings(),
            "jobs": store.list_jobs(10),
        })
    except Exception as exc:
        return _error(exc)


def handle_cast_get_actor(args: dict, **kwargs: Any) -> str:
    try:
        actor = store.get_actor(args.get("actor") or args.get("name"))
        return _result({"ok": True, "actor": actor})
    except Exception as exc:
        return _error(exc)


def handle_cast_add_actor(args: dict, **kwargs: Any) -> str:
    try:
        actor = store.create_actor(args.get("name"), args.get("description", ""), args.get("locked_clause", ""))
        return _result({"ok": True, "actor": actor})
    except Exception as exc:
        return _error(exc)


def handle_cast_update_actor(args: dict, **kwargs: Any) -> str:
    try:
        identifier = args.get("actor") or args.get("name")
        fields = {k: args[k] for k in ("name", "description", "locked_clause") if k in args}
        actor = store.update_actor(identifier, fields)
        return _result({"ok": True, "actor": actor})
    except Exception as exc:
        return _error(exc)


def handle_cast_add_ref(args: dict, **kwargs: Any) -> str:
    try:
        actor = store.add_ref(
            args.get("actor") or args.get("name"),
            args.get("path"),
            args.get("role", "reference"),
            args.get("notes", ""),
            asset_id=args.get("asset_id"),
        )
        return _result({"ok": True, "actor": actor})
    except Exception as exc:
        return _error(exc)


def handle_cast_add_prop(args: dict, **kwargs: Any) -> str:
    try:
        prop = store.add_prop(
            args.get("name"), args.get("description", ""), args.get("path"),
            args.get("kind", "image"), asset_id=args.get("asset_id"),
        )
        return _result({"ok": True, "prop": prop})
    except Exception as exc:
        return _error(exc)


def handle_cast_set_setting(args: dict, **kwargs: Any) -> str:
    try:
        settings = store.set_setting(args.get("key"), args.get("value"))
        return _result({"ok": True, "settings": settings})
    except Exception as exc:
        return _error(exc)


def handle_cast_generate(args: dict, **kwargs: Any) -> str:
    try:
        allowed = {
            "prompt", "actor", "kind", "width", "height", "frames", "seed",
            "prop_ids", "start_frame_path", "end_frame_path",
        }
        job = store.enqueue_generation(**{k: args[k] for k in allowed if k in args})
        _get_worker().start_worker()
        return _result({"ok": True, "job": job, "message": f"Generation queued as {job['id']}; worker started"})
    except Exception as exc:
        return _error(exc)


def handle_cast_jobs(args: dict, **kwargs: Any) -> str:
    try:
        _get_worker().start_worker()
        if args.get("job_id"):
            return _result({"ok": True, "job": store.get_job(args["job_id"])})
        return _result({"ok": True, "jobs": store.list_jobs()})
    except Exception as exc:
        return _error(exc)


def _schema(name, description, properties, required=None):
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
    }


TOOL_SPECS = [
    (
        "cast_list",
        _schema("cast_list", "List Cast characters, props, settings, and recent generation jobs.", {}),
        handle_cast_list,
    ),
    (
        "cast_get_actor",
        _schema(
            "cast_get_actor", "Get a Cast character and all reference file paths for generation context.",
            {"actor": {"type": "string", "description": "Character name or Cast id"}}, ["actor"],
        ),
        handle_cast_get_actor,
    ),
    (
        "cast_add_actor",
        _schema(
            "cast_add_actor", "Create a Cast character that can be referenced as @name in generation prompts.",
            {
                "name": {"type": "string"},
                "description": {"type": "string"},
                "locked_clause": {"type": "string"},
            }, ["name"],
        ),
        handle_cast_add_actor,
    ),
    (
        "cast_update_actor",
        _schema(
            "cast_update_actor", "Update a Cast character's name, description, or locked identity clause.",
            {
                "actor": {"type": "string"},
                "name": {"type": "string"},
                "description": {"type": "string"},
                "locked_clause": {"type": "string"},
            }, ["actor"],
        ),
        handle_cast_update_actor,
    ),
    (
        "cast_add_ref",
        _schema(
            "cast_add_ref", "Attach an existing image or video file to a Cast character as a generation reference.",
            {
                "actor": {"type": "string"}, "path": {"type": "string"},
                "asset_id": {"type": "string", "description": "Reuse a managed Cast asset without copying it."},
                "role": {"type": "string"}, "notes": {"type": "string"},
            }, ["actor"],
        ),
        handle_cast_add_ref,
    ),
    (
        "cast_add_prop",
        _schema(
            "cast_add_prop", "Add a reusable prop, optionally with an existing reference file path.",
            {
                "name": {"type": "string"}, "description": {"type": "string"},
                "path": {"type": "string"}, "kind": {"type": "string"},
                "asset_id": {"type": "string", "description": "Reuse a managed Cast asset without copying it."},
            }, ["name"],
        ),
        handle_cast_add_prop,
    ),
    (
        "cast_set_setting",
        _schema(
            "cast_set_setting", "Set a Cast generation default: default_kind, width, height, frames, or steps.",
            {"key": {"type": "string"}, "value": {}}, ["key", "value"],
        ),
        handle_cast_set_setting,
    ),
    (
        "cast_generate",
        _schema(
            "cast_generate", "Queue a ComfyUI generation. Use @CharacterName in prompt to attach that character's primary reference; optionally include prop_ids.",
            {
                "prompt": {"type": "string"}, "actor": {"type": "string"},
                "kind": {"type": "string", "enum": ["h3_image", "h3_image_edit", "h3_video"]},
                "width": {"type": "integer"}, "height": {"type": "integer"},
                "frames": {"type": "integer"}, "seed": {"type": "integer"},
                "prop_ids": {"type": "array", "items": {"type": "string"}},
                "start_frame_path": {"type": "string"}, "end_frame_path": {"type": "string"},
            }, ["prompt"],
        ),
        handle_cast_generate,
    ),
    (
        "cast_jobs",
        _schema(
            "cast_jobs", "Check Cast generation job status, optionally for one job_id.",
            {"job_id": {"type": "string"}},
        ),
        handle_cast_jobs,
    ),
]
