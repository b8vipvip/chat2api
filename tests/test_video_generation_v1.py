from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.video_generation_v1 import (
    VideoGenerationStore,
    install_video_generation_v1,
    validate_scene_spec,
    validate_video_parameters,
)
from app.video_project_workflow_v2 import VideoProjectWorkflowStore


class FakeReference:
    file_id = "file_reference_0001"
    filename = "moon-reference.jpg"
    mime_type = "image/jpeg"
    size = 1024
    sha256 = "a" * 64


def valid_scene():
    return {
        "version": 1,
        "title": "Moon settlement",
        "summary": "A small lunar habitat with an astronaut and Earth in the distance.",
        "environment": {
            "background": [0.005, 0.008, 0.02],
            "ground_color": [0.18, 0.18, 0.2],
            "ground": "lunar-regolith",
            "star_count": 80,
        },
        "objects": [
            {
                "id": "habitat",
                "type": "habitat",
                "position": [0, 0, 0],
                "scale": [2, 2, 2],
                "rotation": [0, 0, 0],
                "material": {"color": [0.7, 0.72, 0.76], "metallic": 0.3, "roughness": 0.5},
                "motion": [],
            }
        ],
        "shots": [
            {
                "id": "wide",
                "start_frame": 1,
                "end_frame": 120,
                "camera": {"position": [10, -18, 10], "target": [0, 0, 1], "focal_length": 50},
            }
        ],
        "lights": [
            {"type": "area", "position": [0, -5, 10], "color": [1, 1, 1], "energy": 800, "size": 4}
        ],
        "audio": {"enabled": True, "mood": "ambient", "base_frequency": 55},
    }


def test_video_parameters_defaults_and_rejects_unbounded_values():
    params = validate_video_parameters({})
    assert params["duration_seconds"] == 5
    assert params["resolution"] == "720p"
    assert params["fps"] == 24
    assert params["audio"] is True

    with pytest.raises(ValueError):
        validate_video_parameters({"duration_seconds": 300})
    with pytest.raises(ValueError):
        validate_video_parameters({"fps": 120})
    with pytest.raises(ValueError):
        validate_video_parameters({"shell": "echo unsafe"})


def test_scene_spec_accepts_bounded_dsl_and_rejects_executable_fields():
    params = validate_video_parameters({})
    scene = validate_scene_spec(valid_scene(), params)
    assert scene["version"] == 1
    assert scene["objects"][0]["type"] == "habitat"
    assert scene["shots"][0]["end_frame"] == 120

    unsafe = valid_scene()
    unsafe["python"] = "import os; os.system('id')"
    with pytest.raises(ValueError):
        validate_scene_spec(unsafe, params)

    invalid_type = valid_scene()
    invalid_type["objects"][0]["type"] = "arbitrary_script"
    with pytest.raises(ValueError):
        validate_scene_spec(invalid_type, params)


def test_video_store_is_durable_and_owner_scoped(tmp_path):
    store = VideoGenerationStore(tmp_path)
    store.create_reference("user-a", "key-a", FakeReference())
    task = store.create_task(
        user_id="user-a",
        owner_key_id="key-a",
        prompt="A cinematic lunar settlement",
        negative_prompt="blur",
        model="default",
        parameters=validate_video_parameters({}),
        reference_file_ids=[FakeReference.file_id],
    )
    assert task["status"] == "planning"
    assert task["reference_file_ids"] == [FakeReference.file_id]
    assert store.get_task(task["id"], "user-b", "key-b") is None
    assert store.referenced_file_ids() == {FakeReference.file_id}
    store.prepare_reference_assets(task["id"], [("image/jpeg", b"fake-jpeg-reference")])
    staged = tmp_path / "video_generation" / "jobs" / task["id"] / "references" / "ref_00.jpg"
    assert staged.read_bytes() == b"fake-jpeg-reference"

    reopened = VideoGenerationStore(tmp_path)
    restored = reopened.get_task(task["id"], "user-a", "key-a")
    assert restored is not None
    assert restored["prompt"] == "A cinematic lunar settlement"
    assert reopened.list_references("user-a", "key-a")[0]["id"] == FakeReference.file_id


def test_video_api_task_planning_cancel_and_cross_user_isolation(tmp_path):
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    identity = {"user_id": "user-a", "key_id": "key-a", "is_guest": False}

    async def resolve_chat_identity(_request):
        return (
            {"user_id": identity["user_id"], "is_guest": identity["is_guest"]},
            SimpleNamespace(key_id=identity["key_id"], scopes=("chat", "models", "files")),
        )

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)

    created = client.post("/api/user/video/tasks", json={
        "prompt": "A person living on the Moon",
        "model": "default",
        "parameters": {"duration_seconds": 5, "resolution": "720p"},
    })
    assert created.status_code == 201
    task_id = created.json()["id"]
    assert created.json()["status"] == "planning"
    duplicate = client.post("/api/user/video/tasks", json={"prompt": "Another video"})
    assert duplicate.status_code == 409

    scene_response = client.post(
        f"/api/user/video/tasks/{task_id}/scene",
        json={"scene_spec": valid_scene()},
    )
    assert scene_response.status_code == 200
    assert scene_response.json()["status"] == "queued"
    assert scene_response.json()["scene_spec"]["title"] == "Moon settlement"

    identity.update(user_id="user-b", key_id="key-b")
    hidden = client.get(f"/api/user/video/tasks/{task_id}")
    assert hidden.status_code == 404

    identity.update(user_id="user-a", key_id="key-a")
    cancelled = client.post(f"/api/user/video/tasks/{task_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    not_ready = client.get(f"/api/user/video/tasks/{task_id}/download")
    assert not_ready.status_code == 409

def test_server_side_mode1_planning_persists_scene_without_browser_roundtrip(tmp_path, monkeypatch):
    from fastapi.responses import JSONResponse

    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    identity = {"user_id": "user-a", "key_id": "key-a", "is_guest": False}

    async def resolve_chat_identity(_request):
        return (
            {"user_id": identity["user_id"], "is_guest": identity["is_guest"]},
            SimpleNamespace(key_id=identity["key_id"], scopes=("chat", "models", "files")),
        )

    async def fake_adapter(body, request, _principal_arg, request_id, principal):
        assert request.scope["chat2api_mode1_web_chat"] is True
        assert request.scope["chat2api_web_chat_user_id"] == "user-a"
        assert body.stream is False
        assert body.messages[-1].role == "user"
        assert request_id.startswith("req_vidplan_")
        return JSONResponse({"choices": [{"message": {"content": __import__("json").dumps(valid_scene())}}]})

    monkeypatch.setattr(
        "app.web_chat_identity_v1.web_chat_model_decision",
        lambda _app, _principal, _model: {"allowed": True, "model": "default"},
    )
    app.state.chat_completions_adapter = fake_adapter
    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)

    created = client.post("/api/user/video/tasks", json={
        "prompt": "A person living on the Moon",
        "model": "default",
        "parameters": {"duration_seconds": 5, "resolution": "720p"},
    })
    assert created.status_code == 201
    task_id = created.json()["id"]

    planned = client.post(f"/api/user/video/tasks/{task_id}/plan")
    assert planned.status_code == 200
    assert planned.json()["status"] == "queued"
    assert planned.json()["scene_spec"]["title"] == "Moon settlement"

    reopened = client.get(f"/api/user/video/tasks/{task_id}")
    assert reopened.status_code == 200
    assert reopened.json()["scene_spec"]["title"] == "Moon settlement"


def test_video_project_workflow_persists_plan_stage_code_and_resumes(tmp_path):
    video_store = VideoGenerationStore(tmp_path)
    task = video_store.create_task(
        user_id="user-a", owner_key_id="key-a",
        prompt="A five-second lunar settlement film", negative_prompt="flicker",
        model="default", parameters=validate_video_parameters({}),
        reference_file_ids=[],
    )
    workflow = VideoProjectWorkflowStore(tmp_path)
    workflow.ensure(task, "user-a", "key-a")
    token = workflow.claim(task["id"], "user-a", "key-a", "plan")
    plan = {
        "version": 1,
        "title": "Lunar settlement",
        "creative_brief": "A cinematic view of human life on the Moon.",
        "global_style": "Photorealistic cinematic 3D",
        "shots": [
            {"id": "shot_01", "title": "Wide establishing shot", "start_frame": 1,
             "end_frame": 60, "visual_description": "Lunar habitat and Earth."},
            {"id": "shot_02", "title": "Astronaut close-up", "start_frame": 61,
             "end_frame": 120, "visual_description": "Astronaut walking."},
        ],
        "stages": [
            {"id": "S01", "title": "Build lunar environment", "shot_id": "shot_01",
             "objective": "Create the first shot.", "acceptance": ["valid camera", "valid lighting"]},
            {"id": "S02", "title": "Build astronaut shot", "shot_id": "shot_02",
             "objective": "Create the second shot.", "acceptance": ["consistent suit", "continuous motion"]},
        ],
    }
    workflow.save_plan(task["id"], token, plan)
    project = workflow.get(task["id"], "user-a", "key-a")
    assert project["total_stages"] == 2
    assert (tmp_path / "video_generation" / "projects" / task["id"] / "plan.json").is_file()
    assert (tmp_path / "video_generation" / "projects" / task["id"] / "project.json").is_file()

    token, stage = workflow.claim_next_stage(task["id"], "user-a", "key-a")
    assert stage["stage_id"] == "S01"
    workflow.complete_stage(task["id"], token, "S01", {"scene_spec": valid_scene()})
    project_dir = tmp_path / "video_generation" / "projects" / task["id"]
    stage_dir = project_dir / "stages" / "S01"
    assert (stage_dir / "scene_spec.json").is_file()
    renderer = stage_dir / "render_shot.py"
    assert renderer.is_file()
    compile(renderer.read_text(encoding="utf-8"), str(renderer), "exec")
    assert "render_scene.py" in renderer.read_text(encoding="utf-8")
    resumed = VideoProjectWorkflowStore(tmp_path).get(task["id"], "user-a", "key-a")
    assert resumed["completed_stages"] == 1
    assert resumed["stages"][0]["output"]["scene_spec"]["title"] == "Moon settlement"


def test_video_project_ensure_preserves_explicit_github_sync_on_recovery(tmp_path):
    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "a" * 32,
        "prompt": "A cinematic lunar settlement",
        "negative_prompt": "",
        "model": "default",
        "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(
        task, "user-a", "key-a",
        github_repository="b8vipvip/MP4file",
        github_sync_enabled=True,
    )
    # The planning endpoint re-enters ensure() without GitHub arguments.
    # Recovery must not silently clear the target or disable synchronization.
    workflow.ensure(task, "user-a", "key-a")
    project = workflow.get(task["id"], "user-a", "key-a")
    assert project["github_sync_enabled"] is True
    assert project["github_repository"] == "b8vipvip/MP4file"


def test_video_project_ensure_explicitly_disables_github_sync(tmp_path):
    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "b" * 32,
        "prompt": "A lunar habitat",
        "negative_prompt": "",
        "model": "default",
        "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(
        task, "user-a", "key-a",
        github_repository="b8vipvip/MP4file",
        github_sync_enabled=True,
    )
    workflow.ensure(
        task, "user-a", "key-a",
        github_repository="",
        github_sync_enabled=False,
    )
    project = workflow.get(task["id"], "user-a", "key-a")
    assert project["github_sync_enabled"] is False
    assert project["github_repository"] == ""


def test_video_project_github_sync_writes_files_and_requires_verified_commit(tmp_path):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from app.video_project_workflow_v2 import sync_project_to_github

    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "c" * 32,
        "prompt": "A cinematic lunar settlement",
        "negative_prompt": "",
        "model": "default",
        "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(
        task, "user-a", "key-a",
        github_repository="b8vipvip/MP4file",
        github_sync_enabled=True,
    )
    token = workflow.claim(task["id"], "user-a", "key-a", "plan")
    plan = {
        "version": 1, "title": "Lunar settlement",
        "creative_brief": "A lunar habitat film.",
        "global_style": "cinematic",
        "shots": [{"id": "shot_01", "title": "Establishing", "start_frame": 1,
                   "end_frame": 120, "visual_description": "Habitat on the Moon."}],
        "stages": [{"id": "S01", "title": "Build shot", "shot_id": "shot_01",
                    "objective": "Build one shot.",
                    "acceptance": ["visible habitat", "camera framed"]}],
    }
    workflow.save_plan(task["id"], token, plan)
    token, _ = workflow.claim_next_stage(task["id"], "user-a", "key-a")
    workflow.complete_stage(task["id"], token, "S01", {"scene_spec": valid_scene()})

    app = FastAPI()
    calls = []
    commit_sha = "d" * 40

    async def fake_executor(_user, provider, tool_name, payload):
        assert provider == "github"
        calls.append((tool_name, payload["path"]))
        if tool_name == "get_file_contents":
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        assert tool_name == "create_file"
        return JSONResponse({"data": [{
            "operation": "created", "commit_sha": commit_sha,
            "readback_verified": True, "branch": "main",
        }]})

    app.state.execute_plugin_provider_tool = fake_executor
    state = __import__("asyncio").run(
        sync_project_to_github(app, workflow, {"user_id": "user-a"},
                                "user-a", "key-a", task["id"])
    )
    assert state["status"] == "synced"
    assert state["repository"] == "b8vipvip/MP4file"
    assert state["branch"] == "main"
    assert state["last_commit_sha"] == commit_sha
    assert state["files"]
    assert all(item["readback_verified"] for item in state["files"])
    assert any(path.endswith("stages/S01/scene_spec.json") for _, path in calls)
    assert any(path.endswith("stages/S01/render_shot.py") for _, path in calls)
    persisted = workflow.get(task["id"], "user-a", "key-a")
    assert persisted["stages"][0]["commit_sha"] == commit_sha


def test_retry_failed_render_keeps_scene_and_owner_scope(tmp_path):
    store = VideoGenerationStore(tmp_path)
    task = store.create_task(
        user_id="user-a", owner_key_id="key-a", prompt="Moon", negative_prompt="",
        model="default", parameters=validate_video_parameters({}), reference_file_ids=[],
    )
    task_id = task["id"]
    scene = validate_scene_spec(valid_scene(), task["parameters"])
    store.set_scene_spec(task_id, "user-a", "key-a", scene)
    store.set_renderer_progress(task_id, status="failed", stage="渲染失败", progress=0, error="timeout")
    assert store.retry_render(task_id, "user-b", "key-b") is None
    restored = store.retry_render(task_id, "user-a", "key-a")
    assert restored["status"] == "queued"
    assert restored["scene_spec"] == scene
    assert not restored["error"]
    with pytest.raises(ValueError):
        store.retry_render(task_id, "user-a", "key-a")
    store.set_renderer_progress(task_id, status="failed", stage="最终画面检查未通过", progress=0)
    with pytest.raises(ValueError):
        store.retry_render(task_id, "user-a", "key-a")


def test_multi_stage_download_requires_visual_review(tmp_path):
    import hashlib
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)

    async def resolve_chat_identity(_request):
        return ({"user_id": "user-a", "is_guest": False},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)
    store = app.state.video_generation_store
    workflow = app.state.video_project_workflow_store
    task = client.post("/api/user/video/tasks", json={"prompt": "Moon"}).json()
    task_id = task["id"]
    # Seed persisted project metadata to simulate a renderer-complete project.
    with workflow.db() as conn:
        conn.execute("UPDATE projects SET plan_json=?,audit_json=? WHERE task_id=?",
                     ('{"title":"Moon"}', '{"approved":true}', task_id))
    path = store.jobs_dir / task_id / "output.mp4"
    path.write_bytes(b"test mp4 payload")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    store.set_completed(task_id, path, digest, path.stat().st_size)
    url = f"/api/user/video/tasks/{task_id}"
    assert client.get(url).json()["delivery_status"] == "review_pending"
    assert client.get(url).json()["download_url"] is None
    assert client.get(url + "/download").status_code == 409
    assert client.get("/api/user/video/tasks").json()["data"][0]["download_url"] is None
    with workflow.db() as conn:
        conn.execute("UPDATE projects SET review_json=?,status='reviewed' WHERE task_id=?",
                     ('{"approved":true,"output_sha256":"' + digest + '"}', task_id))
    assert client.get(url).json()["delivery_status"] == "approved"
    assert client.get(url + "/download").status_code == 200
    with workflow.db() as conn:
        conn.execute("UPDATE projects SET review_json=? WHERE task_id=?",
                     ('{"approved":true,"output_sha256":"stale"}', task_id))
    assert client.get(url + "/download").status_code == 409


def test_render_review_endpoint_remains_owner_bound_after_scheduler_refactor(tmp_path, monkeypatch):
    import hashlib
    import json
    from app import video_project_workflow_v2 as workflow_module

    async def fake_call_gpt(_request, _principal, _task, _system, _prompt, _prefix, extra_images=None):
        assert extra_images and extra_images[0][0] == "image/jpeg"
        return {"approved": True, "review_notes": "All shots are visually consistent.", "issues": []}

    monkeypatch.setattr(workflow_module, "_call_gpt", fake_call_gpt)
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)

    async def resolve_chat_identity(_request):
        return ({"user_id": "user-a", "is_guest": False, "enabled": True},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)
    store = app.state.video_generation_store
    workflow = app.state.video_project_workflow_store
    task = client.post("/api/user/video/tasks", json={"prompt": "Moon settlement"}).json()
    task_id = task["id"]
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET plan_json=?,audit_json=?,status='audited' WHERE task_id=?",
            ('{"title":"Moon"}', '{"approved":true}', task_id),
        )
    job = store.jobs_dir / task_id
    (job / "review_contact_sheet.jpg").write_bytes(b"synthetic contact sheet")
    (job / "render_manifest.json").write_text(
        json.dumps({"status": "passed", "shots": [{"shot_id": "shot_01"}]}),
        encoding="utf-8",
    )
    output = job / "output.mp4"
    output.write_bytes(b"valid test mp4 bytes")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    store.set_completed(task_id, output, digest, output.stat().st_size)

    response = client.post(f"/api/user/video/projects/{task_id}/render-review")
    assert response.status_code == 200
    assert response.json()["review_status"] == "approved"
    assert response.json()["project"]["review"]["output_sha256"] == digest
    assert response.json()["task"]["delivery_status"] == "approved"


def test_video_auto_review_scheduler_lifecycle_callbacks(tmp_path):
    import asyncio

    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)

    async def resolve_chat_identity(_request):
        return ({"user_id": "user-a", "is_guest": False},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)

    async def exercise():
        await app.state.start_video_review_scheduler()
        task = app.state.video_review_scheduler_task
        assert task is not None and not task.done()
        await app.state.stop_video_review_scheduler()
        assert app.state.video_review_scheduler_task is None
        assert task.done()

    asyncio.run(exercise())


def test_shot_preview_api_is_private_and_returns_only_verified_task_assets(tmp_path):
    import hashlib
    import json

    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    identity = {"user_id": "user-a"}

    async def resolve_chat_identity(_request):
        return ({"user_id": identity["user_id"], "is_guest": False},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)
    store = app.state.video_generation_store
    task = client.post("/api/user/video/tasks", json={"prompt": "Moon"}).json()
    task_id = task["id"]
    job = store.jobs_dir / task_id
    preview_dir = job / "shot_previews"
    preview_dir.mkdir()
    (preview_dir / "shot_01.jpg").write_bytes(b"jpeg preview")
    (job / "render_manifest.json").write_text(json.dumps({
        "status": "passed",
        "renderer": {
            "device": "gpu", "engine": "BLENDER_EEVEE_NEXT",
            "vendor": "NVIDIA Corporation", "renderer": "NVIDIA GeForce RTX 4090",
        },
        "shots": [{"shot_id": "shot_01", "start_frame": 1, "end_frame": 120,
                   "frame_count": 120, "preview": "shot_01.jpg"}],
    }), encoding="utf-8")
    output = job / "output.mp4"
    output.write_bytes(b"mp4")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    store.set_completed(task_id, output, digest, output.stat().st_size)

    response = client.get(f"/api/user/video/tasks/{task_id}/shots")
    assert response.status_code == 200
    assert response.json()["output_sha256"] == digest
    assert response.json()["renderer"]["device"] == "gpu"
    assert response.json()["renderer"]["vendor"] == "NVIDIA Corporation"
    assert response.json()["renderer"]["renderer"] == "NVIDIA GeForce RTX 4090"
    assert response.json()["data"][0]["shot_id"] == "shot_01"
    preview = client.get(response.json()["data"][0]["preview_url"])
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/jpeg"
    assert preview.content == b"jpeg preview"

    identity["user_id"] = "user-b"
    assert client.get(f"/api/user/video/tasks/{task_id}/shots").status_code == 404
    assert client.get(f"/api/user/video/tasks/{task_id}/shots/1/preview").status_code == 404


def test_github_sync_persists_file_progress_and_resumes_idempotently(tmp_path):
    import asyncio
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from app.video_project_workflow_v2 import sync_project_to_github

    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "e" * 32, "prompt": "Moon settlement", "negative_prompt": "",
        "model": "default", "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(
        task, "user-a", "key-a", github_repository="b8vipvip/MP4file",
        github_sync_enabled=True,
    )
    token = workflow.claim(task["id"], "user-a", "key-a", "plan")
    plan = {
        "version": 1, "title": "Moon", "creative_brief": "Lunar habitat",
        "global_style": "cinematic",
        "shots": [{"id": "shot_01", "title": "Wide", "start_frame": 1,
                   "end_frame": 120, "visual_description": "A lunar habitat."}],
        "stages": [{"id": "S01", "title": "Build", "shot_id": "shot_01",
                    "objective": "Build one shot.", "acceptance": ["habitat visible", "camera valid"]}],
    }
    workflow.save_plan(task["id"], token, plan)
    token, _ = workflow.claim_next_stage(task["id"], "user-a", "key-a")
    workflow.complete_stage(task["id"], token, "S01", {"scene_spec": valid_scene()})

    app = FastAPI()
    remote = {}
    failed_once = {"value": False}
    queued_dirty = {"value": False}
    commit_sha = "f" * 40

    async def fake_executor(_user, provider, tool_name, payload):
        assert provider == "github"
        path = payload["path"]
        if tool_name == "get_file_contents":
            if path not in remote:
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            return JSONResponse({"data": [{
                "content": remote[path], "sha": "a" * 40, "truncated": False,
            }]})
        if tool_name in {"create_file", "update_file"}:
            if not failed_once["value"] and path.endswith("brief.json"):
                failed_once["value"] = True
                return JSONResponse({"detail": "temporary upstream failure"}, status_code=503)
            if failed_once["value"] and not queued_dirty["value"]:
                late_file = workflow.root / task["id"] / "audit.json"
                late_file.write_text('{"approved":true}', encoding="utf-8")
                with pytest.raises(RuntimeError, match="正在执行"):
                    workflow.claim_github_sync(task["id"], "user-a", "key-a")
                queued_dirty["value"] = True
            remote[path] = payload["content"]
            return JSONResponse({"data": [{
                "operation": "created", "commit_sha": commit_sha,
                "readback_verified": True, "branch": "main",
            }]})
        raise AssertionError("unexpected GitHub tool: " + tool_name)

    app.state.execute_plugin_provider_tool = fake_executor
    first = asyncio.run(sync_project_to_github(
        app, workflow, {"user_id": "user-a"}, "user-a", "key-a", task["id"],
    ))
    assert first["status"] == "uncertain"
    assert first["completed_files"] == 1
    assert first["total_files"] > 1
    assert len(first["files"]) == 1
    assert len(first["files"][0]["content_sha256"]) == 64
    persisted = workflow.get(task["id"], "user-a", "key-a")["github_sync"]
    assert persisted["status"] == "uncertain"
    assert persisted["completed_files"] == 1

    resumed = asyncio.run(sync_project_to_github(
        app, workflow, {"user_id": "user-a"}, "user-a", "key-a", task["id"],
    ))
    assert resumed["status"] == "synced"
    assert resumed["completed_files"] == resumed["total_files"]
    assert all(item["readback_verified"] for item in resumed["files"])
    assert all(len(item["content_sha256"]) == 64 for item in resumed["files"])
    assert queued_dirty["value"] is True
    assert "projects/" + task["id"] + "/audit.json" in remote


def test_visual_repair_persists_source_output_identity_for_crash_recovery(tmp_path, monkeypatch):
    import hashlib
    import json
    from app import video_project_workflow_v2 as workflow_module

    async def fake_call_gpt(_request, _principal, _task, _system, _prompt, _prefix, extra_images=None):
        return {
            "approved": False, "review_notes": "The camera framing needs correction.",
            "issues": [{"shot_id": "shot_01", "severity": "medium", "problem": "Camera too wide."}],
            "scene_spec": valid_scene(),
        }

    monkeypatch.setattr(workflow_module, "_call_gpt", fake_call_gpt)
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)

    async def resolve_chat_identity(_request):
        return ({"user_id": "user-a", "is_guest": False},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)
    store = app.state.video_generation_store
    workflow = app.state.video_project_workflow_store
    task = client.post("/api/user/video/tasks", json={"prompt": "Moon"}).json()
    task_id = task["id"]
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET plan_json=?,audit_json=?,status='audited' WHERE task_id=?",
            ('{"title":"Moon"}', '{"approved":true}', task_id),
        )
    job = store.jobs_dir / task_id
    (job / "review_contact_sheet.jpg").write_bytes(b"contact sheet")
    (job / "render_manifest.json").write_text(
        json.dumps({"status": "passed", "shots": [{"shot_id": "shot_01"}]}),
        encoding="utf-8",
    )
    output = job / "output.mp4"
    output.write_bytes(b"first render")
    source_sha = hashlib.sha256(output.read_bytes()).hexdigest()
    store.set_completed(task_id, output, source_sha, output.stat().st_size)

    response = client.post(f"/api/user/video/projects/{task_id}/render-review")
    assert response.status_code == 200
    assert response.json()["review_status"] == "repair_queued"
    assert response.json()["task"]["status"] == "queued"
    project = workflow.get(task_id, "user-a", "key-a")
    assert project["review"]["source_output_sha256"] == source_sha
    assert project["review"]["source_completed_at"]
    assert project["review"]["scene_spec_sha256"]
    repaired = json.loads(
        (workflow.root / task_id / "integration" / "scene_spec.json").read_text(encoding="utf-8")
    )
    assert repaired["title"] == "Moon settlement"
    assert repaired["shots"][0]["id"] == "wide"


def test_legacy_approved_review_without_output_hash_must_be_rechecked(tmp_path, monkeypatch):
    import hashlib
    import json
    from app import video_project_workflow_v2 as workflow_module

    async def fake_call_gpt(_request, _principal, _task, _system, _prompt, _prefix, extra_images=None):
        return {"approved": True, "review_notes": "Rechecked against the current MP4.", "issues": []}

    monkeypatch.setattr(workflow_module, "_call_gpt", fake_call_gpt)
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)

    async def resolve_chat_identity(_request):
        return ({"user_id": "user-a", "is_guest": False},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    client = TestClient(app)
    store = app.state.video_generation_store
    workflow = app.state.video_project_workflow_store
    task = client.post("/api/user/video/tasks", json={"prompt": "Legacy moon project"}).json()
    task_id = task["id"]
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET plan_json=?,audit_json=? WHERE task_id=?",
            ('{"title":"Moon"}', '{"approved":true}', task_id),
        )
    job = store.jobs_dir / task_id
    (job / "review_contact_sheet.jpg").write_bytes(b"contact sheet")
    (job / "render_manifest.json").write_text(
        json.dumps({"status": "passed", "shots": [{"shot_id": "shot_01"}]}),
        encoding="utf-8",
    )
    output = job / "output.mp4"
    output.write_bytes(b"legacy output")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    store.set_completed(task_id, output, digest, output.stat().st_size)
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET status='reviewed',review_json=? WHERE task_id=?",
            ('{"approved":true,"review_notes":"old approval without a file hash"}', task_id),
        )

    task_view = client.get(f"/api/user/video/tasks/{task_id}").json()
    assert task_view["delivery_status"] == "review_pending"
    assert task_view["download_url"] is None
    assert client.get(f"/api/user/video/tasks/{task_id}/download").status_code == 409

    response = client.post(f"/api/user/video/projects/{task_id}/render-review")
    assert response.status_code == 200
    assert response.json()["review_status"] == "approved"
    assert response.json()["project"]["review"]["output_sha256"] == digest
    assert response.json()["task"]["delivery_status"] == "approved"


def test_github_sync_lease_fences_concurrent_writers_and_reclaims_expired_owner(tmp_path):
    import time
    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "f" * 32, "prompt": "Moon", "negative_prompt": "",
        "model": "default", "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(
        task, "user-a", "key-a", github_repository="b8vipvip/MP4file",
        github_sync_enabled=True,
    )
    first = workflow.claim_github_sync(task["id"], "user-a", "key-a")
    with pytest.raises(RuntimeError, match="正在执行"):
        workflow.claim_github_sync(task["id"], "user-a", "key-a")
    workflow.set_github_sync(
        task["id"], {"status": "syncing", "completed_files": 1},
        lease_token=first,
    )
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET github_sync_lease_expires_at=? WHERE task_id=?",
            (time.time() - 1, task["id"]),
        )
    second = workflow.claim_github_sync(task["id"], "user-a", "key-a")
    with pytest.raises(RuntimeError, match="lease expired"):
        workflow.set_github_sync(
            task["id"], {"status": "uncertain", "error": "stale writer"},
            lease_token=first, release=True,
        )
    workflow.set_github_sync(
        task["id"], {"status": "synced", "completed_files": 2},
        lease_token=second, release=True,
    )
    project = workflow.get(task["id"], "user-a", "key-a")
    assert project["github_sync"]["status"] == "synced"
    assert "github_sync_lease_token" not in project
    assert "github_sync_lease_expires_at" not in project


def test_server_scheduler_reviews_completed_video_without_browser_request(tmp_path, monkeypatch):
    import asyncio
    import hashlib
    import json
    import threading
    import time
    from app import video_project_workflow_v2 as workflow_module
    from app import web_chat_identity_v1 as identity_module

    async def fake_call_gpt(_request, _principal, _task, _system, _prompt, _prefix, extra_images=None):
        assert extra_images
        return {"approved": True, "review_notes": "Server-side review passed.", "issues": []}

    async def fake_resolve(_app, user, key_id):
        return user, SimpleNamespace(key_id=key_id, scopes=("chat", "models", "files"))

    monkeypatch.setattr(workflow_module, "_call_gpt", fake_call_gpt)
    monkeypatch.setattr(identity_module, "resolve_owned_web_chat_principal", fake_resolve)
    app = FastAPI()
    app.state.settings = SimpleNamespace(data_dir=tmp_path)
    app.state.user_accounts = SimpleNamespace(
        lock=threading.RLock(),
        users={"user-a": {"user_id": "user-a", "enabled": True, "is_guest": False}},
        public=lambda row: row,
    )

    async def resolve_chat_identity(_request):
        return ({"user_id": "user-a", "is_guest": False},
                SimpleNamespace(key_id="key-a", scopes=("chat", "models", "files")))

    install_video_generation_v1(app, resolve_chat_identity, lambda _request: True)
    store = app.state.video_generation_store
    workflow = app.state.video_project_workflow_store
    task = store.create_task(
        user_id="user-a", owner_key_id="key-a", prompt="Moon",
        negative_prompt="", model="default", parameters=validate_video_parameters({}),
        reference_file_ids=[],
    )
    workflow.ensure(task, "user-a", "key-a")
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET plan_json=?,audit_json=?,status='audited',updated_at=? WHERE task_id=?",
            ('{"title":"Moon"}', '{"approved":true}', time.time() - 120, task["id"]),
        )
    job = store.jobs_dir / task["id"]
    (job / "review_contact_sheet.jpg").write_bytes(b"contact sheet")
    (job / "render_manifest.json").write_text(
        json.dumps({"status": "passed", "shots": [{"shot_id": "shot_01"}]}),
        encoding="utf-8",
    )
    output = job / "output.mp4"
    output.write_bytes(b"completed MP4")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    store.set_completed(task["id"], output, digest, output.stat().st_size)

    calls = {"sleep": 0}
    async def one_scheduler_iteration_then_stop(_delay):
        calls["sleep"] += 1
        if calls["sleep"] == 1:
            return
        raise asyncio.CancelledError()

    monkeypatch.setattr(workflow_module.asyncio, "sleep", one_scheduler_iteration_then_stop)

    async def exercise():
        await app.state.start_video_review_scheduler()
        scheduler = app.state.video_review_scheduler_task
        try:
            await scheduler
        except asyncio.CancelledError:
            pass
        finally:
            await app.state.stop_video_review_scheduler()

    asyncio.run(exercise())
    project = workflow.get(task["id"], "user-a", "key-a")
    assert project["status"] == "reviewed"
    assert project["review"]["approved"] is True
    assert project["review"]["output_sha256"] == digest
    completed = store.get_task(task["id"], "user-a", "key-a")
    assert completed["status"] == "completed"


def test_pending_render_review_candidates_are_owner_bound_and_lease_recoverable(tmp_path):
    import time
    store = VideoGenerationStore(tmp_path)
    workflow = VideoProjectWorkflowStore(tmp_path)

    def make_task(owner, key):
        task = store.create_task(
            user_id=owner, owner_key_id=key, prompt="Moon", negative_prompt="",
            model="default", parameters=validate_video_parameters({}), reference_file_ids=[],
        )
        workflow.ensure(task, owner, key)
        return task

    ready = make_task("user-a", "key-a")
    no_audit = make_task("user-b", "key-b")
    old = time.time() - 120
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET audit_json=?,status='audited',updated_at=? WHERE task_id=?",
            ('{"approved":true}', old, ready["id"]),
        )
        conn.execute(
            "UPDATE projects SET status='audited',updated_at=? WHERE task_id=?",
            (old, no_audit["id"]),
        )
    candidates = workflow.pending_render_reviews(min_age_seconds=10)
    assert [item["task_id"] for item in candidates] == [ready["id"]]
    assert candidates[0]["owner_user_id"] == "user-a"
    assert candidates[0]["owner_key_id"] == "key-a"

    token, attempt = workflow.claim_review(ready["id"], "user-a", "key-a")
    assert attempt == 1
    assert workflow.pending_render_reviews(min_age_seconds=10) == []
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET lease_expires_at=?,updated_at=? WHERE task_id=? AND lease_token=?",
            (time.time() - 1, old, ready["id"], token),
        )
    recovered = workflow.pending_render_reviews(min_age_seconds=10)
    assert len(recovered) == 1
    assert recovered[0]["task_id"] == ready["id"]


def test_review_scheduler_uses_json_hash_not_compact_json_text_matching(tmp_path):
    import time
    store = VideoGenerationStore(tmp_path)
    workflow = VideoProjectWorkflowStore(tmp_path)
    now = time.time() - 120

    def add_review(task_id, review_json):
        task = {
            "id": task_id, "prompt": "Moon", "negative_prompt": "",
            "model": "default", "parameters": validate_video_parameters({}),
            "reference_file_ids": [],
        }
        workflow.ensure(task, "user-a", "key-a")
        with workflow.db() as conn:
            conn.execute(
                "UPDATE projects SET audit_json=?,status='reviewed',review_json=?,updated_at=? WHERE task_id=?",
                ('{"approved":true}', review_json, now, task_id),
            )
        return task_id

    valid_hash = "a" * 64
    valid = add_review(
        "vid_" + "a" * 32,
        json.dumps({"approved": True, "output_sha256": valid_hash}, indent=2),
    )
    missing = add_review(
        "vid_" + "b" * 32,
        json.dumps({"approved": True, "review_notes": "legacy record"}, indent=2),
    )
    malformed = add_review("vid_" + "c" * 32, "{broken json")
    candidates = workflow.pending_render_reviews(min_age_seconds=10)
    candidate_ids = {item["task_id"] for item in candidates}
    assert valid not in candidate_ids
    assert missing in candidate_ids
    assert malformed in candidate_ids


def test_expired_visual_review_lease_cannot_overwrite_new_owner_artifacts(tmp_path):
    import time
    store = VideoGenerationStore(tmp_path)
    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "d" * 32, "prompt": "Moon", "negative_prompt": "",
        "model": "default", "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(task, "user-a", "key-a")
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET audit_json=?,status='audited' WHERE task_id=?",
            ('{"approved":true}', task["id"]),
        )
    stale_token, _ = workflow.claim_review(task["id"], "user-a", "key-a")
    with workflow.db() as conn:
        conn.execute(
            "UPDATE projects SET lease_expires_at=?,updated_at=? WHERE task_id=?",
            (time.time() - 1, time.time() - 120, task["id"]),
        )
    current_token, _ = workflow.claim_review(task["id"], "user-a", "key-a")
    render_dir = workflow.root / task["id"] / "render"
    render_dir.mkdir(parents=True, exist_ok=True)
    review_path = render_dir / "review.json"
    review_path.write_text('{"owner":"current"}', encoding="utf-8")
    stale_review = {"approved": True, "output_sha256": "a" * 64, "review_notes": "stale"}
    with pytest.raises(RuntimeError, match="lease expired"):
        workflow.save_review(task["id"], stale_token, stale_review, "reviewed")
    assert review_path.read_text(encoding="utf-8") == '{"owner":"current"}'
    workflow.save_review(
        task["id"], current_token,
        {"approved": True, "output_sha256": "b" * 64, "review_notes": "current"},
        "reviewed",
    )
    assert json.loads(review_path.read_text(encoding="utf-8"))["output_sha256"] == "b" * 64


def test_visual_requeue_checks_owner_before_replacing_scene_file(tmp_path):
    import hashlib
    store = VideoGenerationStore(tmp_path)
    task = store.create_task(
        user_id="user-a", owner_key_id="key-a", prompt="Moon", negative_prompt="",
        model="default", parameters=validate_video_parameters({}), reference_file_ids=[],
    )
    job = store.jobs_dir / task["id"]
    scene_path = job / "scene_spec.json"
    scene_path.write_text('{"owner":"original"}', encoding="utf-8")
    output = job / "output.mp4"
    output.write_bytes(b"completed render")
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    store.set_completed(task["id"], output, digest, output.stat().st_size)

    assert store.requeue_after_visual_review(
        task["id"], "user-b", "key-b", valid_scene(),
    ) is None
    assert scene_path.read_text(encoding="utf-8") == '{"owner":"original"}'

    updated = store.requeue_after_visual_review(
        task["id"], "user-a", "key-a", valid_scene(),
    )
    assert updated["status"] == "queued"
    assert json.loads(scene_path.read_text(encoding="utf-8"))["title"] == "Moon settlement"


def test_video_client_keeps_polling_until_server_visual_review_finishes():
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "app" / "video_generation_v1.js"
    client = source.read_text(encoding="utf-8")
    polling = client.split("  function startPolling(){", 1)[1].split(
        "  function stopPolling()", 1
    )[0]
    assert 'task.status==="completed" && task.delivery_status==="review_pending"' in polling
    assert "Keep polling while the" in polling
    assert "state.pollInFlight" in polling
    assert "if(state.activeId!==taskId)return;" in polling
    assert 'if(task.delivery_status==="review_pending")startPolling();' in client
    assert 'project.status==="reviewing"' in client


def test_concurrent_github_sync_requests_are_drained_before_releasing_lease(tmp_path):
    workflow = VideoProjectWorkflowStore(tmp_path)
    task = {
        "id": "vid_" + "e" * 32, "prompt": "Moon", "negative_prompt": "",
        "model": "default", "parameters": validate_video_parameters({}),
        "reference_file_ids": [],
    }
    workflow.ensure(
        task, "user-a", "key-a", github_repository="b8vipvip/MP4file",
        github_sync_enabled=True,
    )
    token = workflow.claim_github_sync(task["id"], "user-a", "key-a")
    with pytest.raises(RuntimeError, match="正在执行"):
        workflow.claim_github_sync(task["id"], "user-a", "key-a")
    with workflow.db() as conn:
        row = conn.execute(
            "SELECT github_sync_requested,github_sync_lease_token FROM projects WHERE task_id=?",
            (task["id"],),
        ).fetchone()
    assert row["github_sync_requested"] == 1
    assert row["github_sync_lease_token"] == token

    first_state = {"status": "synced", "completed_files": 2}
    assert workflow.set_github_sync(
        task["id"], first_state, lease_token=token, release=True,
    ) is True
    with workflow.db() as conn:
        row = conn.execute(
            "SELECT github_sync_requested,github_sync_lease_token FROM projects WHERE task_id=?",
            (task["id"],),
        ).fetchone()
    assert row["github_sync_requested"] == 0
    assert row["github_sync_lease_token"] == token

    with pytest.raises(RuntimeError, match="正在执行"):
        workflow.claim_github_sync(task["id"], "user-a", "key-a")
    second_state = {"status": "synced", "completed_files": 3}
    assert workflow.set_github_sync(
        task["id"], second_state, lease_token=token, release=True,
    ) is True
    assert workflow.set_github_sync(
        task["id"], second_state, lease_token=token, release=True,
    ) is False
    with workflow.db() as conn:
        row = conn.execute(
            "SELECT github_sync_requested,github_sync_lease_token FROM projects WHERE task_id=?",
            (task["id"],),
        ).fetchone()
    assert row["github_sync_requested"] == 0
    assert row["github_sync_lease_token"] == ""
    project = workflow.get(task["id"], "user-a", "key-a")
    assert project["github_sync"]["completed_files"] == 3
    assert "github_sync_requested" not in project
