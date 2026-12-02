import base64
import pytest

from app.native_video_stream_v1 import NativeVideoStreamStore, scale_native_video_channels


def frame(sequence, timestamp, keyframe=True, payload=b"encoded-vp8"):
    return {"sequence":sequence,"timestamp_us":timestamp,"keyframe":keyframe,
            "data":base64.b64encode(payload).decode("ascii")}


def event(stream, *, batch="a"*32, index=0, frames=None):
    channel=stream["canvases"][index]
    return {"type":"chat.native.video.chunk","stream_id":stream["stream_id"],
            "request_id":stream["request_id"],"revision":stream["revision"],
            "codec":"vp8","canvas_index":index,"width":channel["width"],
            "height":channel["height"],"batch_id":batch,
            "frames":frames or [frame(0,1000)]}


def test_video_stream_owner_socket_revision_and_keyframe():
    store=NativeVideoStreamStore()
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner-a",
        client_id="worker-a",websocket=socket,revision=7,
        canvases=[{"index":0,"width":640,"height":360}])
    payload=event(opened)
    assert store.ingest(client_id="worker-a",websocket=socket,owner_key_id="owner-a",message=payload)["accepted"]
    assert store.ingest(client_id="worker-a",websocket=socket,owner_key_id="owner-a",message=payload)["duplicate"]
    assert store.poll(stream_id=opened["stream_id"],owner_key_id="owner-a",
        request_id=opened["request_id"],canvas_index=0,after=-1)["frames"][0]["keyframe"]
    assert store.ingest(client_id="worker-b",websocket=socket,owner_key_id="owner-a",message=payload)["accepted"] is False
    assert store.ingest(client_id="worker-a",websocket=object(),owner_key_id="owner-a",message=payload)["accepted"] is False
    assert store.ingest(client_id="worker-a",websocket=socket,owner_key_id="owner-b",message=payload)["accepted"] is False
    stale={**payload,"revision":8,"batch_id":"b"*32}
    assert store.ingest(client_id="worker-a",websocket=socket,owner_key_id="owner-a",message=stale)["reason"]=="invalid-video-envelope"


def test_video_stream_sequence_gap_requires_keyframe_and_poll_resets():
    store=NativeVideoStreamStore()
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    first=event(opened,frames=[frame(0,1000,True)])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=first)["accepted"]
    gap=event(opened,batch="b"*32,frames=[frame(2,3000,False)])
    result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=gap)
    assert result["reason"]=="keyframe-required"
    delta=event(opened,batch="c"*32,frames=[frame(3,4000,False)])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=delta)["reason"]=="keyframe-required"
    key=event(opened,batch="d"*32,frames=[frame(4,5000,True),frame(5,6000,False)])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=key)["accepted"]
    result=store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=0)
    assert result["reset_required"] is True
    assert [item["sequence"] for item in result["frames"]]==[4,5]


def test_video_stream_rejects_invalid_base64_and_bounded_payloads():
    store=NativeVideoStreamStore()
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    invalid=event(opened,frames=[{**frame(0,1000),"data":"not-base64!"}])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=invalid)["reason"]=="invalid-video-frame-base64"
    huge=event(opened,frames=[{**frame(0,1000),"data":base64.b64encode(b"x"*600000).decode()}])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=huge)["reason"]=="invalid-video-frame-metadata"
    assert store.total_bytes==0


def test_video_stream_channel_memory_cap_applies_backpressure():
    store=NativeVideoStreamStore()
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    payload=b"x"*192*1024
    sequence=0
    for batch in range(8):
        frames=[]
        for offset in range(4):
            frames.append(frame(sequence,sequence+1,keyframe=(sequence==0),payload=payload))
            sequence+=1
        result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
            message=event(opened,batch=f"{batch+1:032x}",frames=frames))
        assert result["accepted"],result
    assert store.total_bytes==32*len(base64.b64encode(payload))
    overflow=event(opened,batch="f"*32,frames=[frame(sequence,sequence+1,False,payload)])
    result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=overflow)
    assert result["accepted"] is False and result["reason"]=="video-backpressure"
    assert store.total_bytes<=8*1024*1024


def test_video_stream_close_and_idle_expiry():
    now=[0.0]
    store=NativeVideoStreamStore(clock=lambda:now[0])
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    payload=event(opened)
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=payload)["accepted"]
    assert store.close(stream_id=opened["stream_id"],owner_key_id="owner",request_id=opened["request_id"])
    assert store.total_bytes==0
    again=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,canvases=[{"index":0,"width":320,"height":240}])
    now[0]=91.0
    assert store.poll(stream_id=again["stream_id"],owner_key_id="owner",
        request_id=again["request_id"],canvas_index=0,after=-1) is None
    assert again["stream_id"] not in store.sessions


def test_worker_restart_reopens_same_request_with_fresh_keyframe_and_no_old_frames():
    store=NativeVideoStreamStore()
    old_socket=object()
    first=store.create(request_id="req_native_worker_restart123",owner_key_id="owner",
        client_id="worker",websocket=old_socket,revision=9,
        canvases=[{"index":0,"width":320,"height":240}])
    assert store.ingest(client_id="worker",websocket=old_socket,owner_key_id="owner",
        message=event(first,frames=[frame(0,1_000_000,True,b"before-restart")]))["accepted"]
    assert store.close_socket(old_socket)==1
    assert first["stream_id"] not in store.sessions
    assert store.poll(stream_id=first["stream_id"],owner_key_id="owner",
        request_id=first["request_id"],canvas_index=0,after=-1) is None

    new_socket=object()
    resumed=store.create(request_id=first["request_id"],owner_key_id="owner",
        client_id="worker",websocket=new_socket,revision=9,
        canvases=[{"index":0,"width":320,"height":240}])
    assert resumed["stream_id"]!=first["stream_id"]
    delta=event(resumed,batch="b"*32,frames=[frame(1,1_033_333,False,b"delta-after-restart")])
    assert store.ingest(client_id="worker",websocket=new_socket,owner_key_id="owner",
        message=delta)["reason"]=="keyframe-required"
    keyframe=event(resumed,batch="c"*32,frames=[frame(2,1_066_666,True,b"recovery-keyframe")])
    assert store.ingest(client_id="worker",websocket=new_socket,owner_key_id="owner",
        message=keyframe)["accepted"]
    recovered=store.poll(stream_id=resumed["stream_id"],owner_key_id="owner",
        request_id=resumed["request_id"],canvas_index=0,after=-1)
    assert [item["sequence"] for item in recovered["frames"]]==[2]
    assert recovered["frames"][0]["keyframe"] is True
    assert recovered["frames"][0]["timestamp_us"]>1_000_000
    assert b"before-restart" not in base64.b64decode(recovered["frames"][0]["data"])


def test_worker_heartbeat_keeps_static_stream_alive_and_expires_dead_worker():
    now=[0.0]
    store=NativeVideoStreamStore(clock=lambda:now[0])
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])

    now[0]=5.0
    assert store.touch(client_id="worker",websocket=socket,owner_key_id="owner",
        request_id=opened["request_id"],stream_id=opened["stream_id"],revision=1)
    now[0]=10.0
    assert store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1) is not None

    now[0]=15.0
    assert store.touch(client_id="worker",websocket=socket,owner_key_id="owner",
        request_id=opened["request_id"],stream_id=opened["stream_id"],revision=1)
    now[0]=20.0
    assert store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1) is not None

    now[0]=25.0
    assert store.touch(client_id="worker",websocket=socket,owner_key_id="owner",
        request_id=opened["request_id"],stream_id=opened["stream_id"],revision=1)
    now[0]=30.0
    assert store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1) is not None

    now[0]=36.0
    assert store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1) is not None
    now[0]=116.0
    assert store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1) is None
    assert opened["stream_id"] not in store.sessions
    assert store.take_retired_streams()==[("worker","req_native_video123",opened["stream_id"])]


def test_video_stream_keyframe_request_discards_stale_deltas_until_keyframe():
    store=NativeVideoStreamStore()
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    initial=event(opened,frames=[frame(0,1000,True),frame(1,2000,False)])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
        message=initial)["accepted"]
    assert len(store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1)["frames"])==2

    assert store.require_keyframe(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0)
    waiting=store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=1)
    assert waiting["frames"]==[] and waiting["need_keyframe"] is True

    stale_delta=event(opened,batch="b"*32,frames=[frame(2,3000,False)])
    rejected=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
        message=stale_delta)
    assert rejected["accepted"] is False and rejected["reason"]=="keyframe-required"
    fresh_key=event(opened,batch="c"*32,frames=[frame(3,4000,True),frame(4,5000,False)])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
        message=fresh_key)["accepted"]
    recovered=store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=0,after=-1)
    assert [item["sequence"] for item in recovered["frames"]]==[3,4]
    assert recovered["frames"][0]["keyframe"] is True


def test_video_stream_duplicate_create_replaces_prior_owner_session_and_socket_close_releases():
    store=NativeVideoStreamStore()
    socket=object()
    first=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
        message=event(first))["accepted"]
    second=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=2,
        canvases=[{"index":0,"width":320,"height":240}])
    assert first["stream_id"] not in store.sessions
    assert second["stream_id"] in store.sessions
    assert store.total_bytes==0
    payload=event(second)
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=payload)["accepted"]
    assert store.close_socket(socket)==1
    assert store.total_bytes==0 and not store.sessions


def test_video_stream_rejects_malformed_data_types_without_raising():
    store=NativeVideoStreamStore()
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    malformed=event(opened,frames=[{"sequence":0,"timestamp_us":1,"keyframe":True,"data":123}])
    result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=malformed)
    assert result=={"accepted":False,"reason":"invalid-video-batch"}


def test_four_canvas_channels_sustain_30fps_for_thirty_minutes_without_buffer_growth():
    now=[0.0]
    store=NativeVideoStreamStore(clock=lambda:now[0])
    socket=object()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":i,"width":640,"height":360} for i in range(4)])
    cursors={i:-1 for i in range(4)}
    payload=b"v"*2048  # modest encoded VP8 payload; the store keeps only a bounded keyframe ring
    for batch in range(18000):  # 10 batches/sec x 3 frames = 30fps for 30 minutes
        for index in range(4):
            frames=[]
            for offset in range(3):
                sequence=batch*3+offset
                frames.append(frame(sequence,sequence*33333+1,keyframe=(sequence%30==0),payload=payload))
            result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
                message=event(opened,batch=f"{index*18000+batch+1:032x}",
                              index=index,frames=frames))
            assert result["accepted"],(batch,index,result)
            polled=store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
                request_id=opened["request_id"],canvas_index=index,after=cursors[index],limit=8)
            assert len(polled["frames"])==3
            cursors[index]=polled["next_sequence"]
        now[0]+=0.1
    assert cursors=={i:53999 for i in range(4)}
    assert 0 < store.total_bytes <= 4*90*len(base64.b64encode(payload))
    assert len(store.sessions)==1
    assert store.close_socket(socket)==1
    assert store.total_bytes==0 and not store.sessions


def test_ntp_clock_offset_and_uncertainty_estimate():
    from app.native_video_stream_v1 import estimate_ntp_offset
    assert estimate_ntp_offset(1000,1130,1140,1070)=={"offset_ms":100.0,"uncertainty_ms":30.0}
    assert estimate_ntp_offset(1000,1130,1140,1005) is None
    assert estimate_ntp_offset(1000,1140,1130,1070) is None
    assert estimate_ntp_offset(1000,None,1140,1070) is None


def test_single_canvas_4k_stream_dimensions_are_supported():
    store=NativeVideoStreamStore()
    opened=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker",websocket=object(),revision=1,
        canvases=[{"index":0,"width":3840,"height":2160}])
    assert opened["canvases"][0]["width"]==3840
    assert opened["canvases"][0]["height"]==2160
    assert opened["fps"]==7
    with pytest.raises(ValueError):
        store.create(request_id="req_native_video456",owner_key_id="owner",
            client_id="worker",websocket=object(),revision=1,
            canvases=[{"index":0,"width":4097,"height":2160}])
    with pytest.raises(ValueError):
        store.create(request_id="req_native_video789",owner_key_id="owner",
            client_id="worker",websocket=object(),revision=1,
            canvases=[{"index":0,"width":3840,"height":2160},
                      {"index":1,"width":3840,"height":2160}])


def test_native_video_channel_scaler_preserves_4k_and_bounds_multi_canvas_pixels():
    single=scale_native_video_channels([(0,3840,2160)])
    assert single==[{"index":0,"width":3840,"height":2160}]

    multi=scale_native_video_channels([(0,3840,2160),(1,3840,2160)])
    assert len(multi)==2
    assert sum(item["width"]*item["height"] for item in multi)<=12*1024*1024
    assert all(item["width"]<=4096 and item["height"]<=2160 and
               item["width"]%2==0 and item["height"]%2==0 for item in multi)

    oversized=scale_native_video_channels([(0,5000,3000)])
    assert oversized[0]["width"]<=4096 and oversized[0]["height"]<=2160
    assert oversized[0]["width"]%2==0 and oversized[0]["height"]%2==0


def test_idle_expiry_and_replaced_streams_notify_original_worker_for_cleanup():
    now=[0.0]
    store=NativeVideoStreamStore(clock=lambda:now[0])
    socket=object()
    first=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker-a",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240}])
    second=store.create(request_id="req_native_video123",owner_key_id="owner",
        client_id="worker-a",websocket=socket,revision=2,
        canvases=[{"index":0,"width":320,"height":240}])
    assert store.take_retired_streams()==[("worker-a","req_native_video123",first["stream_id"])]
    now[0]=91.0
    assert store.poll(stream_id=second["stream_id"],owner_key_id="owner",
        request_id=second["request_id"],canvas_index=0,after=-1) is None
    assert store.take_retired_streams()==[("worker-a","req_native_video123",second["stream_id"])]
    assert store.take_retired_streams()==[]


def test_video_stream_initial_fps_scales_with_total_pixel_load():
    store=NativeVideoStreamStore()
    one=store.create(request_id="req_native_video_one",owner_key_id="owner",
        client_id="worker",websocket=object(),revision=1,
        canvases=[{"index":0,"width":1920,"height":1080}])
    assert one["fps"]==30
    four=store.create(request_id="req_native_video_four",owner_key_id="owner",
        client_id="worker",websocket=object(),revision=1,
        canvases=[{"index":i,"width":1280,"height":720} for i in range(4)])
    assert 5<=four["fps"]<30
    assert four["fps"]==17


def test_video_rate_limit_isolated_per_canvas_channel():
    now=[0.0]
    store=NativeVideoStreamStore(clock=lambda:now[0])
    socket=object()
    opened=store.create(request_id="req_native_video_fair",owner_key_id="owner",
        client_id="worker",websocket=socket,revision=1,
        canvases=[{"index":0,"width":320,"height":240},{"index":1,"width":320,"height":240}])
    for batch in range(5):
        frames=[frame(batch*8+offset,batch*8+offset+1,
            keyframe=(batch*8+offset)%30==0) for offset in range(8)]
        result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
            message=event(opened,batch=f"{batch+1:032x}",index=0,frames=frames))
        if batch<4:
            assert result["accepted"],result
        else:
            assert result["reason"]=="video-rate-limit"
    sequence=0
    for batch,size in enumerate([8,8,8,8,4]):
        frames=[frame(sequence+offset,sequence+offset+1,
            keyframe=(sequence+offset)%30==0) for offset in range(size)]
        result=store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",
            message=event(opened,batch=f"{batch+20:032x}",index=1,frames=frames))
        assert result["accepted"],result
        sequence+=size
    polled=store.poll(stream_id=opened["stream_id"],owner_key_id="owner",
        request_id=opened["request_id"],canvas_index=1,after=-1,limit=8)
    assert len(polled["frames"])==8
    assert polled["frames"][0]["keyframe"] is True


def test_video_fps_floor_is_five_for_extreme_aggregate_pixel_load():
    store=NativeVideoStreamStore()
    opened=store.create(request_id="req_native_video_minfps",owner_key_id="owner",
        client_id="worker",websocket=object(),revision=1,
        canvases=[{"index":i,"width":3072,"height":960} for i in range(4)])
    assert opened["fps"]==5


def test_invalid_replacement_preserves_active_stream_and_buffer():
    store = NativeVideoStreamStore()
    socket = object()
    opened = store.create(request_id="req_native_video123", owner_key_id="owner",
        client_id="worker", websocket=socket, revision=1,
        canvases=[{"index": 0, "width": 320, "height": 240}])
    assert store.ingest(client_id="worker", websocket=socket, owner_key_id="owner",
        message=event(opened))["accepted"]
    before = store.total_bytes
    with pytest.raises(ValueError):
        store.create(request_id=opened["request_id"], owner_key_id="owner",
            client_id="worker", websocket=socket, revision=2,
            canvases=[{"index": 0, "width": 99999, "height": 240}])
    assert store.total_bytes == before
    assert store.take_retired_streams() == []
    assert len(store.poll(stream_id=opened["stream_id"], owner_key_id="owner",
        request_id=opened["request_id"], canvas_index=0, after=-1)["frames"]) == 1


def test_gap_inside_batch_retains_only_recovery_keyframe_suffix():
    store = NativeVideoStreamStore()
    socket = object()
    opened = store.create(request_id="req_native_video123", owner_key_id="owner",
        client_id="worker", websocket=socket, revision=1,
        canvases=[{"index": 0, "width": 320, "height": 240}])
    frames = [frame(0, 1), frame(1, 2, False), frame(4, 5), frame(5, 6, False)]
    assert store.ingest(client_id="worker", websocket=socket, owner_key_id="owner",
        message=event(opened, frames=frames))["accepted"]
    result = store.poll(stream_id=opened["stream_id"], owner_key_id="owner",
        request_id=opened["request_id"], canvas_index=0, after=-1)
    assert result["reset_required"]
    assert [item["sequence"] for item in result["frames"]] == [4, 5]
    assert result["frames"][0]["keyframe"]
    assert store.total_bytes == sum(len(item["data"]) for item in frames[2:])


def test_jpeg_fallback_owner_codec_dimensions_and_latest_frame():
    import io
    from PIL import Image
    store = NativeVideoStreamStore()
    socket = object()
    opened = store.create(request_id="req_jpeg_fallback123", owner_key_id="owner",
        client_id="worker", websocket=socket, revision=1, codec="jpeg",
        canvases=[{"index":0,"width":320,"height":240}])
    assert opened["fps"] == 5 and opened["codec"] == "jpeg"
    def jpeg(width, height, color):
        out = io.BytesIO()
        Image.new("RGB", (width, height), color).save(out, format="JPEG")
        return out.getvalue()
    def send(sequence, payload, codec="jpeg", keyframe=True, owner="owner"):
        msg = event(opened, batch=f"{sequence+1:032x}",
                    frames=[frame(sequence,sequence+1,keyframe,payload)])
        msg["codec"] = codec
        return store.ingest(client_id="worker", websocket=socket, owner_key_id=owner, message=msg)
    assert not send(0,b"not an image")["accepted"]
    assert not send(0,jpeg(321,240,"red"))["accepted"]
    assert not send(0,jpeg(320,240,"red"),codec="vp8")["accepted"]
    assert not send(0,jpeg(320,240,"red"),owner="other")["accepted"]
    assert not send(0,jpeg(320,240,"red"),keyframe=False)["accepted"]
    too_many = event(opened, frames=[frame(0,1,payload=jpeg(320,240,"red")),
                                     frame(1,2,payload=jpeg(320,240,"red"))])
    too_many["codec"] = "jpeg"
    assert store.ingest(client_id="worker",websocket=socket,owner_key_id="owner",message=too_many)["reason"] == "invalid-video-batch"
    assert send(0,jpeg(320,240,"red"))["accepted"]
    assert send(3,jpeg(320,240,"blue"))["accepted"]
    result = store.poll(stream_id=opened["stream_id"], owner_key_id="owner",
        request_id=opened["request_id"], canvas_index=0, after=-1)
    assert result["codec"] == "jpeg"
    assert [f["sequence"] for f in result["frames"]] == [3]
    assert store.total_bytes == len(result["frames"][0]["data"])
    with pytest.raises(ValueError):
        store.create(request_id=opened["request_id"],owner_key_id="owner",
            client_id="worker",websocket=socket,revision=1,codec="jpeg",
            canvases=[{"index":0,"width":1920,"height":1080}])
    assert opened["stream_id"] in store.sessions
