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
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),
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
    assert (status,data,frame)==("completed","","")
    assert calls==[("move",960,540),("click",)]
    assert len(checks)==2 and fake.FAILSAFE is True


def test_agent_click_aborts_if_frame_changes_before_input(monkeypatch):
    digests=iter(["a"*64,"b"*64])
    calls=[]
    fake=SimpleNamespace(FAILSAFE=False,size=lambda:(1920,1080),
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
