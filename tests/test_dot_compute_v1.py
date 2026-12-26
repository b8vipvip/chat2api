import json
import uuid
import importlib.util
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dot_agent_v1 import parse_plan, planner_messages
from app.dot_compute_v1 import compute_binding

spec = importlib.util.spec_from_file_location("runner",Path(__file__).resolve().parents[1]/"scripts/dot_compute_runner.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_sandbox_fixed_boundary():
    cmd = runner.sandbox_command("dot-"+"a"*32,"example/image@sha256:"+"b"*64)
    for flag in ("--runtime=runsc","--network=none","--read-only","--cap-drop=ALL",
                 "--user=65532:65532","--memory=512m","--pids-limit=128","--pull=never"):
        assert flag in cmd
    assert "-v" not in cmd and "--privileged" not in cmd
    with pytest.raises(runner.Rejected):
        runner.sandbox_command("dot-"+"a"*32,"python:latest")


def test_runner_startup_fails_closed_when_gvisor_runtime_is_missing(tmp_path,monkeypatch):
    socket_path=tmp_path/"runner.sock"
    monkeypatch.setenv("DOT_RUNNER_SOCKET",str(socket_path))
    monkeypatch.delenv("DOT_BROWSER_SESSION_ENABLED",raising=False)
    monkeypatch.delenv("DOT_DESKTOP_SESSION_ENABLED",raising=False)
    calls=[]
    def docker_info(argv,timeout):
        calls.append((argv,timeout))
        return b'{"runc":{}}'
    monkeypatch.setattr(runner.subprocess,"check_output",docker_info)
    with pytest.raises(RuntimeError,match="gVisor runsc runtime required"):
        runner.main()
    assert calls==[([ "docker","info","--format","{{json .Runtimes}}" ],15)]
    assert not socket_path.exists(),"the runner must not publish its IPC socket without gVisor"


@pytest.mark.parametrize("url",["http://example.com","https://localhost","https://example.com@evil.test",
                               "https://example.com:444","https://example.com/#fragment"])
def test_browser_rejects_unapproved_urls(url):
    with pytest.raises(runner.Rejected):
        runner.approved_url(url,{"example.com"})


def test_browser_rejects_private_dns(monkeypatch):
    monkeypatch.setattr(runner.socket,"getaddrinfo",lambda *a,**kw:[(2,1,6,"",("127.0.0.1",443))])
    with pytest.raises(runner.Rejected):
        runner.public_addresses("example.com")


def test_compute_disabled_without_socket(monkeypatch):
    monkeypatch.delenv("CHAT2API_DOT_COMPUTE_SOCKET",raising=False)
    assert compute_binding("code") is None



def test_compute_binding_cleanup_bypasses_only_provider_enable_gate(monkeypatch):
    import stat
    from types import SimpleNamespace

    monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET","/run/dot/runner.sock")
    monkeypatch.setenv("CHAT2API_DOT_COMPUTE_REVISION","rev-1")
    monkeypatch.setenv("CHAT2API_DOT_COMPUTE_PROVIDERS","")
    monkeypatch.setattr("app.dot_compute_v1.os.lstat",
                        lambda _:SimpleNamespace(st_mode=stat.S_IFSOCK))
    assert compute_binding("desktop_session") is None
    assert compute_binding("desktop_session",allow_cleanup=True)
    assert compute_binding("browser_session",allow_cleanup=True)
    assert compute_binding("code",allow_cleanup=True) is None
    assert compute_binding("browser",allow_cleanup=True) is None


def test_disabled_desktop_provider_still_allows_task_cleanup_only(tmp_path,monkeypatch):
    import asyncio
    import json
    import uuid
    from fastapi import HTTPException
    from app.dot_compute_v1 import execute_compute

    async def scenario():
        path=str(tmp_path/"runner.sock")
        seen=[]
        async def handle(reader,writer):
            seen.append(json.loads(await reader.readline()))
            writer.write(b'{"ok":true,"data":[{"text":"Desktop task state deleted"}],"frame":""}\n')
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        server=await asyncio.start_unix_server(handle,path=path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET",path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_REVISION","rev-1")
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_PROVIDERS","")
        try:
            task_id=str(uuid.uuid4())
            reply=await execute_compute({"user_id":"owner"},"desktop_session","delete_task_state",{},
                                        task_id=task_id,manual=True)
            assert json.loads(reply.body)["data"][0]["text"]=="Desktop task state deleted"
            assert seen[0]["tool"]=="delete_task_state"
            assert seen[0]["manual"] is True
            with pytest.raises(HTTPException) as error:
                await execute_compute({"user_id":"owner"},"desktop_session","observe",{},
                                      task_id=task_id,manual=True)
            assert error.value.status_code==503
        finally:
            server.close()
            await server.wait_closed()
    asyncio.run(scenario())


def test_compute_tool_allowlist():
    task={"provider":"code","steps":"[]","goal":"calculate","instructions":""}
    assert parse_plan('{"action":"tool","name":"code.run_python","arguments":{"code":"print(2+2)"}}',task)["name"]=="code.run_python"
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"browser.open_url","arguments":{"url":"https://example.com"}}',task)
    assert "browser.open_url" not in planner_messages(task)[0]["content"].split("Available tools and argument names: ")[-1]


def test_public_dns_rejects_multicast_and_mapped_private():
    for value in ("224.0.0.1","ff02::1","::ffff:127.0.0.1","169.254.169.254","100.64.0.1"):
        assert not runner.public_ip(value)


def test_cleanup_unverified_poison_runner(monkeypatch):
    monkeypatch.setattr(runner,"POISONED",False)
    monkeypatch.setattr(runner.subprocess,"run",lambda *a,**k:None)
    monkeypatch.setattr(runner.subprocess,"check_output",lambda *a,**k:b"still-running")
    with pytest.raises(RuntimeError):
        runner.ensure_removed("dot-"+"a"*32)
    assert runner.handle({}) == {"ok":False,"status":503}


def test_session_pipe_setup_failure_kills_process_and_removes_container(monkeypatch):
    events=[]
    class Stream:
        def __init__(self,name,fd):
            self.name=name
            self.fd=fd
            self.closed=False
        def fileno(self): return self.fd
        def close(self):
            self.closed=True
            events.append(self.name+"_closed")
    class Process:
        def __init__(self):
            self.stdin=Stream("stdin",10)
            self.stdout=Stream("stdout",11)
            self.killed=False
            self.waited=False
        def poll(self): return 0 if self.killed else None
        def kill(self):
            self.killed=True
            events.append("killed")
        def wait(self,timeout=None):
            self.waited=True
            events.append("waited")
            return 0
    process=Process()
    monkeypatch.setattr(runner.subprocess,"Popen",lambda *a,**k:process)
    def set_blocking(fd,blocking):
        events.append("blocking_"+str(fd))
        if fd==11:
            raise OSError("stdout pipe became unavailable")
    monkeypatch.setattr(runner.os,"set_blocking",set_blocking)
    monkeypatch.setattr(runner,"ensure_removed",lambda name:events.append("removed_"+name))
    name="dot-"+"a"*32
    with pytest.raises(OSError,match="stdout pipe"):
        runner.start_session_process(["docker","run",name],name)
    assert process.killed and process.waited
    assert process.stdin.closed and process.stdout.closed
    assert events.index("removed_"+name)>events.index("stdout_closed")


def test_one_shot_sandbox_removes_container_when_process_wait_fails(monkeypatch):
    events=[]
    class Stream:
        closed=False
        def fileno(self): return 10
        def close(self): self.closed=True; events.append("stdout_closed")
    class Process:
        def __init__(self): self.stdout=Stream(); self.killed=False
        def poll(self): return 0 if self.killed else None
        def kill(self): self.killed=True; events.append("killed")
        def wait(self,timeout=None):
            events.append("wait_failed")
            raise runner.subprocess.TimeoutExpired("docker",timeout)
    class Selector:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def register(self,*args): pass
        def select(self,*args): return []
    process=Process()
    monkeypatch.setattr(runner.subprocess,"Popen",lambda *a,**k:process)
    monkeypatch.setattr(runner.selectors,"DefaultSelector",Selector)
    name_holder=[]
    monkeypatch.setattr(runner.uuid,"uuid4",lambda:SimpleNamespace(hex="d"*32))
    monkeypatch.setattr(runner,"ensure_removed",lambda name:(name_holder.append(name),events.append("removed")))
    with pytest.raises(runner.subprocess.TimeoutExpired):
        runner.run_sandbox(b"print(1)", "example/image@sha256:"+"e"*64)
    assert process.killed and process.stdout.closed
    assert name_holder==["dot-"+"d"*32]
    assert events.index("removed")>events.index("stdout_closed")


def test_session_close_removes_container_even_when_pipe_close_fails(monkeypatch):
    events=[]
    class Stream:
        def __init__(self,name,fail=False): self.name=name; self.fail=fail; self.closed=False
        def close(self):
            self.closed=True
            events.append(self.name+"_closed")
            if self.fail: raise OSError("stdin close failed")
    class Process:
        def __init__(self):
            self.stdin=Stream("stdin",fail=True)
            self.stdout=Stream("stdout")
            self.killed=False
        def poll(self): return 0 if self.killed else None
        def kill(self): self.killed=True; events.append("killed")
        def wait(self,timeout=None): events.append("waited"); return 0
    owner="a"*64
    process=Process()
    session={"task":"b"*36,"name":"dot-"+"c"*32,"process":process}
    sessions={owner:session}
    monkeypatch.setattr(runner,"SESSIONS",sessions)
    monkeypatch.setattr(runner,"ensure_removed",lambda name:events.append("removed_"+name))
    with pytest.raises(OSError,match="stdin close"):
        runner.close_session(owner)
    assert owner not in sessions
    assert process.killed and process.stdout.closed
    assert events.index("removed_"+session["name"])>events.index("stdout_closed")


def test_session_reaper_releases_browser_and_desktop_capacity_under_pressure(monkeypatch):
    import threading

    now=10000.0
    monkeypatch.setattr(runner.time,"monotonic",lambda:now)
    browser={}
    desktop={}
    removed=[]
    class Stream:
        def __init__(self): self.closed=False
        def close(self): self.closed=True
    class Process:
        def __init__(self,exited=False):
            self.exited=exited
            self.killed=False
            self.waited=False
            self.stdin=Stream()
            self.stdout=Stream()
        def poll(self): return 0 if self.exited or self.killed else None
        def kill(self): self.killed=True
        def wait(self,timeout=None): self.waited=True; return 0
    for index in range(60):
        owner=f"{index+1:064x}"
        process=Process(exited=index%10==0)
        browser[owner]={"task":f"{index+1:036x}","name":"dot-"+f"{index+1:032x}",
            "process":process,"created":now-1,"last":now-runner.SESSION_IDLE-1}
    for index in range(60):
        owner=f"{index+1001:064x}"
        process=Process(exited=index%10==0)
        desktop[owner]={"task":f"{index+1001:036x}","name":"dot-"+f"{index+1001:032x}",
            "process":process,"created":now-runner.SESSION_LIFETIME-1,"last":now-1,
            "io_lock":threading.Lock(),"autosave":False}
    live_browser=Process()
    live_desktop=Process()
    browser["f"*64]={"task":"a"*36,"name":"dot-"+"f"*32,"process":live_browser,
        "created":now-1,"last":now-1}
    desktop["e"*64]={"task":"b"*36,"name":"dot-"+"e"*32,"process":live_desktop,
        "created":now-1,"last":now-1,"io_lock":threading.Lock(),"autosave":False}
    monkeypatch.setattr(runner,"SESSIONS",browser)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",desktop)
    monkeypatch.setattr(runner,"ensure_removed",lambda name:removed.append(name))

    runner.reap_sessions()

    assert list(browser)==["f"*64]
    assert list(desktop)==["e"*64]
    assert len(removed)==120
    assert len(browser)+len(desktop)==runner.MAX_SESSIONS
    assert live_browser.poll() is None and live_desktop.poll() is None


def test_compute_client_unix_protocol(tmp_path, monkeypatch):
    import asyncio
    import json
    from app.dot_compute_v1 import execute_compute

    async def scenario():
        path = str(tmp_path/"compute.sock")
        async def respond(reader,writer):
            body = json.loads(await reader.readline())
            assert body == {"provider":"code","tool":"run_python","arguments":{"code":"print(2+2)"}}
            writer.write(b'{"ok":true,"data":[{"output":"4"}]}\n')
            await writer.drain()
            writer.close()
        server = await asyncio.start_unix_server(respond,path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET",path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_REVISION","test")
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_PROVIDERS","code")
        async with server:
            assert compute_binding("browser") is None
            reply = await execute_compute({"user_id":"a"},"code","run_python",{"code":"print(2+2)"})
            assert json.loads(reply.body)["data"][0]["output"] == "4"
    asyncio.run(scenario())


def test_interactive_owner_scope_and_missing_session(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    with pytest.raises(runner.Rejected):
        runner.session_command("a"*64,"b"*36,"click",{"x":1,"y":2})
    runner.SESSIONS["a"*64]={"task":"c"*36}
    with pytest.raises(runner.Rejected,match="another browser"):
        runner.session_command("a"*64,"b"*36,"observe",{})
    with pytest.raises(runner.Rejected):
        runner.session_command("z"*64,"b"*36,"observe",{})


def test_desktop_missing_session_is_distinct_from_runner_rejection(monkeypatch):
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    with pytest.raises(runner.SessionMissing,match="session missing"):
        runner.desktop_command("a"*64,"b"*36,"disable_autosave",{},manual=True)


def test_interactive_tool_allowlist():
    task={"provider":"browser_session","steps":"[]","goal":"inspect","instructions":""}
    assert parse_plan('{"action":"tool","name":"browser_session.click","arguments":{"x":4,"y":5}}',task)["name"]=="browser_session.click"
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"code.run_python","arguments":{"code":"print(1)"}}',task)


def test_compute_client_preserves_confirmed_missing_session_status(tmp_path,monkeypatch):
    import asyncio
    import json
    from fastapi import HTTPException
    from app.dot_compute_v1 import execute_compute

    async def scenario():
        path=str(tmp_path/"compute.sock")
        async def respond(reader,writer):
            request=json.loads(await reader.readline())
            assert request["provider"]=="desktop_session"
            assert request["tool"]=="disable_autosave"
            writer.write(b'{"ok":false,"status":404}\n')
            await writer.drain()
            writer.close()
        server=await asyncio.start_unix_server(respond,path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET",path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_REVISION","test")
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_PROVIDERS","desktop_session")
        async with server:
            with pytest.raises(HTTPException) as error:
                await execute_compute({"user_id":"a"},"desktop_session","disable_autosave",{},
                    task_id="b"*36,manual=True)
            assert error.value.status_code==404
    asyncio.run(scenario())


def test_compute_client_supports_short_read_deadlines(tmp_path,monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from app.dot_compute_v1 import execute_compute

    async def scenario():
        path=str(tmp_path/"slow-runner.sock")
        accepted=asyncio.Event()
        disconnected=asyncio.Event()
        async def handle(reader,writer):
            accepted.set()
            try:
                await reader.readline()
                await reader.read()
            finally:
                disconnected.set()
                writer.close()
                await writer.wait_closed()
        server=await asyncio.start_unix_server(handle,path=path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET",path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_REVISION","test-revision")
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_PROVIDERS","code")
        try:
            pending=asyncio.create_task(execute_compute({"user_id":"a"},"code","run_python",
                {"code":"print(1)"},timeout_seconds=0.2))
            await asyncio.wait_for(accepted.wait(),timeout=1)
            with pytest.raises(HTTPException) as error:
                await pending
            assert error.value.status_code==504
            await asyncio.wait_for(disconnected.wait(),timeout=1)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_socket_disconnect_signals_cancel():
    left,right = runner.socket.socketpair()
    try:
        runner.check_client(left)
        right.close()
        with pytest.raises(runner.Cancelled):
            runner.check_client(left)
    finally:
        left.close()


def test_interactive_capacity_fails_before_fetch(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"SESSIONS",{"b"*64:{"task":"b"*36},"c"*64:{"task":"c"*36}})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"bounded_fetch",lambda *args:pytest.fail("fetch before admission"))
    with pytest.raises(runner.Rejected,match="capacity"):
        runner.session_command("a"*64,"d"*36,"navigate",{"url":"https://example.com"})


def test_resource_proxy_allowlist_and_dns_pinning(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_ALLOWED_HOSTS","example.com")
    monkeypatch.setattr(runner,"public_addresses",lambda host:["93.184.216.34"])
    captured={}
    class Response:
        status=200
        def __init__(self): self.sent=False
        def getheader(self,name,default=None):
            return {"Content-Encoding":"identity","Content-Length":"4","Content-Type":"text/html"}.get(name,default)
        def getheaders(self):
            return [("Content-Type","text/html"),("Set-Cookie","sid=abc; Path=/; Secure")]
        def read1(self,size):
            if self.sent: return b""
            self.sent=True
            return b"data"
    class Connection:
        def __init__(self,*a,**kw): pass
        def request(self,method,path,headers): captured.update({"method":method,"path":path,"headers":headers})
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setattr(runner,"PinnedHTTPS",Connection)
    budget={"count":0,"bytes":0}
    result=runner.fetch_resource("https://example.com/app.js","GET",
        {"accept":"text/javascript","cookie":"sid=abc","host":"evil.test"},budget)
    assert result["status"]==200 and result["cookies"]==["sid=abc; Path=/; Secure"]
    assert captured["path"]=="/app.js" and captured["headers"]["cookie"]=="sid=abc"
    assert "host" not in captured["headers"] and budget=={"count":1,"bytes":4}
    with pytest.raises(runner.Rejected):
        runner.fetch_resource("https://127.0.0.1/admin","GET",{},budget)
    with pytest.raises(runner.Rejected):
        runner.fetch_resource("https://example.com/login","POST",{},budget)


def test_resource_proxy_limits(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_ALLOWED_HOSTS","example.com")
    monkeypatch.setattr(runner,"public_addresses",lambda host:["93.184.216.34"])
    with pytest.raises(runner.Rejected):
        runner.fetch_resource("https://example.com/a","GET",{},{"count":48,"bytes":0})
    with pytest.raises(runner.Rejected):
        runner.fetch_resource("https://example.com/a","GET",{},{"count":0,"bytes":8*1024*1024})


def test_runner_restart_reaps_large_orphan_container_set_before_admission(monkeypatch):
    names=[f"dot-{index:032x}" for index in range(96)]
    removed=[]
    monkeypatch.setattr(runner.subprocess,"check_output",lambda *args,**kwargs:("\n".join(names)).encode())
    monkeypatch.setattr(runner.rootfs_lifecycle,"inspect_desktop_container",lambda name:None)
    monkeypatch.setattr(runner,"ensure_removed",lambda name:removed.append(name))
    assert runner.cleanup_orphaned_containers()==96
    assert removed==names


def test_runner_restart_fails_closed_on_unexpected_labeled_container(monkeypatch):
    removed=[]
    monkeypatch.setattr(runner.subprocess,"check_output",lambda *args,**kwargs:b"dot-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\nunknown-container\n")
    monkeypatch.setattr(runner.rootfs_lifecycle,"inspect_desktop_container",lambda name:None)
    monkeypatch.setattr(runner,"ensure_removed",lambda name:removed.append(name))
    with pytest.raises(RuntimeError,match="Unexpected labeled container"):
        runner.cleanup_orphaned_containers()
    assert removed==["dot-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]


def test_browser_profile_clear_never_closes_a_live_task_session(monkeypatch):
    import time
    import uuid

    owner="a"*64
    task=str(uuid.uuid4())
    class LiveProcess:
        def poll(self):
            return None
    session={"task":task,"name":"dot-"+uuid.uuid4().hex,"process":LiveProcess(),
             "last":time.monotonic(),"created":time.monotonic()}
    calls=[]
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"clear_browser_profile",lambda account:calls.append(account))
    runner.SESSIONS[owner]=session
    try:
        with pytest.raises(runner.Rejected,match="Stop the active browser task"):
            runner.session_command(owner,task,"clear_profile",{})
        assert runner.SESSIONS[owner] is session
        assert calls==[]
        runner.SESSIONS.pop(owner,None)
        result=runner.session_command(owner,task,"clear_profile",{})
        assert result["ok"] is True
        assert calls==[owner]
    finally:
        runner.SESSIONS.pop(owner,None)


def test_browser_profile_encrypted_roundtrip_and_clear(tmp_path,monkeypatch):
    state_dir=tmp_path/"profiles"; state_dir.mkdir(mode=0o700); state_dir.chmod(0o700)
    key_file=tmp_path/"key.bin"; key_file.write_bytes(b"k"*32); key_file.chmod(0o600)
    monkeypatch.setenv("DOT_BROWSER_STATE_DIR",str(state_dir))
    monkeypatch.setenv("DOT_BROWSER_STATE_KEY_FILE",str(key_file))
    owner="a"*64
    state={"cookies":[{"name":"session","value":"private-token"}],
           "origins":[{"origin":"https://example.com","localStorage":[{"name":"auth","value":"secret"}]}]}
    runner.save_browser_profile(owner,state)
    encrypted=(state_dir/(owner+".bin")).read_bytes()
    assert b"private-token" not in encrypted and b"secret" not in encrypted
    assert runner.load_browser_profile(owner)==state
    shutil.copyfile(state_dir/(owner+".bin"),state_dir/("b"*64+".bin"))
    (state_dir/("b"*64+".bin")).chmod(0o600)
    with pytest.raises(runner.Rejected,match="authentication"):
        runner.load_browser_profile("b"*64)
    runner.clear_browser_profile(owner)
    assert runner.load_browser_profile(owner) is None


def test_browser_profile_rejects_tamper_and_unsafe_key(tmp_path,monkeypatch):
    state_dir=tmp_path/"profiles"; state_dir.mkdir(mode=0o700); state_dir.chmod(0o700)
    key_file=tmp_path/"key.bin"; key_file.write_bytes(b"k"*32); key_file.chmod(0o600)
    monkeypatch.setenv("DOT_BROWSER_STATE_DIR",str(state_dir))
    monkeypatch.setenv("DOT_BROWSER_STATE_KEY_FILE",str(key_file))
    owner="c"*64
    runner.save_browser_profile(owner,{"cookies":[],"origins":[]})
    path=state_dir/(owner+".bin")
    data=bytearray(path.read_bytes()); data[-1]^=1; path.write_bytes(data); path.chmod(0o600)
    with pytest.raises(runner.Rejected,match="authentication"):
        runner.load_browser_profile(owner)
    key_file.chmod(0o644)
    with pytest.raises(runner.Rejected,match="permissions"):
        runner.load_browser_profile(owner)


def test_manual_takeover_lease_and_stale_plan(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="test",model="default",provider="browser_session",idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",task["id"])
    paused=store.control("a",task["id"],"pause")
    with pytest.raises(KeyError):
        store.manual_claim("b",task["id"],paused["updated"],"navigate")
    with pytest.raises(ValueError):
        store.manual_claim("a",task["id"],paused["updated"]-1,"navigate")
    claimed=store.manual_claim("a",task["id"],paused["updated"],"navigate")
    with pytest.raises(ValueError):
        store.control("a",task["id"],"resume")
    with pytest.raises(ValueError):
        store.manual_claim("a",task["id"],claimed["updated"],"observe")
    assert store.due()==[]
    other=store.create("b",DotGoal(goal="test2",model="default",idempotency_key=uuid.uuid4()))
    store.schedule("b",other["id"])
    with pytest.raises(ValueError,match="capacity"):
        store.claim("b",other["id"],scheduled=True)
    done=store.manual_finish(claimed,evidence={"data":[{"text":"user page"}]})
    assert done["status"]=="paused" and done["phase"]=="model" and done["pending_call"]==""
    assert "user page" in done["manual_context"]
    assert store.frame("b",task["id"])==""
    assert store.frame("a",task["id"],claimed["updated"])==""
    with pytest.raises(ValueError):
        store.manual_finish(claimed)
    store.control("a",task["id"],"resume")
    assert store.claim("a",task["id"],scheduled=True)["phase"]=="model"


def test_manual_action_bounds():
    from app.dot_v1 import browser_arguments
    browser_arguments("click",{"x":799,"y":449})
    browser_arguments("press_key",{"key":"Tab"})
    for action,args in [("click",{"x":800,"y":0}),("click",{"x":True,"y":1}),
                        ("press_key",{"key":"Control+L"}),("observe",{"extra":1})]:
        with pytest.raises(ValueError):
            browser_arguments(action,args)


def test_browser_post_requires_one_time_manual_grant(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_ALLOWED_HOSTS","example.com")
    monkeypatch.setattr(runner,"public_addresses",lambda host:["93.184.216.34"])
    captured={}
    class Response:
        status=302
        def getheader(self,name,default=None): return default
        def getheaders(self): return [("Location","https://example.com/home")]
        def read1(self,size): return b""
    class Connection:
        def __init__(self,*a,**kw): pass
        def request(self,method,path,body=None,headers=None):
            captured.update(method=method,path=path,body=body,headers=headers)
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setattr(runner,"PinnedHTTPS",Connection)
    headers={"content-type":"application/x-www-form-urlencoded","origin":"https://example.com","referer":"https://example.com/login"}
    with pytest.raises(runner.Rejected):
        runner.fetch_resource("https://example.com/login","POST",headers,{"count":0,"bytes":0},body=b"user=a")
    result=runner.fetch_resource("https://example.com/login","POST",headers,{"count":0,"bytes":0},
                                 allow_post=True,body=b"user=a&password=secret")
    assert result["status"]==302
    assert captured["method"]=="POST" and captured["body"]==b"user=a&password=secret"


def test_login_grant_is_manual_only_and_one_shot(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","1")
    owner="a"*64; task="b"*36
    session={"task":task,"current_host":"example.com"}
    monkeypatch.setattr(runner,"SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    with pytest.raises(runner.Rejected):
        runner.session_command(owner,task,"grant_login",{},manual=False)
    result=runner.session_command(owner,task,"grant_login",{},manual=True)
    assert result["ok"] is True and session["write_grant_host"]=="example.com"
    assert session["write_grant_until"]>runner.time.monotonic()


def test_execute_compute_cancel_acknowledgement(tmp_path,monkeypatch):
    import asyncio
    from app import dot_compute_v1 as compute

    async def scenario(cleanup_ok):
        path=str(tmp_path/("runner-ok.sock" if cleanup_ok else "runner-fail.sock"))
        connected=asyncio.Event()
        async def handler(reader,writer):
            await reader.readline()
            connected.set()
            await reader.readline()
            writer.write((json.dumps({"ok":False,"status":409,"cancelled":True,
                                      "cleanup_confirmed":cleanup_ok})+"\n").encode())
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        server=await asyncio.start_unix_server(handler,path=path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET",path)
        monkeypatch.setattr(compute,"compute_binding",lambda provider, *, allow_cleanup=False:True)
        task=asyncio.create_task(compute.execute_compute({"user_id":"test"},"browser","open_url",{"url":"https://example.com"}))
        await connected.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError) as error:
            await task
        assert error.value.cleanup_confirmed is cleanup_ok
        server.close()
        await server.wait_closed()
    asyncio.run(scenario(True))
    asyncio.run(scenario(False))


def test_browser_action_restart_recovery_never_replays(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    body=DotGoal(goal="browser task",model="default",provider="browser_session",idempotency_key=uuid.uuid4())
    task=store.create("a",body,"binding")
    store.schedule("a",task["id"])
    first=store.claim("a",task["id"],scheduled=True)
    store.checkpoint(first,phase="tool",pending_call='{"action":"tool","name":"browser_session.navigate","arguments":{"url":"https://example.com"}}')
    running=store.claim("a",task["id"],scheduled=True)
    assert running["status"]=="running" and running["phase"]=="tool"
    recovered=store.recover_after_restart()
    assert recovered["browser_actions"]==1
    current=store.list("a")[0]
    assert current["status"]=="interrupted"
    assert "not replayed" in current["error"]
    with pytest.raises(ValueError):
        store.claim("a",task["id"],scheduled=True)

    second=store.create("b",body.model_copy(update={"idempotency_key":uuid.uuid4()}),"binding")
    store.schedule("b",second["id"])
    paused=store.control("b",second["id"],"pause")
    manual=store.manual_claim("b",second["id"],paused["updated"],"observe")
    assert manual["status"]=="manual"
    recovered=store.recover_after_restart()
    assert recovered["manual_actions"]==1
    assert store.list("b")[0]["status"]=="interrupted"
    assert store.due()==[]


def test_live_frame_refresh_is_leased_rate_limited_and_read_only(tmp_path,monkeypatch):
    import uuid
    import app.dot_v1 as dot
    store=dot.DotStore(tmp_path)
    task=store.create("a",dot.DotGoal(goal="browser",model="default",provider="browser_session",
                                      idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",task["id"])
    paused=store.control("a",task["id"],"pause")
    frame_task=store.frame_refresh_claim("a",task["id"],paused["updated"])
    assert frame_task["status"]=="manual" and frame_task["request_id"].startswith("frame_")
    with pytest.raises(ValueError):
        store.manual_claim("a",task["id"],frame_task["updated"],"observe")
    done=store.frame_refresh_finish(frame_task,frame="ZmFrZQ==")
    assert done["status"]=="paused" and done["browser_frame"]=="ZmFrZQ=="
    with pytest.raises(ValueError,match="rate limited"):
        store.frame_refresh_claim("a",task["id"],done["updated"])
    now=[dot.time.time()+2]
    monkeypatch.setattr(dot.time,"time",lambda:now[0])
    second=store.frame_refresh_claim("a",task["id"],done["updated"])
    interrupted=store.frame_refresh_finish(second,error="runner disconnected")
    assert interrupted["status"]=="interrupted" and not interrupted["browser_frame"]


def test_frame_refresh_without_new_frame_never_relabels_old_frame(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="browser",model="default",provider="browser_session",
                                 idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",task["id"])
    paused=store.control("a",task["id"],"pause")
    claimed=store.manual_claim("a",task["id"],paused["updated"],"observe")
    done=store.manual_finish(claimed,frame="ZmFrZQ==")
    refreshing=store.frame_refresh_claim("a",task["id"],done["updated"])
    fresh=store.frame_refresh_finish(refreshing)
    assert fresh["status"]=="paused" and not fresh["browser_frame"]
    assert not store.frame("a",task["id"],fresh["updated"])


def test_frame_stream_heartbeat_extends_lease_and_obeys_admin_disable(tmp_path):
    import uuid
    import pytest
    import app.dot_v1 as dot

    store = dot.DotStore(tmp_path)
    owner = "frame-stream-owner"
    task = store.create(owner, dot.DotGoal(
        goal="browser", model="default", provider="browser_session",
        idempotency_key=uuid.uuid4(),
    ), "binding")
    store.schedule(owner, task["id"])
    paused = store.control(owner, task["id"], "pause")
    frame_task = store.frame_refresh_claim(owner, task["id"], paused["updated"])
    original_lease = frame_task["lease_until"]
    store.frame_refresh_heartbeat(frame_task)
    with store.tx() as db:
        renewed = db.execute("SELECT lease_until FROM dot_tasks WHERE owner=? AND id=?",
                              (owner, task["id"])).fetchone()["lease_until"]
    assert renewed > original_lease

    store.admin_set_policy(store._owner_hash(owner), {
        "enabled": False, "max_active_tasks": 1, "max_daily_tasks": 10,
        "max_daily_tool_calls": 10, "max_browser_actions_per_task": 5,
        "require_approval_for_compute": False,
    })
    with pytest.raises(ValueError, match="stopped|disabled"):
        store.frame_refresh_heartbeat(frame_task)
    stopped = store.frame_refresh_finish(frame_task, frame="ZmFrZQ==")
    assert stopped["status"] == "cancelled"


def test_dot_browser_preview_targets_ten_frames_per_second():
    from app.dot_v1 import DOT_FRAME_INTERVAL_SECONDS

    assert DOT_FRAME_INTERVAL_SECONDS == 0.1


def test_frame_preview_is_duration_bounded_and_charged_to_daily_tool_quota(tmp_path):
    import time
    import uuid
    import pytest
    import app.dot_v1 as dot

    store=dot.DotStore(tmp_path)
    owner="frame-quota-owner"
    task=store.create(owner,dot.DotGoal(
        goal="Inspect a page",model="default",provider="browser_session",
        idempotency_key=uuid.uuid4()),"binding")
    owner_hash=store._owner_hash(owner)
    store.admin_set_policy(owner_hash,{
        "enabled":True,"max_active_tasks":1,"max_daily_tasks":10,
        "max_daily_tool_calls":1,"max_browser_actions_per_task":5,
        "require_approval_for_compute":False,
    })
    store.schedule(owner,task["id"],0,86400)
    paused=store.control(owner,task["id"],"pause")
    frame_task=store.frame_refresh_claim(owner,task["id"],paused["updated"])

    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET frame_last_quota_at=? WHERE owner=? AND id=?",
                   (time.time()-31,owner,task["id"]))
    store.frame_refresh_heartbeat(frame_task)
    with store.tx() as db:
        used=db.execute("SELECT tool_calls FROM dot_daily_usage WHERE owner=?",
                        (owner,)).fetchone()["tool_calls"]
        db.execute("UPDATE dot_tasks SET frame_last_quota_at=? WHERE owner=? AND id=?",
                   (time.time()-31,owner,task["id"]))
    assert used==1
    with pytest.raises(ValueError,match="daily Dot tool-call quota"):
        store.frame_refresh_heartbeat(frame_task)

    with store.tx() as db:
        db.execute("UPDATE dot_tasks SET frame_stream_started=? WHERE owner=? AND id=?",
                   (time.time()-1801,owner,task["id"]))
    with pytest.raises(ValueError,match="duration limit"):
        store.frame_refresh_heartbeat(frame_task)


def test_task_bound_browser_checkpoint_encrypted_and_revoked(tmp_path, monkeypatch):
    state_dir=tmp_path/"profiles"
    state_dir.mkdir(mode=0o700)
    key=tmp_path/"key.bin"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_BROWSER_STATE_DIR",str(state_dir))
    monkeypatch.setenv("DOT_BROWSER_STATE_KEY_FILE",str(key))
    owner,task="a"*64,"b"*36
    state={"cookies":[],"origins":[]}
    checkpoint=runner.add_browser_checkpoint(state,task,"https://example.com/dashboard",{"example.com"})
    runner.save_browser_profile(owner,checkpoint)
    url,profile=runner.browser_checkpoint(owner,task,{"example.com"})
    assert url=="https://example.com/dashboard" and profile==state
    assert b"dashboard" not in (state_dir/(owner+".bin")).read_bytes()
    for other,allow in [("c"*36,{"example.com"}),(task,{"other.test"})]:
        with pytest.raises(runner.Rejected):
            runner.browser_checkpoint(owner,other,allow)
    for unsafe in ["https://example.com/?token=secret","https://example.com/#secret","https://example.com@evil.test/"]:
        assert "dot_checkpoint_v1" not in runner.add_browser_checkpoint(state,task,unsafe,{"example.com"})
    runner.clear_browser_profile(owner)
    with pytest.raises(runner.Rejected):
        runner.browser_checkpoint(owner,task,{"example.com"})


def test_delete_browser_task_closes_only_matching_session_and_preserves_profile(tmp_path,monkeypatch):
    state_dir=tmp_path/"profiles"
    state_dir.mkdir(mode=0o700)
    key=tmp_path/"browser-key"
    key.write_bytes(b"b"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_BROWSER_STATE_DIR",str(state_dir))
    monkeypatch.setenv("DOT_BROWSER_STATE_KEY_FILE",str(key))
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","0")
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    owner,task,other="a"*64,"b"*36,"c"*36
    runner.save_browser_profile(owner,runner.add_browser_checkpoint(
        {"cookies":[{"name":"session","value":"keep"}],"origins":[{"origin":"https://example.com","localStorage":[]} ]},
        task,"https://example.com/dashboard",{"example.com"}))
    sessions={owner:{"task":task}}
    monkeypatch.setattr(runner,"SESSIONS",sessions)
    closed=[]
    def close_session(user):
        closed.append(user)
        sessions.pop(user,None)
    monkeypatch.setattr(runner,"close_session",close_session)
    result=runner.session_command(owner,task,"delete_task_session",{},manual=True)
    assert result["ok"] is True
    assert closed==[owner]
    preserved=runner.load_browser_profile(owner)
    assert preserved["cookies"]==[{"name":"session","value":"keep"}]
    assert preserved["origins"]==[{"origin":"https://example.com","localStorage":[]}]
    assert "dot_checkpoint_v1" not in preserved

    runner.save_browser_profile(owner,runner.add_browser_checkpoint(
        {"cookies":[{"name":"other","value":"keep"}],"origins":[]},
        other,"https://example.com/other",{"example.com"}))
    sessions[owner]={"task":other}
    closed.clear()
    runner.session_command(owner,task,"delete_task_session",{},manual=True)
    assert closed==[]
    assert sessions[owner]["task"]==other
    assert runner.load_browser_profile(owner)["dot_checkpoint_v1"]["task"]==other


def test_delete_browser_task_without_profile_storage_is_idempotent(monkeypatch):
    monkeypatch.delenv("DOT_BROWSER_STATE_DIR",raising=False)
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","0")
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    result=runner.session_command("e"*64,"f"*36,"delete_task_session",{},manual=True)
    assert result["ok"] is True


def test_delete_browser_task_without_profile_file_does_not_require_key(tmp_path,monkeypatch):
    state_dir=tmp_path/"profiles"
    state_dir.mkdir(mode=0o700)
    monkeypatch.setenv("DOT_BROWSER_STATE_DIR",str(state_dir))
    monkeypatch.delenv("DOT_BROWSER_STATE_KEY_FILE",raising=False)
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","0")
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    result=runner.session_command("1"*64,"2"*36,"delete_task_session",{},manual=True)
    assert result["ok"] is True


def test_browser_restore_is_manual_and_never_closes_another_task(monkeypatch):
    monkeypatch.setenv("DOT_BROWSER_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_BROWSER_ALLOWED_HOSTS","example.com")
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    owner,task="a"*64,"b"*36
    monkeypatch.setattr(runner,"SESSIONS",{owner:{"task":"c"*36}})
    monkeypatch.setattr(runner,"close_session",lambda *args:pytest.fail("unrelated task was closed"))
    monkeypatch.setattr(runner,"load_browser_profile",lambda *args:pytest.fail("unauthorized profile read"))
    with pytest.raises(runner.Rejected,match="manual"):
        runner.session_command(owner,task,"restore",{})
    with pytest.raises(runner.Rejected,match="another browser"):
        runner.session_command(owner,task,"restore",{},manual=True)
    with pytest.raises(runner.Rejected):
        runner.session_command(owner,task,"navigate",{"url":"https://evil.test/"})


def test_interrupted_browser_restore_replans_without_replaying_stale_action(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore,browser_arguments
    store=DotStore(tmp_path)
    body=DotGoal(goal="browser task",model="default",provider="browser_session",idempotency_key=uuid.uuid4())
    task=store.create("a",body,"binding")
    store.schedule("a",task["id"])
    first=store.claim("a",task["id"],scheduled=True)
    store.checkpoint(first,phase="tool",pending_call='{"action":"tool","name":"browser_session.click","arguments":{"x":1,"y":2}}')
    store.claim("a",task["id"],scheduled=True)
    store.recover_after_restart()
    current=store.list("a")[0]
    assert current["status"]=="interrupted"
    with pytest.raises(ValueError):
        store.manual_claim("a",task["id"],current["updated"],"click")
    with pytest.raises(KeyError):
        store.manual_claim("b",task["id"],current["updated"],"restore")
    browser_arguments("restore",{})
    claim=store.manual_claim("a",task["id"],current["updated"],"restore")
    assert claim["status"]=="manual" and claim["browser_frame"]==""
    restored=store.manual_finish(claim,evidence={"data":[{"restored_checkpoint":True}]})
    assert restored["status"]=="paused" and restored["phase"]=="model" and restored["pending_call"]==""
    store.control("a",task["id"],"resume")
    assert store.claim("a",task["id"],scheduled=True)["phase"]=="model"
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"browser_session.restore","arguments":{}}',
                   {"provider":"browser_session","steps":"[]","goal":"inspect","instructions":""})


def test_desktop_runner_requires_opt_in_owner_and_manual_input(monkeypatch):
    owner,task="a"*64,"b"*36
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.delenv("DOT_DESKTOP_SESSION_ENABLED",raising=False)
    with pytest.raises(runner.Rejected,match="disabled"):
        runner.desktop_command(owner,task,"start",{})
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    for tool,args in [("click",{"x":1,"y":1}),("type_text",{"text":"hello"}),("open_app",{"app":"sh"}),
                      ("navigate",{"url":"https://example.com"}),("press_key",{"key":"Ctrl+Alt+Delete"})]:
        with pytest.raises(runner.Rejected):
            runner.desktop_command(owner,task,tool,args)
    runner.DESKTOP_SESSIONS[owner]={"task":"c"*36}
    with pytest.raises(runner.Rejected,match="another desktop"):
        runner.desktop_command(owner,task,"close",{},manual=True)
    with pytest.raises(runner.Rejected,match="another desktop"):
        runner.desktop_command(owner,task,"start",{},manual=True)
    runner.desktop_arguments("click",{"x":799,"y":449},manual=True)
    runner.desktop_arguments("open_app",{"app":"editor"})
    with pytest.raises(runner.Rejected):
        runner.desktop_arguments("click",{"x":800,"y":0},manual=True)


def test_offline_desktop_planner_and_user_lease(tmp_path):
    import uuid
    from app.dot_v1 import DotGoal,DotStore
    selection={"provider":"desktop_session","steps":"[]","goal":"open editor","instructions":""}
    assert parse_plan('{"action":"tool","name":"desktop_session.start","arguments":{}}',selection)["name"]=="desktop_session.start"
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"desktop_session.type_text","arguments":{"text":"hello"}}',selection)
    store=DotStore(tmp_path)
    task=store.create("a",DotGoal(goal="desktop",model="default",provider="desktop_session",
                                  idempotency_key=uuid.uuid4()),"binding")
    store.schedule("a",task["id"])
    paused=store.control("a",task["id"],"pause")
    with pytest.raises(ValueError):
        store.manual_claim("a",task["id"],paused["updated"],"grant_login")
    with pytest.raises(KeyError):
        store.manual_claim("b",task["id"],paused["updated"],"start")
    claimed=store.manual_claim("a",task["id"],paused["updated"],"start")
    assert claimed["provider"]=="desktop_session"
    finished=store.manual_finish(claimed,frame="ZmFrZQ==")
    assert finished["status"]=="paused" and finished["browser_frame"]
    preview=store.frame_refresh_claim("a",task["id"],finished["updated"])
    assert preview["status"]=="manual"
    store.frame_refresh_finish(preview,frame="ZmFrZQ==")


def test_desktop_workspace_encrypted_task_isolated_and_bounded(tmp_path, monkeypatch):
    import base64
    directory=tmp_path/"desktop"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"w"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="a"*64,"b"*36
    files=[{"name":"note.txt","data":base64.b64encode(b"private desktop contents").decode()}]
    assert runner.desktop_checkpoint(owner,task,files=files)==files
    target=directory/("desktop-"+owner+"-"+task+".bin")
    assert b"note.txt" not in target.read_bytes()
    assert runner.desktop_checkpoint(owner,task)==files
    for other,other_task in [("c"*64,task),(owner,"d"*36)]:
        with pytest.raises(runner.Rejected):
            runner.desktop_checkpoint(other,other_task)
    for invalid in ["../bad","/etc/passwd","a/../b","a/b","a\\\\b","\x00bad"]:
        with pytest.raises(runner.Rejected):
            runner.desktop_checkpoint(owner,task,files=[{"name":invalid,"data":""}])
    with pytest.raises(runner.Rejected):
        runner.desktop_checkpoint(owner,task,files=[{"name":"too-big","data":"A"*(4*((runner.MAX_DESKTOP_WORKSPACE+2)//3)+1)}])
    for unsafe_home_path in (".profile",".bashrc",".config/settings"," .ssh/key"," .local/share/keyrings/key"):
        with pytest.raises(runner.Rejected):
            runner.desktop_checkpoint(owner,task,files=[{"name":unsafe_home_path.strip(),"data":""}])
    assert runner.desktop_checkpoint(owner,task)==files
    with pytest.raises(runner.Rejected):
        runner.desktop_checkpoint(owner,"d"*36,clear=True)
    runner.desktop_checkpoint(owner,task,clear=True)
    assert not target.exists()


def test_deleted_desktop_task_state_clear_is_idempotent_and_works_after_feature_disable(tmp_path,monkeypatch):
    directory=tmp_path/"desktop"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"w"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="a"*64,"b"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    runner.desktop_checkpoint(owner,task,files=[])
    assert target.exists()
    # Turning off future persistence must not prevent deletion of old state.
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","0")
    assert runner.desktop_checkpoint(owner,task,clear=True,retire=True,allow_missing=True)==[]
    assert not target.exists()
    assert runner.desktop_task_retired(owner,task)
    assert runner.desktop_checkpoint(owner,task,clear=True,retire=True,allow_missing=True)==[]

    # With no persistence directory configured, task deletion is a safe no-op.
    monkeypatch.delenv("DOT_DESKTOP_STATE_DIR")
    monkeypatch.delenv("DOT_DESKTOP_STATE_KEY_FILE")
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","0")
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    result=runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
    assert result["ok"] is True
    assert result["data"][0]["text"]=="Desktop task state deleted"


def test_corrupt_task_checkpoint_can_be_deleted_without_decrypting(tmp_path,monkeypatch):
    directory=tmp_path/"desktop"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"z"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","0")
    owner,task="e"*64,"f"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    runner.desktop_checkpoint(owner,task,files=[{"name":"notes.txt","data":"aGVsbG8="}])
    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)

    # Restore must fail closed; explicit task deletion can still remove only
    # the exact task-scoped, owner-private corrupted blob.
    with pytest.raises(runner.Rejected,match="authentication failed"):
        runner.desktop_checkpoint(owner,task)
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    result=runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
    assert result["ok"] is True
    assert not target.exists()
    assert runner.desktop_task_retired(owner,task)


def test_corrupt_checkpoint_with_unsafe_permissions_is_not_deleted(tmp_path,monkeypatch):
    directory=tmp_path/"desktop"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"z"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="9"*64,"8"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    runner.desktop_checkpoint(owner,task,files=[])
    target.write_bytes(b"damaged")
    target.chmod(0o640)
    with pytest.raises(runner.Rejected,match="Unsafe desktop checkpoint"):
        runner.desktop_checkpoint(owner,task,clear=True)
    assert target.exists()



def test_desktop_checkpoint_recovers_previous_committed_generation_when_latest_is_corrupt(tmp_path,monkeypatch):
    import base64
    directory=tmp_path/"desktop-backup"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"b"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="1"*64,"2"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    first_files=[{"name":"notes.txt","data":base64.b64encode(b"first committed notes").decode()}]
    second_files=[{"name":"notes.txt","data":base64.b64encode(b"second committed notes").decode()}]
    first_environment={"apps":["editor"],"config":[],"display":{"width":800,"height":450},
                       "windows":[],"active_app":""}
    second_environment={"apps":["files"],"config":[],"display":{"width":800,"height":450},
                        "windows":[],"active_app":""}

    runner.desktop_checkpoint(owner,task,files=first_files,environment=first_environment,
                              image_digest="registry.example/desktop@sha256:"+"a"*64)
    runner.desktop_checkpoint(owner,task,files=second_files,environment=second_environment,
                              image_digest="registry.example/desktop@sha256:"+"a"*64)
    assert target.exists() and backup.exists()
    current=runner.desktop_checkpoint(owner,task,include_environment=True)
    assert current["files"]==second_files
    assert current["environment"]==second_environment

    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)
    recovered=runner.desktop_checkpoint(owner,task,include_environment=True)
    assert recovered["files"]==first_files
    assert recovered["environment"]==first_environment
    assert recovered["_recovered_from_backup"] is True
    assert recovered["_recovery_head_repaired"] is True
    assert target.read_bytes()==backup.read_bytes(), (
        "the authenticated previous generation must atomically heal the corrupt head"
    )
    repaired=runner.desktop_checkpoint(owner,task,include_environment=True)
    assert repaired["files"]==first_files
    assert repaired.get("_recovered_from_backup") is not True
    assert backup.exists(), "repair must retain the previous authenticated generation"

    # A new explicit save replaces the repaired head while preserving the last
    # authenticated generation. A later damaged head still falls back safely.
    third_files=[{"name":"notes.txt","data":base64.b64encode(b"third committed notes").decode()}]
    runner.desktop_checkpoint(owner,task,files=third_files,environment=second_environment,
                              image_digest="registry.example/desktop@sha256:"+"a"*64)
    assert runner.desktop_checkpoint(owner,task)==third_files
    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)
    assert runner.desktop_checkpoint(owner,task)==first_files


def test_desktop_checkpoint_delete_removes_both_corrupt_generations(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-backup-delete"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"d"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","0")
    owner,task="3"*64,"4"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    runner.desktop_checkpoint(owner,task,files=[])
    runner.desktop_checkpoint(owner,task,files=[{"name":"next.txt","data":"bmV4dA=="}])
    assert target.exists() and backup.exists()
    for path in (target,backup):
        damaged=bytearray(path.read_bytes())
        damaged[-1]^=0x01
        path.write_bytes(damaged)
        path.chmod(0o600)
    with pytest.raises(runner.CheckpointCorrupt,match="no valid recovery generation"):
        runner.desktop_checkpoint(owner,task)
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    result=runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
    assert result["ok"] is True
    assert not target.exists() and not backup.exists()
    assert runner.desktop_task_retired(owner,task)



def test_desktop_checkpoint_update_at_global_task_limit_keeps_authenticated_backup(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-global-backup-limit"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"g"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="9"*64,"a"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    runner.desktop_checkpoint(owner,task,files=[{"name":"state.txt","data":"b2xk"}])
    runner.desktop_checkpoint(owner,task,files=[{"name":"state.txt","data":"c2Vjb25k"}])
    assert target.exists() and backup.exists()

    for index in range(255):
        other_owner=f"{index+1:064x}"
        other_task=f"{index+1:036x}"
        other=directory/f"desktop-{other_owner}-{other_task}.bin"
        other.write_bytes(b"x")
        other.chmod(0o600)
    assert len(list(directory.glob("desktop-*.bin"))) == 256
    assert len(list(directory.glob("desktop-*.bin.prev"))) == 1

    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)
    replacement=[{"name":"state.txt","data":"dGhpcmQ="}]
    runner.desktop_checkpoint(owner,task,files=replacement)
    assert runner.desktop_checkpoint(owner,task)==replacement
    # The previous authenticated generation remains available even though the
    # global task limit is full and the current head had to be replaced.
    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)
    assert runner.desktop_checkpoint(owner,task)==[{"name":"state.txt","data":"b2xk"}]

def test_desktop_checkpoint_backup_rejects_symlink_without_following_or_deleting_target(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-backup-symlink"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"s"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="5"*64,"6"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    sentinel=tmp_path/"outside-checkpoint"
    sentinel.write_bytes(b"outside file must never be read or deleted")
    runner.desktop_checkpoint(owner,task,files=[])
    runner.desktop_checkpoint(owner,task,files=[{"name":"latest.txt","data":"bGF0ZXN0"}])
    assert target.exists() and backup.exists()
    backup.unlink()
    backup.symlink_to(sentinel)

    with pytest.raises(runner.Rejected,match="Unsafe desktop checkpoint"):
        runner.desktop_checkpoint(owner,task,include_environment=True)
    with pytest.raises(runner.Rejected,match="Unsafe desktop checkpoint"):
        runner.desktop_checkpoint(owner,task,clear=True)
    assert target.exists()
    assert backup.is_symlink()
    assert sentinel.read_bytes()==b"outside file must never be read or deleted"


def test_desktop_checkpoint_save_and_task_cleanup_ignore_corrupt_unscoped_legacy_blob(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-corrupt-legacy"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"l"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="7"*64,"8"*36
    legacy=directory/("desktop-"+owner+".bin")
    target=directory/("desktop-"+owner+"-"+task+".bin")
    legacy.write_bytes(b"damaged legacy state")
    legacy.chmod(0o600)
    files=[{"name":"new-task.txt","data":"bmV3IHRhc2s="}]

    runner.desktop_checkpoint(owner,task,files=files)
    assert target.exists()
    assert legacy.read_bytes()==b"damaged legacy state"
    assert runner.desktop_checkpoint(owner,task)==files

    # The task-scoped checkpoint can be deleted, but the unbound legacy file
    # is retained because its task identity cannot be authenticated.
    runner.desktop_checkpoint(owner,task,clear=True)
    assert not target.exists()
    assert legacy.exists()
    assert legacy.read_bytes()==b"damaged legacy state"

def test_deleted_desktop_task_state_can_be_removed_after_key_loss(tmp_path,monkeypatch):
    directory=tmp_path/"desktop"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"x"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="c"*64,"d"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    runner.desktop_checkpoint(owner,task,files=[])
    runner.desktop_checkpoint(owner,task,files=[{"name":"latest.txt","data":"bmV4dA=="}])
    assert target.exists() and backup.exists()
    # Both task-scoped encrypted generations can be safely unlinked without
    # decrypting them; deletion must not depend on a key that has already been lost.
    key.unlink()
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","0")
    assert runner.desktop_checkpoint(owner,task,clear=True,retire=True,allow_missing=True)==[]
    assert not target.exists() and not backup.exists()
    assert runner.desktop_task_retired(owner,task)


def test_desktop_workspace_child_rejects_links_and_restores_files(tmp_path):
    import base64
    import importlib.util
    import os
    from pathlib import Path
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    desktop.workspace_fd=os.open(tmp_path,os.O_RDONLY|os.O_DIRECTORY)
    try:
        files=[{"name":"example.txt","data":base64.b64encode(b"hello").decode()}]
        desktop.import_workspace(files)
        assert desktop.export_workspace()==files
        with pytest.raises(ValueError):
            desktop.import_workspace(files)
        (tmp_path/"linked").symlink_to("/etc/passwd")
        assert desktop.export_workspace()==files, "external symlinks are omitted without breaking valid checkpoints"
        (tmp_path/"linked").unlink()
        (tmp_path/"example.txt").unlink()
        with pytest.raises(ValueError):
            desktop.import_workspace([{"name":"../outside","data":""}])
        assert not list(tmp_path.iterdir())
    finally:
        os.close(desktop.workspace_fd)


def test_workspace_controls_not_available_to_agent():
    for tool in ("save_workspace","restore_workspace","clear_workspace","save_close","enable_autosave","disable_autosave"):
        with pytest.raises(runner.Rejected):
            runner.desktop_arguments(tool,{})
        runner.desktop_arguments(tool,{},manual=True)
        with pytest.raises(ValueError):
            parse_plan(json.dumps({"action":"tool","name":"desktop_session."+tool,"arguments":{}}),
                {"provider":"desktop_session","steps":"[]","goal":"test","instructions":""})


def test_desktop_vision_requires_consent_and_binds_exact_frame(monkeypatch):
    import base64
    import hashlib
    from app.dot_agent_v1 import planner_messages,parse_plan
    raw=b"\xff\xd8test-frame"
    frame=base64.b64encode(raw).decode()
    digest=hashlib.sha256(raw).hexdigest()
    task={"provider":"desktop_session","steps":"[]","goal":"desktop","instructions":"",
          "desktop_vision":True,"browser_frame":frame}
    plan=json.dumps({"action":"tool","name":"desktop_session.click",
                     "arguments":{"x":1,"y":2,"frame_sha256":digest}})
    monkeypatch.delenv("CHAT2API_DOT_DESKTOP_VISION_ENABLED",raising=False)
    assert isinstance(planner_messages(task)[-1]["content"],str)
    with pytest.raises(ValueError):
        parse_plan(plan,task)
    monkeypatch.setenv("CHAT2API_DOT_DESKTOP_VISION_ENABLED","1")
    content=planner_messages(task)[-1]["content"]
    assert content[1]["image_url"]["url"]=="data:image/jpeg;base64,"+frame
    assert digest in content[0]["text"]
    assert parse_plan(plan,task)["arguments"]["frame_sha256"]==digest
    for other in [{**task,"desktop_vision":False},{**task,"browser_frame":""}]:
        assert isinstance(planner_messages(other)[-1]["content"],str)
        with pytest.raises(ValueError):
            parse_plan(plan,other)
    with pytest.raises(ValueError):
        parse_plan(plan.replace(digest,"a"*64),task)
    from app.models import ChatCompletionRequest
    body=ChatCompletionRequest(model="default",messages=planner_messages(task))
    assert body.messages[-1].has_user_content()


def test_desktop_visual_input_fails_closed_on_changed_frame(monkeypatch):
    import base64
    import hashlib
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    raw=b"\xff\xd8new-frame"
    desktop.screenshot=lambda:base64.b64encode(raw).decode()
    calls=[]
    monkeypatch.setattr(child,"run",lambda argv,**kwargs: calls.append(argv) or b"window")
    args={"action":"click","x":1,"y":2,"expected_frame":"a"*64}
    stale=desktop.command(args)
    assert stale["data"][0]["action_applied"] is False
    assert calls==[]
    args["expected_frame"]=hashlib.sha256(raw).hexdigest()
    done=desktop.command(args)
    assert done["data"][0]["action_applied"] is True
    assert calls[0]==["xdotool","mousemove","1","2","click","1"]
    monkeypatch.delenv("DOT_DESKTOP_AGENT_INPUT_ENABLED",raising=False)
    with pytest.raises(runner.Rejected):
        runner.desktop_arguments("click",{"x":1,"y":2,"frame_sha256":args["expected_frame"]})
    monkeypatch.setenv("DOT_DESKTOP_AGENT_INPUT_ENABLED","1")
    runner.desktop_arguments("click",{"x":1,"y":2,"frame_sha256":args["expected_frame"]})
    with pytest.raises(runner.Rejected):
        runner.desktop_arguments("click",{"x":800,"y":2,"frame_sha256":args["expected_frame"]})


def test_desktop_vision_consent_persisted_and_idempotent(tmp_path,monkeypatch):
    import uuid
    from app.dot_v1 import DotStore,DotGoal
    store=DotStore(tmp_path)
    goal=DotGoal(goal="desktop",model="default",provider="desktop_session",
                 desktop_vision=True,idempotency_key=uuid.uuid4())
    monkeypatch.delenv("CHAT2API_DOT_DESKTOP_VISION_ENABLED",raising=False)
    with pytest.raises(ValueError):
        store.create("a",goal,"binding")
    monkeypatch.setenv("CHAT2API_DOT_DESKTOP_VISION_ENABLED","1")
    row=store.create("a",goal,"binding")
    assert row["desktop_vision"]==1
    assert store.create("a",goal,"binding")["id"]==row["id"]
    with pytest.raises(ValueError):
        store.create("a",goal.model_copy(update={"desktop_vision":False}),"binding")


def test_workspace_save_rejection_does_not_close_live_desktop(monkeypatch):
    owner,task="a"*64,"b"*36
    session={"task":task,"process":object(),"last":0}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"desktop_state_config",lambda:None)
    def rejected(*args):
        raise runner.WorkspaceRejected("too big")
    monkeypatch.setattr(runner,"desktop_exchange",rejected)
    monkeypatch.setattr(runner,"close_session",lambda *args,**kwargs:pytest.fail("save refusal closed desktop"))
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"save_workspace",{},manual=True)
    assert runner.DESKTOP_SESSIONS[owner] is session


def test_desktop_in_memory_capture_reuses_unchanged_encoded_frame(monkeypatch):
    import importlib.util
    from pathlib import Path
    from PIL import Image,ImageGrab
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    colors=["red","red","blue"]
    monkeypatch.setattr(ImageGrab,"grab",lambda **kwargs:Image.new("RGB",(800,450),colors.pop(0)))
    monkeypatch.setattr(child,"run",lambda *a,**k:pytest.fail("unexpected scrot fallback"))
    first=desktop.screenshot()
    second=desktop.screenshot()
    third=desktop.screenshot()
    assert first==second and third!=first
    assert len(first)<=32000 and len(third)<=32000


def test_desktop_preview_pacing_and_duplicate_keepalive():
    from app.dot_v1 import dot_frame_interval,dot_frame_should_send
    assert dot_frame_interval("desktop_session")<=1/30
    assert dot_frame_interval("browser_session")==0.1
    assert dot_frame_should_send("","frame",0)
    assert dot_frame_should_send("old","new",0.05)
    assert not dot_frame_should_send("same","same",0.05)
    assert dot_frame_should_send("same","same",1.0)


def test_workspace_nested_tree_and_independent_task_checkpoints(tmp_path,monkeypatch):
    import base64
    import importlib.util
    import os
    from pathlib import Path
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,first,second="a"*64,"b"*36,"c"*36
    tree=[{"name":"project","directory":True},{"name":"project/empty","directory":True},
          {"name":"project/file.txt","data":base64.b64encode(b"x"*(1024*1024)).decode()}]
    other=[{"name":"notes.txt","data":""}]
    runner.desktop_checkpoint(owner,first,files=tree)
    runner.desktop_checkpoint(owner,second,files=other)
    assert runner.desktop_checkpoint(owner,first)==tree
    assert runner.desktop_checkpoint(owner,second)==other
    runner.desktop_checkpoint(owner,second,clear=True)
    assert runner.desktop_checkpoint(owner,first)==tree
    for bad in [[{"name":"a/b","data":""}],[{"name":"a","data":""},{"name":"a/b","data":""}],
                [{"name":"a","directory":True},{"name":"a/../b","data":""}]]:
        with pytest.raises(runner.Rejected):
            runner.workspace_files(bad)
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    root=tmp_path/"workspace"
    root.mkdir()
    desk=child.Desktop.__new__(child.Desktop)
    desk.workspace_fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        desk.import_workspace(tree)
        assert desk.export_workspace()==tree
        assert (root/"project/empty").is_dir()
        assert (root/"project/file.txt").stat().st_mode&0o777==0o600
        (root/"project/link").symlink_to("/etc/passwd")
        assert desk.export_workspace()==tree, "external symlinks must not abort independent task checkpoints"
    finally:
        os.close(desk.workspace_fd)


def test_workspace_legacy_checkpoint_migration_does_not_erase_other_task(tmp_path,monkeypatch):
    import json
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,first,second="a"*64,"b"*36,"c"*36
    files=[{"name":"legacy.txt","data":""}]
    legacy=directory/("desktop-"+owner+".bin")
    nonce=b"n"*12
    legacy.write_bytes(runner.DESKTOP_MAGIC+nonce+AESGCM(b"k"*32).encrypt(nonce,
        json.dumps({"task":first,"files":files}).encode(),b"chat2api-dot-desktop:"+owner.encode()))
    legacy.chmod(0o600)
    runner.desktop_checkpoint(owner,second,files=[])
    assert runner.desktop_checkpoint(owner,first)==files and legacy.exists()
    runner.desktop_checkpoint(owner,first,files=files)
    assert not legacy.exists()
    assert runner.desktop_checkpoint(owner,first)==files
    assert runner.desktop_checkpoint(owner,second)==[]


def test_desktop_sandbox_file_limit_matches_workspace_and_preserves_isolation():
    image="registry.example/desktop@sha256:"+"a"*64
    command=runner.desktop_sandbox_command("dot-"+"a"*32,image)
    assert "--ulimit=fsize=25165824:25165824" in command
    assert "--ulimit=fsize=1048576:1048576" in runner.sandbox_command("dot-"+"a"*32,image)
    assert "--runtime=runsc" in command and "--network=none" in command
    assert "--read-only" in command and "--cap-drop=ALL" in command
    assert "--mount" not in command and "-v" not in command





def test_desktop_rootfs_sandbox_is_writable_only_with_opt_in_and_ready_image(monkeypatch):
    image="registry.example/desktop@sha256:"+"a"*64
    owner,task="b"*64,"c"*36
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_RUNTIME","runsc-dot-rootfs")
    monkeypatch.setattr(runner,"DESKTOP_ROOTFS_IMAGE_READY",True)
    command=runner.desktop_sandbox_command("dot-"+"d"*32,image,owner,task,image)
    assert "--rm" not in command
    assert "--read-only" not in command
    assert "--runtime=runsc-dot-rootfs" in command and "--network=none" in command
    assert "--runtime=runsc" not in command
    assert "--cap-drop=ALL" in command and "--security-opt=no-new-privileges" in command
    assert "--user=65532:65532" in command
    assert "--ulimit=fsize=1073741824:1073741824" in command
    assert "chat2api.dot.desktop=1" in command
    assert "chat2api.dot.owner="+owner in command
    assert "chat2api.dot.task="+task in command
    assert "chat2api.dot.base_image="+image in command
    assert not any(value.startswith("/home/dot/workspace:") for value in command)
    assert "/home/dot/workspace/.ssh:rw,nosuid,nodev,noexec,size=16m,mode=700,uid=65532,gid=65532" in command
    assert "--mount" not in command and "-v" not in command


def test_desktop_rootfs_sandbox_fails_closed_without_ready_image(monkeypatch):
    image="registry.example/desktop@sha256:"+"a"*64
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_ROOTFS_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_ROOTFS_IMAGE_READY",False)
    with pytest.raises(runner.Rejected,match="rootfs-ready"):
        runner.desktop_sandbox_command("dot-"+"d"*32,image,"b"*64,"c"*36,image)


def test_desktop_checkpoint_storage_quota_is_serialized_across_owners(tmp_path,monkeypatch):
    import threading

    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))

    # Leave room for exactly one more checkpoint under the global 256-file cap.
    for index in range(255):
        owner=f"{index+1:064x}"
        task=f"{index+1:036x}"
        path=directory/f"desktop-{owner}-{task}.bin"
        path.write_bytes(b"x")
        path.chmod(0o600)
        previous=directory/(path.name+".prev")
        previous.write_bytes(b"p")
        previous.chmod(0o600)

    original_glob=Path.glob
    guard=threading.Lock()
    arrivals=0
    both_snapshots=threading.Event()

    def snapshot_glob(path,pattern):
        nonlocal arrivals
        if path==directory and pattern=="desktop-*.bin":
            snapshot=list(original_glob(path,pattern))
            with guard:
                arrivals+=1
                if arrivals>=2:
                    both_snapshots.set()
            both_snapshots.wait(0.2)
            return iter(snapshot)
        return original_glob(path,pattern)

    monkeypatch.setattr(Path,"glob",snapshot_glob)
    owners=[("e"*64,"f"*36),("1"*64,"2"*36)]
    saved=[]
    failures=[]

    def write(owner,task):
        try:
            runner.desktop_checkpoint(owner,task,files=[])
            saved.append((owner,task))
        except Exception as exc:
            failures.append(exc)

    threads=[threading.Thread(target=write,args=item) for item in owners]
    for thread in threads: thread.start()
    for thread in threads: thread.join(timeout=3)
    assert all(not thread.is_alive() for thread in threads)
    assert len(saved)==1
    assert len(failures)==1 and isinstance(failures[0],runner.Rejected)
    assert len(list(directory.glob("desktop-*.bin")))==256


def test_desktop_environment_checkpoint_is_encrypted_and_validated(tmp_path,monkeypatch):
    import base64
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="a"*64,"b"*36
    env={"apps":["editor","files"],"config":[
        {"name":"mousepad/mousepadrc","data":base64.b64encode(b"private setting").decode()},
        {"name":"gtk-3.0/settings.ini","data":base64.b64encode(b"[Settings]\ngtk-application-prefer-dark-theme=true").decode()},
    ],"display":{"width":800,"height":450},
       "windows":[{"app":"editor","x":12,"y":18,"width":640,"height":360}],
       "active_app":"editor"}
    runner.desktop_checkpoint(owner,task,files=[],environment=env)
    saved=runner.desktop_checkpoint(owner,task,include_environment=True)
    assert saved["environment"]==env
    assert b"mousepad" not in next(directory.glob("*.bin")).read_bytes()
    for bad in [
        {"apps":["sh"],"config":[]},
        {"apps":[],"config":[{"name":"autostart/evil.desktop","data":""}]},
        {**env,"windows":[{"app":"editor","x":-1,"y":0,"width":640,"height":360}]},
        {**env,"active_app":"terminal"},
        {**env,"display":{"width":1920,"height":1080}},
    ]:
        with pytest.raises(runner.Rejected):
            runner.desktop_checkpoint(owner,task,files=[],environment=bad)
    assert runner.desktop_checkpoint(owner,task,include_environment=True)==saved



def test_desktop_window_layout_and_active_application_roundtrip(tmp_path,monkeypatch):
    import importlib.util
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    calls=[]
    def fake_run(argv,*,output=False):
        calls.append(list(argv))
        if argv[:4]==["xdotool","search","--onlyvisible","--pid"]:
            return b"100\n"
        if argv[:3]==["xdotool","getwindowgeometry","--shell"]:
            return b"WINDOW=100\nX=12\nY=18\nWIDTH=640\nHEIGHT=360\nSCREEN=0\n"
        if argv==["xdotool","getactivewindow"]:
            return b"100\n"
        if argv[:2]==["xdotool","getwindowpid"]:
            return b"42\n"
        return b""
    monkeypatch.setattr(child,"run",fake_run)
    class Process:
        pid=42
        def poll(self): return None
    process=Process()
    source=child.Desktop.__new__(child.Desktop)
    source.apps=[process]
    source.app_names={42:"editor"}
    source.config=tmp_path/"source-config"
    source.config.mkdir()
    exported=source.export_environment()
    assert exported["display"]=={"width":800,"height":450}
    assert exported["windows"]==[{"app":"editor","x":12,"y":18,"width":640,"height":360}]
    assert exported["active_app"]=="editor"

    target=child.Desktop.__new__(child.Desktop)
    target.apps=[]
    target.app_names={}
    target.children=[]
    target.config=tmp_path/"target-config"
    target.config.mkdir()
    def open_app(app):
        assert app=="editor"
        target.apps.append(process)
        target.children.append(process)
        target.app_names[42]=app
    target.open_app=open_app
    target.import_environment(exported)
    assert [call[1] for call in calls if call[0]=="xdotool" and call[1] in {"windowmove","windowsize","windowactivate"}]==[
        "windowmove","windowsize","windowactivate"]



def test_desktop_save_close_only_after_checkpoint_commit(monkeypatch):
    owner,task="a"*64,"b"*36
    session={"task":task,"process":object(),"last":0}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"desktop_state_config",lambda:None)
    monkeypatch.setattr(runner,"desktop_exchange",lambda *args:{"ok":True,"data":[{}],"frame":"frame","workspace":[],"environment":{"apps":["editor"],"config":[]}})
    events=[]
    def checkpoint(*args,**kwargs):
        events.append("save")
        assert kwargs["environment"]["apps"]==["editor"]
        return []
    def close(*args,**kwargs):
        events.append("close")
        runner.DESKTOP_SESSIONS.pop(owner)
    monkeypatch.setattr(runner,"desktop_checkpoint",checkpoint)
    monkeypatch.setattr(runner,"close_session",close)
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"save_close",{})
    result=runner.desktop_command(owner,task,"save_close",{},manual=True)
    assert events==["save","close"] and result["frame"]=="" and result["data"][0]["closed"]


def test_desktop_configuration_child_only_restores_allowlisted_files(tmp_path,monkeypatch):
    import base64
    import importlib.util
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    desktop.config=tmp_path/"config"
    desktop.config.mkdir()
    desktop.apps=[]
    desktop.app_names={}
    desktop.children=[]
    opened=[]
    desktop.open_app=lambda app:opened.append(app)
    env={"apps":["editor"],"config":[
        {"name":"gtk-3.0/settings.ini","data":base64.b64encode(b"[Settings]\ngtk-application-prefer-dark-theme=true").decode()},
        {"name":"pcmanfm/default/pcmanfm.conf","data":base64.b64encode(b"[config]\nshow_hidden=1").decode()},
    ]}
    desktop.import_environment(env)
    assert opened==["editor"]
    assert desktop.export_environment()["config"]==env["config"]
    with pytest.raises((ValueError,OSError)):
        desktop.import_environment(env)
    with pytest.raises(ValueError):
        desktop.import_environment({"apps":["editor"],"config":[{"name":"autostart/x.desktop","data":""}]})
    assert not (desktop.config/"autostart").exists()





def test_desktop_environment_restore_rolls_back_partial_config_on_symlink_parent(tmp_path):
    import base64
    import importlib.util
    spec=importlib.util.spec_from_file_location("desktop_child_rollback",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    desktop.config=tmp_path/"config"
    desktop.config.mkdir()
    desktop.apps=[]
    desktop.app_names={}
    desktop.children=[]
    outside=tmp_path/"outside"
    outside.mkdir()
    (desktop.config/"pcmanfm").symlink_to(outside,target_is_directory=True)
    env={"apps":[],"config":[
        {"name":"mousepad/mousepadrc","data":base64.b64encode(b"first config").decode()},
        {"name":"pcmanfm/default/pcmanfm.conf","data":base64.b64encode(b"second config").decode()},
    ]}
    with pytest.raises(OSError):
        desktop.import_environment(env)
    assert not (desktop.config/"mousepad").exists()
    assert (desktop.config/"pcmanfm").is_symlink()
    assert list(outside.iterdir())==[]


def test_desktop_close_reaps_all_children_when_one_exits_during_terminate(tmp_path,monkeypatch):
    import importlib.util
    spec=importlib.util.spec_from_file_location("desktop_child_teardown_race",
        Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    desktop.workspace_fd=123
    monkeypatch.setattr(child.os,"close",lambda fd:(_ for _ in ()).throw(OSError("already closed")))
    events=[]
    class ExitedDuringTerminate:
        pid=101
        def poll(self): return None
        def terminate(self):
            events.append("race_terminate")
            raise ProcessLookupError("already exited")
        def wait(self,timeout=None): events.append("race_wait")
    class NeedsKill:
        pid=102
        def __init__(self): self.waits=0; self.killed=False
        def poll(self): return None if not self.killed else 0
        def terminate(self): events.append("stubborn_terminate")
        def wait(self,timeout=None):
            self.waits+=1
            events.append("stubborn_wait_"+str(self.waits))
            if self.waits==1: raise child.subprocess.TimeoutExpired("app",timeout)
        def kill(self): self.killed=True; events.append("stubborn_kill")
    class Healthy:
        pid=103
        def poll(self): return None
        def terminate(self): events.append("healthy_terminate")
        def wait(self,timeout=None): events.append("healthy_wait")
    stubborn=NeedsKill()
    desktop.children=[ExitedDuringTerminate(),stubborn,Healthy()]
    desktop.apps=list(desktop.children)
    desktop.app_names={process.pid:"app" for process in desktop.children}

    desktop.close()

    assert "race_wait" in events
    assert stubborn.killed and "stubborn_wait_2" in events
    assert "healthy_terminate" in events and "healthy_wait" in events
    assert desktop.workspace_fd is None
    assert desktop.children==[] and desktop.apps==[] and desktop.app_names=={}


def test_desktop_environment_restore_rolls_back_when_app_launch_fails(tmp_path):
    import base64
    import importlib.util
    spec=importlib.util.spec_from_file_location("desktop_child_app_rollback",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desktop=child.Desktop.__new__(child.Desktop)
    desktop.config=tmp_path/"config"
    desktop.config.mkdir()
    desktop.apps=[]
    desktop.app_names={}
    desktop.children=[]
    class FakeProcess:
        pid=123
        terminated=False
        def poll(self):
            return 0 if self.terminated else None
        def terminate(self):
            self.terminated=True
        def wait(self,timeout=None):
            return 0
        def kill(self):
            self.terminated=True
    process=FakeProcess()
    def fail_open(app):
        desktop.children.append(process)
        desktop.apps.append(process)
        desktop.app_names[process.pid]=app
        raise RuntimeError("app launch failed")
    desktop.open_app=fail_open
    env={"apps":["editor"],"config":[
        {"name":"mousepad/mousepadrc","data":base64.b64encode(b"first config").decode()}]}
    with pytest.raises(RuntimeError,match="app launch failed"):
        desktop.import_environment(env)
    assert process.terminated
    assert desktop.children==[] and desktop.apps==[] and desktop.app_names=={}
    assert not (desktop.config/"mousepad").exists()


def test_desktop_save_close_rejection_preserves_live_session(monkeypatch):
    owner,task="a"*64,"b"*36
    session={"task":task,"process":object(),"last":0}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"desktop_state_config",lambda:None)
    monkeypatch.setattr(runner,"desktop_exchange",lambda *args:{"ok":True,"data":[{}],"frame":"frame","workspace":[]})
    def refuse(*args,**kwargs):
        raise runner.Rejected("storage full")
    monkeypatch.setattr(runner,"desktop_checkpoint",refuse)
    monkeypatch.setattr(runner,"close_session",lambda *args,**kwargs:pytest.fail("failed save destroyed desktop"))
    with pytest.raises(runner.WorkspaceRejected):
        runner.desktop_command(owner,task,"save_close",{},manual=True)
    assert runner.DESKTOP_SESSIONS[owner] is session


def test_desktop_workspace_unicode_hidden_deep_tree_and_expanded_quota(tmp_path, monkeypatch):
    import base64
    import importlib.util
    import os
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("desktop_child", Path(__file__).resolve().parents[1] / "dot_compute/desktop.py")
    child = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    root = tmp_path / "workspace"
    root.mkdir()
    desk = child.Desktop.__new__(child.Desktop)
    desk.workspace_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    folder = "资料"
    files = [{"name": folder, "directory": True}]
    for part in range(8):
        folder += "/层" + str(part)
        files.append({"name": folder, "directory": True})
    files.append({"name": folder + "/.设置", "data": base64.b64encode(b"x" * (3 * 1024 * 1024)).decode()})
    # User-space Python tools and libraries live under ~/.local and must
    # survive a full desktop checkpoint restore; only credential stores are excluded.
    files.extend([
        {"name":".local","directory":True},
        {"name":".local/bin","directory":True},
        {"name":".local/bin/dot-helper","data":base64.b64encode(b"#!/usr/bin/env python3\nprint('restored')\n").decode(),"executable":True},
        {"name":".local/bin/dot-helper-link","symlink":"dot-helper"},
        {"name":".local/lib","directory":True},
        {"name":".local/lib/python3.12","directory":True},
        {"name":".local/lib/python3.12/site-packages","directory":True},
        {"name":".local/lib/python3.12/site-packages/dot_extension.py","data":base64.b64encode(b"VALUE = 'restored'\n").decode()},
    ])
    files=sorted(files,key=lambda item:item["name"])
    try:
        assert runner.workspace_files(files) == files
        desk.import_workspace(files)
        assert desk.export_workspace() == files
        assert os.stat(root/".local/bin/dot-helper").st_mode & 0o100
        assert os.readlink(root/".local/bin/dot-helper-link")=="dot-helper"
        assert (root/".local/bin/dot-helper-link").resolve()==(root/".local/bin/dot-helper").resolve()
        assert not (os.stat(root/".local/lib/python3.12/site-packages/dot_extension.py").st_mode & 0o111)
        with pytest.raises(runner.Rejected,match="executable"):
            runner.workspace_files([{"name":"bad","data":"","executable":"yes"}])
        with pytest.raises(runner.Rejected,match="symlink"):
            runner.workspace_files([{"name":"bad-link","symlink":"../../../../etc/passwd"}])
        with pytest.raises(runner.Rejected,match="symlink target"):
            runner.workspace_files([{"name":"bad-link","symlink":"missing"}])
        for invalid in ("../x", "a/../b", "/x", "a//b", "a\\b", "x\u202e", "x\ud800", "界"*86, "/".join(["a"]*13),
                        ".profile", ".bashrc", ".config/settings", ".ssh/key", ".local/share/keyrings/key"):
            assert not child.workspace_path(invalid)
            assert not runner.workspace_path(invalid)
            assert child.MAX_WORKSPACE == runner.MAX_DESKTOP_WORKSPACE == 24 * 1024 * 1024
        assert child.MAX_FILES == runner.MAX_DESKTOP_FILES == 2048
        assert child.MAX_LINE == runner.MAX_DESKTOP_IPC == 48 * 1024 * 1024
    finally:
        os.close(desk.workspace_fd)


def test_desktop_workspace_skips_external_symlinks_without_breaking_checkpoint(tmp_path):
    import base64
    import importlib.util
    import os
    from pathlib import Path
    spec=importlib.util.spec_from_file_location("desktop_child_symlink_skip",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    root=tmp_path/"workspace"
    root.mkdir()
    (root/"notes.txt").write_bytes(b"kept")
    (root/"external-link").symlink_to("/etc/passwd")
    desk=child.Desktop.__new__(child.Desktop)
    desk.workspace_fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        entries=desk.export_workspace()
        assert entries==[{"name":"notes.txt","data":base64.b64encode(b"kept").decode()}]
    finally:
        os.close(desk.workspace_fd)


def test_desktop_standard_user_folders_are_checkpointed_without_home_scripts(tmp_path):
    import base64
    import importlib.util
    import os
    from pathlib import Path
    spec=importlib.util.spec_from_file_location("desktop_child",Path(__file__).resolve().parents[1]/"dot_compute/desktop.py")
    child=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(child)
    desk=child.Desktop.__new__(child.Desktop)
    root=tmp_path/"root"
    root.mkdir()
    desk.root=root
    desk.home=root/"workspace"
    desk.home.mkdir()
    desk.workspace=desk.home
    desk.config=root/".config"
    desk.config.mkdir()
    desk.user_folders_ready=False
    desk.workspace_fd=os.open(desk.workspace,os.O_RDONLY|os.O_DIRECTORY)
    try:
        desk.import_workspace([{"name":"Desktop","data":base64.b64encode(b"legacy").decode()}])
        desk.ensure_user_folders()
        desk.ensure_user_folders()
        assert (desk.home/"Desktop").is_file()
        assert (desk.home/"Desktop").read_bytes()==b"legacy"
        assert (desk.home/"Documents").is_dir()
        (desk.home/"Documents"/"报告.txt").write_text("saved")
        (desk.home/".profile").write_text("do not persist")
        (desk.home/".ssh").mkdir()
        (desk.home/".ssh"/"key").write_text("secret")
        snapshot={item["name"]:item for item in desk.export_workspace()}
        assert snapshot["Documents/报告.txt"]["data"]==base64.b64encode(b"saved").decode()
        assert snapshot["Desktop"]["data"]==base64.b64encode(b"legacy").decode()
        assert ".profile" not in snapshot and ".ssh" not in snapshot
        user_dirs=(desk.config/"user-dirs.dirs").read_text()
        assert 'XDG_DOCUMENTS_DIR="$HOME/Documents"' in user_dirs
        assert 'XDG_DESKTOP_DIR="$HOME"' in user_dirs
        assert not (desk.home/"Documents").is_symlink()
    finally:
        os.close(desk.workspace_fd)


def test_desktop_autosave_requires_opt_in_is_task_bound_and_does_not_extend_idle(monkeypatch):
    from types import SimpleNamespace
    owner,task="a"*64,"b"*36
    session={"task":task,"process":SimpleNamespace(poll=lambda:None),"last":100,"created":90}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_AUTOSAVE_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"desktop_state_config",lambda:None)
    clock=[100]
    monkeypatch.setattr(runner.time,"monotonic",lambda:clock[0])
    saves=[]
    monkeypatch.setattr(runner,"desktop_exchange",lambda *args:{"workspace":[],"environment":{"apps":[],"config":[]}})
    monkeypatch.setattr(runner,"desktop_checkpoint",lambda *args,**kwargs:saves.append((args,kwargs)))
    runner.desktop_autosave_tick()
    assert saves==[]
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"enable_autosave",{})
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,"c"*36,"enable_autosave",{},manual=True)
    runner.desktop_command(owner,task,"enable_autosave",{},manual=True)
    runner.desktop_autosave_tick()
    session["autosave_thread"].join(timeout=2)
    assert not session["autosave_thread"].is_alive()
    assert saves[0][0]==(owner,task) and session["last"]==100
    runner.desktop_autosave_tick()
    assert len(saves)==1
    clock[0]+=60
    runner.desktop_autosave_tick()
    session["autosave_thread"].join(timeout=2)
    assert not session["autosave_thread"].is_alive()
    assert len(saves)==2
    runner.desktop_command(owner,task,"clear_workspace",{},manual=True)
    assert session["autosave"] is False
    assert saves[-1]==((owner,task),{"clear":True,"retire":False,"allow_missing":True})
    clock[0]+=60
    runner.desktop_autosave_tick()
    assert len(saves)==3
    monkeypatch.delenv("DOT_DESKTOP_AUTOSAVE_ENABLED")
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"enable_autosave",{},manual=True)


def test_delete_desktop_task_closes_container_even_when_checkpoint_clear_fails(monkeypatch):
    from contextlib import nullcontext
    owner,task="a"*64,"b"*36
    session={"task":task,"autosave":True,"autosave_status":"active"}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"cancel_desktop_autosave",lambda value:None)
    monkeypatch.setattr(runner,"desktop_session_lock",lambda value:nullcontext())
    monkeypatch.setattr(runner,"desktop_checkpoint",lambda *args,**kwargs:(_ for _ in ()).throw(runner.Rejected("disk unavailable")))
    closed=[]
    def close(user,**kwargs):
        closed.append((user,kwargs))
        runner.DESKTOP_SESSIONS.pop(user,None)
    monkeypatch.setattr(runner,"close_session",close)
    with pytest.raises(runner.Rejected,match="disk unavailable"):
        runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
    assert closed==[(owner,{"sessions":runner.DESKTOP_SESSIONS})]
    assert owner not in runner.DESKTOP_SESSIONS


def test_desktop_autosave_rejection_preserves_last_committed_checkpoint(monkeypatch):
    from types import SimpleNamespace
    owner,task="a"*64,"b"*36
    session={"task":task,"process":SimpleNamespace(poll=lambda:None),"last":100,"created":90,
             "autosave":True,"autosave_at":0,"autosave_until":190}
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"desktop_autosave_enabled",lambda:True)
    monkeypatch.setattr(runner,"desktop_state_config",lambda:None)
    monkeypatch.setattr(runner.time,"monotonic",lambda:100)
    def reject(*args):
        raise runner.WorkspaceRejected("unsafe tree")
    monkeypatch.setattr(runner,"desktop_exchange",reject)
    monkeypatch.setattr(runner,"desktop_checkpoint",lambda *args,**kwargs:pytest.fail("rejected snapshot committed"))
    runner.desktop_autosave_tick()
    session["autosave_thread"].join(timeout=2)
    assert not session["autosave_thread"].is_alive()
    assert runner.DESKTOP_SESSIONS[owner] is session
    assert session["autosave_status"]=="rejected"


def test_desktop_autosave_runs_off_loop_and_revocation_interrupts_ipc(monkeypatch):
    import threading
    import time
    from types import SimpleNamespace

    owner,task="a"*64,"b"*36
    session={"task":task,"process":SimpleNamespace(poll=lambda:None),"last":100,"created":90,
             "autosave":True,"autosave_at":0,"autosave_until":190}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_AUTOSAVE_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"desktop_state_config",lambda:None)
    monkeypatch.setattr(runner.time,"monotonic",lambda:100)
    entered=threading.Event()
    cancelled=threading.Event()
    saved=[]

    def blocked_exchange(process,command,client,cancel_event=None):
        entered.set()
        assert cancel_event is not None
        assert cancel_event.wait(2)
        cancelled.set()
        raise runner.Cancelled()

    monkeypatch.setattr(runner,"desktop_exchange",blocked_exchange)
    monkeypatch.setattr(runner,"desktop_checkpoint",lambda *args,**kwargs:saved.append((args,kwargs)))
    started=time.perf_counter()
    runner.desktop_autosave_tick()
    assert time.perf_counter()-started<0.2,"server-loop autosave scheduling must not wait for desktop IPC"
    assert entered.wait(1),"background autosave worker did not start"
    runner.desktop_command(owner,task,"disable_autosave",{},manual=True)
    assert cancelled.is_set()
    assert session["autosave"] is False
    assert saved==[],"revoked autosave must not commit a checkpoint after its acknowledgement"
    session["autosave_thread"].join(timeout=1)
    assert not session["autosave_thread"].is_alive()


def test_cancelled_autosave_does_not_overwrite_disabled_status(monkeypatch):
    import threading

    owner="a"*64
    cancel=threading.Event()
    cancel.set()

    class BusyLock:
        def acquire(self,timeout=None): return False

    session={"autosave":False,"autosave_status":"disabled","autosave_cancel":cancel,
             "io_lock":BusyLock()}
    runner.desktop_autosave_worker(owner,session,cancel)
    assert session["autosave_status"]=="disabled"


def test_autosave_lease_expires_and_renewal_never_reenables(monkeypatch):
    from types import SimpleNamespace
    owner,task="a"*64,"b"*36
    session={"task":task,"process":SimpleNamespace(poll=lambda:None),"last":100,"created":90,
             "autosave":True,"autosave_at":0,"autosave_until":110}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_AUTOSAVE_ENABLED","1")
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"desktop_exchange",lambda *args:pytest.fail("expired consent exported files"))
    clock=[105]
    monkeypatch.setattr(runner.time,"monotonic",lambda:clock[0])
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"renew_autosave",{})
    runner.desktop_command(owner,task,"renew_autosave",{},manual=True)
    assert session["autosave_until"]==195 and session["last"]==100
    clock[0]=196
    runner.desktop_autosave_tick()
    assert session["autosave"] is False
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"renew_autosave",{},manual=True)


def test_desktop_start_automatically_restores_task_checkpoint_after_restart(monkeypatch):
    owner,task="a"*64,"b"*36
    image="registry.example/desktop@sha256:"+"a"*64
    snapshot={"files":[{"name":"notes.txt","data":"aGVsbG8="}],
              "environment":{"apps":["editor"],"config":[{"name":"mousepad/mousepadrc","data":"eA=="}]},
              "image":image}
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"desktop_checkpoint",lambda *args,**kwargs:snapshot if kwargs.get("allow_missing") else snapshot)
    monkeypatch.setattr(runner,"configured_image",lambda *args:image)
    monkeypatch.setattr(runner,"desktop_sandbox_command",lambda *args:["30s"])
    class Stream:
        def fileno(self): return 1
    class Process:
        stdin=Stream()
        stdout=Stream()
        def poll(self): return None
    process=Process()
    monkeypatch.setattr(runner.subprocess,"Popen",lambda *args,**kwargs:process)
    monkeypatch.setattr(runner.os,"set_blocking",lambda *args,**kwargs:None)
    calls=[]
    def exchange(proc,command,client):
        calls.append(command)
        return {"ok":True,"data":[{"text":"Offline Linux desktop"}],"frame":""}
    monkeypatch.setattr(runner,"desktop_exchange",exchange)
    result=runner.desktop_command(owner,task,"start",{},manual=True)
    assert calls[0]["action"]=="restore_workspace"
    assert calls[0]["files"]==snapshot["files"]
    assert calls[0]["environment"]==snapshot["environment"]
    assert result["data"][0]["workspace_restored"] is True
    assert runner.DESKTOP_SESSIONS[owner]["image"]==image


def test_desktop_checkpoint_global_quota_is_serialized_across_processes(tmp_path,monkeypatch):
    import multiprocessing
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"q"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))

    for index in range(255):
        owner=f"{index+1:064x}"
        task=f"{index+1:036x}"
        path=directory/f"desktop-{owner}-{task}.bin"
        path.write_bytes(b"x");path.chmod(0o600)
        previous=directory/(path.name+".prev")
        previous.write_bytes(b"p");previous.chmod(0o600)

    context=multiprocessing.get_context("fork")
    start=context.Event()
    results=context.Queue()
    owners=[("a"*64,"b"*36),("c"*64,"d"*36)]

    def save_in_runner_process(owner,task):
        start.wait(5)
        try:
            runner.desktop_checkpoint(owner,task,files=[])
            results.put("saved")
        except runner.Rejected:
            results.put("rejected")

    processes=[context.Process(target=save_in_runner_process,args=item) for item in owners]
    for process in processes: process.start()
    start.set()
    for process in processes: process.join(5)
    assert all(process.exitcode==0 for process in processes)
    outcomes=sorted([results.get(timeout=1),results.get(timeout=1)])
    assert outcomes==["rejected","saved"]
    assert len(list(directory.glob("desktop-*.bin")))==256
    assert (directory/".desktop-checkpoints.lock").exists()


def test_desktop_retirement_fence_blocks_late_cross_process_autosave(tmp_path,monkeypatch):
    import multiprocessing
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"t"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="e"*64,"f"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    runner.desktop_checkpoint(owner,task,files=[])

    context=multiprocessing.get_context("fork")
    release=context.Event()
    results=context.Queue()
    def late_autosave():
        release.wait(5)
        try:
            runner.desktop_checkpoint(owner,task,files=[{"name":"late.txt","data":"bGF0ZQ=="}])
            results.put("saved")
        except runner.Rejected as error:
            results.put(str(error))

    process=context.Process(target=late_autosave)
    process.start()
    # Deletion publishes a durable retirement fence before removing the
    # checkpoint. A different Runner process must not resurrect it later.
    runner.desktop_checkpoint(owner,task,clear=True,retire=True,allow_missing=True)
    release.set()
    process.join(5)
    assert process.exitcode==0
    assert "deleted" in results.get(timeout=1).lower()
    assert not target.exists()
    assert runner.desktop_task_retired(owner,task)
    with pytest.raises(runner.Rejected,match="deleted"):
        runner.desktop_checkpoint(owner,task)


def test_desktop_autosave_tick_closes_session_retired_by_another_runner(tmp_path,monkeypatch):
    import threading
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"u"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="1"*64,"2"*36

    class Stream:
        def close(self): pass
    class Process:
        def __init__(self):
            self.stdin=Stream()
            self.stdout=Stream()
            self.killed=False
        def poll(self): return None if not self.killed else 0
        def kill(self): self.killed=True
        def wait(self,timeout=None): return 0

    process=Process()
    session={"task":task,"name":"dot-"+"a"*32,"process":process,
        "io_lock":threading.Lock(),"autosave":True,"autosave_cancel":threading.Event(),
        "autosave_thread":None}
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"ensure_removed",lambda name:None)
    runner.desktop_checkpoint(owner,task,clear=True,retire=True,allow_missing=True)
    runner.desktop_autosave_tick()
    assert owner not in runner.DESKTOP_SESSIONS
    assert session["autosave"] is False
    assert process.killed is True


def test_desktop_checkpoint_survives_runner_restart_with_real_encryption(tmp_path,monkeypatch):
    from types import SimpleNamespace
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"r"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="7"*64,"6"*36
    image="registry.example/desktop@sha256:"+"c"*64
    files=[
        {"name":"Projects","directory":True},
        {"name":"Projects/notes.txt","data":"cHJlc2VydmVkIGFjcm9zcyByZXN0YXJ0"},
    ]
    environment={"apps":["editor"],"config":[{"name":"mousepad/mousepadrc","data":"c2V0dGluZ3M="}]}
    runner.desktop_checkpoint(owner,task,files=files,environment=environment,image_digest=image)

    # Read the encrypted file from a separate OS process, as a replacement
    # Runner would after the service/container has restarted.
    import multiprocessing
    context=multiprocessing.get_context("fork")
    result_queue=context.Queue()
    def read_from_restarted_runner():
        result_queue.put(runner.desktop_checkpoint(owner,task))
    reader=context.Process(target=read_from_restarted_runner)
    reader.start()
    reader.join(5)
    assert reader.exitcode==0
    assert result_queue.get(timeout=1)==files

    # Simulate a new runner process: no in-memory session survives, only the
    # encrypted task-bound checkpoint and configured key remain.
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"configured_image",lambda *args:image)
    monkeypatch.setattr(runner,"desktop_sandbox_command",lambda *args:["30s"])
    class Stream:
        def fileno(self): return 1
        def close(self): pass
    class Process:
        stdin=Stream()
        stdout=Stream()
        def poll(self): return None
        def wait(self,timeout=None): return 0
        def kill(self): pass
    process=Process()
    monkeypatch.setattr(runner.subprocess,"Popen",lambda *args,**kwargs:process)
    monkeypatch.setattr(runner.os,"set_blocking",lambda *args,**kwargs:None)
    calls=[]
    def exchange(proc,command,client):
        calls.append(command)
        return {"ok":True,"data":[{"text":"restored"}],"frame":""}
    monkeypatch.setattr(runner,"desktop_exchange",exchange)

    result=runner.desktop_command(owner,task,"start",{},manual=True)
    assert calls[0]["action"]=="restore_workspace"
    assert calls[0]["files"]==files
    assert calls[0]["environment"]==environment
    assert result["data"][0]["workspace_restored"] is True
    assert runner.DESKTOP_SESSIONS[owner]["image"]==image


def test_desktop_checkpoint_concurrent_save_and_cleanup_pressure(tmp_path,monkeypatch):
    import base64
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"p"*32);key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))

    owners=[(f"{index+1:064x}",f"{index+1:036x}") for index in range(24)]
    barrier=Barrier(len(owners))

    def save_repeatedly(pair):
        owner,task=pair
        barrier.wait(timeout=5)
        for revision in range(12):
            raw=f"{owner[-4:]}:{revision}".encode()
            runner.desktop_checkpoint(owner,task,files=[
                {"name":"workspace","directory":True},
                {"name":"workspace/state.txt","data":base64.b64encode(raw).decode()},
            ])
        return owner,task,base64.b64encode(f"{owner[-4:]}:11".encode()).decode()

    with ThreadPoolExecutor(max_workers=len(owners)) as pool:
        expected=list(pool.map(save_repeatedly,owners))
    assert len(list(directory.glob("desktop-*.bin")))==len(owners)
    for owner,task,data in expected:
        assert runner.desktop_checkpoint(owner,task)==[
            {"name":"workspace","directory":True},
            {"name":"workspace/state.txt","data":data},
        ]

    # Concurrent task deletions must not damage or resurrect another owner's
    # checkpoint while shared storage accounting and fsync are in progress.
    deleted=expected[::2]
    retained=expected[1::2]
    with ThreadPoolExecutor(max_workers=len(deleted)) as pool:
        list(pool.map(lambda item:runner.desktop_checkpoint(
            item[0],item[1],clear=True,allow_missing=True),deleted))
    assert len(list(directory.glob("desktop-*.bin")))==len(retained)
    for owner,task,data in retained:
        assert runner.desktop_checkpoint(owner,task)[1]["data"]==data
    for owner,task,_ in deleted:
        with pytest.raises(runner.Rejected):
            runner.desktop_checkpoint(owner,task)


def test_desktop_runtime_image_change_blocks_checkpoint_restore(tmp_path,monkeypatch):
    directory=tmp_path/"state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="a"*64,"b"*36
    saved_image="registry.example/desktop@sha256:"+"a"*64
    new_image="registry.example/desktop@sha256:"+"b"*64
    runner.desktop_checkpoint(owner,task,files=[],image_digest=saved_image)
    monkeypatch.setenv("DOT_DESKTOP_SESSION_IMAGE",new_image)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    monkeypatch.setattr(runner,"SESSIONS",{})
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    with pytest.raises(runner.Rejected,match="image digest changed"):
        runner.desktop_command(owner,task,"start",{})


def test_desktop_manual_runner_rejects_missing_frame_binding(monkeypatch):
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{})
    with pytest.raises(runner.Rejected,match="fresh desktop frame"):
        runner.desktop_command("a"*64,"b"*36,"click",{"x":1,"y":2},manual=True)



def test_container_shutdown_grace_exceeds_compute_cancel_ack_timeout():
    import re
    from app.dot_compute_v1 import COMPUTE_CANCEL_ACK_TIMEOUT_SECONDS
    root=Path(__file__).resolve().parents[1]
    compose=(root/"docker-compose.yml").read_text(encoding="utf-8")
    dockerfile=(root/"Dockerfile").read_text(encoding="utf-8")
    compose_match=re.search(r"^\s*stop_grace_period:\s*(\d+)s\s*$",compose,re.MULTILINE)
    uvicorn_match=re.search(r"--timeout-graceful-shutdown\s+(\d+)",dockerfile)
    assert compose_match and uvicorn_match
    docker_grace=int(compose_match.group(1))
    uvicorn_grace=int(uvicorn_match.group(1))
    assert uvicorn_grace>=COMPUTE_CANCEL_ACK_TIMEOUT_SECONDS+10
    assert docker_grace>=uvicorn_grace+10


def test_browser_and_desktop_session_deadlines_share_a_bounded_long_lived_timeout():
    assert runner.SESSION_IDLE == 15 * 60
    assert runner.SESSION_LIFETIME == 4 * 60 * 60
    assert runner.session_timeout_arg() == "14400s"
    assert runner.MAX_SESSIONS == 2

def test_desktop_checkpoint_keeps_last_committed_generation_when_head_replace_crashes(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-crash-window"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"c"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","0")
    owner,task="5"*64,"6"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    first=[{"name":"workspace.txt","data":"Zmlyc3QgY29tbWl0"}]
    second=[{"name":"workspace.txt","data":"c2Vjb25kIGNvbW1pdA=="}]
    runner.desktop_checkpoint(owner,task,files=first)
    real_replace=runner.os.replace
    replace_calls=[]

    def crash_before_new_head(source,destination):
        replace_calls.append((str(source),str(destination)))
        if len(replace_calls)==2:
            raise OSError("simulated process crash before new head rename")
        return real_replace(source,destination)

    monkeypatch.setattr(runner.os,"replace",crash_before_new_head)
    with pytest.raises(OSError,match="simulated process crash"):
        runner.desktop_checkpoint(owner,task,files=second)
    monkeypatch.setattr(runner.os,"replace",real_replace)

    assert len(replace_calls)==2
    assert target.exists() and backup.exists()
    assert runner.desktop_checkpoint(owner,task)==first
    assert runner.desktop_checkpoint(owner,task,include_environment=True)["files"]==first
    assert not list(directory.glob("*.tmp"))



def test_desktop_checkpoint_prefers_valid_head_and_reseals_corrupt_backup(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-corrupt-backup"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"v"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="7"*64,"8"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    first=[{"name":"workspace.txt","data":"Zmlyc3Q="}]
    second=[{"name":"workspace.txt","data":"c2Vjb25k"}]
    third=[{"name":"workspace.txt","data":"dGhpcmQ="}]

    runner.desktop_checkpoint(owner,task,files=first)
    runner.desktop_checkpoint(owner,task,files=second)
    assert target.exists() and backup.exists()

    damaged=bytearray(backup.read_bytes())
    damaged[-1]^=0x01
    backup.write_bytes(damaged)
    backup.chmod(0o600)

    current=runner.desktop_checkpoint(owner,task,include_environment=True)
    assert current["files"]==second
    assert current.get("_recovered_from_backup") is not True, (
        "a corrupt previous generation must never override a valid committed head"
    )

    # The next successful commit must reseal the backup from the valid head,
    # rather than propagating the corrupt .prev bytes into the recovery chain.
    runner.desktop_checkpoint(owner,task,files=third)
    assert runner.desktop_checkpoint(owner,task)==third
    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)

    recovered=runner.desktop_checkpoint(owner,task,include_environment=True)
    assert recovered["files"]==second
    assert recovered["_recovered_from_backup"] is True
    assert recovered["_recovery_head_repaired"] is True
    assert target.read_bytes()==backup.read_bytes()


def test_desktop_checkpoint_prefers_valid_head_and_rebuilds_corrupt_previous_generation(tmp_path,monkeypatch):
    import base64
    directory=tmp_path/"desktop-corrupt-previous"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"p"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="7"*64,"8"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")
    first=[{"name":"state.txt","data":base64.b64encode(b"first").decode()}]
    second=[{"name":"state.txt","data":base64.b64encode(b"second").decode()}]
    third=[{"name":"state.txt","data":base64.b64encode(b"third").decode()}]

    runner.desktop_checkpoint(owner,task,files=first)
    runner.desktop_checkpoint(owner,task,files=second)
    assert target.exists() and backup.exists()

    damaged=bytearray(backup.read_bytes())
    damaged[-1]^=0x01
    backup.write_bytes(damaged)
    backup.chmod(0o600)
    assert runner.desktop_checkpoint(owner,task)==second, (
        "a valid current generation must take priority over a corrupt previous generation"
    )

    # A later committed save must replace the damaged backup with the exact
    # authenticated current head, not copy untrusted bytes from the old backup.
    runner.desktop_checkpoint(owner,task,files=third)
    assert runner.desktop_checkpoint(owner,task)==third
    assert target.exists() and backup.exists()
    damaged=bytearray(target.read_bytes())
    damaged[-1]^=0x01
    target.write_bytes(damaged)
    target.chmod(0o600)
    assert runner.desktop_checkpoint(owner,task)==second, (
        "the regenerated backup must be the last trusted head before the new save"
    )
    assert target.read_bytes()==backup.read_bytes(), (
        "fallback must atomically repair the head from the regenerated authenticated backup"
    )


def test_desktop_checkpoint_fails_closed_when_only_previous_generation_is_corrupt(tmp_path,monkeypatch):
    directory=tmp_path/"desktop-only-corrupt-previous"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"q"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="9"*64,"a"*36
    target=directory/("desktop-"+owner+"-"+task+".bin")
    backup=directory/(target.name+".prev")

    runner.desktop_checkpoint(owner,task,files=[{"name":"state.txt","data":"b25l"}])
    runner.desktop_checkpoint(owner,task,files=[{"name":"state.txt","data":"dHdv"}])
    assert target.exists() and backup.exists()
    target.unlink()
    damaged=bytearray(backup.read_bytes())
    damaged[-1]^=0x01
    backup.write_bytes(damaged)
    backup.chmod(0o600)

    with pytest.raises(runner.CheckpointCorrupt,match="no valid recovery generation"):
        runner.desktop_checkpoint(owner,task)


def test_orphan_desktop_checkpoint_temps_are_reaped_safely_on_next_transaction(tmp_path,monkeypatch):
    import os
    import time

    directory=tmp_path/"desktop-orphan-temps"
    directory.mkdir(mode=0o700)
    key=tmp_path/"key"
    key.write_bytes(b"t"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    owner,task="a"*64,"b"*36

    stale_atomic=directory/("."+owner+"."+"c"*32+".tmp")
    stale_retirement=directory/(".retired-"+owner+"-"+task+".bin."+"d"*32+".tmp")
    recent_atomic=directory/("."+owner+"."+"e"*32+".tmp")
    unrelated=directory/(".not-a-checkpoint."+"f"*32+".tmp")
    victim=tmp_path/"outside-victim"
    victim.write_text("keep")
    stale_symlink=directory/("."+owner+"."+"9"*32+".tmp")
    for path in (stale_atomic,stale_retirement,recent_atomic,unrelated):
        path.write_bytes(b"orphan")
        path.chmod(0o600)
    old=time.time()-runner.DESKTOP_CHECKPOINT_TEMP_TTL-60
    os.utime(stale_atomic,(old,old))
    os.utime(stale_retirement,(old,old))
    stale_symlink.symlink_to(victim)

    saved=runner.desktop_checkpoint(owner,task,files=[])
    assert saved==[]
    assert not stale_atomic.exists()
    assert not stale_retirement.exists()
    assert recent_atomic.exists(),"recent temporary files must not be mistaken for crash leftovers"
    assert unrelated.exists(),"unrecognized temporary names must be left untouched"
    assert stale_symlink.is_symlink(),"symlink candidates must never be followed or deleted as regular temp files"
    assert victim.read_text()=="keep"


def test_desktop_restore_workspace_rolls_back_partial_workspace_and_user_folders(tmp_path):
    import base64
    import os
    from dot_compute.desktop import Desktop, WIDTH, HEIGHT

    workspace = tmp_path / "workspace"
    config = tmp_path / "config"
    workspace.mkdir()
    config.mkdir()
    workspace_fd = os.open(
        workspace, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    )
    desktop = Desktop.__new__(Desktop)
    desktop.workspace = workspace
    desktop.workspace_fd = workspace_fd
    desktop.config = config
    desktop.user_folders_ready = False
    desktop.user_folder_restore_state = {"directories": [], "user_dirs_file": False}
    desktop.children = []
    desktop.apps = []
    desktop.app_names = {}
    files = [{
        "name": "checkpoint.txt",
        "data": base64.b64encode(b"checkpoint contents").decode("ascii"),
    }]
    environment = {
        "apps": ["unsupported-app"],
        "config": [],
        "display": {"width": WIDTH, "height": HEIGHT},
        "windows": [],
        "active_app": "",
    }
    try:
        with pytest.raises(ValueError, match="Invalid saved applications"):
            desktop.command({
                "action": "restore_workspace",
                "files": files,
                "environment": environment,
            })
        assert list(workspace.iterdir()) == []
        assert list(config.iterdir()) == []
        assert desktop.user_folders_ready is False
        assert desktop.user_folder_restore_state == {
            "directories": [], "user_dirs_file": False,
        }
    finally:
        os.close(workspace_fd)


def test_desktop_user_folder_creation_rolls_back_on_partial_failure(tmp_path, monkeypatch):
    import os
    from dot_compute.desktop import Desktop

    workspace = tmp_path / "workspace"
    config = tmp_path / "config"
    workspace.mkdir()
    config.mkdir()
    workspace_fd = os.open(
        workspace, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    )
    desktop = Desktop.__new__(Desktop)
    desktop.workspace = workspace
    desktop.workspace_fd = workspace_fd
    desktop.config = config
    desktop.user_folders_ready = False
    desktop.user_folder_restore_state = {"directories": [], "user_dirs_file": False}
    original_mkdir = os.mkdir

    def fail_on_downloads(name, mode=0o777, *, dir_fd=None):
        if name == "Downloads":
            raise OSError("injected user-folder creation failure")
        return original_mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", fail_on_downloads)
    try:
        with pytest.raises(OSError, match="injected user-folder creation failure"):
            desktop.ensure_user_folders()
        assert list(workspace.iterdir()) == []
        assert list(config.iterdir()) == []
        assert desktop.user_folders_ready is False
    finally:
        os.close(workspace_fd)



def test_desktop_workspace_file_index_and_download_are_owner_task_scoped(tmp_path,monkeypatch):
    import base64
    import uuid

    directory=tmp_path/"desktop-state"
    directory.mkdir(mode=0o700)
    key=tmp_path/"desktop-state.key"
    key.write_bytes(b"k"*32)
    key.chmod(0o600)
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_STATE_DIR",str(directory))
    monkeypatch.setenv("DOT_DESKTOP_STATE_KEY_FILE",str(key))
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","0")

    owner="a"*64
    task=str(uuid.uuid4())
    files=[
        {"name":"notes.txt","data":base64.b64encode(b"hello").decode()},
        {"name":"docs","directory":True},
        {"name":"docs/readme.md","data":base64.b64encode(b"# Dot").decode(),"executable":False},
        {"name":"latest.txt","symlink":"notes.txt"},
    ]
    runner.desktop_checkpoint(owner,task,files=files,environment={"apps":[],"config":[]})

    listing=runner.desktop_command(owner,task,"list_workspace",{})
    assert listing["ok"] is True
    assert listing["data"][0]["configured"] is True
    indexed={item["path"]:item for item in listing["data"][0]["files"]}
    assert indexed["notes.txt"]=={"path":"notes.txt","type":"file","size":5,"executable":False}
    assert indexed["docs"]=={"path":"docs","type":"directory","size":0}
    assert indexed["latest.txt"]=={"path":"latest.txt","type":"symlink","size":0,"target":"notes.txt"}

    downloaded=runner.desktop_command(owner,task,"download_workspace_file",{"path":"docs/readme.md"})
    item=downloaded["data"][0]
    assert item["name"]=="docs/readme.md" and item["size"]==5
    assert base64.b64decode(item["data"],validate=True)==b"# Dot"

    other_task=runner.desktop_command(owner,str(uuid.uuid4()),"list_workspace",{})
    assert other_task["data"][0]["files"]==[]
    other_owner=runner.desktop_command("b"*64,task,"list_workspace",{})
    assert other_owner["data"][0]["files"]==[]
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"download_workspace_file",{"path":"../notes.txt"})
    with pytest.raises(runner.Rejected):
        runner.desktop_command(owner,task,"download_workspace_file",{"path":"docs"})


def test_desktop_workspace_file_index_reports_unconfigured_persistence(tmp_path,monkeypatch):
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","0")
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","0")
    monkeypatch.delenv("DOT_DESKTOP_STATE_DIR",raising=False)
    monkeypatch.delenv("DOT_DESKTOP_STATE_KEY_FILE",raising=False)
    result=runner.desktop_command("a"*64,str(uuid.uuid4()),"list_workspace",{})
    assert result["data"][0]["configured"] is False
    assert result["data"][0]["files"]==[]


def test_compute_raw_workspace_response_accepts_explicit_bounded_large_reply(tmp_path,monkeypatch):
    import asyncio
    import json
    import uuid
    from app.dot_compute_v1 import execute_compute

    async def scenario():
        path=str(tmp_path/"runner.sock")
        expected="x"*100000
        async def handle(reader,writer):
            request=json.loads(await reader.readline())
            assert request["provider"]=="desktop_session"
            assert request["tool"]=="download_workspace_file"
            writer.write((json.dumps({"ok":True,"data":[{"data":expected}]})+"\n").encode())
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        server=await asyncio.start_unix_server(handle,path=path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_SOCKET",path)
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_REVISION","rev-1")
        monkeypatch.setenv("CHAT2API_DOT_COMPUTE_PROVIDERS","desktop_session")
        try:
            result=await execute_compute({"user_id":"owner"},"desktop_session","download_workspace_file",
                {"path":"large.bin"},task_id=str(uuid.uuid4()),timeout_seconds=10,
                max_reply=200000,raw_result=True)
            assert result["data"][0]["data"]==expected
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(scenario())


def test_desktop_rootfs_remove_image_does_not_hide_cleanup_failures(monkeypatch):
    def fail(owner, task):
        raise runner.rootfs_lifecycle.RootfsLifecycleError("docker unavailable")
    monkeypatch.setattr(runner.rootfs_lifecycle, "remove_owned_image", fail)
    with pytest.raises(runner.rootfs_lifecycle.RootfsLifecycleError, match="docker unavailable"):
        runner.desktop_rootfs_remove_image("a" * 64, "b" * 36)


def test_deleted_desktop_task_closes_session_even_if_rootfs_image_cleanup_fails(monkeypatch):
    owner,task="a"*64,"b"*36
    session={"task":task,"autosave":True,"autosave_cancel":None}
    closed=[]
    monkeypatch.setenv("DOT_DESKTOP_PERSISTENCE_ENABLED","1")
    monkeypatch.setenv("DOT_DESKTOP_SESSION_ENABLED","1")
    monkeypatch.setattr(runner,"reap_sessions",lambda:None)
    monkeypatch.setattr(runner,"DESKTOP_SESSIONS",{owner:session})
    monkeypatch.setattr(runner,"desktop_checkpoint",lambda *args,**kwargs:[])
    monkeypatch.setattr(runner,"desktop_rootfs_clear_snapshot",lambda *args,**kwargs:0)
    monkeypatch.setattr(runner.rootfs_lifecycle,"remove_owned_task_containers",lambda *args,**kwargs:[])
    def fail_remove(*args,**kwargs):
        raise runner.rootfs_lifecycle.RootfsLifecycleError("docker unavailable")
    monkeypatch.setattr(runner,"desktop_rootfs_remove_image",fail_remove)
    monkeypatch.setattr(runner,"close_session",lambda *args,**kwargs:closed.append(owner))

    with pytest.raises(runner.rootfs_lifecycle.RootfsLifecycleError,match="docker unavailable"):
        runner.desktop_command(owner,task,"delete_task_state",{},manual=True)
    assert closed==[owner]
