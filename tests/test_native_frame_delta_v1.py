import base64
import io
import pytest
from PIL import Image
from app.native_frame_delta_v1 import FrameBases, decode_frame, digest_png, clock_sample


def raster(color):
    image = Image.new("RGBA", (32,32), color)
    image.putpixel((0,0), (0,0,0,255))
    buf=io.BytesIO()
    image.save(buf,format="PNG")
    return {"tag":"canvas_raster","width":32,"height":32,"png":base64.b64encode(buf.getvalue()).decode()}


def test_full_delta_unchanged_and_wrong_base():
    a,b=raster((255,0,0,255)),raster((0,255,0,255))
    socket=object()
    cache=FrameBases()
    key=("owner","req",1,0,"worker")
    raw,canon=decode_frame({"frame":a},None)
    cache.put(key,socket,raw,canon)
    base=cache.get(key,socket)
    old,new=a["png"],b["png"]
    prefix=0
    while prefix<min(len(old),len(new)) and old[prefix]==new[prefix]:
        prefix+=1
    suffix=0
    while suffix<min(len(old),len(new))-prefix and old[-1-suffix]==new[-1-suffix]:
        suffix+=1
    delta={"frame_mode":"delta","base_sha256":base.digest,"source_sha256":digest_png(new),
           "frame_delta":{"prefix":prefix,"suffix":suffix,"middle":new[prefix:len(new)-suffix if suffix else len(new)]}}
    rebuilt,verified=decode_frame(delta,base)
    assert rebuilt==b
    assert verified==decode_frame({"frame":b},None)[1]
    assert decode_frame({"frame_mode":"unchanged","base_sha256":base.digest,"source_sha256":base.digest},base)==(raw,canon)
    for invalid in [
        {**delta,"source_sha256":"0"*64},
        {**delta,"base_sha256":"0"*64},
        {**delta,"frame_delta":{"prefix":len(old)+1,"suffix":0,"middle":""}},
        {**delta,"frame_delta":{"prefix":0,"suffix":0,"middle":"A"*700000}},
        {**delta,"frame":a},
    ]:
        with pytest.raises(ValueError):
            decode_frame(invalid,base)
    with pytest.raises(ValueError):
        decode_frame(delta,None)


def test_base_cache_bounds_and_socket_isolation():
    a=raster((255,0,0,255))
    raw,canonical=decode_frame({"frame":a},None)
    cache=FrameBases(max_entries=2,max_bytes=100000)
    socket=object()
    for i in range(3):
        cache.put(("owner",i),socket,raw,canonical)
    assert len(cache.entries)==2
    assert cache.get(("owner",0),socket) is None
    assert cache.get(("other",1),socket) is None
    assert cache.get(("owner",1),object()) is None
    assert cache.get(("owner",2),socket) is not None
    cache.get(("owner",2),socket).expires=0
    assert cache.get(("owner",2),socket) is None
    assert cache.bytes==0


def test_clock_estimate_and_uncertainty():
    assert clock_sample(1000,1130,1140,1070)=={"offset_ms":100,"uncertainty_ms":30}
    assert clock_sample(1000,1130,1140,1005) is None
    assert clock_sample(1000,None,1140,1070) is None
    assert clock_sample(1000,1140,1130,1070) is None
