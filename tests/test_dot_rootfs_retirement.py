"""Private synthetic rootfs retirement and lifecycle fence regressions.

Docker boundary operations are synthetic in these tests; actual encrypted
checkpoint files, tombstones, flock and controlled child processes are real.
"""
import io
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

OWNER="a"*64
TASK="12345678-1234-1234-1234-123456789abc"
BASE="registry.example/desktop@sha256:"+"b"*64
NAME="dot-"+"c"*32
CONTAINER_ID="d"*64


class RootfsDeletion(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="dot-rootfs-retirement-")
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.state=self.root/"state"
        self.state.mkdir(mode=0o700)
        self.key=self.root/"key"
        self.key.write_bytes(b"k"*32)
        self.key.chmod(0o600)
        self.tag=self.root/"synthetic-docker-task-tag"
        env=patch.dict(os.environ,{
            "DOT_DESKTOP_SESSION_ENABLED":"1","DOT_DESKTOP_PERSISTENCE_ENABLED":"1",
            "DOT_DESKTOP_ROOTFS_ENABLED":"1","DOT_DESKTOP_ROOTFS_RUNTIME":"runsc-dot-rootfs",
            "DOT_DESKTOP_STATE_DIR":str(self.state),"DOT_DESKTOP_STATE_KEY_FILE":str(self.key),
        })
        env.start()
        self.addCleanup(env.stop)
        self.derived=runner.desktop_rootfs_config()[1]

    def snapshot(self):
        return checkpoint.write_snapshot(self.state,io.BytesIO(b"synthetic isolated rootfs archive"),
                                         self.derived,OWNER,TASK,BASE)

    def remove_tag(self,owner,task):
        self.assertEqual((owner,task),(OWNER,TASK))
        self.tag.unlink(missing_ok=True)
        return True

    def fake_commit(self,*args,**kwargs):
        self.tag.write_text("synthetic-owned-task-tag")
        return self.snapshot()

    def delete(self):
        with patch.object(runner,"desktop_rootfs_remove_image",side_effect=self.remove_tag), \
                patch.object(runner.rootfs_lifecycle,"remove_owned_task_containers",return_value=[]):
            return runner.desktop_command(OWNER,TASK,"delete_task_state",{},manual=True)

    def no_state(self):
        current,previous=checkpoint.snapshot_paths(self.state,OWNER,TASK)
        return not (current.exists() or previous.exists() or self.tag.exists())

    def test_unsafe_archive_delete_reports_failure_and_closes_exact_session(self):
        self.snapshot()
        current,_=checkpoint.snapshot_paths(self.state,OWNER,TASK)
        witness=self.root/"hardlink-witness"
        os.link(current,witness)
        self.tag.write_text("synthetic-owned-task-tag")
        proc=subprocess.Popen([sys.executable,"-I","-B","-c","import time; time.sleep(120)"],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE)
        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            proc.stdin.close()
            proc.stdout.close()
        self.addCleanup(stop)
        session={"task":TASK,"name":NAME,"process":proc,"autosave":False,
                 "created":time.monotonic(),"last":time.monotonic(),"io_lock":threading.Lock()}
        with patch.dict(runner.DESKTOP_SESSIONS,{OWNER:session},clear=True), \
                patch.object(runner,"ensure_removed") as remove:
            with self.assertRaisesRegex(checkpoint.SnapshotError,"Unsafe rootfs snapshot"):
                self.delete()
            self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
            self.assertTrue(current.exists())
            self.assertTrue(witness.exists())
            self.assertFalse(self.tag.exists(),"exact image cleanup was not attempted")
            self.assertNotIn(OWNER,runner.DESKTOP_SESSIONS)
            self.assertIsNotNone(proc.poll())
            remove.assert_called_once_with(NAME)
            witness.unlink()
            result=self.delete()
            self.assertTrue(result["ok"])
            self.assertTrue(self.no_state(),"retry did not complete cleanup")
            remove.assert_called_once_with(NAME)

    def test_retired_task_cannot_start_late_commit(self):
        self.assertTrue(self.delete()["ok"])
        self.assertTrue(runner.desktop_task_retired(OWNER,TASK))
        with patch.object(runner,"require_desktop_rootfs_runtime") as runtime, \
                patch.object(runner.rootfs_runtime,"require_container_runtime",return_value=CONTAINER_ID), \
                patch.object(runner.rootfs_lifecycle,"save_container_rootfs",side_effect=self.fake_commit) as save:
            with self.assertRaises(runner.SessionMissing):
                runner.save_verified_desktop_rootfs(NAME,self.state,self.derived,OWNER,TASK,BASE)
            runtime.assert_not_called()
            save.assert_not_called()
        self.assertTrue(self.no_state())

    def test_retired_task_cannot_load_late_image(self):
        self.assertTrue(self.delete()["ok"])
        def fake_load(*args,**kwargs):
            self.tag.write_text("synthetic-loaded-tag")
            return "sha256:"+"e"*64
        with patch.object(runner,"DESKTOP_ROOTFS_IMAGE_READY",True), \
                patch.object(runner,"require_desktop_rootfs_runtime"), \
                patch.object(runner,"recover_orphaned_desktop_container",return_value=False), \
                patch.object(runner.rootfs_lifecycle,"restore_image",side_effect=fake_load) as load:
            with self.assertRaises(runner.SessionMissing):
                runner.desktop_rootfs_restore_image(OWNER,TASK,BASE)
            load.assert_not_called()
        self.assertTrue(self.no_state())

    @unittest.skipUnless(sys.platform=="linux","Linux flock/fork regression")
    def test_inflight_commit_cannot_recreate_state_after_delete_ack(self):
        ctx=multiprocessing.get_context("fork")
        entered=ctx.Event();release=ctx.Event();deleted=ctx.Event()
        outcome=ctx.Queue()
        def delayed_commit(*args,**kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("synthetic commit gate timeout")
            return self.fake_commit(*args,**kwargs)
        def writer():
            try:
                with patch.object(runner,"require_desktop_rootfs_runtime"), \
                        patch.object(runner.rootfs_runtime,"require_container_runtime",return_value=CONTAINER_ID), \
                        patch.object(runner.rootfs_lifecycle,"save_container_rootfs",side_effect=delayed_commit):
                    runner.save_verified_desktop_rootfs(NAME,self.state,self.derived,OWNER,TASK,BASE)
                outcome.put(("writer","completed"))
            except Exception as exc:
                outcome.put(("writer",type(exc).__name__))
        def deleter():
            try:
                self.delete()
                outcome.put(("delete","ok"))
                deleted.set()
            except Exception as exc:
                outcome.put(("delete",type(exc).__name__))
                deleted.set()
        first=ctx.Process(target=writer)
        second=ctx.Process(target=deleter)
        first.start()
        try:
            self.assertTrue(entered.wait(3))
            second.start()
            deadline=time.monotonic()+3
            while not runner.desktop_task_retired(OWNER,TASK) and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertTrue(runner.desktop_task_retired(OWNER,TASK),"real deletion tombstone not published")
            early_ack=deleted.wait(.4)
        finally:
            release.set()
            for child in (first,second):
                if child.pid is not None:
                    child.join(6)
                    if child.is_alive():
                        child.kill()
                        child.join(2)
        self.assertEqual(first.exitcode,0)
        self.assertEqual(second.exitcode,0)
        results=dict(outcome.get(timeout=2) for _ in range(2))
        self.assertEqual(results,{"writer":"completed","delete":"ok"})
        # The old baseline has already ACKed deletion while the writer
        # creates real encrypted bytes and a synthetic Docker tag afterward.
        self.assertTrue(self.no_state(),"late commit recreated rootfs after deletion ACK")
        self.assertFalse(early_ack,"deletion ACKed before admitted commit released its lifecycle fence")
        outcome.close()

    @unittest.skipUnless(sys.platform=="linux","Linux flock/fork regression")
    def test_inflight_load_cannot_recreate_tag_after_delete_ack(self):
        self.snapshot()
        ctx=multiprocessing.get_context("fork")
        entered=ctx.Event();release=ctx.Event();deleted=ctx.Event()
        outcome=ctx.Queue()
        def delayed_load(*args,**kwargs):
            # Read and authenticate the real archive while holding the
            # ordinary snapshot lock, then emulate Docker load completing
            # after that storage lock has been released.
            output=io.BytesIO()
            checkpoint.restore_snapshot(self.state,output,self.derived,OWNER,TASK,BASE)
            if output.getvalue()!=b"synthetic isolated rootfs archive":
                raise AssertionError("restored bytes changed")
            entered.set()
            if not release.wait(5):
                raise RuntimeError("synthetic load gate timeout")
            self.tag.write_text("synthetic-loaded-tag")
            return "sha256:"+"e"*64
        def loader():
            try:
                with patch.object(runner,"DESKTOP_ROOTFS_IMAGE_READY",True), \
                        patch.object(runner,"require_desktop_rootfs_runtime"), \
                        patch.object(runner,"recover_orphaned_desktop_container",return_value=False), \
                        patch.object(runner.rootfs_lifecycle,"restore_image",side_effect=delayed_load):
                    runner.desktop_rootfs_restore_image(OWNER,TASK,BASE)
                outcome.put(("loader","completed"))
            except Exception as exc:
                outcome.put(("loader",type(exc).__name__))
        def deleter():
            try:
                result=self.delete()
                outcome.put(("delete","ok" if result["ok"] else "error"))
            except Exception as exc:
                outcome.put(("delete",type(exc).__name__))
            finally:
                deleted.set()
        first=ctx.Process(target=loader)
        second=ctx.Process(target=deleter)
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
                    if child.is_alive():
                        child.kill()
                        child.join(2)
        self.assertEqual(first.exitcode,0)
        self.assertEqual(second.exitcode,0)
        self.assertEqual(dict(outcome.get(timeout=2) for _ in range(2)),{"loader":"completed","delete":"ok"})
        self.assertTrue(self.no_state(),"late load recreated exact retired image tag")
        self.assertFalse(early_ack)
        outcome.close()

    def test_lock_names_are_task_bound_and_bounded(self):
        import re
        names={runner.desktop_rootfs_lock_name(OWNER,
                "12345678-1234-1234-1234-"+format(i,"012x")) for i in range(1024)}
        self.assertLessEqual(len(names),256)
        self.assertGreater(len(names),1)
        self.assertTrue(all(re.fullmatch(r"\.rootfs-lifecycle-[0-9a-f]{2}\.lock",name) for name in names))
        name=runner.desktop_rootfs_lock_name(OWNER,TASK)
        self.assertEqual(name,runner.desktop_rootfs_lock_name(OWNER,TASK))
        with runner.desktop_rootfs_transaction(self.state,OWNER,TASK):
            self.assertEqual((self.state/name).stat().st_mode&0o777,0o600)

    def test_unsafe_lifecycle_lock_does_not_follow_symlink(self):
        witness=self.root/"unrelated"
        witness.write_bytes(b"unrelated synthetic evidence")
        (self.state/runner.desktop_rootfs_lock_name(OWNER,TASK)).symlink_to(witness)
        with patch.object(runner.rootfs_lifecycle,"save_container_rootfs") as save:
            with self.assertRaises(OSError):
                runner.save_verified_desktop_rootfs(NAME,self.state,self.derived,OWNER,TASK,BASE)
            save.assert_not_called()
        self.assertEqual(witness.read_bytes(),b"unrelated synthetic evidence")


if __name__=="__main__":
    unittest.main()
