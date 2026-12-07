# Changelog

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
