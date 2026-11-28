"""No synthetic CI screenshot may claim real deployed native 1:1.

These fixtures check comparison mechanics and strict refusal conditions only.
"""
import io
import json
import zipfile
from PIL import Image

from scripts.native_visual_compare_v299 import load_capture, compare

RID = "req_" + "a" * 32


def _bundle(tmp_path, role, *, color=(200, 200, 200), request=RID,
            verified=True, truncated=False, count=1, size=(64, 64)):
    original = role == "original"
    manifest = {
        "request_id": request,
        "source": "existing-chatgpt-page" if original else "native-public-renderer",
        "request_binding": "live-request-marker" if original else "owner-message-id-verified",
        "native_finality": "verified-final" if verified else "rejected-final",
        "media_assets": 2,
        "media_sha256_status": "verified-sha256" if verified else "unverified",
        "truncated": truncated,
        "full_reply_screenshot": not truncated,
        "screenshot_count": count,
        "capture_rect": {"width": size[0], "height": size[1]*count},
    }
    path = tmp_path / f"{role}_{color}_{request[-4:]}.zip"
    with zipfile.ZipFile(path, "w") as result:
        result.writestr("manifest.json",json.dumps(manifest))
        for index in range(count):
            image = Image.new("RGB", size, color)
            pixels = io.BytesIO()
            image.save(pixels, format="PNG")
            result.writestr(f"screenshots/{'assistant' if original else 'native'}_{index:02d}.png",
                            pixels.getvalue())
    return path


def test_same_request_complete_verified_pixels_pass_only_real_comparison_metric(tmp_path):
    a = load_capture(_bundle(tmp_path, "original"), "original")
    b = load_capture(_bundle(tmp_path, "native"), "native")
    result = compare(a, b)
    assert result["status"] == "passed"
    assert result["strips"][0]["mean_absolute_error"] == 0
    assert result["strips"][0]["changed_pixel_ratio"] == 0
    assert result["decision_owner"] == "native-visual-parity-v299"


def test_wrong_pixels_fail_even_with_matching_dom_and_asset_counts(tmp_path):
    a=load_capture(_bundle(tmp_path,"original"),"original")
    b=load_capture(_bundle(tmp_path,"native",color=(1,20,100)),"native")
    report=compare(a,b)
    assert report["status"] == "rejected"
    assert report["reason"] == "pixel-diff-exceeds-limit"


def test_cross_request_and_viewport_mismatch_do_not_claim_parity(tmp_path):
    a=load_capture(_bundle(tmp_path,"original"),"original")
    b=load_capture(_bundle(tmp_path,"native",request="req_"+"b"*32),"native")
    assert compare(a,b)["reason"] == "request-id-mismatch"
    c=load_capture(_bundle(tmp_path,"native",size=(80,64)),"native")
    assert compare(a,c)["reason"] == "viewport-or-screenshot-geometry-mismatch"


def test_unverified_original_or_native_is_never_a_valid_witness(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="native-final-revision-unverified"):
        load_capture(_bundle(tmp_path,"native",verified=False),"native")
    with pytest.raises(ValueError, match="screenshot-capture-incomplete"):
        load_capture(_bundle(tmp_path,"original",truncated=True),"original")


def test_v300_declared_full_screenshot_cannot_hide_cropped_width_or_height(tmp_path):
    import pytest
    image=_bundle(tmp_path, "original")
    with zipfile.ZipFile(image, "r") as archive:
        items={name: archive.read(name) for name in archive.namelist()}
    manifest=json.loads(items["manifest.json"])
    manifest["capture_rect"]["width"]=80
    items["manifest.json"]=json.dumps(manifest).encode()
    with zipfile.ZipFile(image, "w") as archive:
        for key, value in items.items():
            archive.writestr(key, value)
    with pytest.raises(ValueError, match="screenshot-pixels-do-not-cover-capture-rect"):
        load_capture(image, "original")

    actual=_bundle(tmp_path, "native")
    with zipfile.ZipFile(actual, "r") as archive:
        items={name: archive.read(name) for name in archive.namelist()}
    manifest=json.loads(items["manifest.json"])
    manifest["capture_rect"]["height"]=80
    items["manifest.json"]=json.dumps(manifest).encode()
    with zipfile.ZipFile(actual, "w") as archive:
        for key, value in items.items():
            archive.writestr(key, value)
    with pytest.raises(ValueError, match="screenshot-pixels-do-not-cover-capture-rect"):
        load_capture(actual, "native")


def test_hyphenated_real_request_shape_is_supported(tmp_path):
    request="req_12345678-1234-1234-1234-123456789abc"
    a=load_capture(_bundle(tmp_path,"original",request=request),"original")
    b=load_capture(_bundle(tmp_path,"native",request=request),"native")
    assert compare(a,b)["status"]=="passed"


def test_native_capture_requires_message_binding(tmp_path):
    import pytest
    path=_bundle(tmp_path,"native")
    with zipfile.ZipFile(path) as archive:
        items={name:archive.read(name) for name in archive.namelist()}
    manifest=json.loads(items["manifest.json"])
    manifest["request_binding"]="unknown"
    items["manifest.json"]=json.dumps(manifest).encode()
    with zipfile.ZipFile(path,"w") as archive:
        for key,value in items.items():
            archive.writestr(key,value)
    with pytest.raises(ValueError,match="native-message-identity-unverified"):
        load_capture(path,"native")


def test_scroll_strip_boundaries_do_not_change_pixel_comparison(tmp_path):
    original=load_capture(_bundle(tmp_path,"original",count=2,size=(64,64)),"original")
    native=load_capture(_bundle(tmp_path,"native",count=4,size=(64,32)),"native")
    assert compare(original,native)["status"]=="passed"
    native["images"][2]=Image.new("RGB",(64,32),(0,0,0))
    assert compare(original,native)["reason"]=="pixel-diff-exceeds-limit"


def test_scroll_capture_restores_position_and_rejects_changed_revision(monkeypatch, tmp_path):
    import asyncio
    from scripts import native_visual_capture_candidate_v299 as capture
    import pytest

    restored=[]
    class FakeCDP:
        async def call(self, method, args):
            assert method=="Page.captureScreenshot"
            image=Image.new("RGB",(64,32),(200,200,200))
            data=io.BytesIO()
            image.save(data,format="PNG")
            import base64
            return {"data":base64.b64encode(data.getvalue()).decode()}

    state={"change":False}
    async def probe(cdp, request_id, offset=None, restore=None):
        if restore is not None:
            restored.append(restore)
            return {"ok":True}
        row={"ok":True,"revision":"1","width":64,"height":64,"scrollTop":7}
        if offset is not None:
            row.update(offset=offset,clip={"x":0,"y":0,"width":64,"height":32,"scale":1})
            if state["change"]:
                row["revision"]="2"
        return row
    monkeypatch.setattr(capture,"_scroll_probe",probe)
    report={"revision":"1","rect":{"w":64,"h":64}}
    path=tmp_path/"scroll.zip"
    with zipfile.ZipFile(path,"w") as archive:
        assert asyncio.run(capture._capture_web_chat_strips(FakeCDP(),RID,report,archive))==(2,{"width":64,"height":64})
        assert archive.namelist()==["screenshots/native_00.png","screenshots/native_01.png"]
    state["change"]=True
    with zipfile.ZipFile(path,"w") as archive:
        with pytest.raises(ValueError,match="revision-or-geometry-changed"):
            asyncio.run(capture._capture_web_chat_strips(FakeCDP(),RID,report,archive))
    assert restored==[7,7]
