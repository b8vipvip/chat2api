"""The update overview's fixed public GitHub check must not stampede."""
import asyncio
from types import SimpleNamespace

from fastapi import FastAPI

import app.server_update_patch as update_patch


def _smart_response():
    line = ("a" * 40 + " refs/heads/main\n").encode()
    return SimpleNamespace(
        content=f"{len(line) + 4:04x}".encode() + line,
        raise_for_status=lambda: None,
    )


def test_cold_and_expired_remote_overview_requests_share_completed_fetch(monkeypatch):
    async def run():
        clock = [100.0]
        monkeypatch.setattr(update_patch, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        requests = []
        gate = asyncio.Event()
        started = asyncio.Event()

        class Client:
            def __init__(self, **kwargs):
                assert kwargs == {"timeout": 8.0, "follow_redirects": True}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get(self, url, **_):
                requests.append(url)
                started.set()
                await gate.wait()
                return _smart_response()

        monkeypatch.setattr(update_patch.httpx, "AsyncClient", Client)
        app = FastAPI()
        first = asyncio.create_task(update_patch._remote_main(app))
        await started.wait()
        others = [asyncio.create_task(update_patch._remote_main(app, refresh=True)) for _ in range(7)]
        await asyncio.sleep(0)
        gate.set()
        values = await asyncio.gather(first, *others)
        assert requests == [update_patch.GITHUB_SMART_REFS]
        assert all(item["ok"] and item["sha"] == "a" * 40 for item in values)

        clock[0] += update_patch.REMOTE_CACHE_SECONDS + 1
        requests.clear()
        gate.clear()
        started.clear()
        tasks = [asyncio.create_task(update_patch._remote_main(app, refresh=bool(i % 2))) for i in range(8)]
        await started.wait()
        await asyncio.sleep(0)
        gate.set()
        values = await asyncio.gather(*tasks)
        assert requests == [update_patch.GITHUB_SMART_REFS]
        assert all(item["sha"] == "a" * 40 for item in values)

    asyncio.run(run())


def test_concurrent_failed_remote_lookup_reuses_honest_failure(monkeypatch):
    async def run():
        requests = []
        gate = asyncio.Event()

        class Client:
            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get(self, url, **_):
                requests.append(url)
                await gate.wait()
                raise RuntimeError("fixture unavailable")

        monkeypatch.setattr(update_patch.httpx, "AsyncClient", Client)
        app = FastAPI()
        tasks = [asyncio.create_task(update_patch._remote_main(app, refresh=True)) for _ in range(6)]
        await asyncio.sleep(0)
        gate.set()
        results = await asyncio.gather(*tasks)
        assert requests == [update_patch.GITHUB_SMART_REFS, update_patch.GITHUB_MAIN_API]
        assert all(not item["ok"] and item["sha"] == "" and "fixture unavailable" in item["error"] for item in results)

    asyncio.run(run())


def test_remote_cache_uses_full_ttl_after_network_completion(monkeypatch):
    async def run():
        clock = [100.0]
        monkeypatch.setattr(update_patch, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        requests = []

        class Client:
            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get(self, url, **_):
                requests.append(url)
                clock[0] += update_patch.REMOTE_CACHE_SECONDS + 1
                return _smart_response()

        monkeypatch.setattr(update_patch.httpx, "AsyncClient", Client)
        app = FastAPI()
        assert (await update_patch._remote_main(app))["ok"]
        assert (await update_patch._remote_main(app, refresh=True))["ok"]
        assert requests == [update_patch.GITHUB_SMART_REFS]

    asyncio.run(run())


def test_cancelled_remote_lookup_releases_lock_without_incomplete_cache(monkeypatch):
    async def run():
        requests = []
        blocked = asyncio.Event()
        started = asyncio.Event()

        class Client:
            def __init__(self, **_):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def get(self, url, **_):
                requests.append(url)
                if len(requests) == 1:
                    started.set()
                    await blocked.wait()
                return _smart_response()

        monkeypatch.setattr(update_patch.httpx, "AsyncClient", Client)
        app = FastAPI()
        first = asyncio.create_task(update_patch._remote_main(app))
        await started.wait()
        second = asyncio.create_task(update_patch._remote_main(app))
        await asyncio.sleep(0)
        try:
            assert requests == [update_patch.GITHUB_SMART_REFS]
        finally:
            first.cancel()
            try:
                await first
            except asyncio.CancelledError:
                pass
        result = await asyncio.wait_for(second, timeout=1)
        assert result["ok"] and result["sha"] == "a" * 40
        assert requests == [update_patch.GITHUB_SMART_REFS] * 2

    asyncio.run(run())
