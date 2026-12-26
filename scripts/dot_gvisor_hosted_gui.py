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
import threading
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
translate=sig('XTranslateCoordinates',[D,W,W,I,I,c.POINTER(I),c.POINTER(I),c.POINTER(W)],I)
class ClassHint(c.Structure):
    _fields_=[('res_name',D),('res_class',D)]
class_hint=sig('XGetClassHint',[D,W,c.POINTER(ClassHint)],I)
display=open_display(None)
if not display: raise RuntimeError('XOpenDisplay failed')
root=root_window(display)
rows=[]
def describe_window(window):
    if not window:return None
    a=Attributes()
    if not attributes(display,window,c.byref(a)):return None
    name_ptr=D();title=''
    if fetch_name(display,window,c.byref(name_ptr)) and name_ptr:
        title=c.string_at(name_ptr).decode('utf-8','replace')[:160]
        free(name_ptr)
    hint=ClassHint();wm_class=[]
    if class_hint(display,window,c.byref(hint)):
        try:
            for value in (hint.res_name,hint.res_class):
                if value:wm_class.append(c.string_at(value).decode('utf-8','replace')[:80])
        finally:
            for value in (hint.res_name,hint.res_class):
                if value:free(value)
    root_x=I();root_y=I();child=W()
    translated=translate(display,window,root,0,0,c.byref(root_x),c.byref(root_y),c.byref(child))
    return {'id':window,'title':title,'wm_class':wm_class,'map_state':a.map_state,
            'geometry':[a.x,a.y,a.width,a.height],
            'root_position':[root_x.value,root_y.value] if translated else None}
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
    active=prop('_NET_ACTIVE_WINDOW')
    values=active.get('values',[])
    active_id=values[0] if active.get('rc')==0 and active.get('format')==32 and active.get('count')==1 and len(values)==1 else 0
    print(json.dumps({'root':root,'windows':rows,'focus':focused.value,
        'wm_check':prop('_NET_SUPPORTING_WM_CHECK'),'active':active,
        'active_window':describe_window(active_id),'focus_window':describe_window(focused.value) if focused.value>1 else None,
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
    rows=list(state["windows"])
    active=state.get("active_window")
    if isinstance(active,dict) and not any(row["id"]==active["id"] for row in rows):
        rows.append(active)
    return [row for row in rows if "calculator" in row["title"].lower() or "xcalc" in row["title"].lower()]


def active_calculator(state):
    property_=state.get("active") or {}
    active=state.get("active_window")
    if not isinstance(active,dict) or property_.get("values")!=[active.get("id")]:
        return False
    title=active["title"].lower()
    classes=[value.lower() for value in active["wm_class"]]
    geometry=active["geometry"]
    return (active["map_state"]==2 and ("calculator" in title or "xcalc" in title)
            and (not classes or any("xcalc" in value for value in classes))
            and len(geometry)==4 and geometry[2]>=80 and geometry[3]>=60)


def wm_ready(state):
    row=state.get("wm_check") or {}
    return row.get("rc")==0 and row.get("format")==32 and row.get("count")==1 and bool(row.get("values"))


def stabilize_frame(command,live,owner,task,image,result,state):
    """Require bounded repeatable GUI baseline and actual WM registration."""
    started=time.monotonic()
    deadline=started+3
    previous=jpeg_frame(result)
    same=1
    while time.monotonic()<deadline:
        if same>=3:
            state=xlib_state(live,owner,task,image)
            if wm_ready(state):
                return previous,{"stable":True,"wm_ready":True,
                                 "wait_ms":round((time.monotonic()-started)*1000)}
        time.sleep(.2)
        current=jpeg_frame(command("observe"))
        same=same+1 if current==previous else 1
        previous=current
    state=xlib_state(live,owner,task,image)
    status={"stable":False,"wm_ready":wm_ready(state),"equal_frames":same,
            "wait_ms":round((time.monotonic()-started)*1000)}
    print("Synthetic GUI stable-baseline window expired:",json.dumps(status),flush=True)
    return previous,status


def observe_calculator(command,live,owner,task,image,initial):
    """Measure all variants for the same full interval; a changing background
    alone is not a mapped Calculator or a successful GUI frame.
    """
    result=command("open_app",{"app":"calculator"})
    started=time.monotonic()
    deadline=started+8
    observations=[]
    first_mapped_ms=None
    while True:
        frame=jpeg_frame(result)
        title=result["data"][0]["active_window"][:160]
        changed=frame!=initial
        if first_mapped_ms is None and changed and ("xcalc" in title.lower() or "calculator" in title.lower()):
            state=xlib_state(live,owner,task,image)
            if active_calculator(state):
                first_mapped_ms=round((time.monotonic()-started)*1000)
        observations.append({"frame_sha256":frame,"changed":changed,"title":title})
        remaining=deadline-time.monotonic()
        if remaining<=0:
            break
        time.sleep(min(.2,remaining))
        result=command("observe")
    state=xlib_state(live,owner,task,image)
    windows=calculator_windows(state)
    final_mapped=active_calculator(state)
    return {"mapped":first_mapped_ms is not None and final_mapped,
            "first_mapped_ms":first_mapped_ms,"final_mapped":final_mapped,
            "any_frame_changed":any(row["changed"] for row in observations),
            "final_calculator_windows":windows,"final_active_window":state.get("active_window"),"observations":observations}


def controlled_gui_trial(image, candidate, *, expect_old, stabilize, without_readiness):
    """Same corrected ownership, real IPC, same eight-second app observation."""
    assert (image != candidate)==expect_old and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./:_-]*@sha256:[0-9a-f]{64}",image)
    owner=uuid.uuid4().hex+uuid.uuid4().hex
    task=str(uuid.uuid4())
    tag=checkpoint.image_tag(owner,task)
    names=[]
    labels={"chat2api.dot.desktop":"1","chat2api.dot.owner":owner,
            "chat2api.dot.task":task,"chat2api.dot.base_image":image}
    original=runner.start_session_process
    def record_start(command,name,**kwargs):
        names.append(name)
        if without_readiness:
            # Synthetic control only: exact same image and sandbox argv, but
            # load the real child with its new readiness method omitted.
            assert command[-4:]==["python3","-I","-B","/opt/dot/desktop.py"]
            loader=("import importlib.util; "
                    "s=importlib.util.spec_from_file_location('desktop','/opt/dot/desktop.py'); "
                    "d=importlib.util.module_from_spec(s);s.loader.exec_module(d); "
                    "d.Desktop.wait_window_manager_ready=lambda self,wm:None; d.main()")
            command=command[:-1]+["-c",loader]
        return original(command,name,**kwargs)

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

    with tempfile.TemporaryDirectory(prefix="dot-hosted-font-trial-") as directory:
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
            started=time.monotonic()
            result=command("start")
            live=runner.DESKTOP_SESSIONS[owner]["name"]
            before=xlib_state(live,owner,task,image)
            assert bool(before["bitmap_8x13"])!=expect_old, "Unexpected X11 8x13 availability"
            label=("old-font" if expect_old else "new-font")+("-stable-control" if stabilize else "-immediate")+("-no-barrier" if without_readiness else "-production-barrier")
            print("Controlled trial pre-launch:",label,json.dumps({
                "8x13":before["bitmap_8x13"],"font_paths":before["font_paths"],
                "wm_ready_at_first_frame":wm_ready(before),
                "start_ms":round((time.monotonic()-started)*1000),
            }),flush=True)
            if stabilize:
                initial,readiness=stabilize_frame(command,live,owner,task,image,result,before)
            else:
                initial=jpeg_frame(result)
                readiness={"stable":False,"wm_ready":wm_ready(before),"wait_ms":0}
            measured=observe_calculator(command,live,owner,task,image,initial)
            measured.update({"label":label,"readiness":readiness,"8x13":before["bitmap_8x13"]})
            if expect_old or without_readiness or not measured["mapped"]:
                report=diagnose_gui(live,owner,task,image)
                direct=report.get("direct_xcalc") or {}
                measured["direct_8x13_warning"]='Cannot convert string "8x13" to type FontStruct' in direct.get("stderr","")
            print("Actual controlled trial result:",json.dumps(measured),flush=True)
            command("delete_task_state")
            assert owner not in runner.DESKTOP_SESSIONS
            gone=subprocess.run(["docker","inspect","--type","container",live],
                                capture_output=True,text=True,timeout=15)
            assert gone.returncode!=0 and "No such" in gone.stderr
            return measured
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
    old_image=os.environ["DOT_HOSTED_OLD_FONT_DESKTOP_IMAGE"]
    old_immediate=controlled_gui_trial(old_image,image,expect_old=True,stabilize=False,without_readiness=True)
    old_stable=controlled_gui_trial(old_image,image,expect_old=True,stabilize=True,without_readiness=True)
    new_immediate=controlled_gui_trial(image,image,expect_old=False,stabilize=False,without_readiness=True)
    new_ready=controlled_gui_trial(image,image,expect_old=False,stabilize=False,without_readiness=False)
    print("Controlled comparison before mandatory production candidate:",json.dumps({
        "old_immediate_mapped":old_immediate["mapped"],"old_stable_mapped":old_stable["mapped"],
        "old_frame_or_background_changed":old_immediate["any_frame_changed"] or old_stable["any_frame_changed"],
        "old_direct_font_warning":old_immediate.get("direct_8x13_warning") or old_stable.get("direct_8x13_warning"),
        "new_immediate_without_barrier_mapped":new_immediate["mapped"],
        "new_production_barrier_mapped":new_ready["mapped"],
        "new_direct_font_warning":new_immediate.get("direct_8x13_warning"),
        "font_causal_claim":False,
    }),flush=True)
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
        def record_start(command,name,**kwargs):
            names.append(name)
            return original(command,name,**kwargs)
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
            result=command("start")
            jpeg_frame(result)
            print("PASS: real runner IPC desktop start (800x450 JPEG)",flush=True)
            assert runner.desktop_rootfs_pending_start(state,owner,task) is None
            assert not runner.desktop_rootfs_pending_path(state,owner,task).exists()
            print("PASS: actual first IPC and live immutable identity resolved durable startup receipt",flush=True)
            live=runner.DESKTOP_SESSIONS[owner]["name"]
            before=xlib_state(live,owner,task,image)
            print("Candidate font availability:",
                  json.dumps({"8x13":before["bitmap_8x13"],"font_paths":before["font_paths"]}),flush=True)
            assert before["bitmap_8x13"], "Candidate lacks required X11 8x13 bitmap font"
            initial=jpeg_frame(result)
            assert wm_ready(before), "Production start returned without WM identity"
            measured=observe_calculator(command,live,owner,task,image,initial)
            measured["production_wm_ready"]=wm_ready(before)
            print("Mandatory production-ready GUI result:",json.dumps(measured),flush=True)
            if not measured["mapped"]:
                diagnose_gui(live,owner,task,image)
                raise AssertionError("Calculator did not present a real changed GUI frame with map_state2")
            print("PASS: real mapped calculator window and changed GUI frame",flush=True)
            stale=command("click",{"x":1,"y":1,"frame_sha256":"0"*64})
            jpeg_frame(stale)
            assert stale["data"][0]["action_applied"] is False
            print("PASS: stale observed-frame GUI input refused",flush=True)
            # Real child IPC cancellation evidence, not a synthetic reply.
            # Inject revocation only after a successful first write to this
            # exact owned child; the actual save response must be drained.
            os.environ["DOT_DESKTOP_AUTOSAVE_ENABLED"]="1"
            command("enable_autosave")
            session=runner.DESKTOP_SESSIONS[owner]
            assert session["task"]==task and session["rootfs"] is True
            cancel=threading.Event()
            session["autosave_cancel"]=cancel
            fd=session["process"].stdin.fileno()
            original_write=runner.os.write
            original_loads=runner.json.loads
            dispatched=[]
            completed_export=[]
            def inspect_actual_reply(*args,**kwargs):
                value=original_loads(*args,**kwargs)
                if (isinstance(value,dict) and value.get("ok") is True
                        and isinstance(value.get("workspace"),list)
                        and isinstance(value.get("environment"),dict)):
                    completed_export.append(True)
                return value
            def revoke_after_write(target,data):
                count=original_write(target,data)
                if target==fd and count>0 and not dispatched:
                    dispatched.append(count)
                    session["autosave"]=False
                    session["autosave_status"]="disabled"
                    cancel.set()
                return count
            runner.os.write=revoke_after_write
            runner.json.loads=inspect_actual_reply
            try:
                runner.desktop_autosave_worker(owner,session,cancel)
            finally:
                runner.os.write=original_write
                runner.json.loads=original_loads
            assert completed_export==[True], "No successful actual child export drained"
            assert dispatched and cancel.is_set() and session["autosave"] is False
            assert session["autosave_status"]=="disabled" and session["autosave_cancel"] is None
            assert runner.DESKTOP_SESSIONS.get(owner) is session
            assert runner.desktop_checkpoint(owner,task,include_environment=True,allow_missing=True) is None
            assert not lifecycle.snapshot_exists(state,owner,task)
            # A stale save reply contains a workspace payload and is rejected
            # by desktop_command; require the next actual foreground frame.
            after_cancel=command("observe")
            after_frame=jpeg_frame(after_cancel)
            assert "workspace" not in after_cancel and "environment" not in after_cancel
            # Desktop.command preserves xdotool's trailing LF, whereas the
            # direct XFetchName returns the actual title without it. Require
            # exact agreement (allow this one delimiter only), and the same
            # real active client identity that mapped before cancellation.
            post_state=xlib_state(live,owner,task,image)
            post_active=post_state.get("active_window")
            pre_active=measured["final_active_window"]
            raw_title=after_cancel["data"][0].get("active_window")
            print("Post-cancellation actual foreground identity:",json.dumps({
                "raw_title":raw_title[:160] if isinstance(raw_title,str) else None,
                "frame_sha256":after_frame,"before":pre_active,"after":post_active,
                "active_property":post_state.get("active"),
                "no_workspace_payload":True,
            }),flush=True)
            assert active_calculator(post_state)
            assert pre_active["title"]==post_active["title"]=="Calculator"
            assert post_active["id"]==pre_active["id"]
            assert post_active["wm_class"]==pre_active["wm_class"]==["xcalc","XCalc"]
            assert post_active["geometry"]==pre_active["geometry"]
            assert raw_title in (post_active["title"],post_active["title"]+"\n")
            assert after_cancel["data"][0]["autosave_enabled"] is False
            print("PASS: real dispatched autosave revoked, owned reply drained; next Calculator observation valid; no workspace/rootfs commit",flush=True)
            active_name=runner.DESKTOP_SESSIONS[owner]["name"]
            command("delete_task_state")
            assert owner not in runner.DESKTOP_SESSIONS
            gone=subprocess.run(["docker","inspect","--type","container",active_name],
                                capture_output=True,text=True,timeout=15)
            assert gone.returncode!=0 and "No such" in gone.stderr
            print("PASS: actual runner synthetic task teardown (container absent)",flush=True)
            # Both real production-barrier trials must map. The no-barrier
            # control records either outcome; it cannot satisfy acceptance.
            assert old_stable["readiness"]["stable"] and old_stable["readiness"]["wm_ready"], "Old stable-frame/WM baseline incomplete"
            assert new_ready["mapped"], "Candidate production readiness trial failed"
            assert not new_immediate.get("direct_8x13_warning"), "Corrected image still reported the missing bitmap font"
            if old_immediate["mapped"] or old_stable["mapped"]:
                print("CONTROL RESULT: old font image mapped a Calculator. Font availability improved; missing font is not proven mapping cause.",flush=True)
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
