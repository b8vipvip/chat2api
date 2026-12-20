"""Exercise the actual helper scanner in private directories, without root."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("probe", ["idle", "busy", "missing", "error", "changed"])
def test_cleanup_scanner_is_bounded_and_never_follows_links(tmp_path, probe):
    helper = (ROOT / "scripts/linux_worker_device_controller_helper.sh").read_text()
    scan = helper.split("<<'CLEANUP_PY'\n", 1)[1].split("\nCLEANUP_PY", 1)[0]
    work = tmp_path / "temp"
    work.mkdir()
    work.chmod(0o1777)
    for root in ("/var/cache/apt/archives", "/var/tmp", "/tmp"):
        scan = scan.replace(f'"{root}"', repr(str(work if root == "/tmp" else tmp_path / "absent")))
    scan = scan.replace(".st_uid != 0", ".st_uid != os.getuid()")
    stub = tmp_path / "probe"
    stub.write_text({"idle": "#!/bin/sh\nexit 1", "busy": "#!/bin/sh\nexit 0",
                     "error": "#!/bin/sh\necho failed >&2\nexit 1",
                     "missing": "", "changed": '#!/bin/sh\nchmod 644 "$2"\nexit 1'}[probe])
    stub.chmod(0o700)
    path = None if probe == "missing" else str(stub)
    scan = scan.replace('shutil.which("fuser")', repr(path))
    def create(name, age=10):
        entry = work / name
        entry.write_text("data")
        entry.chmod(0o600)
        old = time.time() - age * 86400
        os.utime(entry, (old, old))
        return entry
    old = create("chat2api-worker-bundle.abcdefghij")
    retained = [create("unrelated"), create("chat2api-worker-manifest.newFile123", 1),
                create("chat2api-worker-bundle.linked1234"), create("chat2api-worker-manifest.public1234")]
    os.link(retained[2], work / "also-linked")
    retained[3].chmod(0o644)
    (work / "chat2api-worker-bundle.symlink123").symlink_to(retained[0])
    (work / "sub").mkdir()
    retained.append(create("sub/chat2api-worker-bundle.abcdefghij"))
    def invoke(preview):
        return list(map(int, subprocess.check_output(
            [sys.executable, "-I", "-c", scan, str(int(preview))], text=True, timeout=5).split()))
    assert invoke(True)[2] == 0 and old.exists()
    assert invoke(False)[2] == int(probe == "idle")
    assert old.exists() == (probe != "idle")
    assert all(entry.read_text() == "data" for entry in retained)
    assert (work / "chat2api-worker-bundle.symlink123").is_symlink()
    assert invoke(False)[2] == 0
