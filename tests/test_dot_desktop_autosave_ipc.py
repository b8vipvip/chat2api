"""Real pipe/child regression for canceled desktop autosave framing."""
import os
import selectors
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from scripts import dot_compute_runner as runner


CHILD = r"""
import base64,json,os,sys,time
gate=int(sys.argv[1])
mode=sys.argv[2]
for raw in sys.stdin.buffer:
    request=json.loads(raw)
    action=request["action"]
    if action=="save_workspace":
        sys.stderr.write("save_received\n")
        sys.stderr.flush()
        os.read(gate,1)
        if mode=="malformed":
            sys.stdout.write('invalid-json\n')
            sys.stdout.flush()
            break
    else:
        # Let the first reply reach the receiver independently; the old code
        # can consume that unclaimed reply as the next foreground result.
        time.sleep(.15)
    row={"ok":True,"data":[{"marker":action}],
         "frame":base64.b64encode(b"\xff\xd8"+action.encode()+b"\xff\xd9").decode()}
    if action=="save_workspace":
        row["workspace"]=[]
        row["environment"]={"apps":[],"config":[]}
    sys.stdout.write(json.dumps(row)+"\n")
    sys.stdout.flush()
"""


class RealChild:
    def __init__(self, mode="valid"):
        read, self.gate = os.pipe()
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-B", "-u", "-c", CHILD, str(read), mode],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                pass_fds=(read,), close_fds=True)
        finally:
            os.close(read)
        os.set_blocking(self.proc.stdin.fileno(), False)
        os.set_blocking(self.proc.stdout.fileno(), False)

    def wait_for_save(self):
        with selectors.DefaultSelector() as selector:
            selector.register(self.proc.stderr, selectors.EVENT_READ)
            if not selector.select(3):
                raise AssertionError("child did not receive complete autosave")
        if self.proc.stderr.readline() != b"save_received\n":
            raise AssertionError("unexpected child marker")

    def release(self):
        if self.gate is not None:
            try:
                os.write(self.gate, b"1")
            finally:
                os.close(self.gate)
                self.gate = None

    def close(self):
        if self.gate is not None:
            os.close(self.gate)
            self.gate=None
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=3)
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            pipe.close()


class DesktopAutosaveIPC(unittest.TestCase):
    def setUp(self):
        self.child=RealChild()
        self.addCleanup(self.child.close)

    def test_dispatched_cancel_drains_owned_reply_before_next_observe(self):
        cancel=threading.Event()
        done=threading.Event()
        errors=[]
        def export():
            try:
                runner.desktop_exchange(self.child.proc, {"action":"save_workspace"}, None, cancel)
            except Exception as error:
                errors.append(error)
            finally:
                done.set()
        thread=threading.Thread(target=export, daemon=True)
        thread.start()
        try:
            self.child.wait_for_save()
            cancel.set()
            exited_before_response=done.wait(.6)
        finally:
            self.child.release()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        # Even if the broken baseline returned early, let the real child
        # provide the delayed save response and inspect the actual next result.
        reply=runner.desktop_exchange(self.child.proc, {"action":"observe"}, None)
        self.assertEqual(reply["data"][0]["marker"], "observe",
                         "next observe consumed the old autosave reply")
        self.assertFalse(exited_before_response, "dispatched request abandoned")
        self.assertEqual(len(errors),1)
        self.assertIsInstance(errors[0],runner.Cancelled)
        self.assertNotIn("workspace",reply)

    def test_cancel_before_first_byte_does_not_send_request(self):
        cancel=threading.Event()
        cancel.set()
        with self.assertRaises(runner.Cancelled):
            runner.desktop_exchange(self.child.proc, {"action":"save_workspace"}, None,cancel)
        reply=runner.desktop_exchange(self.child.proc, {"action":"observe"},None)
        self.assertEqual(reply["data"][0]["marker"],"observe")

    def test_cancel_after_partial_write_finishes_same_request(self):
        cancel=threading.Event()
        done=threading.Event()
        errors=[]
        write=os.write
        target=self.child.proc.stdin.fileno()
        writes=[]
        def partial(fd, data):
            if fd==target:
                if not writes:
                    count=write(fd,data[:5])
                    writes.append(count)
                    cancel.set()
                    return count
                writes.append(len(data))
            return write(fd,data)
        def export():
            try:
                runner.desktop_exchange(self.child.proc, {"action":"save_workspace"},None,cancel)
            except Exception as exc:
                errors.append(exc)
            finally:
                done.set()
        with patch.object(runner.os,"write",side_effect=partial):
            thread=threading.Thread(target=export,daemon=True)
            thread.start()
            try:
                self.child.wait_for_save()
                self.assertFalse(done.is_set())
            finally:
                self.child.release()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(writes[0],5)
        self.assertGreater(len(writes),1)
        self.assertEqual(len(errors),1)
        self.assertIsInstance(errors[0],runner.Cancelled)
        self.assertEqual(runner.desktop_exchange(self.child.proc,{"action":"observe"},None)["data"][0]["marker"],"observe")

    def test_revocation_and_foreground_share_one_real_stream(self):
        owner="a"*64;task="b"*36
        cancel=threading.Event()
        now=time.monotonic()
        session={"task":task,"name":"dot-"+"d"*32,"process":self.child.proc,
                 "created":now,"last":now,"image":"test","rootfs":True,
                 "io_lock":threading.Lock(),"autosave":True,
                 "autosave_until":now+30,"autosave_cancel":cancel}
        errors=[]; replies=[]; foreground_done=threading.Event()
        def foreground():
            try:
                with runner.desktop_session_lock(session):
                    replies.append(runner.desktop_exchange(self.child.proc,{"action":"observe"},None))
            except Exception as exc:
                errors.append(exc)
            finally:
                foreground_done.set()
        with patch.dict(runner.DESKTOP_SESSIONS,{owner:session},clear=True), \
                patch.object(runner,"desktop_task_retired",return_value=False), \
                patch.object(runner,"desktop_autosave_enabled",return_value=True), \
                patch.object(runner,"desktop_state_config"), \
                patch.object(runner,"desktop_checkpoint") as checkpoint, \
                patch.object(runner,"desktop_rootfs_snapshot") as snapshot, \
                patch.object(runner,"close_session") as close:
            worker=threading.Thread(target=runner.desktop_autosave_worker,args=(owner,session,cancel),daemon=True)
            worker.start()
            observer=threading.Thread(target=foreground,daemon=True)
            try:
                self.child.wait_for_save()
                session["autosave"]=False
                session["autosave_status"]="disabled"
                cancel.set()
                observer.start()
                self.assertFalse(foreground_done.wait(.4), "foreground entered before owned reply drained")
            finally:
                self.child.release()
                worker.join(3)
                if observer.ident is not None:
                    observer.join(3)
            self.assertFalse(worker.is_alive())
            self.assertFalse(observer.is_alive())
            self.assertFalse(errors)
            self.assertEqual(replies[0]["data"][0]["marker"],"observe")
            self.assertEqual(session["autosave_status"],"disabled")
            self.assertIsNone(session["autosave_cancel"])
            checkpoint.assert_not_called()
            snapshot.assert_not_called()
            close.assert_not_called()

    def test_delayed_autosave_old_tombstone_never_retires_replacement(self):
        owner="a"*64;old_task="b"*36;new_task="c"*36
        old_cancel=threading.Event()
        old_cancel.set()
        now=time.monotonic()
        old={"task":old_task,"name":"dot-"+"1"*32,"process":self.child.proc,
             "created":now,"last":now,"io_lock":threading.Lock(),
             "autosave":False,"autosave_cancel":old_cancel}
        replacement={"task":new_task,"name":"dot-"+"2"*32,
                     "io_lock":threading.Lock(),"autosave":True}
        # The real owner table changed before the scheduled worker starts.
        def old_deleted(candidate_owner,task):
            return candidate_owner==owner and task==old_task
        closed=[]
        def close(candidate_owner,**kwargs):
            closed.append((candidate_owner,runner.DESKTOP_SESSIONS[candidate_owner]["task"]))
            runner.DESKTOP_SESSIONS.pop(candidate_owner,None)
        with patch.dict(runner.DESKTOP_SESSIONS,{owner:replacement},clear=True), \
                patch.object(runner,"desktop_task_retired",side_effect=old_deleted), \
                patch.object(runner,"close_session",side_effect=close), \
                patch.object(runner,"desktop_exchange") as exchange:
            runner.desktop_autosave_worker(owner,old,old_cancel)
            self.assertEqual(closed,[], "stale old lock closed the replacement")
            self.assertIs(runner.DESKTOP_SESSIONS[owner],replacement)
            self.assertTrue(replacement["autosave"])
            self.assertTrue(runner.retire_session_if_needed(owner,old,lock_held=True))
            self.assertIs(runner.DESKTOP_SESSIONS[owner],replacement)
            exchange.assert_not_called()
            self.assertFalse(old["io_lock"].locked())
            self.assertIsNone(old["autosave_cancel"])

    def test_preserved_rootfs_stream_teardown_does_not_remove_container(self):
        owner="a"*64;other="e"*64
        session={"task":"b"*36,"name":"dot-"+"f"*32,"process":self.child.proc,
                 "io_lock":threading.Lock(),"autosave":True,"rootfs":True}
        unrelated={"name":"dot-"+"1"*32}
        with patch.dict(runner.DESKTOP_SESSIONS,{owner:session,other:unrelated},clear=True), \
                patch.object(runner,"ensure_removed") as remove, \
                patch.object(runner,"save_desktop_session_locked") as save, \
                session["io_lock"]:
            self.assertFalse(runner.close_session(owner,sessions=runner.DESKTOP_SESSIONS,
                lock_held=True,save_rootfs=False,preserve_container=True))
            self.assertIsNotNone(self.child.proc.poll())
            self.assertNotIn(owner,runner.DESKTOP_SESSIONS)
            self.assertIs(runner.DESKTOP_SESSIONS[other],unrelated)
            self.assertTrue(self.child.proc.stdin.closed)
            self.assertTrue(self.child.proc.stdout.closed)
            save.assert_not_called()
            remove.assert_not_called()

    def test_revoked_malformed_drain_retires_only_owned_stream_without_save(self):
        bad=RealChild("malformed")
        self.addCleanup(bad.close)
        owner="a"*64;task="b"*36
        cancel=threading.Event()
        now=time.monotonic()
        session={"task":task,"name":"dot-"+"c"*32,"process":bad.proc,
                 "created":now,"last":now,"image":"test","rootfs":True,
                 "io_lock":threading.Lock(),"autosave":True,
                 "autosave_until":now+30,"autosave_cancel":cancel}
        closed=[]
        errors=[]
        def close(*args,**kwargs):
            closed.append((args,kwargs))
            runner.DESKTOP_SESSIONS.pop(owner,None)
        def work():
            try:
                runner.desktop_autosave_worker(owner,session,cancel)
            except Exception as exc:
                errors.append(exc)
        with patch.dict(runner.DESKTOP_SESSIONS,{owner:session},clear=True), \
                patch.object(runner,"desktop_task_retired",return_value=False), \
                patch.object(runner,"desktop_autosave_enabled",return_value=True), \
                patch.object(runner,"desktop_state_config"), \
                patch.object(runner,"desktop_checkpoint") as checkpoint, \
                patch.object(runner,"desktop_rootfs_snapshot") as snapshot, \
                patch.object(runner,"close_session",side_effect=close):
            thread=threading.Thread(target=work,daemon=True)
            thread.start()
            try:
                bad.wait_for_save()
                cancel.set()
            finally:
                bad.release()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertFalse(errors)
            checkpoint.assert_not_called()
            snapshot.assert_not_called()
            self.assertEqual(len(closed),1)
            args,kwargs=closed[0]
            self.assertEqual(args,(owner,))
            self.assertIs(kwargs["sessions"],runner.DESKTOP_SESSIONS)
            self.assertTrue(kwargs["lock_held"])
            self.assertFalse(kwargs["save_rootfs"])
            self.assertTrue(kwargs["preserve_container"])
            self.assertNotIn(owner,runner.DESKTOP_SESSIONS)
            self.assertFalse(session["io_lock"].locked())


if __name__=="__main__":
    unittest.main()
