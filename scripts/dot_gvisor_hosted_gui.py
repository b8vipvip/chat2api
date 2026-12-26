#!/usr/bin/env python3
"""Actual hosted gVisor desktop IPC/GUI startup, no user data or production."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
import uuid

if not (os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "Linux"
        and os.environ.get("RUNNER_ARCH") == "X64"
        and not os.environ.get("DOCKER_HOST")
        and not os.environ.get("DOCKER_CONTEXT")):
    raise SystemExit("FAIL: hosted GUI proof requires an ephemeral GitHub VM")

from scripts import dot_compute_runner as runner
from scripts import dot_rootfs_lifecycle as lifecycle
from scripts import dot_rootfs_checkpoint as checkpoint

SUFFIX = ",uid=65532,gid=65532"
PATHS = ("/home/dot/runtime", "/home/dot/cache", "/home/dot/.config",
         "/home/dot/workspace/.ssh", "/home/dot/workspace/.gnupg",
         "/home/dot/workspace/.local/share/keyrings", "/home/dot/workspace/.local/share/kwallet",
         "/home/dot/workspace/.cache", "/home/dot/shell-history")
PROBE = """import os,stat,json,errno,sys
assert os.getuid()==65532 and os.getgid()==65532
assert int(next(l.split()[1] for l in open('/proc/self/status') if l.startswith('CapEff:')),16)==0
rows=[]
for path in sys.argv[1:]:
    info=os.stat(path)
    marker=path+'/.hosted-ownership-probe'
    error=None
    try:
        fd=os.open(marker,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except OSError as exc:
        error=exc.errno
    else:
        os.close(fd); os.unlink(marker)
    rows.append({'path':path,'uid':info.st_uid,'gid':info.st_gid,
                 'mode':stat.S_IMODE(info.st_mode),'write_errno':error})
print(json.dumps(rows))
"""


XLIB_DIAGNOSTIC = """import ctypes as c,json
x=c.CDLL('libX11.so.6')
D=c.c_void_p; W=c.c_ulong; U=c.c_uint; I=c.c_int
def sig(name,args,ret):
    f=getattr(x,name);f.argtypes=args;f.restype=ret;return f
open_display=sig('XOpenDisplay',[c.c_char_p],D)
close_display=sig('XCloseDisplay',[D],I)
root_window=sig('XDefaultRootWindow',[D],W)
free=sig('XFree',[D],I)
query_tree=sig('XQueryTree',[D,W,c.POINTER(W),c.POINTER(W),c.POINTER(c.POINTER(W)),c.POINTER(U)],I)
fetch_name=sig('XFetchName',[D,W,c.POINTER(D)],I)
class Attributes(c.Structure):
    _fields_=[('x',I),('y',I),('width',I),('height',I),('border_width',I),('depth',I),
              ('visual',D),('root',W),('class_',I),('bit_gravity',I),('win_gravity',I),
              ('backing_store',I),('backing_planes',W),('backing_pixel',W),('save_under',I),
              ('colormap',W),('map_installed',I),('map_state',I),('all_event_masks',c.c_long),
              ('your_event_mask',c.c_long),('do_not_propagate_mask',c.c_long),
              ('override_redirect',I),('screen',D)]
attributes=sig('XGetWindowAttributes',[D,W,c.POINTER(Attributes)],I)
list_fonts=sig('XListFonts',[D,c.c_char_p,I,c.POINTER(I)],c.POINTER(c.c_char_p))
free_fonts=sig('XFreeFontNames',[c.POINTER(c.c_char_p)],I)
get_font_path=sig('XGetFontPath',[D,c.POINTER(I)],c.POINTER(c.c_char_p))
free_font_path=sig('XFreeFontPath',[c.POINTER(c.c_char_p)],I)
intern=sig('XInternAtom',[D,c.c_char_p,I],W)
property_=sig('XGetWindowProperty',[D,W,W,c.c_long,c.c_long,I,W,c.POINTER(W),c.POINTER(I),
                                    c.POINTER(W),c.POINTER(W),c.POINTER(D)],I)
focus=sig('XGetInputFocus',[D,c.POINTER(W),c.POINTER(I)],I)
display=open_display(None)
if not display: raise RuntimeError('XOpenDisplay failed')
root=root_window(display)
rows=[]
def visit(window,depth):
    if depth>2 or len(rows)>=32:return
    rt=W();parent=W();children=c.POINTER(W)();count=U()
    if not query_tree(display,window,c.byref(rt),c.byref(parent),c.byref(children),c.byref(count)):return
    try:
        for child in [children[i] for i in range(min(count.value,32))]:
            a=Attributes();name_ptr=D();title=''
            if fetch_name(display,child,c.byref(name_ptr)) and name_ptr:
                title=c.string_at(name_ptr, min(160,len(c.string_at(name_ptr)))).decode('utf-8','replace')
                free(name_ptr)
            if attributes(display,child,c.byref(a)):
                rows.append({'id':child,'parent':window,'title':title,'map_state':a.map_state,
                             'geometry':[a.x,a.y,a.width,a.height]})
            if len(rows)>=32:break
            visit(child,depth+1)
    finally:
        if children:free(c.cast(children,D))
def prop(name):
    atom=intern(display,name.encode(),1)
    if not atom:return {'absent_atom':True}
    actual=W();fmt=I();count=W();after=W();data=D()
    rc=property_(display,root,atom,0,4,0,0,c.byref(actual),c.byref(fmt),
                 c.byref(count),c.byref(after),c.byref(data))
    values=[]
    try:
        if data and fmt.value==32:
            values=[c.cast(data,c.POINTER(W))[i] for i in range(min(count.value,4))]
        return {'rc':rc,'format':fmt.value,'count':count.value,'values':values}
    finally:
        if data:free(data)
def fonts(pattern):
    count=I();result=list_fonts(display,pattern.encode(),8,c.byref(count))
    try:return [result[i].decode('ascii','replace')[:160] for i in range(min(count.value,8))]
    finally:
        if result:free_fonts(result)
try:
    visit(root,0)
    count=I();paths=get_font_path(display,c.byref(count))
    try:font_paths=[paths[i].decode('utf-8','replace')[:200] for i in range(min(count.value,12))]
    finally:
        if paths:free_font_path(paths)
    focused=W();revert=I();focus(display,c.byref(focused),c.byref(revert))
    print(json.dumps({'root':root,'windows':rows,'focus':focused.value,
        'wm_check':prop('_NET_SUPPORTING_WM_CHECK'),'active':prop('_NET_ACTIVE_WINDOW'),
        'fixed':fonts('fixed'),'bitmap_8x13':fonts('8x13'),'helvetica':fonts('-*-helvetica-*-*-*-*-*-*-*-*-*-*-*-*'),
        'font_paths':font_paths}))
finally:close_display(display)
"""

GUI_DIAGNOSTIC = """import json,os,shutil,subprocess,time,sys
allowed={'Xvfb','Xorg','openbox','xcalc','python3','timeout','docker-init'}
processes=[]
for item in os.listdir('/proc'):
    if not item.isdigit(): continue
    try:
        comm=open('/proc/'+item+'/comm',encoding='utf-8').read().strip()
        if comm not in allowed: continue
        status=dict(line.split(':',1) for line in open('/proc/'+item+'/status',encoding='ascii') if ':' in line)
        fd_types={}
        try:
            for fd in os.listdir('/proc/'+item+'/fd')[:64]:
                target=os.readlink('/proc/'+item+'/fd/'+fd)
                kind='socket' if target.startswith('socket:') else 'pipe' if target.startswith('pipe:') else 'other'
                fd_types[kind]=fd_types.get(kind,0)+1
        except OSError:pass
        try:wchan=open('/proc/'+item+'/wchan').read().strip()[:64]
        except OSError:wchan=''
        processes.append({'pid':int(item),'comm':comm,'state':status.get('State','').strip()[:32],
                          'wchan':wchan,'fd_types':fd_types})
    except OSError: continue
deadline=time.monotonic()+18
def command(argv,limit=1200):
    remaining=deadline-time.monotonic()
    if remaining<=0: return {'error_type':'DiagnosticBudgetExceeded'}
    try:
        value=subprocess.run(argv,stdin=subprocess.DEVNULL,capture_output=True,text=True,
                             errors='replace',timeout=min(2,remaining))
        return {'rc':value.returncode,'stdout':value.stdout[:limit],'stderr':value.stderr[:limit]}
    except (OSError,subprocess.SubprocessError) as exc:
        return {'error_type':type(exc).__name__}
active=command(['xdotool','getactivewindow'])
visible=command(['xdotool','search','--onlyvisible','--name','.'])
windows=[]
for window in visible.get('stdout','').splitlines()[:12]:
    if window.isdigit():
        windows.append({'id':window,'name':command(['xdotool','getwindowname',window],160),
                        'geometry':command(['xdotool','getwindowgeometry','--shell',window],240),
                        'pid':command(['xdotool','getwindowpid',window],40)})
xlib_report=command([sys.executable,'-I','-B','-c',sys.argv[1]],8000)
out={'xlib':xlib_report,'uid':os.getuid(),'gid':os.getgid(),'display':os.environ.get('DISPLAY'),
     'known_processes':processes[:32],'active':active,'visible':visible,'windows':windows,
     'root_wm':command(['xprop','-root','_NET_SUPPORTING_WM_CHECK','_NET_ACTIVE_WINDOW']),
     'fixed_font':command(['xlsfonts','-fn','fixed'],500),
     'helvetica_fonts':command(['xlsfonts','-fn','-*-helvetica-*-*-*-*-*-*-*-*-*-*-*-*'],500),
     'packages':command(['dpkg-query','-W','xfonts-base','xfonts-75dpi','xfonts-100dpi','x11-apps','xvfb','openbox']),
     'xcalc_path':shutil.which('xcalc')}
# Direct synthetic launch diagnostics even when original processes remain
# asleep. Each is terminated by its own Popen handle; the failed gate
# remains failed and no app output is persisted outside bounded test logs.
def launch_diagnostic(argv):
    try:
        p=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE,cwd='/home/dot/workspace')
        was_alive=False
        try:
            _,err=p.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            was_alive=True
            p.terminate()
            try: _,err=p.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill();_,err=p.communicate(timeout=2)
        return {'alive_after_2s':was_alive,'rc':p.returncode,
                'stderr':err.decode('utf-8','replace')[:1600]}
    except (OSError,subprocess.SubprocessError) as exc:
        return {'error_type':type(exc).__name__}
out['direct_xcalc']=launch_diagnostic(['xcalc'])
out['direct_openbox']=launch_diagnostic(['openbox','--sm-disable'])
print(json.dumps({'direct_xcalc':out.pop('direct_xcalc',None),'direct_openbox':out.pop('direct_openbox',None),**out}))
"""

def docker(*args):
    return subprocess.check_output(["docker",*args], text=True, timeout=30).strip()


def jpeg_frame(result):
    assert result["ok"] is True
    frame=base64.b64decode(result["frame"],validate=True)
    assert frame.startswith(b"\xff\xd8") and frame.endswith(b"\xff\xd9") and len(frame)<=30000
    offset=2
    while offset+4<=len(frame):
        assert frame[offset]==255
        marker=frame[offset+1]
        length=int.from_bytes(frame[offset+2:offset+4],"big")
        assert length>=2 and offset+2+length<=len(frame)
        if marker in (0xc0,0xc1,0xc2):
            height,width=struct.unpack(">HH",frame[offset+5:offset+9])
            assert (width,height)==(800,450)
            return hashlib.sha256(frame).hexdigest()
        offset+=2+length
    raise AssertionError("No JPEG size marker")


def exec_gui_metadata(name,owner,task,image,program,*args,timeout=45):
    runner.rootfs_runtime.require_container_runtime(name,owner,task,image)
    return subprocess.run(
        ["docker","exec","--user","65532:65532","--env","DISPLAY=:97",
         "--env","HOME=/home/dot/workspace","--env","XDG_CONFIG_HOME=/home/dot/.config",
         "--env","XDG_RUNTIME_DIR=/home/dot/runtime","--env","XDG_CACHE_HOME=/home/dot/cache",
         name,"python3","-I","-B","-c",program,*args],
        capture_output=True,text=True,timeout=timeout)


def xlib_state(name,owner,task,image):
    report=exec_gui_metadata(name,owner,task,image,XLIB_DIAGNOSTIC,timeout=10)
    assert report.returncode==0, "Synthetic Xlib state unavailable"
    return json.loads(report.stdout)


def diagnose_gui(name,owner,task,image):
    report=exec_gui_metadata(name,owner,task,image,GUI_DIAGNOSTIC,XLIB_DIAGNOSTIC)
    print("Synthetic live GUI diagnostic:",report.stdout[:20000],
          "rc=",report.returncode,"stderr=",report.stderr[:1000],flush=True)
    assert report.returncode==0, "Synthetic GUI diagnostic failed"
    return json.loads(report.stdout)


def calculator_windows(state):
    return [row for row in state["windows"]
            if "calculator" in row["title"].lower() or "xcalc" in row["title"].lower()]


def old_font_baseline(image, candidate):
    """Actual controlled baseline: old exact source image, corrected ownership."""
    assert image != candidate and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:_-]*@sha256:[0-9a-f]{64}",image)
    owner=uuid.uuid4().hex+uuid.uuid4().hex
    task=str(uuid.uuid4())
    tag=checkpoint.image_tag(owner,task)
    names=[]
    labels={"chat2api.dot.desktop":"1","chat2api.dot.owner":owner,
            "chat2api.dot.task":task,"chat2api.dot.base_image":image}
    original=runner.start_session_process
    def record_start(command,name):
        names.append(name)
        return original(command,name)

    def remove_owned(name):
        result=subprocess.run(["docker","inspect","--type","container",name],
                              capture_output=True,text=True,timeout=15)
        if result.returncode:
            if "No such" in result.stderr:
                return
            raise RuntimeError("Cannot inspect old-font synthetic desktop for cleanup")
        row,=json.loads(result.stdout)
        assert row["Name"]=="/"+name
        assert all(row["Config"]["Labels"].get(k)==v for k,v in labels.items())
        assert re.fullmatch(r"[0-9a-f]{64}",row["Id"])
        docker("rm","-f",row["Id"])

    with tempfile.TemporaryDirectory(prefix="dot-hosted-old-font-") as directory:
        key=Path(directory)/"key";key.write_bytes(os.urandom(32));key.chmod(0o600)
        state=Path(directory)/"state";state.mkdir(mode=0o700)
        update={"DOT_DESKTOP_SESSION_IMAGE":image,"DOT_DESKTOP_SESSION_ENABLED":"1",
                "DOT_DESKTOP_PERSISTENCE_ENABLED":"1","DOT_DESKTOP_ROOTFS_ENABLED":"1",
                "DOT_DESKTOP_ROOTFS_RUNTIME":"runsc-dot-rootfs",
                "DOT_DESKTOP_STATE_DIR":str(state),"DOT_DESKTOP_STATE_KEY_FILE":str(key)}
        previous={k:os.environ.get(k) for k in update}
        os.environ.update(update)
        runner.DESKTOP_ROOTFS_IMAGE_READY=lifecycle.image_supports_rootfs(image)
        assert runner.DESKTOP_ROOTFS_IMAGE_READY
        assert runner.require_desktop_rootfs_runtime(startup=True)=="runsc-dot-rootfs"
        runner.start_session_process=record_start
        try:
            def command(tool,args=None):
                return runner.desktop_command(owner,task,tool,args or {},manual=True)
            initial=jpeg_frame(command("start"))
            live=runner.DESKTOP_SESSIONS[owner]["name"]
            before=xlib_state(live,owner,task,image)
            print("Controlled old-font pre-launch availability:",
                  json.dumps({"8x13":before["bitmap_8x13"],"font_paths":before["font_paths"]}),flush=True)
            assert not before["bitmap_8x13"], "Old-font image unexpectedly supplies 8x13"
            result=command("open_app",{"app":"calculator"})
            deadline=time.monotonic()+8
            while time.monotonic()<deadline:
                assert jpeg_frame(result)==initial, "Old-font calculator unexpectedly changed the GUI frame"
                assert not result["data"][0]["active_window"], "Old-font calculator unexpectedly became active"
                time.sleep(.2)
                result=command("observe")
            report=diagnose_gui(live,owner,task,image)
            info=json.loads(report["xlib"]["stdout"])
            assert report["xlib"]["rc"]==0
            windows=calculator_windows(info)
            assert windows and all(row["map_state"]==0 for row in windows)
            assert not info["bitmap_8x13"]
            assert 'Cannot convert string "8x13" to type FontStruct' in report["direct_xcalc"]["stderr"]
            print("PASS: controlled old-font image exact 8x13 warning + unmapped Calculator + unchanged frame",flush=True)
            command("delete_task_state")
            assert owner not in runner.DESKTOP_SESSIONS
            gone=subprocess.run(["docker","inspect","--type","container",live],
                                capture_output=True,text=True,timeout=15)
            assert gone.returncode!=0 and "No such" in gone.stderr
        finally:
            runner.start_session_process=original
            if owner in runner.DESKTOP_SESSIONS:
                runner.close_session(owner,sessions=runner.DESKTOP_SESSIONS)
            for name in names:
                remove_owned(name)
            if lifecycle._inspect_image_for_cleanup(tag) is not None:
                lifecycle._verify_image(tag,owner,task,image)
                lifecycle.remove_owned_image(owner,task)
            checkpoint.clear_snapshot(state,owner,task)
            for k,v in previous.items():
                if v is None:os.environ.pop(k,None)
                else:os.environ[k]=v


def main():
    assert docker("context","inspect","--format","{{.Endpoints.docker.Host}}")=="unix:///var/run/docker.sock"
    image=os.environ["DOT_DESKTOP_SESSION_IMAGE"]
    old_font_baseline(os.environ["DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE"],image)
    owner=uuid.uuid4().hex+uuid.uuid4().hex
    task=str(uuid.uuid4())
    tag=checkpoint.image_tag(owner,task)
    names=[]
    labels={"chat2api.dot.desktop":"1","chat2api.dot.owner":owner,
            "chat2api.dot.task":task,"chat2api.dot.base_image":image}

    def remove_owned(name):
        result=subprocess.run(["docker","inspect","--type","container",name],
                              capture_output=True,text=True,timeout=15)
        if result.returncode:
            if "No such" in result.stderr:
                return
            raise RuntimeError("Cannot inspect synthetic desktop for cleanup")
        row,=json.loads(result.stdout)
        assert row["Name"]=="/"+name
        assert all(row["Config"]["Labels"].get(k)==v for k,v in labels.items())
        identity=row["Id"]
        assert re.fullmatch(r"[0-9a-f]{64}",identity)
        docker("rm","-f",identity)

    def argv(name, old=False):
        correct=runner.desktop_sandbox_command(name,image,owner,task,image)
        if not old:
            return correct
        # Faithful .417 argv differential: remove only the new owner suffix
        # on private desktop tmpfs mounts. No other Docker argument changes.
        baseline=correct.copy()
        changed=[]
        for i,value in enumerate(baseline[:-1]):
            if value=="--tmpfs" and baseline[i+1].startswith("/home/dot/"):
                assert baseline[i+1].endswith(SUFFIX)
                changed.append(baseline[i+1].split(":",1)[0])
                baseline[i+1]=baseline[i+1].removesuffix(SUFFIX)
        assert tuple(changed)==PATHS
        return baseline

    def run_probe(old):
        name="dot-"+uuid.uuid4().hex
        names.append(name)
        command=argv(name,old)
        idx=command.index(image)
        completed=subprocess.run(
            command[:idx+1]+["--signal=KILL","30s","python3","-I","-B","-c",PROBE,*PATHS],
            capture_output=True,text=True,timeout=45,check=True)
        rows=json.loads(completed.stdout)
        assert tuple(r["path"] for r in rows)==PATHS
        print("Old private mount metadata:" if old else "Corrected private mount metadata:",
              json.dumps(rows),flush=True)
        for row in rows:
            assert row["mode"]==0o700
            if old:
                assert row["uid"]==0 and row["gid"]==0 and row["write_errno"] in (1,13)
            else:
                assert row["uid"]==65532 and row["gid"]==65532 and row["write_errno"] is None
        remove_owned(name)

    with tempfile.TemporaryDirectory(prefix="dot-hosted-gui-") as directory:
        key=Path(directory)/"key"
        key.write_bytes(os.urandom(32));key.chmod(0o600)
        state=Path(directory)/"state";state.mkdir(mode=0o700)
        os.environ.update({
            "DOT_DESKTOP_SESSION_ENABLED":"1","DOT_DESKTOP_PERSISTENCE_ENABLED":"1",
            "DOT_DESKTOP_ROOTFS_ENABLED":"1","DOT_DESKTOP_ROOTFS_RUNTIME":"runsc-dot-rootfs",
            "DOT_DESKTOP_STATE_DIR":str(state),"DOT_DESKTOP_STATE_KEY_FILE":str(key),
        })
        runner.DESKTOP_ROOTFS_IMAGE_READY=lifecycle.image_supports_rootfs(image)
        assert runner.DESKTOP_ROOTFS_IMAGE_READY
        assert runner.require_desktop_rootfs_runtime(startup=True)=="runsc-dot-rootfs"
        original=runner.start_session_process
        def record_start(command,name):
            names.append(name)
            return original(command,name)
        runner.start_session_process=record_start
        try:
            run_probe(old=True)
            old_name="dot-"+uuid.uuid4().hex
            names.append(old_name)
            proc=subprocess.run(argv(old_name,old=True),
                                input=b'{"action":"start"}\n',capture_output=True,timeout=35)
            reply=json.loads(proc.stdout)
            assert reply=={"ok":False,"status":502,
                           "error_type":"PermissionError","error_stage":"start"}
            print("PASS: actual old GUI startup returns PermissionError with root-owned private tmpfs",flush=True)
            remove_owned(old_name)
            run_probe(old=False)
            def command(tool,args=None):
                return runner.desktop_command(owner,task,tool,args or {},manual=True)
            initial=jpeg_frame(command("start"))
            print("PASS: real runner IPC desktop start (800x450 JPEG)",flush=True)
            live=runner.DESKTOP_SESSIONS[owner]["name"]
            before=xlib_state(live,owner,task,image)
            print("Candidate font availability:",
                  json.dumps({"8x13":before["bitmap_8x13"],"font_paths":before["font_paths"]}),flush=True)
            assert before["bitmap_8x13"], "Candidate lacks required X11 8x13 bitmap font"
            result=command("open_app",{"app":"calculator"})
            deadline=time.monotonic()+8
            observations=[]
            while time.monotonic()<deadline:
                frame=jpeg_frame(result)
                raw_title=result["data"][0]["active_window"][:160]
                title=raw_title.lower()
                observations.append({"frame_sha256":frame,"changed":frame!=initial,"title":raw_title})
                if frame!=initial and ("xcalc" in title or "calculator" in title):
                    break
                time.sleep(.2)
                result=command("observe")
            else:
                print("Calculator frame/active-window observations:",json.dumps(observations),flush=True)
                try:
                    live=runner.DESKTOP_SESSIONS[owner]["name"]
                    diagnose_gui(live,owner,task,image)
                except Exception as diagnostic_error:
                    print("Synthetic GUI diagnostic incomplete:",type(diagnostic_error).__name__,flush=True)
                raise AssertionError("Calculator did not present a real changed GUI frame")
            visible=xlib_state(live,owner,task,image)
            assert any(row["map_state"]==2 for row in calculator_windows(visible))
            print("PASS: real mapped calculator window and changed GUI frame",flush=True)
            stale=command("click",{"x":1,"y":1,"frame_sha256":"0"*64})
            jpeg_frame(stale)
            assert stale["data"][0]["action_applied"] is False
            print("PASS: stale observed-frame GUI input refused",flush=True)
            active_name=runner.DESKTOP_SESSIONS[owner]["name"]
            command("delete_task_state")
            assert owner not in runner.DESKTOP_SESSIONS
            gone=subprocess.run(["docker","inspect","--type","container",active_name],
                                capture_output=True,text=True,timeout=15)
            assert gone.returncode!=0 and "No such" in gone.stderr
            print("PASS: actual runner synthetic task teardown (container absent)",flush=True)
        finally:
            runner.start_session_process=original
            if owner in runner.DESKTOP_SESSIONS:
                runner.close_session(owner,sessions=runner.DESKTOP_SESSIONS)
            for name in names:
                remove_owned(name)
            if lifecycle._inspect_image_for_cleanup(tag) is not None:
                lifecycle._verify_image(tag,owner,task,image)
                lifecycle.remove_owned_image(owner,task)
            checkpoint.clear_snapshot(state,owner,task)


if __name__=="__main__":
    main()
