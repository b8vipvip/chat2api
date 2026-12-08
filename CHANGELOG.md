# Changelog

## v0.22.326 — 2026-12-08

- GitHub 工程文件写入支持用户拥有的上传文件与生成资产引用，避免将图片、音频、视频等二进制内容放入 Mode 2 Prompt 或 SQLite 工具计划。
- GitHub 文件写入增加 20 MiB 单资产安全上限、文件归属校验、大小与 Git Blob SHA 回读验证。
- 生成文件归档支持 PNG、JPEG、WebP、GIF；分块暂存与归档统一支持每次最多 8 个文件，单次响应总量仍为 24 MiB。
- 保留 512 KiB 内联文本上限，作为模型文本工具参数限制，而非整个工程文件容量限制。


## v0.22.325 — 2026-12-08

### Web Chat GitHub durable file writes

- Preserve full UTF-8 file payloads up to 512 KiB in the durable planner checkpoint and execution journal, independently of metadata limits.
- Allocate the extended server-side write task budget and keep submitted source out of repeated model context while retaining commit evidence.
- Require verified mutation readback before marking a GitHub write task complete.

### Versions

- Server Runtime: `0.22.325`.
- Chrome Bridge / Bundle: `0.22.325`.

## v0.22.324 — 2026-12-07

### Web Chat GitHub plugin write and recovery

- Remove the contradictory global read-only plugin instruction; explicitly listed GitHub tools may perform read or write actions only when the user's request and server-side permission checks authorize them.
- Retry one terminal, owner-bound Mode 2 planner failure with a fresh request ID before yielding to durable recovery.
- Preserve completed GitHub read results across planner retry; do not replay provider writes or uncertain write outcomes.

### Versions

- Server Runtime: `0.22.324`.
- Chrome Bridge / Bundle: `0.22.324`.

## v0.22.316 — 2026-12-06

### Worker total window count and scheduling

- Redefine the Worker setting as the total number of physical ChatGPT windows to keep open, including windows currently handling requests.
- Remove the extra N+1 standby window and prevent request admission from creating windows outside the configured total.
- Ignore stale reservation IDs when calculating the physical pool target; count the union of route-owned and active physical windows.
- Align the Worker list and Window Manager labels to “窗口数量” and “当前窗口”, and stop marking ready idle windows as unavailable reserves.
- Make the server request-admission limit follow the configured window count, while retaining migration compatibility for existing `max_concurrency` settings.

### Versions

- Server Runtime: `0.22.316`.
- Chrome Bridge / Bundle: `0.22.316`.
