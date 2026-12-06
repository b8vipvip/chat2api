# Changelog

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
