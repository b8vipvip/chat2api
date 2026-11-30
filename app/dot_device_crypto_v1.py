"""Authenticated encryption for short-lived local device results."""
from __future__ import annotations

import base64
import json
import hashlib
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .private_storage import read_private_bytes, write_private_bytes_atomic


class DeviceResultCipher:
    def __init__(self, data_dir, db):
        path=data_dir/"dot_device_result.key"
        key=read_private_bytes(path)
        db.execute("CREATE TABLE IF NOT EXISTS dot_device_crypto_meta (id INTEGER PRIMARY KEY CHECK(id=1))")
        if "key_fingerprint" not in {row[1] for row in db.execute("PRAGMA table_info(dot_device_crypto_meta)")}:
            db.execute("ALTER TABLE dot_device_crypto_meta ADD COLUMN key_fingerprint TEXT NOT NULL DEFAULT ''")
        initialized=db.execute("SELECT key_fingerprint FROM dot_device_crypto_meta WHERE id=1").fetchone()
        if key is None:
            if initialized or db.execute("SELECT 1 FROM dot_device_jobs WHERE result_encrypted=1 LIMIT 1").fetchone():
                raise RuntimeError("Dot device result key missing; restore from backup")
            key=os.urandom(32)
            write_private_bytes_atomic(path,key)
        if len(key)!=32:
            raise RuntimeError("Invalid Dot device result key")
        fingerprint=hashlib.sha256(b"chat2api.dot.device-result.key.v1\x00"+key).hexdigest()
        if initialized and initialized["key_fingerprint"] and not hmac.compare_digest(initialized["key_fingerprint"],fingerprint):
            raise RuntimeError("Dot device result key mismatch; restore from backup")
        self.cipher=AESGCM(key)
        if not initialized or not initialized["key_fingerprint"]:
            # Upgrading the first encryption revision: authenticate a stored
            # envelope before pinning an existing key.
            sample=db.execute("""SELECT owner,id,device_id,action,result FROM dot_device_jobs
                WHERE status='completed' AND result_encrypted=1 LIMIT 1""").fetchone()
            if sample:
                try:
                    self.open(sample["owner"],sample["id"],sample["device_id"],sample["action"],sample["result"])
                except ValueError as error:
                    raise RuntimeError("Dot device result key verification failed") from error
            db.execute("INSERT INTO dot_device_crypto_meta(id,key_fingerprint) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET key_fingerprint=excluded.key_fingerprint",(fingerprint,))

    @staticmethod
    def aad(owner,job_id,device_id,action):
        return json.dumps(["chat2api.dot.device-result.v1",owner,job_id,device_id,action],
                          ensure_ascii=False,separators=(",",":")).encode("utf-8")

    def seal(self,owner,job_id,device_id,action,value):
        nonce=os.urandom(12)
        data=self.cipher.encrypt(nonce,value.encode("utf-8"),self.aad(owner,job_id,device_id,action))
        return "v1:"+base64.b64encode(nonce+data).decode("ascii")

    def open(self,owner,job_id,device_id,action,value):
        try:
            if not value.startswith("v1:") or len(value)>250000:
                raise ValueError("Invalid envelope")
            payload=base64.b64decode(value[3:],validate=True)
            return self.cipher.decrypt(payload[:12],payload[12:],self.aad(owner,job_id,device_id,action)).decode("utf-8")
        except (InvalidTag,ValueError,TypeError) as error:
            raise ValueError("Device result authentication failed") from error

    def migrate(self,db):
        for row in db.execute("""SELECT owner,id,device_id,action,result FROM dot_device_jobs
                              WHERE status='completed' AND result_encrypted=0""").fetchall():
            envelope=self.seal(row["owner"],row["id"],row["device_id"],row["action"],row["result"])
            db.execute("UPDATE dot_device_jobs SET result=?,result_encrypted=1 WHERE owner=? AND id=?",
                       (envelope,row["owner"],row["id"]))
