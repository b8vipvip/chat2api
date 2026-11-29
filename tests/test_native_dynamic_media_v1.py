import base64
import hashlib
import io

import pytest
from PIL import Image

from app.media_archive_v173 import MediaArchive
from app.native_dynamic_media_v1 import archive_interaction_images,interaction_image_projection


def test_interaction_media_original_integrity_and_owner_scope(tmp_path):
    archive=MediaArchive(tmp_path,"test-master")
    out=io.BytesIO()
    Image.new("RGB",(12,12),"red").save(out,"PNG")
    raw=out.getvalue()
    digest=hashlib.sha256(raw).hexdigest()
    snapshot={"version":1,"revision":2,"root":{"tag":"div","children":[
        {"tag":"img","media_index":0,"source_sha256":digest},
        {"tag":"img","media_index":1,"source_sha256":digest}]}}
    payload={"sha256":digest,"mime":"image/png","base64":base64.b64encode(raw).decode()}
    with pytest.raises(ValueError):
        archive_interaction_images(archive,"alice","req_dynamic_media_123",snapshot,[])
    with pytest.raises(ValueError):
        archive_interaction_images(archive,"alice","req_dynamic_media_123",snapshot,[{**payload,"base64":"AAAA"}])
    manifest=archive_interaction_images(archive,"alice","req_dynamic_media_123",snapshot,[payload])
    assert len(manifest)==1 and manifest[0]["sha256"]==digest
    assert archive_interaction_images(archive,"alice","req_dynamic_media_123",snapshot,[])==manifest
    urls,metadata=interaction_image_projection(archive,"alice","req_dynamic_media_123",snapshot,manifest)
    assert len(urls)==1 and metadata[0]["sha256"]==digest
    _,media_id,token=urls[0].rsplit("/",2)
    assert archive.load(media_id,token)[0]==raw
    assert interaction_image_projection(archive,"bob","req_dynamic_media_123",snapshot,manifest)==([],[])
    assert interaction_image_projection(archive,"alice","req_other_media_123",snapshot,manifest)==([],[])
    with pytest.raises(ValueError):
        archive_interaction_images(archive,"bob","req_dynamic_media_123",snapshot,[])
    with pytest.raises(ValueError):
        archive_interaction_images(archive,"alice","req_dynamic_media_123",snapshot,[{**payload,"url":"https://example.test"}])


def test_large_chunked_media_out_of_order_retries_and_capacity(tmp_path):
    import json
    import random
    from app.native_dynamic_media_v1 import InteractionMediaChunks,INTERACTION_MEDIA_CHUNK
    raw_rgb=random.Random(123).randbytes(600*600*3)
    out=io.BytesIO()
    Image.frombytes("RGB",(600,600),raw_rgb).save(out,"PNG")
    raw=out.getvalue()
    assert len(raw)>768*1024
    digest=hashlib.sha256(raw).hexdigest()
    media=[{"sha256":digest,"mime":"image/png","base64":base64.b64encode(raw).decode()}]
    encoded=json.dumps(media,separators=(",",":"))
    parts=[encoded[i:i+INTERACTION_MEDIA_CHUNK] for i in range(0,len(encoded),INTERACTION_MEDIA_CHUNK)]
    chunks=InteractionMediaChunks()
    with pytest.raises(ValueError):
        chunks.add({"index":0,"count":len(parts),"data":parts[0]},0)
    for index in reversed(range(len(parts))):
        chunk={"index":index,"count":len(parts),"data":parts[index]}
        chunks.add(chunk,24*1024*1024)
        chunks.add(chunk,0)
    assert chunks.size==len(encoded)
    with pytest.raises(ValueError):
        chunks.add({"index":0,"count":len(parts),"data":"x"*INTERACTION_MEDIA_CHUNK},24*1024*1024)
    assert chunks.finish(len(parts))==media
    incomplete=InteractionMediaChunks()
    incomplete.add({"index":0,"count":len(parts),"data":parts[0]},24*1024*1024)
    with pytest.raises(ValueError):
        incomplete.finish(len(parts))
    snapshot={"version":1,"revision":2,"root":{"tag":"img","media_index":0,"source_sha256":digest}}
    archive=MediaArchive(tmp_path,"test-master")
    manifest=archive_interaction_images(archive,"alice","req_large_dynamic_123",snapshot,chunks.finish(len(parts)))
    urls,_=interaction_image_projection(archive,"alice","req_large_dynamic_123",snapshot,manifest)
    _,media_id,token=urls[0].rsplit("/",2)
    assert archive.load(media_id,token)[0]==raw


def test_interaction_snapshot_chunk_reassembly_and_limits():
    import json
    from app.native_dynamic_media_v1 import InteractionSnapshotChunks, INTERACTION_MEDIA_CHUNK
    snapshot={"version":1,"revision":2,"root":{"tag":"div","text":"中文🙂"*70000}}
    data=json.dumps(snapshot,ensure_ascii=True,separators=(",",":"))
    parts=[data[i:i+INTERACTION_MEDIA_CHUNK] for i in range(0,len(data),INTERACTION_MEDIA_CHUNK)]
    chunks=InteractionSnapshotChunks()
    with pytest.raises(ValueError):
        chunks.add({"index":0,"count":len(parts),"data":parts[0]},0)
    for index in reversed(range(len(parts))):
        part={"index":index,"count":len(parts),"data":parts[index]}
        chunks.add(part,24*1024*1024)
        chunks.add(part,0)
    assert chunks.finish(len(parts))==snapshot
    with pytest.raises(ValueError):
        chunks.finish(len(parts)+1)
    with pytest.raises(ValueError):
        chunks.add({"index":0,"count":len(parts),"data":"x"*INTERACTION_MEDIA_CHUNK},24*1024*1024)
    invalid=InteractionSnapshotChunks()
    invalid.add({"index":0,"count":1,"data":"[]"},1024)
    with pytest.raises(ValueError):
        invalid.finish(1)
