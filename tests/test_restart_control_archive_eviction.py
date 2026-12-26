import asyncio

from app.telemetry import TelemetryStore


def test_evicted_queued_and_paused_recover_on_restart(tmp_path):
    async def run():
        before = TelemetryStore(tmp_path, max_items=1)
        await before.upsert({'request_id':'old-q','api_key_id':'owner-a','status':'queued',
                             'diagnostics':{'request_admission_stage':'waiting-capacity'}})
        await before.upsert({'request_id':'old-p','api_key_id':'owner-b','status':'paused',
                             'web_chat_mode':True,'response_text':'partial preview','diagnostics':{'admin_paused':True}})
        await before.upsert({'request_id':'active-q','status':'queued'})
        await before.upsert({'request_id':'active-p','status':'paused'})
        await before.upsert({'request_id':'recent','status':'completed','response_text':'verified'})
        # Build the old offset index before reboot; no new persistent schema required.
        assert before.get_archived('old-q')['status']=='queued'
        store = TelemetryStore(tmp_path,max_items=1)
        await store.load()
        assert store.get('old-q') is None and store.get('old-p') is None
        assert await store.recover_queued_after_restart({'active-q'}) == 1
        assert await store.recover_paused_after_restart({'active-p'}) == 1
        q=store.get_archived('old-q'); p=store.get_archived('old-p')
        assert q['status']==p['status']=='stalled'
        assert q['api_key_id']=='owner-a' and p['api_key_id']=='owner-b'
        assert q['diagnostics']['request_admission_failure_kind']=='server_restart'
        assert p['diagnostics']['admin_paused'] is False
        assert p['response_text']=='' and p['response_text_provisional']=='partial preview'
        assert p['response_text_provisional_unverified'] is True
        assert p['completion_chars']==0
        assert store.get_archived('active-q')['status']=='queued'
        assert store.get_archived('active-p')['status']=='paused'
        assert store.get_archived('recent')['response_text']=='verified'
        assert await store.recover_queued_after_restart({'active-q'}) == 0
        assert await store.recover_paused_after_restart({'active-p'}) == 0
    asyncio.run(run())


def test_startup_control_cas_preserves_new_terminal_and_resumed_row(tmp_path):
    async def run():
        store = TelemetryStore(tmp_path,max_items=1)
        for status in ('queued','paused'):
            await store.upsert({'request_id':status,'status':status,'api_key_id':'owner'})
        original = store._durable_control_recovery_rows

        async def race(status):
            async for row in original(status):
                # A newer durable version wins between page read and write.
                if status == 'queued':
                    await store.upsert({**row,'status':'completed','response_text':'verified'})
                else:
                    await store.upsert({**row,'status':'running'})
                yield row
        store._durable_control_recovery_rows = race
        assert await store.recover_queued_after_restart() == 0
        assert await store.recover_paused_after_restart() == 0
        assert store.get_archived('queued')['response_text']=='verified'
        assert store.get_archived('paused')['status']=='running'
    asyncio.run(run())


def test_queued_control_pages_skip_superseded_history_and_preserve_active(tmp_path):
    async def run():
        store = TelemetryStore(tmp_path,max_items=1)
        for i in range(70):
            await store.upsert({'request_id':str(i),'status':'queued'})
        await store.upsert({'request_id':'0','status':'completed','response_text':'verified'})
        assert await store.recover_queued_after_restart({'1'}) == 68
        assert store.get_archived('0')['response_text']=='verified'
        assert store.get_archived('1')['status']=='queued'
        assert all(store.get_archived(str(i))['status']=='stalled' for i in range(2,70))
        assert await store.recover_queued_after_restart({'1'}) == 0
    asyncio.run(run())
