import base64
import io
from pathlib import Path

import pytest
from PIL import Image
from app.media_archive_v173 import MediaArchive


def example_image() -> bytes:
    img = Image.new("RGB", (1254, 1254), (120, 190, 100))
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def test_generated_image_is_locally_archived_with_distinct_thumbnail_and_opaque_url(tmp_path: Path):
    store = MediaArchive(tmp_path, "test-master-secret")
    original = example_image()
    encoded = base64.b64encode(original).decode()
    markdown = "开始\n![Generated image](data:image/png;base64," + encoded + ")\n结束"
    fixed, rows = store.rewrite_markdown(markdown, "key_1", "req_42", "https://chat2api.example")
    assert len(rows) == 1
    row = rows[0]
    assert "data:image" not in fixed
    assert "chat2api.example/api/media/" in fixed
    assert f"![Generated image]({row['url']})" in fixed
    assert row["thumbnail_url"] not in fixed
    assert fixed.endswith("\n结束")
    assert row["backend"] == "local"
    assert row["url"] != row["thumbnail_url"]
    assert row["url"] in row["thumbnail_url"]
    assert row["bytes"] == len(original)
    assert store.public_config()["count"] == 1
    rec = store.list_items()[0]
    assert "token" not in rec and "secret" not in rec
    media_id, token = row["url"].split("/api/media/", 1)[1].split("/")
    stored, mime = store.load(media_id, token)
    assert stored == original and mime == "image/png"
    thumb, thumb_mime = store.load(media_id, token, thumbnail=True)
    assert thumb_mime == "image/webp" and len(thumb) < len(original)
    with Image.open(io.BytesIO(thumb)) as img:
        assert max(img.size) <= 384
    with pytest.raises(KeyError):
        store.load(media_id, "wrong")


def test_generated_png_file_marker_is_left_for_generated_file_archive(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    raw = example_image()
    marker = "![📎 design.png](data:image/png;base64," + base64.b64encode(raw).decode() + ")"
    rewritten, rows = store.rewrite_markdown(
        marker, "owner", "req-png-file-marker", "https://chat2api.example"
    )
    assert rewritten == marker
    assert rows == []
    assert store.public_config()["count"] == 0


def test_storage_config_secrets_are_encrypted_redacted_and_require_https(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    config = store.configure({"backend": "local", "public_base_url": "https://chat2api.example"})
    assert config["backend"] == "local"
    with pytest.raises(ValueError):
        store.configure({"public_base_url": "http://unsafe.example"})
    with pytest.raises(ValueError):
        store.configure({"backend": "s3"})
    config = store.configure({"backend": "s3", "s3": {"bucket": "example",
        "region": "us-east-1", "access_key_id": "test-access", "secret_access_key": "extremely-secret"}})
    assert config["s3"]["credentials_configured"] is True
    assert "secret_access_key" not in config["s3"]
    assert b"extremely-secret" not in store.settings_path.read_bytes()
    assert store.settings_path.stat().st_mode & 0o777 == 0o600
    assert MediaArchive(tmp_path, "master").public_config()["backend"] == "s3"


def test_reject_non_image_and_corrupt_inline_data_without_external_network(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    with pytest.raises(ValueError):
        store.rewrite_markdown("![file](data:image/png;base64,SGVsbG8=)",
                               "key", "req", "https://chat2api.example")
    assert store.public_config()["count"] == 0


def test_oversized_base64_image_is_refused_before_decode_allocation(tmp_path: Path, monkeypatch):
    """20 MiB decoded cap must be checked before allocating another bytearray."""
    import app.media_archive_v173 as module

    store = MediaArchive(tmp_path, "master")
    monkeypatch.setattr(module, "MAX_BYTES", 32)
    decoded = []

    def must_not_decode(*args, **kwargs):
        decoded.append(True)
        raise AssertionError("oversized base64 should never be decoded")

    monkeypatch.setattr(module.base64, "b64decode", must_not_decode)
    huge_inline = "![Generated](data:image/png;base64," + ("A" * 80) + ")"
    with pytest.raises(ValueError, match="could not be transferred"):
        store.rewrite_markdown(huge_inline, "owner", "req_image", "https://site.example")
    assert decoded == []
    assert store.public_config()["count"] == 0


def test_real_storage_healthcheck_for_local_and_fake_s3(tmp_path: Path, monkeypatch):
    store = MediaArchive(tmp_path, "master")
    assert store.test_backend() == {"ok": True, "backend": "local", "verified": "write-read"}
    store.configure({"backend": "s3", "s3": {"bucket": "bucket-1", "region": "us-east-1",
                    "access_key_id": "AK", "secret_access_key": "SK"}})

    class Body:
        def __init__(self, content):
            self.content = content
        def read(self):
            return self.content

    class FakeS3:
        def __init__(self):
            self.items = {}
        def put_object(self, **kw):
            assert kw["ServerSideEncryption"] == "AES256"
            self.items[kw["Key"]] = kw["Body"]
        def get_object(self, **kw):
            return {"Body": Body(self.items[kw["Key"]])}
        def delete_object(self, **kw):
            self.items.pop(kw["Key"], None)

    remote = FakeS3()
    monkeypatch.setattr(store, "_s3", lambda config: remote)
    assert store.test_backend() == {"ok": True, "backend": "s3", "verified": "write-read"}
    assert remote.items == {}, "temporary healthcheck object must be removed"
    row = store.store_image(example_image(), "image/png", "key-1", "req-2")
    payload, mime = store.load(row["id"], row["token"])
    assert payload.startswith(b"\x89PNG") and mime == "image/png"
    store.configure({"backend": "local"})
    payload, _ = store.load(row["id"], row["token"])
    assert payload.startswith(b"\x89PNG"), "existing remote items remain readable after default changes"


def test_chatgpt_cdn_image_is_copied_and_untrusted_remote_image_not_fetched(tmp_path: Path, monkeypatch):
    store = MediaArchive(tmp_path, "master")
    payload = example_image()
    requests_seen = []
    class Response:
        headers = {"content-type": "image/png", "content-length": str(len(payload))}
        def raise_for_status(self):
            return None
        def iter_bytes(self):
            yield payload[:100]
            yield payload[100:]
        def __enter__(self): return self
        def __exit__(self, *_): return False
    class Client:
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False
            assert kwargs["trust_env"] is False
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def stream(self, method, url, headers):
            assert method == "GET"
            requests_seen.append(url)
            return Response()
    monkeypatch.setattr("app.media_archive_v173.httpx.Client", Client)
    url = "https://files.oaiusercontent.com/generated/photo.png"
    fixed, media = store.rewrite_markdown(
        f"![Generated image]({url})", "client", "req", "https://chat2api.example")
    assert "files.oaiusercontent.com" not in fixed
    assert "chat2api.example/api/media/" in fixed
    assert len(media) == 1 and requests_seen == [url]
    dangerous = "https://files.oaiusercontent.com.evil.test/private"
    fixed, media = store.rewrite_markdown(
        f"![Some image]({dangerous})", "client", "req", "https://chat2api.example")
    assert fixed == f"![Some image]({dangerous})"
    assert media == []
    assert requests_seen == [url], "never fetch arbitrary URL targets"


def test_admin_delete_expires_download_token_and_removes_both_variants(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    row = store.store_image(example_image(), "image/png", "admin", "req")
    assert store.delete(row["id"]) is True
    assert store.delete(row["id"]) is False
    assert store.list_items() == []
    with pytest.raises(KeyError):
        store.load(row["id"], row["token"])


def test_media_description_is_owner_scoped_and_does_not_expose_foreign_tokens(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    row = store.store_image(example_image(), "image/png", "key-a", "req-1")
    own = store.describe(row["id"], "key-a")
    assert own["token"] == row["token"]
    assert own["request_id"] == "req-1"
    assert own["width"] == 1254 and own["height"] == 1254
    with pytest.raises(KeyError):
        store.describe(row["id"], "key-b")
    with pytest.raises(KeyError):
        store.describe("med_unknown", "key-a")
    assert store.describe(row["id"], "master", admin=True)["token"] == row["token"]


def test_missing_or_corrupt_thumbnail_backfill_preserves_original_and_access_token(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    original = example_image()
    row = store.store_image(original, "image/png", "owner-key", "req-100")
    thumb_path = store.root / f"objects/{row['id']}-thumb.webp"
    first = store.repair_thumbnails()
    assert first["scanned"] == 1 and first["intact"] == 1 and first["repaired"] == 0

    thumb_path.unlink()
    repaired = store.repair_thumbnails()
    assert repaired["repaired"] == 1 and repaired["failed"] == 0
    assert store.load(row["id"], row["token"])[0] == original
    preview, mime = store.load(row["id"], row["token"], thumbnail=True)
    assert mime == "image/webp" and preview.startswith(b"RIFF")
    assert store.describe(row["id"], "owner-key")["token"] == row["token"]

    thumb_path.write_bytes(b"corrupt")
    repaired = store.repair_thumbnails(limit=1)
    assert repaired["repaired"] == 1 and repaired["next_offset"] == 1
    with Image.open(io.BytesIO(store.load(row["id"], row["token"], thumbnail=True)[0])) as image:
        assert image.format == "WEBP"


def test_backfill_keeps_original_backend_after_default_storage_changed(tmp_path: Path):
    store = MediaArchive(tmp_path, "master")
    row = store.store_image(example_image(), "image/png", "owner", "req")
    (store.root / f"objects/{row['id']}-thumb.webp").unlink()
    store.configure({"backend": "s3", "s3": {"bucket": "bucket", "access_key_id": "ak", "secret_access_key": "sk"}})
    report = store.repair_thumbnails()
    assert report["repaired"] == 1 and report["failed"] == 0
    assert store.load(row["id"], row["token"], thumbnail=True)[1] == "image/webp"


def test_terminal_replay_reuses_same_request_image_without_duplicate_archive_rows(tmp_path):
    store = MediaArchive(tmp_path, "master")
    raw = example_image()
    encoded = base64.b64encode(raw).decode()
    source = "![Generated image](data:image/png;base64," + encoded + ")"

    first_text, first_rows = store.rewrite_markdown(
        source, "owner-key", "req-replay", "https://chat2api.example"
    )
    second_text, second_rows = store.rewrite_markdown(
        source, "owner-key", "req-replay", "https://chat2api.example"
    )
    assert second_text == first_text
    assert second_rows[0]["id"] == first_rows[0]["id"]
    assert second_rows[0]["url"] == first_rows[0]["url"]
    assert store.public_config()["count"] == 1
    assert store.load(first_rows[0]["id"], first_rows[0]["url"].split("/")[-1])[0] == raw

    # Identical bytes from another request or owner must not inherit the first
    # request's opaque media URL or authorization boundary.
    _, other_request = store.rewrite_markdown(
        source, "owner-key", "req-other", "https://chat2api.example"
    )
    _, other_owner = store.rewrite_markdown(
        source, "other-owner", "req-replay", "https://chat2api.example"
    )
    assert other_request[0]["id"] != first_rows[0]["id"]
    assert other_owner[0]["id"] != first_rows[0]["id"]
    assert store.public_config()["count"] == 3


def test_failed_replay_does_not_delete_media_reused_from_prior_archive(tmp_path):
    store = MediaArchive(tmp_path, "master")
    raw = example_image()
    encoded = base64.b64encode(raw).decode()
    valid = "![Generated image](data:image/png;base64," + encoded + ")"
    _, rows = store.rewrite_markdown(
        valid, "owner-key", "req-replay-rollback", "https://chat2api.example"
    )
    media_id = rows[0]["id"]
    token = rows[0]["url"].split("/")[-1]

    invalid = "![Broken image](data:image/png;base64,SGVsbG8=)"
    with pytest.raises(ValueError):
        store.rewrite_markdown(
            valid + "\n" + invalid, "owner-key", "req-replay-rollback",
            "https://chat2api.example",
        )

    assert store.public_config()["count"] == 1
    assert store.load(media_id, token)[0] == raw
