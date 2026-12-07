# Web Chat Video Generation — Development Plan v1

## Product goal

Add a first-class **生成视频** workspace to Chat2API Web Chat. It is a separate product surface, not a chat prompt preset or a plugin. Users stay inside the existing Web Chat account and can create, inspect, resume, cancel, preview and download code-generated MP4 projects.

The first reference workflow is the five-second lunar-life film built in `b8vipvip/MP4file`: procedural 3D scene construction, generated ambience, FFmpeg H.264/AAC encoding, ffprobe validation and downloadable MP4 delivery.

## User experience

- Add **生成视频** to the left navigation beside 新对话、我的 Dot、插件 and 资料库.
- Open a dedicated workspace at `/chat/video`; do not replace or modify ordinary chat behavior.
- Main workspace:
  - Prompt editor with AI prompt enhancement and a negative-prompt field.
  - Reference-image upload, up to four images, with previews and remove/reorder controls.
  - **沿用上次参考图** toggle and a history picker for images used by previous projects.
  - Parameters: generation model, duration, aspect ratio, resolution, FPS, visual style, camera movement, audio, seed and quality preset.
  - Storyboard / generated scene-spec viewer, render progress, task status, video preview and download.
- A persistent project list shows the user's recent jobs and supports reopening completed or interrupted work.
- Responsive desktop and mobile layouts; theme follows `chat2api.webchat.theme`.

## Generation architecture

1. The browser uploads reference images through an authenticated, same-origin endpoint. Files remain private and are associated with the logged-in account's internal Web Chat key.
2. The server creates a durable, owner-bound video task before planning begins.
3. Prompt enhancement and scene planning use the existing Mode 1 Web Chat request path (the authenticated ChatGPT Worker). Reference images are supplied as multimodal input. The planner returns a versioned, declarative scene specification.
4. The server validates the scene specification against a strict schema and bounded limits. The model must not return executable shell commands or arbitrary Python for execution.
5. A dedicated renderer worker converts the validated scene specification into Blender operations, renders numbered frames, generates original audio, and encodes MP4 with FFmpeg.
6. The server validates the resulting file with ffprobe (container, video/audio streams, duration, dimensions, FPS, frame count and codec) before marking the task completed.
7. The browser receives an owner-authorized preview/download URL. Generated files and reference images are private; they are never committed to the public `MP4file` repository.

## Security and privacy boundaries

- Every task, reference and output is scoped to the authenticated `user_id` and internal Web Chat `owner_key_id`; client-supplied owner IDs are never trusted.
- Same-origin checks, session authentication, private/no-store responses, bounded request bodies and strict file validation apply to every mutation.
- The public `MP4file` repository is source/template material only. User prompts, uploaded reference images, scene specifications, generated code and MP4 outputs must not be pushed to it or exposed in public Actions logs/artifacts.
- Do not execute model-generated Python, JavaScript or shell code. The model emits a constrained scene DSL; only the trusted renderer implementation executes.
- The renderer runs separately from the API process with no network access, no Docker socket, no host filesystem mount beyond the dedicated video-job volume, non-root execution, bounded CPU/memory/PIDs, temporary storage and hard task timeouts.
- Enforce per-user concurrency, duration/frame/resolution limits, output-size limits, cancellation and cleanup.
- A server restart must not lose task state. Expired render leases are reconciled to a safe retryable or stalled state; a completed MP4 is not reported until its bytes and ffprobe metadata are verified.

## API contract (planned)

- `GET /api/user/video/tasks` — list the current user's recent tasks.
- `POST /api/user/video/tasks` — create a durable planning task with prompt, parameters and reference IDs.
- `GET /api/user/video/tasks/{task_id}` — read task state and progress.
- `POST /api/user/video/tasks/{task_id}/scene` — submit a validated scene specification and queue rendering.
- `POST /api/user/video/tasks/{task_id}/cancel` — request cancellation.
- `GET /api/user/video/tasks/{task_id}/download` — owner-authorized MP4 download/inline playback.
- `GET /api/user/video/references` — list recent reference images used by this user's projects.
- `POST /api/user/video/references` — upload a private reference image.

The API may add a read-only source/spec endpoint for inspecting or exporting the generated scene plan. No endpoint accepts a client-selected owner.

## Phased delivery

### P0 — Architecture and safety contract
- Record this plan and align it with the existing Web Chat session, Mode 1, file-store and media-delivery boundaries.
- Confirm that the current native Canvas video relay is only a live preview transport, not the MP4 rendering pipeline.
- Keep ordinary chat and the existing native video stream unchanged.

**Acceptance:** the architecture, privacy rules, task states and API ownership model are documented.

### P1 — Dedicated Web Chat workspace
- Add the sidebar navigation item and `/chat/video` route.
- Add a dedicated responsive page with prompt editor, negative prompt, reference-image controls, last-reference reuse, parameter controls and project history.
- Reuse the existing account session, theme and visual language.

**Acceptance:** logged-in users can open the independent workspace on desktop/mobile; normal chat, plugins, library, Dot and conversation history remain unchanged.

### P2 — Durable task and reference APIs
- Add a SQLite-backed task store with owner-bound task records, explicit states, progress, cancellation intent, timestamps and renderer lease fields.
- Add reference upload/list/reuse endpoints with strict image validation and ownership checks.
- Integrate referenced image IDs with the existing Web Chat file-retention boundary.
- Add task recovery, idempotent transitions and private output storage.

**Acceptance:** cross-user access is rejected; tasks and references survive server restart; an image used by a project is not removed by orphan-file retention.

### P3 — Mode 1 prompt and scene planning
- Add AI prompt enhancement and a versioned JSON scene-spec generation prompt.
- Pass reference images as multimodal input through the existing Mode 1 path.
- Validate all fields, object types, coordinates, frame counts and aggregate complexity before queueing.
- Persist the generated scene specification for review and retry.

**Acceptance:** prompt + reference images produce a valid, inspectable scene specification; malformed or oversized model output fails closed without reaching the renderer.

### P4 — Isolated Blender renderer
- Extract a reusable code-first renderer from the `MP4file` prototype into a generic, versioned scene-spec compiler.
- Add a separate renderer image/service; the API container does not gain a Docker socket or execute render code.
- Implement bounded object primitives/presets, materials, camera keyframes, animation, lighting and reference-image textures.
- Implement queue claiming, heartbeats, cancellation, timeouts and restart reconciliation.

**Acceptance:** a clean renderer build can compile a validated scene spec without network access and without reading another user's job directory.

### P5 — Audio and MP4 delivery
- Generate original procedural ambience/music or allow silent output.
- Render frames, encode H.264/AAC MP4 with fast-start metadata.
- Validate with ffprobe and verify output SHA-256/readback before task completion.

**Acceptance:** output matches requested duration/aspect/resolution/FPS within documented bounds, has expected audio/video streams and plays in a browser.

### P6 — Project management and polish
- Add task history, progress timeline, retry/cancel, preview, download and scene-spec/source export.
- Support reusing previous reference images and parameters.
- Add helpful failure reasons and safe recovery for interrupted tasks.
- Complete mobile layout, accessibility, empty/loading/error states and visual regression.

**Acceptance:** users can manage multiple projects independently; leaving the page does not cancel an accepted render task.

### P7 — Quotas, hardening and release
- Add per-user concurrent-job and daily resource quotas, renderer CPU/memory/frame/output budgets and retention settings.
- Add API, store, renderer, browser and restart-recovery tests.
- Build and validate the exact target SHA through the repository's required CI/release gates.
- Do not deploy automatically; production update remains subject to the existing exact-SHA and administrator-click policy.

**Acceptance:** all required checks pass on the exact target SHA; no ordinary-chat regression; the renderer is isolated and resource-bounded.

## Initial parameter bounds

The UI can expose a broader set of choices, but the server remains authoritative. Initial safe defaults are 5 seconds, 24 FPS, 16:9, 1280×720, up to four reference images and one concurrent render per user. Higher duration/resolution/FPS options are enabled only when the renderer's measured resource budget and quota policy support them.

## Relationship to existing work

- Reuse the Web Chat authentication and Mode 1 request boundary; do not create a second user identity system.
- Reuse the existing file-store ownership and media-delivery principles; keep video task artifacts separate from conversation message history.
- Keep the native Canvas/WebGL video relay for real-time preview of native content. The new generator is a durable render/encode job system and must not overload that relay.
- Reuse the code-first Blender/Python/FFmpeg workflow from `b8vipvip/MP4file` as the initial reference implementation, not as a public user-data transport.
