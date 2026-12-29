"""Shared Cast queue worker and Studio Reel workflow validation."""
from __future__ import annotations

import copy
import fcntl
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent
logger = logging.getLogger("cast")
STUDIO_DASHBOARD = Path(
    os.environ.get(
        "CAST_STUDIO_REEL_DASHBOARD",
        str(PLUGIN_ROOT.parent / "studio-reel" / "dashboard"),
    )
)
_adapters = None
_comfy_module = None


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def get_adapters():
    global _adapters
    if _adapters is None:
        _adapters = _load_module(
            "cast_studio_reel_workflow_adapters",
            STUDIO_DASHBOARD / "workflow_adapters.py",
        )
    return _adapters


def get_comfy_module():
    global _comfy_module
    if _comfy_module is None:
        _comfy_module = _load_module(
            "cast_studio_reel_comfy_client",
            STUDIO_DASHBOARD / "comfy_client.py",
        )
    return _comfy_module


def validate_params(params):
    """Build once without submitting, so invalid requests never enter the queue."""
    adapters = get_adapters()
    req = adapters.GenerationRequest.from_dict(copy.deepcopy(params))
    adapters.build_workflow(req.kind, req)
    return True


class CastWorker:
    ACTIVE_STATES = ("submitting", "running", "finalizing")
    TERMINAL_STATES = ("succeeded", "failed", "cancelled", "unknown")
    MEDIA_SUFFIXES = {
        ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".webm", ".mkv",
        ".wav", ".flac", ".mp3",
    }

    def __init__(self, store):
        self.store = store
        self.adapters = get_adapters()
        self.comfy_module = get_comfy_module()
        self._client = None
        self._worker_thread = None
        self._worker_stop = threading.Event()
        self._worker_lock = None
        self._lifecycle_lock = threading.RLock()

    def get_client(self):
        if self._client is None:
            self._client = self.comfy_module.ComfyClient(
                gate_url=os.environ.get("CAST_COMFY_GATE", "http://comfy-ui.invalid"),
                read_url=os.environ.get("CAST_COMFY_READ", "http://comfy-ui.invalid"),
                submit_timeout=float(os.environ.get("CAST_COMFY_SUBMIT_TIMEOUT", "840")),
            )
        return self._client

    def set_client(self, client):
        self._client = client
        return client

    def _acquire_worker_lock(self):
        self.store.data_root.mkdir(parents=True, exist_ok=True)
        handle = (self.store.data_root / "worker.lock").open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            handle.close()
            return False
        self._worker_lock = handle
        return True

    def _release_worker_lock(self, handle=None):
        with self._lifecycle_lock:
            if handle is None:
                handle = self._worker_lock
            if handle is None:
                return
            if handle is self._worker_lock:
                self._worker_lock = None
            if handle.closed:
                return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def _stage_inputs(self, workflow, job_id, staged=None):
        """Copy absolute media inputs into ComfyUI and rewrite node slots."""
        staged = {} if staged is None else staged
        input_dir = self.store.comfy_input_dir
        input_dir.mkdir(parents=True, exist_ok=True)

        def stage(path):
            path = str(path)
            if path in staged:
                return staged[path]
            source = self.store.resolve_managed_path(path)
            digest = self.store._sha256_file(source)
            safe_job = re.sub(r"[^A-Za-z0-9_.-]+", "_", job_id)
            name = f"cast{safe_job}_{digest[:12]}_{source.name}"
            destination = input_dir / name
            if not destination.exists() or self.store._sha256_file(destination) != digest:
                part = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.part")
                try:
                    shutil.copy2(source, part)
                    if self.store._sha256_file(part) != digest:
                        raise IOError(f"staged input hash mismatch: {source}")
                    os.replace(part, destination)
                finally:
                    if part.exists():
                        part.unlink()
            staged[path] = name
            return name

        slots = {
            "LoadImage": "image",
            "LoadAudio": "audio",
            "VHS_LoadVideoFFmpeg": "video",
        }
        for node in workflow.values():
            key = slots.get(node.get("class_type"))
            if not key:
                continue
            value = (node.get("inputs") or {}).get(key)
            if isinstance(value, str) and value and os.path.isabs(value):
                node["inputs"][key] = stage(value)
        return workflow

    @staticmethod
    def _history_entry(client, prompt_id):
        hist = client.history(prompt_id) or {}
        if prompt_id in hist:
            return hist[prompt_id]
        if len(hist) == 1:
            # Defensive fallback for responses keyed differently; only accept the
            # entry when it verifiably belongs to this prompt, never misattribute
            # another prompt's outputs to this job.
            entry = next(iter(hist.values()))
            embedded = entry.get("prompt") if isinstance(entry, dict) else None
            if isinstance(embedded, (list, tuple)) and len(embedded) > 1 and embedded[1] == prompt_id:
                return entry
        return {}

    @staticmethod
    def _collect_outputs(entry):
        outputs = []
        seen = set()

        def add(item):
            key = item.get("_abs") or (
                item.get("type", "output"), item.get("subfolder", ""), item.get("filename", "")
            )
            if key not in seen:
                seen.add(key)
                outputs.append(item)

        for node_output in (entry.get("outputs") or {}).values():
            for key in ("images", "gifs", "audio"):
                value = node_output.get(key) or []
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if isinstance(item, dict) and item.get("type", "output") in ("output", "temp"):
                        add(item)
                    elif isinstance(item, str) and item.startswith("/"):
                        if os.path.splitext(item)[1].lower() in CastWorker.MEDIA_SUFFIXES:
                            add({"filename": os.path.basename(item), "subfolder": "", "type": "output", "_abs": item})
            for key, value in node_output.items():
                if key in ("images", "gifs", "audio"):
                    continue
                values = value if isinstance(value, list) else [value]
                for item in values:
                    if isinstance(item, str) and item.startswith("/"):
                        if os.path.splitext(item)[1].lower() in CastWorker.MEDIA_SUFFIXES:
                            add({"filename": os.path.basename(item), "subfolder": "", "type": "output", "_abs": item})
        return outputs

    def _output_path(self, item):
        folder = (
            self.store.comfy_output_dir
            if item.get("type", "output") == "output"
            else self.store.comfy_root / "temp"
        ).resolve()
        if item.get("_abs"):
            candidate = Path(item["_abs"]).expanduser().resolve()
        else:
            candidate = (folder / str(item.get("subfolder") or "") / str(item["filename"])).resolve()
        if candidate != folder and folder not in candidate.parents:
            raise ValueError(f"output path is outside ComfyUI managed output: {candidate}")
        return candidate

    @staticmethod
    def _kind_for_path(path):
        suffix = path.suffix.lower()
        if suffix in {".mp4", ".mov", ".webm", ".mkv"}:
            return "video"
        if suffix in {".wav", ".flac", ".mp3"}:
            return "audio"
        return "image"

    @staticmethod
    def _write_json_atomic(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
        try:
            part.write_text(json.dumps(value, indent=2, default=str))
            os.replace(part, path)
        finally:
            if part.exists():
                part.unlink()

    def _provenance_dir(self, job_id):
        return self.store.data_root / "provenance" / re.sub(r"[^A-Za-z0-9_.-]+", "_", job_id)

    def _run_context(self, req, workflow, staged, job_id, workflow_path):
        params = getattr(req, "params", {}) or {}
        references = []
        ordered_paths = list(getattr(req, "ref_asset_paths", []) or [])
        for path in (getattr(req, "start_frame_path", None), getattr(req, "end_frame_path", None)):
            if path:
                ordered_paths.append(path)
        for path in dict.fromkeys(ordered_paths):
            source = self.store.resolve_managed_path(path)
            staged_name = staged.get(str(path))
            references.append({
                "path": str(source),
                "sha256": self.store._sha256_file(source),
                "staged": staged_name,
                "staged_path": str(self.store.comfy_input_dir / staged_name) if staged_name else None,
            })
        model = params.get("model") or ""
        lora = params.get("lora") or ""
        vae = params.get("vae") or ""
        seed = getattr(req, "seed", None)
        for node in workflow.values():
            inputs = node.get("inputs") or {}
            model = model or inputs.get("unet_name") or inputs.get("model_name") or ""
            lora = lora or inputs.get("lora_name") or ""
            vae = vae or inputs.get("vae_name") or ""
            if seed is None and isinstance(inputs.get("seed"), int):
                seed = inputs["seed"]
        inputs = {
            "prompt": getattr(req, "prompt", ""),
            "ref_asset_paths": list(getattr(req, "ref_asset_paths", []) or []),
            "start_frame_path": getattr(req, "start_frame_path", None),
            "end_frame_path": getattr(req, "end_frame_path", None),
            "width": getattr(req, "width", None),
            "height": getattr(req, "height", None),
            "frames": getattr(req, "frames", None),
            "seed": seed,
            "params": params,
            "references": references,
            "staged_inputs": staged,
        }
        return {
            "workflow_path": str(workflow_path),
            "inputs": inputs,
            "model": model,
            "lora": lora,
            "vae": vae,
            "seed": seed,
        }

    def _read_run_context(self, job):
        path = self._provenance_dir(job["id"]) / "run.json"
        if path.is_file():
            try:
                return json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                pass
        params = json.loads(job["params_json"] or "{}")
        return {
            "workflow_path": str(self._provenance_dir(job["id"]) / "workflow.json"),
            "inputs": params,
            "model": (params.get("params") or {}).get("model", ""),
            "seed": params.get("seed"),
        }

    def _fail_job(self, job_id, exc):
        current = self.store.get_job(job_id)
        if current["state"] in self.TERMINAL_STATES or current["state"] not in self.ACTIVE_STATES:
            return current
        updated = self.store.update_job(
            job_id, "failed", expected_states=(current["state"],), error=str(exc), finished=time.time()
        )
        return updated or self.store.get_job(job_id)

    def _finalize_job(self, job, entry):
        job_id = job["id"]
        if job["state"] == "running":
            job = self.store.update_job(job_id, "finalizing", expected_states=("running",))
            if job is None:
                return self.store.get_job(job_id)
        if job["state"] != "finalizing":
            return self.store.get_job(job_id)
        outputs = self._collect_outputs(entry)
        if not outputs:
            raise RuntimeError("ComfyUI returned no outputs")
        sources = []
        for item in outputs:
            source = self._output_path(item)
            if not source.is_file():
                raise RuntimeError(f"output file not found: {source}")
            if source not in sources:
                sources.append(source)
        provenance = self._read_run_context(job)
        assets = [
            self.store.mint_asset(
                source, kind=self._kind_for_path(source), name=source.name,
                job_id=job_id, provenance=provenance,
            )
            for source in sources
        ]
        result = self.store.update_job(
            job_id, "succeeded", expected_states=("finalizing",),
            result_json=json.dumps({"assets": assets}), finished=time.time(),
        )
        return result or self.store.get_job(job_id)

    def _poll_job(self, job, client, poll_interval=1.0, timeout=None, recovering=False):
        job_id = job["id"]
        prompt_id = job["comfy_prompt_id"]
        deadline = time.time() + (timeout or float(os.environ.get("CAST_JOB_TIMEOUT", "1800")))
        missing = int(job.get("recovery_rounds") or 0) if recovering else 0
        while time.time() < deadline:
            current = self.store.get_job(job_id)
            if current["state"] in self.TERMINAL_STATES:
                return current
            if current["state"] not in ("running", "finalizing"):
                return current
            try:
                entry = self._history_entry(client, prompt_id)
                position = None if entry else client.queue_position(prompt_id)
            except Exception:
                # A transient ComfyUI read failure must not permanently fail a job
                # that may still be rendering or already completed. Keep polling.
                if poll_interval:
                    time.sleep(poll_interval)
                continue
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error" or entry.get("error"):
                    raise RuntimeError(status.get("messages") or entry.get("error") or "ComfyUI execution failed")
                status_str = status.get("status_str")
                outputs = self._collect_outputs(entry)
                if status_str == "success" or (not status_str and outputs):
                    if not outputs:
                        raise RuntimeError("ComfyUI returned no outputs")
                    return self._finalize_job(current, entry)
            elif position is None:
                missing += 1
                if recovering:
                    updated = self.store.update_job(
                        job_id, current["state"], expected_states=(current["state"],), recovery_rounds=missing
                    )
                    if updated is None:
                        return self.store.get_job(job_id)
                    if missing >= 3 and self._job_age_seconds(updated) >= self._recovery_grace_seconds():
                        return self.store.update_job(
                            job_id, "unknown", expected_states=(current["state"],),
                            error="prompt is in neither ComfyUI queue nor history; recovery interrupted",
                            finished=time.time(),
                        ) or self.store.get_job(job_id)
                elif missing >= 3:
                    raise RuntimeError("prompt is in neither ComfyUI queue nor history")
            else:
                missing = 0
                if recovering and current.get("recovery_rounds"):
                    self.store.update_job(
                        job_id, current["state"], expected_states=(current["state"],), recovery_rounds=0
                    )
            if poll_interval:
                time.sleep(poll_interval)
        # Deadline reached: best-effort cancel the remote prompt so GPU work is
        # not left running and uncollected, then fail the job.
        cancel_detail = "not attempted"
        if prompt_id:
            try:
                accepted = client.cancel(prompt_id)
                cancel_detail = "accepted" if accepted is not False else "rejected"
            except Exception as exc:  # noqa: BLE001
                cancel_detail = f"failed: {exc}"
        raise TimeoutError(f"ComfyUI job timed out; remote cancellation {cancel_detail}")

    @staticmethod
    def _job_age_seconds(job):
        value = job.get("started") or job.get("created")
        if not value:
            return float("inf")
        try:
            started = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            return max(0.0, (datetime.now(timezone.utc) - started).total_seconds())
        except ValueError:
            return float("inf")

    @staticmethod
    def _recovery_grace_seconds():
        return float(os.environ.get("CAST_RECOVERY_GRACE_SECONDS", "300"))

    def process_one_queued_job(self, poll_interval=1.0, timeout=None):
        """Claim and run one job synchronously; the background thread calls this repeatedly."""
        job = self.store.claim_job()
        if job is None:
            return None
        job_id = job["id"]
        try:
            current = self.store.get_job(job_id)
            if current["state"] != "submitting":
                return current
            client = self.get_client()
            params = json.loads(job["params_json"])
            req = self.adapters.GenerationRequest.from_dict(params)
            workflow = self.adapters.build_workflow(job["kind"], req)
            staged = {}
            workflow = self._stage_inputs(workflow, job_id, staged)
            provenance_dir = self._provenance_dir(job_id)
            workflow_path = provenance_dir / "workflow.json"
            self._write_json_atomic(workflow_path, workflow)
            context = self._run_context(req, workflow, staged, job_id, workflow_path)
            self._write_json_atomic(provenance_dir / "run.json", context)
            current = self.store.get_job(job_id)
            if current["state"] != "submitting":
                return current
            prompt_id = client.submit(workflow, client_id=f"cast-{job_id.replace(':', '-')}")
            updated = self.store.update_job(
                job_id, "running", expected_states=("submitting",), comfy_prompt_id=prompt_id
            )
            if updated is None:
                current = self.store.get_job(job_id)
                if current["state"] == "cancelled" and prompt_id:
                    try:
                        accepted = client.cancel(prompt_id)
                        detail = "ComfyUI rejected the cancellation request" if accepted is False else None
                    except Exception as exc:
                        accepted = False
                        detail = str(exc)
                    if accepted is False:
                        message = f"remote cancellation failed: {detail or 'unknown ComfyUI error'}"
                        self.store.update_job(
                            job_id, "cancelled", expected_states=("cancelled",),
                            error=message, finished=time.time(),
                        )
                    elif str(current.get("error") or "").startswith("remote cancellation failed"):
                        self.store.update_job(
                            job_id, "cancelled", expected_states=("cancelled",), error=None,
                        )
                    return self.store.get_job(job_id)
                elif current["state"] == "submitting":
                    raise RuntimeError("could not record ComfyUI prompt ID")
                return current
            return self._poll_job(updated, client, poll_interval=poll_interval, timeout=timeout)
        except Exception as exc:
            return self._fail_job(job_id, exc)

    def recover_jobs(self, poll_interval=1.0, timeout=None):
        """Resume active prompts from ComfyUI history without ever resubmitting them."""
        recovered = []
        for job in self.store.list_jobs(limit=100):
            if job["state"] not in self.ACTIVE_STATES:
                continue
            if not job.get("comfy_prompt_id"):
                if self._job_age_seconds(job) >= self._recovery_grace_seconds():
                    updated = self.store.update_job(
                        job["id"], "unknown", expected_states=(job["state"],),
                        error="interrupted submission before ComfyUI prompt ID was recorded",
                        finished=time.time(),
                    )
                    recovered.append(updated or self.store.get_job(job["id"]))
                continue
            client = self.get_client()
            if job["state"] == "submitting":
                job = self.store.update_job(
                    job["id"], "running", expected_states=("submitting",),
                    comfy_prompt_id=job["comfy_prompt_id"],
                )
                if job is None:
                    recovered.append(self.store.get_job(job["id"]))
                    continue
            try:
                recovered.append(self._poll_job(job, client, poll_interval=poll_interval, timeout=timeout, recovering=True))
            except Exception as exc:
                recovered.append(self._fail_job(job["id"], exc))
        return recovered

    def start_worker(self):
        if os.environ.get("CAST_ENABLE_WORKER", "1") == "0":
            return None
        with self._lifecycle_lock:
            if self._worker_thread and self._worker_thread.is_alive():
                return self._worker_thread
            if self._worker_lock is not None:
                self._release_worker_lock()
            if not self._acquire_worker_lock():
                return None
            lock_handle = self._worker_lock
            stop_event = threading.Event()
            self._worker_stop = stop_event

            def loop():
                try:
                    while not stop_event.is_set():
                        try:
                            self.recover_jobs()
                            self.process_one_queued_job()
                        except Exception:
                            # Job-level failures are recorded; keep the worker alive for later jobs.
                            logger.debug("cast worker iteration failed", exc_info=True)
                        stop_event.wait(1.0)
                finally:
                    self._release_worker_lock(lock_handle)

            self._worker_thread = threading.Thread(target=loop, name="cast-comfy-worker", daemon=True)
            self._worker_thread.start()
            return self._worker_thread

    def stop_worker(self, timeout=3):
        with self._lifecycle_lock:
            thread = self._worker_thread
            stop_event = self._worker_stop
        if stop_event is not None:
            stop_event.set()
        if thread and thread.is_alive():
            thread.join(timeout)
        with self._lifecycle_lock:
            if self._worker_thread is thread and (thread is None or not thread.is_alive()):
                self._worker_thread = None
                self._release_worker_lock()
