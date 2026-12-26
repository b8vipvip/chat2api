"""Exact task orphan cleanup and startup receipt fencing.

Docker invocations here are synthetic metadata boundaries; encrypted files,
OS child processes, cross-process flock and actual runner IPC are real.
"""
import base64
import contextlib
import io
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from scripts import dot_compute_runner as runner
from scripts import dot_rootfs_checkpoint as checkpoint
from scripts import dot_rootfs_lifecycle as lifecycle

OWNER="a"*64
TASK="12345678-1234-1234-1234-123456789abc"
BASE="registry.example/desktop@sha256:"+"b"*64
NAME="dot-"+"c"*32
ID="c"*64
OTHER="dot-"+"d"*32
OTHER_ID="d"*64
CHILD=r"""
import base64,json,sys
for line in sys.stdin.buffer:
    action=json.loads(line)["action"]
    print(json.dumps({"ok":True,"data":[{"marker":action}],
          "frame":base64.b64encode(b"\xff\xd8fixture\xff\xd9").decode()}),flush=True)
"""


class FakeDocker:
    def __init__(self,root):
        self.root=root
        self.removed=[]
        self.queries=[]
        self.processes={}

    def path(self,identity):
        return self.root/(identity+".json")

    def add(self,identity,name,owner,task,process=None):
        labels={"chat2api.dot.desktop":"1","chat2api.dot.ephemeral":"1",
                "chat2api.dot.owner":owner,"chat2api.dot.task":task,
                "chat2api.dot.base_image":BASE}
        row={"Name":"/"+name,"Id":identity,"Config":{"Labels":labels},
             "HostConfig":{"Runtime":"runsc-dot-rootfs"}}
        self.path(identity).write_text(json.dumps(row))
        if process is not None:self.processes[identity]=process

    def inspect(self,argv,**kwargs):
        if argv[:4]!=["docker","inspect","--type","container"]:
            raise AssertionError("Unexpected inspect")
        return [json.loads(self.path(argv[4]).read_text())]

    def query(self,argv,**kwargs):
        if argv[:4]!=["docker","ps","-a","--no-trunc"]:
            raise AssertionError("Unexpected enumeration")
        self.queries.append(argv)
        filters=[argv[i+1] for i,x in enumerate(argv[:-1]) if x=="--filter"]
        if not filters:
            raise AssertionError("Broad enumeration")
        rows=[]
        for path in self.root.glob("*.json"):
            row=json.loads(path.read_text())
            labels=row["Config"]["Labels"]
            def match(value):
                kind,_,arg=value.partition("=")
                if kind=="id":return row["Id"]==arg
                if kind=="label":
                    k,_,v=arg.partition("=")
                    return labels.get(k)==v
                raise AssertionError("Unexpected filter")
            if all(match(f) for f in filters):
                rows.append(row["Id"])
        return "\n".join(sorted(rows))

    def remove(self,argv,**kwargs):
        if argv[:3]!=["docker","rm","-f"] or len(argv)!=4 or len(argv[3])!=64:
            raise AssertionError("Removal must identify an immutable full ID")
        identity=argv[3]
        self.removed.append(identity)
        p=self.processes.get(identity)
        if p is not None and p.poll() is None:
            p.kill();p.wait(timeout=3)
        self.path(identity).unlink(missing_ok=True)
        return subprocess.CompletedProcess(argv,0)

    @contextlib.contextmanager
    def installed(self):
        with patch.object(lifecycle,"_run_text",side_effect=self.query),\
                patch.object(lifecycle,"_docker_json",side_effect=self.inspect),\
                patch.object(lifecycle.subprocess,"run",side_effect=self.remove),\
                patch.object(runner,"desktop_rootfs_remove_image",return_value=True),\
                patch.object(runner,"ensure_removed",side_effect=AssertionError("Unexpected name-based orphan removal")):
            yield


class OrphanRetirement(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="dot-orphan-test-")
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.state=self.root/"state";self.state.mkdir(mode=0o700)
        self.key=self.root/"key";self.key.write_bytes(b"k"*32);self.key.chmod(0o600)
        docker_dir=self.root/"docker";docker_dir.mkdir()
        self.docker=FakeDocker(docker_dir)
        env=patch.dict(os.environ,{
            "DOT_DESKTOP_SESSION_ENABLED":"1","DOT_DESKTOP_PERSISTENCE_ENABLED":"1",
            "DOT_DESKTOP_ROOTFS_ENABLED":"1","DOT_DESKTOP_ROOTFS_RUNTIME":"runsc-dot-rootfs",
            "DOT_DESKTOP_SESSION_IMAGE":BASE,
            "DOT_DESKTOP_STATE_DIR":str(self.state),"DOT_DESKTOP_STATE_KEY_FILE":str(self.key),
        })
        env.start();self.addCleanup(env.stop)
        _,self.derived=runner.desktop_rootfs_config()

    def child(self):
        process=subprocess.Popen([sys.executable,"-I","-B","-u","-c",CHILD],
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        os.set_blocking(process.stdin.fileno(),False)
        os.set_blocking(process.stdout.fileno(),False)
        def stop():
            if process.poll() is None:process.kill()
            process.wait(timeout=3)
            process.stdin.close();process.stdout.close()
        self.addCleanup(stop)
        return process

    def delete(self):
        return runner.desktop_command(OWNER,TASK,"delete_task_state",{},manual=True)

    def test_delete_exact_orphan_and_preserve_unrelated_real_child(self):
        owned=self.child();unrelated=self.child()
        self.docker.add(ID,NAME,OWNER,TASK,owned)
        self.docker.add(OTHER_ID,OTHER,"e"*64,TASK,unrelated)
        checkpoint.write_snapshot(self.state,io.BytesIO(b"synthetic"),self.derived,OWNER,TASK,BASE)
        with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True):
            result=self.delete()
            self.assertTrue(result["ok"])
            self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
        self.assertIsNotNone(owned.poll())
        self.assertIsNone(unrelated.poll())
        self.assertEqual(self.docker.removed,[ID])
        self.assertFalse(self.docker.path(ID).exists())
        self.assertTrue(self.docker.path(OTHER_ID).exists())
        self.assertFalse(lifecycle.snapshot_exists(self.state,OWNER,TASK))
        task_queries=[q for q in self.docker.queries if "label=chat2api.dot.owner="+OWNER in q]
        self.assertGreaterEqual(len(task_queries),2)
        for query in task_queries:
            self.assertIn("label=chat2api.dot.desktop=1",query)
            self.assertIn("label=chat2api.dot.ephemeral=1",query)
            self.assertIn("label=chat2api.dot.task="+TASK,query)

    def test_reinspection_refuses_foreign_identity(self):
        self.docker.add(ID,NAME,"e"*64,TASK)
        with self.docker.installed():
            with self.assertRaises(lifecycle.RootfsLifecycleError):
                lifecycle.remove_owned_task_container_id(ID,OWNER,TASK)
        self.assertEqual(self.docker.removed,[])
        self.assertTrue(self.docker.path(ID).exists())

    def test_failed_exact_removal_does_not_ack_delete(self):
        self.docker.add(ID,NAME,OWNER,TASK)
        with self.docker.installed(),patch.object(lifecycle.subprocess,"run",return_value=subprocess.CompletedProcess([],1)),\
                patch.dict(runner.DESKTOP_SESSIONS,{},clear=True):
            with self.assertRaisesRegex(lifecycle.RootfsLifecycleError,"removal"):
                self.delete()
        self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
        self.assertTrue(self.docker.path(ID).exists())

    def start_patches(self,spawn):
        stack=contextlib.ExitStack()
        stack.enter_context(patch.object(runner,"desktop_rootfs_restore_image",return_value=None))
        stack.enter_context(patch.object(runner,"require_desktop_rootfs_runtime"))
        stack.enter_context(patch.object(runner,"desktop_sandbox_command",return_value=["synthetic"]))
        stack.enter_context(patch.object(runner,"start_session_process",side_effect=spawn))
        stack.enter_context(patch.object(runner.rootfs_runtime,"require_container_runtime",return_value=ID))
        return stack

    def test_tombstoned_fresh_start_does_not_spawn(self):
        with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True):
            self.assertTrue(self.delete()["ok"])
            with self.start_patches(lambda *args,**kwargs: self.fail("Retired task spawned")):
                with self.assertRaises(runner.SessionMissing):
                    runner.desktop_command(OWNER,TASK,"start",{},manual=True)
        self.assertIsNone(runner.desktop_rootfs_pending_start(self.state,OWNER,TASK))

    def test_first_real_ipc_resolves_pending_receipt(self):
        def spawn(command,name,**kwargs):
            pending=runner.desktop_rootfs_pending_start(self.state,OWNER,TASK)
            self.assertEqual(pending["name"],name)
            process=self.child()
            self.docker.add(ID,name,OWNER,TASK,process)
            return process
        with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True),self.start_patches(spawn):
            result=runner.desktop_command(OWNER,TASK,"start",{},manual=True)
            self.assertEqual(result["data"][0]["marker"],"start")
            self.assertIsNone(runner.desktop_rootfs_pending_start(self.state,OWNER,TASK))
            # Actual live rootfs task deletion stops the local IPC but removes
            # its authenticated container via immutable ID, never its name.
            self.assertTrue(self.delete()["ok"])
        self.assertEqual(self.docker.removed,[ID])

    def test_unconfirmed_creation_survives_restart_and_blocks_delete_ack(self):
        def spawn(*args,**kwargs):raise OSError("Synthetic Docker create outcome unknown")
        with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True),self.start_patches(spawn):
            with self.assertRaisesRegex(runner.Rejected,"cleanup is unconfirmed"):
                runner.desktop_command(OWNER,TASK,"start",{},manual=True)
        pending=runner.desktop_rootfs_pending_start(self.state,OWNER,TASK)
        self.assertIsNotNone(pending)
        self.assertEqual(runner.desktop_rootfs_pending_path(self.state,OWNER,TASK).stat().st_mode&0o777,0o600)
        # No in-memory session/lock state is required to detect ambiguity.
        with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True):
            with self.assertRaisesRegex(runner.Rejected,"outcome unresolved"):
                self.delete()
            self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
            self.assertEqual(runner.desktop_rootfs_pending_start(self.state,OWNER,TASK),pending)
            # Later the exact outstanding create becomes visible. A retry
            # removes its actual immutable identity before clearing receipt.
            self.docker.add(ID,pending["name"],OWNER,TASK)
            self.assertTrue(self.delete()["ok"])
        self.assertIsNone(runner.desktop_rootfs_pending_start(self.state,OWNER,TASK))

    def test_rootfs_pipe_setup_failure_does_not_remove_unconfirmed_name(self):
        process=self.child()
        with patch.object(runner.subprocess,"Popen",return_value=process),\
                patch.object(runner.os,"set_blocking",side_effect=OSError("synthetic pipe setup")),\
                patch.object(runner,"ensure_removed") as remove:
            with self.assertRaises(OSError):
                runner.start_session_process(["synthetic"],NAME,remove_on_setup_failure=False)
            remove.assert_not_called()
        self.assertIsNotNone(process.poll())
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)

    def test_unsafe_pending_receipt_never_authorizes_delete_ack(self):
        with runner.desktop_rootfs_transaction(self.state,OWNER,TASK):
            runner.write_desktop_rootfs_pending_start(self.state,OWNER,TASK,NAME,BASE)
        path=runner.desktop_rootfs_pending_path(self.state,OWNER,TASK)
        witness=self.root/"hardlink-witness"
        os.link(path,witness)
        with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True):
            with self.assertRaisesRegex(runner.Rejected,"Unsafe desktop startup receipt"):
                self.delete()
            self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
        self.assertTrue(path.exists())
        self.assertTrue(witness.exists())
        self.assertEqual(self.docker.removed,[])

    def test_malformed_container_ids_fail_before_any_removal(self):
        with patch.object(lifecycle,"_run_text",return_value="not-an-immutable-id"),\
                patch.object(lifecycle,"_docker_json") as inspect,\
                patch.object(lifecycle.subprocess,"run") as remove:
            with self.assertRaises(lifecycle.RootfsLifecycleError):
                lifecycle.remove_owned_task_containers(OWNER,TASK)
            inspect.assert_not_called();remove.assert_not_called()

    @unittest.skipUnless(sys.platform=="linux","Linux flock/fork regression")
    def test_delayed_spawn_cannot_appear_after_delete_ack(self):
        ctx=multiprocessing.get_context("fork")
        entered=ctx.Event();release=ctx.Event();deleted=ctx.Event();results=ctx.Queue()
        def starter():
            process=None
            def spawn(command,name,**kwargs):
                nonlocal process
                entered.set()
                if not release.wait(5):raise RuntimeError("synthetic spawn gate timeout")
                process=subprocess.Popen([sys.executable,"-I","-B","-u","-c",CHILD],
                                         stdin=subprocess.PIPE,stdout=subprocess.PIPE)
                os.set_blocking(process.stdin.fileno(),False);os.set_blocking(process.stdout.fileno(),False)
                self.docker.add(ID,name,OWNER,TASK,process)
                return process
            try:
                with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True),self.start_patches(spawn):
                    runner.desktop_command(OWNER,TASK,"start",{},manual=True)
                results.put(("start","ok"))
            except Exception as exc:
                results.put(("start",type(exc).__name__))
            finally:
                if process is not None:
                    if process.poll() is None:process.kill()
                    process.wait(timeout=3)
                    process.stdin.close();process.stdout.close()
        def deleter():
            try:
                with self.docker.installed(),patch.dict(runner.DESKTOP_SESSIONS,{},clear=True):
                    result=self.delete()
                results.put(("delete","ok" if result["ok"] else "error"))
            except Exception as exc:
                results.put(("delete",type(exc).__name__))
            finally:
                deleted.set()
        first=ctx.Process(target=starter); second=ctx.Process(target=deleter)
        first.start()
        try:
            self.assertTrue(entered.wait(3))
            second.start()
            deadline=time.monotonic()+3
            while not runner.desktop_task_retired(OWNER,TASK) and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
            early_ack=deleted.wait(.4)
        finally:
            release.set()
            for child in (first,second):
                if child.pid is not None:
                    child.join(6)
                    if child.is_alive():child.kill();child.join(2)
        self.assertEqual(first.exitcode,0);self.assertEqual(second.exitcode,0)
        self.assertEqual(dict(results.get(timeout=2) for _ in range(2)),{"start":"SessionMissing","delete":"ok"})
        self.assertFalse(early_ack,"delete ACK preceded pending spawn")
        self.assertFalse(self.docker.path(ID).exists())
        self.assertIsNone(runner.desktop_rootfs_pending_start(self.state,OWNER,TASK))
        results.close()


if __name__=="__main__":
    unittest.main()
