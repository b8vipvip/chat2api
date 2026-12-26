import base64
import hashlib
import importlib.util
import io
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


SCRIPT=Path(__file__).resolve().parents[1]/"scripts"/"dot_local_client.py"
SPEC=importlib.util.spec_from_file_location("dot_local_client_test",SCRIPT)
client=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(client)


def test_capture_frame_is_letterboxed_and_hashes_pixels(monkeypatch):
    from PIL import Image,ImageGrab
    monkeypatch.setattr(ImageGrab,"grab",lambda:Image.new("RGB",(1920,1080),(40,80,120)))
    data,digest,size=client.capture_frame()
    decoded=base64.b64decode(data,validate=True)
    with Image.open(io.BytesIO(decoded)) as image:
        assert image.size==(800,450)
    assert size==(1920,1080)
    assert len(digest)==64 and all(ch in "0123456789abcdef" for ch in digest)


def test_frame_coordinate_mapping_accounts_for_letterbox():
    assert client.map_frame_coordinates(400,225,(1920,1080))==(960,540)
    assert client.map_frame_coordinates(40,225,(1920,1200))==(0,600)
    with pytest.raises(ValueError):
        client.map_frame_coordinates(20,225,(1920,1200))


def test_agent_click_requires_local_confirmation_and_unchanged_frame(monkeypatch):
    digest="a"*64
    calls=[]
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),position=lambda:(960,540),
        moveTo=lambda x,y,**kwargs:calls.append(("move",x,y)),
        click=lambda:calls.append(("click",)))
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(client,"capture_frame",lambda:("encoded",digest,(1920,1080)))
    monkeypatch.setattr(client.time,"sleep",lambda _:None)
    answers=iter(["YES","YES"])
    monkeypatch.setattr("builtins.input",lambda _:next(answers))
    checks=[]
    status,data,frame=client.execute_local_job(
        {"action":"click_once","share_with_model":True,
         "arguments":{"x":400,"y":225,"frame_sha256":digest}},
        lambda:checks.append(True),lambda *_:None,allow_input=True)
    assert (status,data,frame)==("completed","encoded",digest)
    assert calls==[("move",960,540),("click",)]
    assert len(checks)==5 and fake.FAILSAFE is True


def test_agent_click_returns_fresh_post_action_frame_for_next_step(monkeypatch):
    frames=iter([
        ("before","a"*64,(1920,1080)),
        ("before-again","a"*64,(1920,1080)),
        ("after-move","a"*64,(1920,1080)),
        ("after","b"*64,(1920,1080)),
    ])
    calls=[]
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),position=lambda:(960,540),
        moveTo=lambda x,y,**kwargs:calls.append(("move",x,y)),
        click=lambda:calls.append(("click",)))
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(client,"capture_frame",lambda:next(frames))
    monkeypatch.setattr(client.time,"sleep",lambda _:None)
    answers=iter(["YES","YES"])
    monkeypatch.setattr("builtins.input",lambda _:next(answers))
    checks=[]
    status,data,digest=client.execute_local_job(
        {"action":"click_once","share_with_model":True,
         "arguments":{"x":400,"y":225,"frame_sha256":"a"*64}},
        lambda:checks.append(True),lambda *_:None,allow_input=True)
    assert (status,data,digest)==("completed","after","b"*64)
    assert calls==[("move",960,540),("click",)]
    assert len(checks)==5


def test_agent_click_aborts_if_frame_changes_before_input(monkeypatch):
    digests=iter(["a"*64,"b"*64])
    calls=[]
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),position=lambda:(960,540),
        moveTo=lambda *args,**kwargs:calls.append(("move",)),
        click=lambda:calls.append(("click",)))
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(client,"capture_frame",lambda:("encoded",next(digests),(1920,1080)))
    monkeypatch.setattr(client.time,"sleep",lambda _:None)
    answers=iter(["YES","YES"])
    monkeypatch.setattr("builtins.input",lambda _:next(answers))
    status,data,frame=client.execute_local_job(
        {"action":"click_once","share_with_model":True,
         "arguments":{"x":400,"y":225,"frame_sha256":"a"*64}},
        lambda:None,lambda *_:None,allow_input=True)
    assert (status,data,frame)==("denied","","")
    assert calls==[]


def test_agent_input_is_denied_without_local_opt_in():
    status,data,frame=client.execute_local_job(
        {"action":"navigation_key","share_with_model":True,
         "arguments":{"key":"enter","frame_sha256":"a"*64}},
        lambda:None,lambda *_:None,allow_input=False)
    assert (status,data,frame)==("denied","","")



def test_selected_text_reads_only_regular_bounded_utf8_file_and_requires_confirmation(tmp_path):
    path=tmp_path/"notes.txt"
    path.write_text("hello",encoding="utf-8")
    checks=[]
    assert client.read_selected_text(path,lambda:checks.append(True),lambda:True)==("completed","hello","")
    assert len(checks)==2
    assert client.read_selected_text(path,lambda:None,lambda:False)==("denied","","")
    path.write_bytes(b"\x00binary")
    with pytest.raises(ValueError,match="binary"):
        client.read_selected_text(path,lambda:None,lambda:True)
    path.write_bytes(b"x"*8193)
    with pytest.raises(ValueError,match="too large"):
        client.read_selected_text(path,lambda:None,lambda:True)


def test_selected_text_rejects_symlink(tmp_path):
    target=tmp_path/"private.txt"
    target.write_text("private",encoding="utf-8")
    link=tmp_path/"selected.txt"
    link.symlink_to(target)
    with pytest.raises(ValueError,match="regular file"):
        client.read_selected_text(link,lambda:None,lambda:True)


def test_selected_text_rejects_symlink_swap_between_validation_and_open(monkeypatch,tmp_path):
    selected=tmp_path/"selected.txt"
    target=tmp_path/"target.txt"
    selected.write_text("safe",encoding="utf-8")
    target.write_text("private",encoding="utf-8")
    real_open=client.os.open
    swapped=False
    def race_open(path,flags,*args,**kwargs):
        nonlocal swapped
        if not swapped:
            swapped=True
            Path(path).unlink()
            Path(path).symlink_to(target)
        return real_open(path,flags,*args,**kwargs)
    monkeypatch.setattr(client.os,"open",race_open)
    with pytest.raises((OSError,ValueError)):
        client.read_selected_text(selected,lambda:None,lambda:True)



def test_local_preview_stream_is_paced_and_bounded(monkeypatch):
    now=[0.0]
    uploads=[]
    checks=[]
    monkeypatch.setattr(client,"LOCAL_PREVIEW_FPS",2)
    monkeypatch.setattr(client,"LOCAL_PREVIEW_DURATION_SECONDS",3)
    monkeypatch.setattr(client,"LOCAL_PREVIEW_MAX_FRAMES",6)
    monkeypatch.setattr(client.time,"monotonic",lambda:now[0])
    monkeypatch.setattr(client.time,"sleep",lambda seconds:now.__setitem__(0,now[0]+seconds))
    monkeypatch.setattr(client,"capture_jpeg",lambda:"jpeg")
    monkeypatch.setattr("builtins.input",lambda _: "YES")
    result=client.execute_local_job({"action":"preview","arguments":{}},
        lambda:checks.append(now[0]),lambda sequence,data:uploads.append((sequence,now[0],data)))
    assert result==("completed","","")
    assert [row[0] for row in uploads]==[1,2,3,4,5,6]
    assert [row[1] for row in uploads]==pytest.approx([0,.5,1,1.5,2,2.5])
    assert all(row[2]=="jpeg" for row in uploads)
    assert len(checks)==6



def test_local_preview_can_be_stopped_by_user_and_completed(monkeypatch):
    now=[0.0]
    uploads=[]
    monkeypatch.setattr(client,"LOCAL_PREVIEW_FPS",2)
    monkeypatch.setattr(client,"LOCAL_PREVIEW_DURATION_SECONDS",30)
    monkeypatch.setattr(client,"LOCAL_PREVIEW_MAX_FRAMES",60)
    monkeypatch.setattr(client.time,"monotonic",lambda:now[0])
    monkeypatch.setattr(client.time,"sleep",lambda seconds:now.__setitem__(0,now[0]+seconds))
    monkeypatch.setattr(client,"capture_jpeg",lambda:"jpeg")
    monkeypatch.setattr("builtins.input",lambda _: "YES")
    def upload(sequence,data):
        uploads.append((sequence,data))
        if sequence==2:
            raise KeyboardInterrupt()
    result=client.execute_local_job({"action":"preview","arguments":{}},lambda:None,upload)
    assert result==("completed","","")
    assert uploads==[(1,"jpeg"),(2,"jpeg")]


def test_preview_completion_window_covers_full_preview_lease():
    assert client.completion_window_seconds("preview")==client.LOCAL_PREVIEW_DURATION_SECONDS+115
    assert client.completion_window_seconds("screenshot")==115


def test_preview_cancel_before_first_frame_reports_failed_job(monkeypatch):
    monkeypatch.setattr("builtins.input",lambda _: "YES")
    def stop_before_capture():
        raise KeyboardInterrupt()
    result=client.execute_local_job({"action":"preview","arguments":{}},
        stop_before_capture,lambda *_:None)
    assert result==("failed","","")


def test_agent_input_failure_reports_uncertain_outcome(monkeypatch,capsys):
    digest="a"*64
    calls=[]
    def click():
        calls.append("click")
        raise RuntimeError("response lost after input")
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),position=lambda:(960,540),
        moveTo=lambda *args,**kwargs:calls.append("move"),click=click)
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(client,"capture_frame",lambda:("encoded",digest,(1920,1080)))
    monkeypatch.setattr(client.time,"sleep",lambda _:None)
    answers=iter(["YES","YES"])
    monkeypatch.setattr("builtins.input",lambda _:next(answers))
    status,_,_=client.execute_local_job(
        {"action":"click_once","share_with_model":True,
         "arguments":{"x":400,"y":225,"frame_sha256":digest}},
        lambda:None,lambda *_:None,allow_input=True)
    assert status=="failed"
    assert calls==["move","click"]
    assert "outcome is uncertain" in capsys.readouterr().out


def test_preview_failure_does_not_claim_no_frames_were_uploaded(monkeypatch,capsys):
    now=[0.0]
    uploads=[]
    monkeypatch.setattr(client,"LOCAL_PREVIEW_FPS",2)
    monkeypatch.setattr(client,"LOCAL_PREVIEW_DURATION_SECONDS",3)
    monkeypatch.setattr(client,"LOCAL_PREVIEW_MAX_FRAMES",6)
    monkeypatch.setattr(client.time,"monotonic",lambda:now[0])
    monkeypatch.setattr(client.time,"sleep",lambda seconds:now.__setitem__(0,now[0]+seconds))
    monkeypatch.setattr(client,"capture_jpeg",lambda:"jpeg")
    monkeypatch.setattr("builtins.input",lambda _:"YES")
    def upload(sequence,data):
        if sequence==2:
            raise RuntimeError("server rejected frame")
        uploads.append(sequence)
    result=client.execute_local_job({"action":"preview","arguments":{}},lambda:None,upload)
    assert result==("failed","","")
    assert uploads==[1]
    assert "previously accepted frames may remain" in capsys.readouterr().out



def test_selected_text_rejects_hard_link(tmp_path):
    target=tmp_path/"private.txt"
    target.write_text("private",encoding="utf-8")
    linked=tmp_path/"selected.txt"
    linked.hardlink_to(target)
    with pytest.raises(ValueError,match="Hard-linked"):
        client.read_selected_text(linked,lambda:None,lambda:True)

def test_local_device_credential_roundtrip_and_private_storage(tmp_path):
    path=tmp_path/"private"/"device.bin"
    config={"server":"https://chat2api.example.test","name":"Office PC",
            "id":"a"*32,"token":"b"*64}
    client.save_device_config(path,config)
    loaded=client.load_device_config(path)
    assert loaded=={"version":1,"server":config["server"],"name":config["name"],
                    "id":config["id"],"token":config["token"],"protocol":2}
    if client.os.name=="nt":
        assert config["token"].encode() not in path.read_bytes()
    else:
        assert path.stat().st_mode&0o077==0
    assert client.forget_device_config(path) is True
    with pytest.raises(FileNotFoundError):
        client.load_device_config(path)


def test_local_device_credential_rejects_broad_permissions_and_symlinks(tmp_path):
    path=tmp_path/"device.json"
    client.save_device_config(path,{"server":"https://chat2api.example.test","name":"PC",
                                    "id":"a"*32,"token":"b"*64})
    if client.os.name!="nt":
        path.chmod(0o644)
        with pytest.raises(ValueError,match="Unsafe local device config"):
            client.load_device_config(path)
        path.chmod(0o600)
    alias=tmp_path/"alias.json"
    try:
        alias.symlink_to(path)
    except (OSError,NotImplementedError):
        if client.os.name=="nt":
            pytest.skip("Windows runner does not allow unprivileged symlink creation")
        raise
    with pytest.raises(ValueError,match="Unsafe local device config"):
        client.load_device_config(alias)


def test_local_device_config_rejects_credentials_and_non_https_origins(tmp_path):
    path=tmp_path/"device.json"
    with pytest.raises(ValueError,match="HTTPS server origin"):
        client.save_device_config(path,{"server":"http://chat2api.example.test","name":"PC",
                                        "id":"a"*32,"token":"b"*64})
    with pytest.raises(ValueError,match="Invalid local device config"):
        client.save_device_config(path,{"server":"https://chat2api.example.test","name":"PC",
                                        "id":"bad","token":"b"*64})

def test_save_device_config_rejects_symlink_parent_before_changing_target_permissions(tmp_path):
    if client.os.name=="nt":
        pytest.skip("POSIX directory-fd symlink protection is tested on Unix")
    real=tmp_path/"real"
    real.mkdir(mode=0o755)
    real.chmod(0o755)
    alias=tmp_path/"alias"
    alias.symlink_to(real,target_is_directory=True)
    before=real.stat().st_mode&0o777
    with pytest.raises((OSError,ValueError)):
        client.save_device_config(alias/"device.json",{
            "server":"https://chat2api.example.test","name":"PC","id":"a"*32,"token":"b"*64})
    assert real.stat().st_mode&0o777==before
    assert not (real/"device.json").exists()


def test_save_device_config_rejects_dangling_final_symlink(tmp_path):
    if client.os.name=="nt":
        pytest.skip("Unprivileged symlink creation is not guaranteed on Windows")
    target=tmp_path/"missing-target"
    alias=tmp_path/"device.json"
    alias.symlink_to(target)
    with pytest.raises(ValueError,match="unsafe local device config"):
        client.save_device_config(alias,{
            "server":"https://chat2api.example.test","name":"PC","id":"a"*32,"token":"b"*64})
    assert alias.is_symlink()
    assert not target.exists()


def test_selected_text_rejects_mutation_during_read(monkeypatch,tmp_path):
    path=tmp_path/"changing.txt"
    path.write_text("stable",encoding="utf-8")
    real_fdopen=client.os.fdopen

    class MutatingReader:
        def __init__(self,fd,*args,**kwargs):
            self.stream=real_fdopen(fd,*args,**kwargs)
        def __enter__(self):
            return self
        def read(self,limit):
            value=self.stream.read(limit)
            path.write_text("changed while reading",encoding="utf-8")
            return value
        def __exit__(self,*args):
            self.stream.close()

    monkeypatch.setattr(client.os,"fdopen",lambda fd,*args,**kwargs:MutatingReader(fd,*args,**kwargs))
    with pytest.raises(ValueError,match="changed while reading"):
        client.read_selected_text(path,lambda:None,lambda:True)

def test_local_device_polling_is_responsive_and_uses_bounded_backoff():
    assert client.local_device_poll_delay(5,False)==5
    assert client.local_device_poll_delay(5,True)==10
    assert client.local_device_poll_delay(10,True)==20
    assert client.local_device_poll_delay(40,True)==60
    assert client.local_device_poll_delay(60,True)==60
    assert client.local_device_poll_delay(60,False)==5



def test_windows_dot_client_build_embeds_current_release_version():
    root=Path(__file__).resolve().parents[1]
    build=(root/"scripts"/"build_dot_local_client.ps1").read_text(encoding="utf-8")
    version=(root/"scripts"/"dot_local_client_version.txt").read_text(encoding="utf-8")
    assert "--version-file scripts/dot_local_client_version.txt" in build
    assert "filevers=(0, 22, 312, 0)" in version
    assert "prodvers=(0, 22, 312, 0)" in version
    assert 'StringStruct("ProductVersion", "0.22.312")' in version
    assert 'StringStruct("OriginalFilename", "Chat2API-Dot-LocalClient.exe")' in version

@pytest.mark.parametrize("fault", ["hover", "revoked", "geometry", "pointer"])
def test_agent_click_rechecks_binding_after_pointer_move(monkeypatch, capsys, fault):
    """A move may trigger a hover UI or lose the authorization before click."""
    digest="a"*64
    calls=[]
    moved=False
    def move(*args, **kwargs):
        nonlocal moved
        moved=True
        calls.append("move")
    def capture():
        return ("encoded","b"*64 if moved and fault=="hover" else digest,
                (1280,720) if moved and fault=="geometry" else (1920,1080))
    def check():
        if moved and fault=="revoked":
            raise ValueError("claim revoked")
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),moveTo=move,
                         position=lambda:(800,500) if fault=="pointer" else (960,540),
                         click=lambda:calls.append("click"))
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(client,"capture_frame",capture)
    monkeypatch.setattr(client.time,"sleep",lambda _:None)
    answers=iter(["YES","YES"])
    monkeypatch.setattr("builtins.input",lambda _:next(answers))
    result=client.execute_local_job(
        {"action":"click_once","share_with_model":True,
         "arguments":{"x":400,"y":225,"frame_sha256":digest}},
        check,lambda *_:None,allow_input=True)
    assert result==(("failed" if fault=="revoked" else "denied"),"","")
    assert calls==["move"]
    assert "click was not sent" in capsys.readouterr().out


@pytest.mark.parametrize("receipt", [None, [], {}, {"ok":False}, {"ok":1}, {"ok":"true"}])
def test_claim_check_requires_explicit_true_receipt(monkeypatch, receipt):
    monkeypatch.setattr(client,"post",lambda *args, **kwargs:receipt)
    with pytest.raises(ValueError,match="claim"):
        client.check_device_claim(None,"https://example.invalid","/job","claim","token")


def test_claim_check_accepts_exact_authority_receipt(monkeypatch):
    calls=[]
    def post(*args):
        calls.append(args)
        return {"ok":True}
    monkeypatch.setattr(client,"post",post)
    client.check_device_claim("opener","https://example.invalid","/job","claim","token")
    assert calls==[("opener","https://example.invalid","/job/check",{"claim":"claim"},"token")]
