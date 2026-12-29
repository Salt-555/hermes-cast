import base64
import importlib.util
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def cast_env(tmp_path, monkeypatch):
    data = tmp_path / "data"
    source = tmp_path / "studio" / "source.db"
    source.parent.mkdir(parents=True)
    comfy = tmp_path / "comfy"
    (comfy / "input").mkdir(parents=True)
    (comfy / "output").mkdir()
    (data / "uploads").mkdir(parents=True)
    ref = source.parent / "actors" / "1" / "hercules_seed.png"
    ref.parent.mkdir(parents=True)
    ref.write_bytes(b"fake-image")
    prop = data / "uploads" / "crown.png"
    prop.write_bytes(b"fake-prop")

    con = sqlite3.connect(source)
    con.executescript(
        """
        CREATE TABLE actor (id INTEGER PRIMARY KEY, name TEXT, description TEXT, locked_clause TEXT, created TEXT);
        CREATE TABLE actor_ref (id INTEGER PRIMARY KEY, actor_id INTEGER, role TEXT, asset_id INTEGER, ref_order INTEGER, notes TEXT);
        CREATE TABLE asset (id INTEGER PRIMARY KEY, path TEXT, kind TEXT);
        INSERT INTO actor VALUES (1, 'Hercules', 'Greek hero', 'Keep his identity consistent', 'now');
        INSERT INTO asset VALUES (10, '%s', 'image');
        INSERT INTO actor_ref VALUES (20, 1, 'seed', 10, 0, 'front view');
        """ % ref
    )
    con.commit()
    con.close()

    monkeypatch.setenv("CAST_DATA_ROOT", str(data))
    monkeypatch.setenv("CAST_SOURCE_DB", str(source))
    monkeypatch.setenv("CAST_COMFY_ROOT", str(comfy))
    monkeypatch.setenv("CAST_COMFY_INPUT_DIR", str(comfy / "input"))
    monkeypatch.setenv("CAST_COMFY_OUTPUT_DIR", str(comfy / "output"))
    monkeypatch.setenv("CAST_ENABLE_WORKER", "0")
    return {"root": data, "source": source, "comfy": comfy, "ref": ref, "prop": prop}


def load_store(cast_env):
    return load_module("cast_store_under_test", PLUGIN_ROOT / "cast_store.py").CastStore.from_env()


def test_mention_generation_uses_primary_actor_ref_and_prop(cast_env):
    store = load_store(cast_env)
    store.init_db()
    prop = store.add_prop("Crown", "A golden crown", str(cast_env["prop"]), "image")

    job = store.enqueue_generation(
        "A cinematic portrait of @hercules wearing the crown",
        prop_ids=prop["id"],
    )

    params = json.loads(job["params_json"])
    assert params["kind"] == "h3_image"
    assert params["mention_actor_ids"] == ["sr:1"]
    assert str(cast_env["ref"]) in params["ref_asset_paths"]
    assert prop["path"] in params["ref_asset_paths"]
    assert "@hercules" not in params["prompt"]
    assert "hercules" in params["prompt"].lower()


def test_unknown_mention_fails_without_creating_job(cast_env):
    store = load_store(cast_env)
    store.init_db()
    with pytest.raises(ValueError, match="Unknown cast member"):
        store.enqueue_generation("Make @nobody a shot")
    assert store.list_jobs() == []


def test_claim_is_atomic_and_only_backend_claims(cast_env):
    store = load_store(cast_env)
    store.init_db()
    first = store.enqueue_generation("Portrait of @Hercules")
    second = store.enqueue_generation("Another portrait of @Hercules")

    claimed = store.claim_job()
    assert claimed["id"] == first["id"]
    assert store.get_job(first["id"])["state"] == "submitting"
    assert store.claim_job()["id"] == second["id"]
    assert store.claim_job() is None


def test_dashboard_generate_and_worker_submit(cast_env, monkeypatch):
    monkeypatch.setenv("CAST_ENABLE_WORKER", "0")
    api = load_module("cast_api_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    api.store.init_db()
    actor = api.store.get_actor("hercules")
    assert actor["refs"][0]["path"] == str(cast_env["ref"])

    job = api.store.enqueue_generation("Portrait of @Hercules")

    class FakeClient:
        def __init__(self):
            self.submitted = None

        def submit(self, workflow, client_id=None):
            self.submitted = workflow
            return "prompt-123"

        def history(self, prompt_id):
            assert prompt_id == "prompt-123"
            return {
                prompt_id: {
                    "outputs": {
                        "9": {
                            "images": [
                                {"filename": "result.png", "subfolder": "", "type": "output"}
                            ]
                        }
                    },
                    "status": {"status_str": "success"},
                }
            }

        def queue_position(self, prompt_id):
            return 0

    (cast_env["comfy"] / "output" / "result.png").write_bytes(b"rendered")
    client = FakeClient()
    api.set_client(client)
    api.process_one_queued_job(poll_interval=0, timeout=1)

    assert client.submitted is not None
    assert job["id"] in api.store.get_job(job["id"])["params_json"]
    finished = api.store.get_job(job["id"])
    assert finished["state"] == "succeeded", finished["error"]
    assert finished["comfy_prompt_id"] == "prompt-123"
    staged = list((cast_env["comfy"] / "input").iterdir())
    assert len(staged) == 1
    assert staged[0].read_bytes() == b"fake-image"
    result = json.loads(finished["result_json"])
    assert result["assets"][0]["path"].endswith("result.png")
    assert Path(result["assets"][0]["path"]).read_bytes() == b"rendered"
    assert (api.store.data_root / "provenance" / job["id"].replace(":", "_") / "workflow.json").exists()


def test_chat_tools_use_same_store(cast_env):
    tools = load_module("cast_tools_under_test", PLUGIN_ROOT / "cast_tools.py")
    tools.store = load_store(cast_env)
    tools.store.init_db()

    created = json.loads(tools.handle_cast_add_actor({"name": "Pingu", "description": "Penguin"}))
    assert created["ok"] is True
    assert created["actor"]["name"] == "Pingu"
    tools.store.add_ref(created["actor"]["id"], str(cast_env["ref"]), "seed")

    generated = json.loads(tools.handle_cast_generate({"prompt": "Portrait of @Pingu"}))
    assert generated["ok"] is True
    assert generated["job"]["state"] == "queued"
    assert json.loads(tools.handle_cast_list({}))["actors"][-1]["name"] == "Pingu"


def test_edit_dimensions_preserve_zero_for_source_canvas(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation(
        "Edit @Hercules into a left profile", kind="h3_image_edit", width=0, height=0
    )
    params = json.loads(job["params_json"])
    assert params["width"] == 0
    assert params["height"] == 0


def test_desktop_upload_accepts_query_metadata(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_upload_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    response = TestClient(app).post(
        "/upload?actor_id=sr%3A1&kind=image",
        files={"file": ("hero.png", b"fake-image", "image/png")},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True, payload
    assert payload["actor"]["id"] == "sr:1"
    assert payload["asset"]["kind"] == "image"


def test_reference_media_serves_source_and_cast_refs(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_ref_media_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    source_response = client.get("/refs/sr_ref:20/data")
    assert source_response.status_code == 200, source_response.text
    source_payload = source_response.json()
    assert source_payload["ok"] is True
    assert source_payload["contentType"] == "image/png"
    encoded = source_payload["data_url"].split(",", 1)[1]
    assert base64.b64decode(encoded) == b"fake-image"
    assert source_payload["data_url"].startswith("data:image/png;base64,")

    actor = api.store.create_actor("Local", "Local character")
    local = api.store.add_ref(actor["id"], str(cast_env["ref"]), "seed")
    local_ref = next(ref for ref in local["refs"] if ref["source"] == "cast")
    local_response = client.get(f"/refs/{local_ref['id']}/data")
    assert local_response.status_code == 200, local_response.text
    local_payload = local_response.json()
    encoded = local_payload["data_url"].split(",", 1)[1]
    assert base64.b64decode(encoded) == b"fake-image"


def test_reference_media_rejects_oversized_files(cast_env, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_ref_media_limit_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    monkeypatch.setattr(api, "MEDIA_DATA_MAX_BYTES", 4)
    app = FastAPI()
    app.include_router(api.router)

    response = TestClient(app).get("/refs/sr_ref:20/data")

    assert response.status_code == 413, response.text
    assert "too large" in response.json()["error"]


def test_reference_media_rejects_paths_outside_allowed_roots(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    outside = cast_env["source"].parent.parent / "outside.png"
    outside.write_bytes(b"outside")
    con = sqlite3.connect(cast_env["source"])
    con.execute("UPDATE asset SET path=? WHERE id=10", (str(outside),))
    con.commit()
    con.close()

    api = load_module("cast_api_ref_media_guard_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    response = TestClient(app).get("/refs/sr_ref:20/data")
    assert response.status_code == 404, response.text
    assert "outside" in response.json()["error"]


def test_identity_context_and_kind_specific_defaults(cast_env):
    store = load_store(cast_env)

    still = store.enqueue_generation("Portrait of @Hercules")
    still_params = json.loads(still["params_json"])
    assert "Greek hero" in still_params["prompt"]
    assert "Keep his identity consistent" in still_params["prompt"]
    assert (still_params["width"], still_params["height"]) == (2656, 1504)

    video = store.enqueue_generation("Hercules walks toward camera", kind="h3_video")
    video_params = json.loads(video["params_json"])
    assert video_params["frames"] == 124
    assert (video_params["width"], video_params["height"]) == (1344, 768)


def test_invalid_requests_fail_before_job_insert(cast_env):
    store = load_store(cast_env)

    with pytest.raises(ValueError, match="17\\*k"):
        store.enqueue_generation("Hercules walks", kind="h3_video", frames=24)
    with pytest.raises(ValueError, match="source reference"):
        store.enqueue_generation("Make a text-only edit", kind="h3_image_edit")
    with pytest.raises(ValueError, match="start frame"):
        store.enqueue_generation(
            "Hercules walks", kind="h3_video", start_frame_path="/missing/frame.png"
        )

    assert store.list_jobs() == []


def test_default_kind_switch_replaces_related_defaults(cast_env):
    store = load_store(cast_env)
    store.set_setting("width", 1344)
    store.set_setting("height", 768)
    store.set_setting("frames", 24)

    settings = store.set_setting("default_kind", "h3_video")

    assert settings["default_kind"] == "h3_video"
    assert (settings["width"], settings["height"], settings["frames"]) == (1344, 768, 124)
    settings = store.set_setting("default_kind", "h3_image")
    assert (settings["width"], settings["height"], settings["frames"]) == (2656, 1504, 1)


def test_native_generate_starts_worker_and_completes_with_injected_client(cast_env, monkeypatch):
    monkeypatch.setenv("CAST_ENABLE_WORKER", "1")
    tools = load_module("cast_tools_worker_under_test", PLUGIN_ROOT / "cast_tools.py")
    tools.store = load_store(cast_env)
    worker = tools._get_worker()

    class FakeClient:
        def submit(self, workflow, client_id=None):
            self.workflow = workflow
            return "native-prompt"

        def history(self, prompt_id):
            return {
                prompt_id: {
                    "outputs": {
                        "8": {"images": [{"filename": "native.png", "subfolder": "", "type": "output"}]}
                    },
                    "status": {"status_str": "success"},
                }
            }

        def queue_position(self, prompt_id):
            return 0

    (cast_env["comfy"] / "output" / "native.png").write_bytes(b"native-render")
    worker.set_client(FakeClient())
    try:
        response = json.loads(tools.handle_cast_generate({"prompt": "Portrait of @Hercules"}))
        assert response["ok"] is True, response
        job_id = response["job"]["id"]
        deadline = time.time() + 5
        while time.time() < deadline:
            finished = tools.store.get_job(job_id)
            if finished["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.05)
        assert finished["state"] == "succeeded", finished["error"]
        assert finished["comfy_prompt_id"] == "native-prompt"
    finally:
        worker.stop_worker()


def test_output_path_rejects_parent_traversal(cast_env):
    store = load_store(cast_env)
    worker_module = load_module("cast_worker_path_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)

    with pytest.raises(ValueError, match="outside"):
        worker._output_path({"filename": "../outside.png", "subfolder": "", "type": "output"})


def test_add_ref_rejects_unmanaged_source_path(cast_env):
    store = load_store(cast_env)
    actor = store.get_actor("sr:1")
    outside = cast_env["root"].parent / "private.png"
    outside.write_bytes(b"private")

    with pytest.raises(ValueError, match="outside managed"):
        store.add_ref(actor["id"], str(outside))


def test_late_worker_update_cannot_override_cancellation(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")
    assert store.claim_job()["id"] == job["id"]
    store.update_job(job["id"], "running", expected_states=("submitting",), comfy_prompt_id="prompt-1")
    store.update_job(job["id"], "cancelled", expected_states=("running",), finished=time.time())

    late = store.update_job(
        job["id"], "succeeded", expected_states=("running",), result_json="{}"
    )

    assert late is None
    assert store.get_job(job["id"])["state"] == "cancelled"


def test_cancel_route_is_idempotent_for_terminal_jobs(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_cancel_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    job = api.store.enqueue_generation("Portrait of @Hercules")
    api.store.claim_job()
    api.store.update_job(job["id"], "running", expected_states=("submitting",), comfy_prompt_id="prompt-cancel")

    class FakeClient:
        def __init__(self):
            self.cancelled = []

        def cancel(self, prompt_id):
            self.cancelled.append(prompt_id)
            return True

    client = FakeClient()
    api.set_client(client)
    app = FastAPI()
    app.include_router(api.router)
    http = TestClient(app)

    first = http.post(f"/jobs/{job['id']}/cancel")
    second = http.post(f"/jobs/{job['id']}/cancel")

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert api.store.get_job(job["id"])["state"] == "cancelled"
    assert client.cancelled == ["prompt-cancel"]


def test_recovery_resumes_submitted_prompt_without_resubmitting(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")
    store.claim_job()
    store.update_job(job["id"], "running", expected_states=("submitting",), comfy_prompt_id="prompt-recover")
    output = cast_env["comfy"] / "output" / "recovered.png"
    output.write_bytes(b"recovered-render")

    class FakeClient:
        def __init__(self):
            self.submit_calls = 0

        def submit(self, workflow, client_id=None):
            self.submit_calls += 1
            raise AssertionError("recovery must not resubmit")

        def history(self, prompt_id):
            return {prompt_id: {
                "status": {"status_str": "success"},
                "outputs": {"9": {"images": [{"filename": "recovered.png", "subfolder": "", "type": "output"}]}},
            }}

        def queue_position(self, prompt_id):
            return None

    worker_module = load_module("cast_worker_recovery_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    client = FakeClient()
    worker.set_client(client)
    worker.recover_jobs(poll_interval=0, timeout=1)

    finished = store.get_job(job["id"])
    assert finished["state"] == "succeeded", finished["error"]
    assert client.submit_calls == 0
    result = json.loads(finished["result_json"])
    assert Path(result["assets"][0]["path"]).read_bytes() == b"recovered-render"


def test_recovery_marks_interrupted_submission_unknown(cast_env, monkeypatch):
    monkeypatch.setenv("CAST_RECOVERY_GRACE_SECONDS", "0")
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")
    store.claim_job()

    class FakeClient:
        def submit(self, workflow, client_id=None):
            raise AssertionError("interrupted submission must not be resubmitted")

    worker_module = load_module("cast_worker_interrupted_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    worker.set_client(FakeClient())
    worker.recover_jobs(poll_interval=0, timeout=1)

    finished = store.get_job(job["id"])
    assert finished["state"] == "unknown", finished
    assert "interrupted" in finished["error"].lower()


def test_worker_cancellation_after_submit_wins_over_late_success(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")

    class FakeClient:
        def __init__(self):
            self.cancelled = []

        def submit(self, workflow, client_id=None):
            store.update_job(job["id"], "cancelled", expected_states=("submitting",), finished=time.time())
            return "prompt-race"

        def cancel(self, prompt_id):
            self.cancelled.append(prompt_id)
            return True

        def history(self, prompt_id):
            return {prompt_id: {"status": {"status_str": "success"}, "outputs": {}}}

        def queue_position(self, prompt_id):
            return 0

    (cast_env["comfy"] / "output" / "late.png").write_bytes(b"late")
    worker_module = load_module("cast_worker_race_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    client = FakeClient()
    worker.set_client(client)
    worker.process_one_queued_job(poll_interval=0, timeout=1)

    assert store.get_job(job["id"])["state"] == "cancelled"
    assert client.cancelled == ["prompt-race"]


def test_worker_records_remote_cancel_failure_after_submit(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")

    class FakeClient:
        def submit(self, workflow, client_id=None):
            store.update_job(job["id"], "cancelled", expected_states=("submitting",), finished=time.time())
            return "prompt-cancel-failed"

        def cancel(self, prompt_id):
            return False

    worker_module = load_module("cast_worker_cancel_failure_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    worker.set_client(FakeClient())
    worker.process_one_queued_job(poll_interval=0, timeout=1)

    finished = store.get_job(job["id"])
    assert finished["state"] == "cancelled"
    assert finished["error"].startswith("remote cancellation failed"), finished


def test_history_entry_for_different_prompt_is_not_minted(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")

    class FakeClient:
        def submit(self, workflow, client_id=None):
            return "prompt-mine"

        def history(self, prompt_id):
            # Anomalous response: the only entry belongs to a different prompt.
            return {"someone-elses-prompt": {
                "status": {"status_str": "success"},
                "outputs": {"9": {"images": [
                    {"filename": "not-mine.png", "subfolder": "", "type": "output"}
                ]}},
            }}

        def queue_position(self, prompt_id):
            return None

    (cast_env["comfy"] / "output" / "not-mine.png").write_bytes(b"not-mine")
    worker_module = load_module("cast_worker_misattribution_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    worker.set_client(FakeClient())
    worker.process_one_queued_job(poll_interval=0, timeout=5)

    finished = store.get_job(job["id"])
    assert finished["state"] == "failed", finished
    assert store.list_assets() == [], store.list_assets()


def test_transient_history_read_failure_does_not_permanently_fail_job(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")

    class FakeClient:
        def __init__(self):
            self.history_calls = 0

        def submit(self, workflow, client_id=None):
            return "prompt-transient"

        def history(self, prompt_id):
            self.history_calls += 1
            if self.history_calls <= 2:
                raise RuntimeError("ComfyUI history read failed: transient blip")
            return {prompt_id: {
                "status": {"status_str": "success"},
                "outputs": {"9": {"images": [
                    {"filename": "recovered.png", "subfolder": "", "type": "output"}
                ]}},
            }}

        def queue_position(self, prompt_id):
            return 0

    (cast_env["comfy"] / "output" / "recovered.png").write_bytes(b"recovered-render")
    worker_module = load_module("cast_worker_transient_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    client = FakeClient()
    worker.set_client(client)
    worker.process_one_queued_job(poll_interval=0, timeout=5)

    finished = store.get_job(job["id"])
    assert finished["state"] == "succeeded", finished["error"]
    assert client.history_calls >= 3
    result = json.loads(finished["result_json"])
    assert Path(result["assets"][0]["path"]).read_bytes() == b"recovered-render"


def test_persistent_history_read_failure_respects_deadline_and_cancels_remote(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")

    class FakeClient:
        def __init__(self):
            self.cancelled = []

        def submit(self, workflow, client_id=None):
            return "prompt-deadline"

        def history(self, prompt_id):
            raise RuntimeError("ComfyUI history read failed: read node down")

        def queue_position(self, prompt_id):
            raise RuntimeError("ComfyUI read failed: read node down")

        def cancel(self, prompt_id):
            self.cancelled.append(prompt_id)
            return True

    worker_module = load_module("cast_worker_deadline_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    client = FakeClient()
    worker.set_client(client)
    worker.process_one_queued_job(poll_interval=0, timeout=0.2)

    finished = store.get_job(job["id"])
    assert finished["state"] == "failed", finished
    assert "timed out" in finished["error"], finished["error"]
    assert client.cancelled == ["prompt-deadline"], client.cancelled


def test_missing_output_file_fails_whole_job(cast_env):
    store = load_store(cast_env)
    job = store.enqueue_generation("Portrait of @Hercules")
    (cast_env["comfy"] / "output" / "good.png").write_bytes(b"good")

    class FakeClient:
        def submit(self, workflow, client_id=None):
            return "prompt-missing"

        def history(self, prompt_id):
            return {prompt_id: {
                "status": {"status_str": "success"},
                "outputs": {"9": {"images": [
                    {"filename": "good.png", "subfolder": "", "type": "output"},
                    {"filename": "missing.png", "subfolder": "", "type": "output"},
                ]}},
            }}

        def queue_position(self, prompt_id):
            return 0

    worker_module = load_module("cast_worker_missing_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    worker.set_client(FakeClient())
    worker.process_one_queued_job(poll_interval=0, timeout=1)

    finished = store.get_job(job["id"])
    assert finished["state"] == "failed"
    assert "missing.png" in finished["error"]
    assert store.list_assets() == []


def test_mint_asset_is_hashed_atomic_and_deduplicated(cast_env):
    store = load_store(cast_env)
    store.init_db()
    source = cast_env["comfy"] / "output" / "pixel.png"
    source.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))

    first = store.mint_asset(source, kind="image", name="pixel.png", job_id="job:one")
    second = store.mint_asset(source, kind="image", name="pixel.png", job_id="job:one")

    assert first["id"] == second["id"]
    assert first["sha256"]
    assert first["width"] == 1 and first["height"] == 1
    assert len(store.list_assets()) == 1
    assert not list((store.output_dir / "job_one").glob("*.part"))


def test_settings_update_is_atomic(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_settings_atomic_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    before = api.store.get_settings()["width"]
    app = FastAPI()
    app.include_router(api.router)
    response = TestClient(app).put("/settings", json={"width": before + 1, "not_a_setting": 1})

    assert response.status_code == 400
    assert api.store.get_settings()["width"] == before


def test_upload_reuses_one_asset_file_for_ref_and_prop(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_upload_single_copy_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    app = FastAPI()
    app.include_router(api.router)
    before = set(api.store.upload_dir.iterdir())
    response = TestClient(app).post(
        "/upload?actor_id=sr%3A1&prop_name=Crown&kind=image",
        files={"file": ("hero.png", b"fake-image", "image/png")},
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    actor_ref = next(ref for ref in payload["actor"]["refs"] if ref["source"] == "cast")
    assert actor_ref["path"] == payload["asset"]["path"]
    assert payload["prop"]["path"] == payload["asset"]["path"]
    created = set(api.store.upload_dir.iterdir()) - before
    assert len(created) == 1
    assert not list(api.store.upload_dir.glob("*.part"))


def test_native_tools_reuse_asset_for_ref_and_prop(cast_env):
    tools = load_module("cast_tools_asset_reuse_under_test", PLUGIN_ROOT / "cast_tools.py")
    tools.store = load_store(cast_env)
    tools.store.init_db()
    asset = tools.store.add_asset(cast_env["prop"], kind="image", name="crown.png")

    ref_result = json.loads(tools.handle_cast_add_ref({
        "actor": "sr:1", "asset_id": asset["id"], "role": "seed",
    }))
    prop_result = json.loads(tools.handle_cast_add_prop({
        "name": "Generated crown", "asset_id": asset["id"],
    }))

    assert ref_result["ok"] is True, ref_result
    assert prop_result["ok"] is True, prop_result
    actor_ref = next(ref for ref in ref_result["actor"]["refs"] if ref.get("asset_id") == asset["id"])
    assert actor_ref["path"] == asset["path"]
    assert prop_result["prop"]["path"] == asset["path"]
    assert prop_result["prop"]["source_asset_id"] == asset["id"]

    specs = {spec[0]: spec[1] for spec in tools.TOOL_SPECS}
    assert "asset_id" in specs["cast_add_ref"]["parameters"]["properties"]
    assert "asset_id" in specs["cast_add_prop"]["parameters"]["properties"]
    assert "path" not in specs["cast_add_ref"]["parameters"]["required"]


def test_cancel_route_rereads_prompt_id_after_db_cancel(cast_env, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_cancel_race_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    store = api.store
    job = store.enqueue_generation("Portrait of @Hercules")
    assert store.claim_job()["id"] == job["id"]
    class FakeClient:
        def __init__(self):
            self.cancelled = []

        def cancel(self, prompt_id):
            self.cancelled.append(prompt_id)
            return True

    client = FakeClient()
    api.set_client(client)
    app = FastAPI()
    app.include_router(api.router)
    http = TestClient(app)
    original_update = store.update_job

    def record_submission_between_read_and_cancel(job_id, state, expected_states=None, **fields):
        if state == "cancelled":
            original_update(job_id, "running", expected_states=("submitting",), comfy_prompt_id="prompt-race-route")
        return original_update(job_id, state, expected_states=expected_states, **fields)

    monkeypatch.setattr(store, "update_job", record_submission_between_read_and_cancel)
    response = http.post(f"/jobs/{job['id']}/cancel")
    assert response.status_code == 200, response.text
    assert client.cancelled == ["prompt-race-route"]
    assert store.get_job(job["id"])["state"] == "cancelled"


def test_cancel_route_retries_failed_remote_cancel(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_cancel_retry_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    job = api.store.enqueue_generation("Portrait of @Hercules")
    api.store.claim_job()
    api.store.update_job(job["id"], "running", expected_states=("submitting",), comfy_prompt_id="prompt-retry")

    class FakeClient:
        def __init__(self):
            self.cancelled = []

        def cancel(self, prompt_id):
            self.cancelled.append(prompt_id)
            return len(self.cancelled) > 1

    client = FakeClient()
    api.set_client(client)
    app = FastAPI()
    app.include_router(api.router)
    http = TestClient(app)

    first = http.post(f"/jobs/{job['id']}/cancel")
    second = http.post(f"/jobs/{job['id']}/cancel")

    assert first.status_code == 400
    assert "remote cancellation failed" in first.json()["error"]
    assert second.status_code == 200, second.text
    assert client.cancelled == ["prompt-retry", "prompt-retry"]
    assert api.store.get_job(job["id"])["error"] is None


def test_mint_asset_rejects_symlinked_destination_before_writing(cast_env):
    store = load_store(cast_env)
    store.init_db()
    source = cast_env["comfy"] / "output" / "source.png"
    source.write_bytes(b"source-image")
    outside = cast_env["root"].parent / "outside"
    outside.mkdir()
    (store.output_dir / "job_link").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="outside managed|symlink"):
        store.mint_asset(source, name="result.png", job_id="job:link")

    assert not (outside / "result.png").exists()


def test_upload_rejects_symlinked_upload_directory_before_writing(cast_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    api = load_module("cast_api_upload_symlink_under_test", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    outside = cast_env["root"].parent / "upload-outside"
    outside.mkdir()
    uploads = api.store.upload_dir
    uploads.rename(uploads.with_name("uploads-real"))
    uploads.symlink_to(outside, target_is_directory=True)
    app = FastAPI()
    app.include_router(api.router)
    http = TestClient(app)

    response = http.post(
        "/upload?kind=image",
        files={"file": ("hero.png", b"fake-image", "image/png")},
    )

    assert response.status_code == 400
    assert not list(outside.iterdir())


def test_legacy_actor_ref_schema_is_migrated(cast_env):
    store = load_store(cast_env)
    with sqlite3.connect(store.db_path) as con:
        con.execute(
            """CREATE TABLE actor_ref (
                   id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, role TEXT,
                   path TEXT NOT NULL, ref_order INTEGER DEFAULT 0,
                   notes TEXT DEFAULT '', created TEXT NOT NULL
               )"""
        )
    store.init_db()
    with sqlite3.connect(store.db_path) as con:
        con.execute(
            "INSERT INTO actor (id,name,description,locked_clause,created) VALUES (?,?,?,?,?)",
            ("local-1", "Local hero", "", "", "now"),
        )
        con.execute(
            "INSERT INTO actor_ref (id,actor_id,role,path,ref_order,notes,created) VALUES (?,?,?,?,?,?,?)",
            ("ref-1", "local-1", "seed", str(cast_env["prop"]), 0, "", "now"),
        )

    local = next(actor for actor in store.list_actors() if actor["id"] == "local-1")
    assert local["refs"][0]["asset_id"] is None


def test_collect_outputs_accepts_absolute_audio_strings():
    worker_module = load_module("cast_worker_audio_under_test", PLUGIN_ROOT / "cast_worker.py")
    outputs = worker_module.CastWorker._collect_outputs({
        "outputs": {"9": {"audio": [str(Path.cwd() / "audio.wav")]}},
    })
    assert len(outputs) == 1
    assert outputs[0]["_abs"] == str(Path.cwd() / "audio.wav")


def test_concurrent_worker_start_creates_one_loop(cast_env, monkeypatch):
    import itertools
    import threading

    monkeypatch.setenv("CAST_ENABLE_WORKER", "1")
    store = load_store(cast_env)
    worker_module = load_module("cast_worker_lifecycle_under_test", PLUGIN_ROOT / "cast_worker.py")
    worker = worker_module.CastWorker(store)
    worker.recover_jobs = lambda: None
    worker.process_one_queued_job = lambda: time.sleep(0.01)
    original_acquire = worker._acquire_worker_lock
    acquire_barrier = threading.Barrier(2)
    acquire_calls = itertools.count()

    def synchronized_acquire():
        call = next(acquire_calls)
        result = original_acquire()
        if call < 2:
            try:
                acquire_barrier.wait(timeout=0.2)
            except threading.BrokenBarrierError:
                pass
        return result

    worker._acquire_worker_lock = synchronized_acquire
    barrier = threading.Barrier(8)
    results = []

    def start():
        barrier.wait(timeout=2)
        results.append(worker.start_worker())

    callers = [threading.Thread(target=start) for _ in range(8)]
    try:
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join(timeout=3)
        assert all(not caller.is_alive() for caller in callers)
        started = [thread for thread in results if thread is not None]
        assert started
        assert len({id(thread) for thread in started}) == 1
    finally:
        worker._worker_stop.set()
        for thread in results:
            if thread is not None:
                thread.join(timeout=1)
        worker.stop_worker()


def test_concurrent_mint_never_shares_a_path_with_different_hashes(cast_env):
    import hashlib
    import threading

    store_module = load_module("cast_store_mint_race_under_test", PLUGIN_ROOT / "cast_store.py")
    store = store_module.CastStore.from_env()
    store.init_db()
    output = cast_env["comfy"] / "output"
    source_a = output / "a" / "shared.png"
    source_b = output / "b" / "shared.png"
    source_a.parent.mkdir(parents=True)
    source_b.parent.mkdir(parents=True)
    source_a.write_bytes(b"image-a")
    source_b.write_bytes(b"image-b")
    hash_a = hashlib.sha256(b"image-a").hexdigest()
    hash_b = hashlib.sha256(b"image-b").hexdigest()

    errors = []

    def mint(source):
        try:
            store.mint_asset(source, name="shared.png", job_id="job-race")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    # Real contention on the mint lock; the final-state assertions below do not
    # depend on which thread acquires it first.
    threads = [
        threading.Thread(target=mint, args=(source_a,), name="mint-a"),
        threading.Thread(target=mint, args=(source_b,), name="mint-b"),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert not errors, errors
    assert all(not thread.is_alive() for thread in threads)

    assets = store.list_assets()
    assert len(assets) == 2
    paths = {asset["path"] for asset in assets}
    assert len(paths) == 2, "different content must not share a destination path"
    for asset in assets:
        path = Path(asset["path"])
        assert path.is_file()
        assert store._sha256_file(path) == asset["sha256"]
        # Content-addressed: the destination filename embeds the source hash.
        assert asset["sha256"] in path.name
    hashes = {asset["sha256"] for asset in assets}
    assert hashes == {hash_a, hash_b}

