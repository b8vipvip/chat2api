from __future__ import annotations
import json, subprocess
from pathlib import Path
import pytest
from scripts import chat2api_server_pins as pins

def git(repo: Path,*args: str)->str:
    result=subprocess.run(["git","-C",str(repo),*args],capture_output=True,text=True,check=False,timeout=30)
    assert result.returncode==0,result.stderr
    return result.stdout.strip()

def repository(tmp_path: Path)->tuple[Path,str]:
    repo=tmp_path/"repo"; repo.mkdir()
    git(repo,"init","--initial-branch=main")
    git(repo,"config","user.name","Chat2API Tests"); git(repo,"config","user.email","tests@example.invalid")
    (repo/"app.py").write_text("print('pinned')\n",encoding="utf-8")
    git(repo,"add","app.py"); git(repo,"commit","-m","initial deployed version")
    return repo,git(repo,"rev-parse","HEAD")

def test_pin_bundle_is_private_and_can_restore_pruned_git_objects(tmp_path):
    repo,sha=repository(tmp_path); data=tmp_path/"data"; data.mkdir()
    entry=pins.create_pin(repo,data,pin_id="pin_0123456789abcdef01",commit_sha=sha,version="0.22.320",name="生产稳定版")
    bundle=data/"server-pinned-releases"/entry["bundle_file"]
    assert bundle.is_file() and bundle.stat().st_mode&0o777==0o600
    assert entry["verified"] is True and entry["commit"]==sha
    git(repo,"update-ref","-d","refs/heads/main"); git(repo,"reflog","expire","--expire=now","--all"); git(repo,"gc","--prune=now")
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.run(["git","-C",str(repo),"cat-file","-e",f"{sha}^{{commit}}"],check=True,capture_output=True,text=True)
    restored=pins.verify_pin(repo,data,entry["id"])
    assert restored["commit"]==sha
    git(repo,"cat-file","-e",f"{sha}^{{commit}}")

def test_pin_verification_rejects_checksum_tampering(tmp_path):
    repo,sha=repository(tmp_path); data=tmp_path/"data"; data.mkdir()
    entry=pins.create_pin(repo,data,pin_id="pin_1123456789abcdef01",commit_sha=sha,version="0.22.320")
    bundle=data/"server-pinned-releases"/entry["bundle_file"]; bundle.write_bytes(bundle.read_bytes()+b"tampered")
    with pytest.raises(RuntimeError,match="SHA-256"): pins.verify_pin(repo,data,entry["id"])

def test_pin_rejects_invalid_ids_and_does_not_overwrite_existing_record(tmp_path):
    repo,sha=repository(tmp_path); data=tmp_path/"data"; data.mkdir()
    with pytest.raises(ValueError,match="Invalid pin ID"):
        pins.create_pin(repo,data,pin_id="../bad",commit_sha=sha,version="0.22.320")
    pins.create_pin(repo,data,pin_id="pin_2123456789abcdef01",commit_sha=sha,version="0.22.320")
    with pytest.raises(ValueError,match="已存在"):
        pins.create_pin(repo,data,pin_id="pin_2123456789abcdef01",commit_sha=sha,version="0.22.320")
    assert len(json.loads((data/"server-pinned-releases.json").read_text(encoding="utf-8"))["pins"])==1

def test_pin_verification_rejects_symlink_bundle(tmp_path):
    repo,sha=repository(tmp_path); data=tmp_path/"data"; data.mkdir()
    entry=pins.create_pin(repo,data,pin_id="pin_3123456789abcdef01",commit_sha=sha,version="0.22.320")
    bundle=data/"server-pinned-releases"/entry["bundle_file"]; outside=tmp_path/"outside"
    outside.write_bytes(bundle.read_bytes()); bundle.unlink(); bundle.symlink_to(outside)
    with pytest.raises(RuntimeError,match="single-link"): pins.verify_pin(repo,data,entry["id"])


def test_remove_pin_keeps_other_pins_and_running_commit(tmp_path):
    repo,sha=repository(tmp_path); data=tmp_path/"data"; data.mkdir()
    a=pins.create_pin(repo,data,pin_id="pin_4123456789abcdef01",commit_sha=sha,version="0.22.320")
    b=pins.create_pin(repo,data,pin_id="pin_5123456789abcdef01",commit_sha=sha,version="0.22.320")
    assert pins.remove_pin(data,a["id"]) == {"id":a["id"],"removed":True}
    assert not (data/"server-pinned-releases"/a["bundle_file"]).exists()
    assert pins.verify_pin(repo,data,b["id"])["commit"]==sha
    assert git(repo,"rev-parse","HEAD")==sha
    with pytest.raises(FileNotFoundError): pins.verify_pin(repo,data,a["id"])
    with pytest.raises(ValueError): pins.remove_pin(data,"../bad")



def test_pin_removal_recovers_crash_after_index_commit(tmp_path, monkeypatch):
    repo,sha=repository(tmp_path); data=tmp_path/"data"; data.mkdir()
    entry=pins.create_pin(repo,data,pin_id="pin_6123456789abcdef01",commit_sha=sha,version="0.22.320")
    keep=pins.create_pin(repo,data,pin_id="pin_7123456789abcdef01",commit_sha=sha,version="0.22.320")
    bundle=data/"server-pinned-releases"/entry["bundle_file"]
    original=Path.unlink
    def crash(self,*args,**kwargs):
        if self==bundle:
            raise OSError("simulated power loss")
        return original(self,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path,"unlink",crash)
        with pytest.raises(OSError,match="simulated power loss"):
            pins.remove_pin(data,entry["id"])
    assert bundle.exists()
    assert pins.recover_pending_removals(data)==[entry["id"]]
    assert not bundle.exists()
    assert pins.remove_pin(data,entry["id"])=={"id":entry["id"],"removed":True}
    assert pins.recover_pending_removals(data)==[]
    assert pins.verify_pin(repo,data,keep["id"])["commit"]==sha
