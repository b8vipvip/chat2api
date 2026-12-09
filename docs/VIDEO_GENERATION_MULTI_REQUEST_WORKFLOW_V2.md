# Web Chat Video Generation — Multi-Request Engineering Workflow v2

## Product decision

The Web Chat “生成视频” feature is a durable video-project workspace, not a one-shot prompt-to-render endpoint.

The user submits a brief once. GPT-6 first creates a machine-readable engineering plan and shot list. The plan is persisted before code generation. Every later GPT request implements one bounded stage, persists its output and progress, and returns control to the workspace. The final audit is a distinct request after all planned stages have completed.

## Required lifecycle

1. created: persist prompt, negative prompt, model, parameters, references and project identity.
2. planning: one GPT request produces a concise creative brief, shot breakdown, stage dependency graph and acceptance criteria. Persist it before continuing.
3. planned: display stages and wait for an explicit “继续下一阶段” action. Do not start all stages in the same HTTP request.
4. implementing: each click/request claims exactly one pending stage with a lease, invokes GPT-6 once, validates bounded output, persists files/metadata, and marks only that stage complete.
5. final_audit: only after all planned stages complete, invoke a separate GPT request to review cross-stage consistency, identify repairs, and append repair stages if needed.
6. rendering: render each shot independently; persist per-shot status, preview frames, logs and checksums. Failed shots can be retried without re-rendering completed shots.
7. assembling: concatenate shots, add transitions/audio, encode MP4, and validate codec, dimensions, FPS, frame count and duration.
8. completed: publish the MP4 and retain source/project files and artifact metadata.

## Request-size and recovery contract

- Never generate the complete video source in one GPT request.
- The planning request creates tasks only; it does not write shot implementation code or start rendering.
- One stage-generation request handles one stage, with bounded prompt/context/output.
- Use stable stage IDs and idempotency keys. A retry must not duplicate already committed files or completed stages.
- Persist plan, stage status, generated code, validation results, attempts, lease, and commit metadata.
- A lease expires after worker/request interruption; the next request can safely reclaim the same incomplete stage.
- Browser refresh, navigation, server restart, and Worker interruption must not lose project progress.
- Final audit is not implicit in the last implementation response. It is a separate request.
- Render retries operate per shot and resume from validated shot outputs.
- Never report completion based solely on a model response; require renderer and MP4 validation evidence.

## Source and execution model

- The project plan and implementation files belong in the configured GitHub video-project repository (default project repository currently b8vipvip/MP4file).
- Keep the Chat2API application code separate from per-video generated source.
- Generated source is stored as project code. It must not execute in the API process.
- Renderer execution remains isolated from network access and the API container. Validate generated project manifests and use an explicit allowlisted build entrypoint; do not allow arbitrary model-provided shell commands or unrestricted host paths.
- Keep a local durable mirror of project metadata so GitHub/network outages do not destroy task progress. Synchronize commits idempotently when repository access is available.
- Preserve current prompt, reference image, previous reference image, model, duration, aspect ratio, resolution, FPS, style, camera movement, quality, seed and audio controls.

## UI requirements

- Project history shows lifecycle status and completed/total stages.
- Project detail shows the full plan, shot list, per-stage acceptance criteria, current stage, attempts, last error, changed files and commit SHA.
- “继续下一阶段” performs one stage only.
- “重试当前阶段” retries only the failed/incomplete stage.
- “最终审查 / 修复” is enabled only after all planned implementation stages complete.
- Rendering shows per-shot progress and preview/validation evidence.
- Final result provides MP4 playback/download and project source/commit references.

## Migration from the existing one-shot planner

The existing /plan endpoint currently asks GPT to return a complete constrained scene DSL and immediately transitions the task to the render queue. This is not the required lifecycle. It must be replaced by plan-only generation plus explicit stage execution. Keep the current validated scene DSL and isolated Blender/FFmpeg renderer as a temporary backend adapter while introducing per-stage project source and per-shot rendering. Do not silently keep the old one-request behavior behind the new UI.
