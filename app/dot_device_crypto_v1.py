"""Authenticated encryption for short-lived local device results."""
from __future__ import annotations

import base64
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .private_storage import read_private_bytes, write_private_bytes_atomic


class DeviceResultCipher:
    def __init__(self, data_dir, db):
        path=data_dir/"dot_device_result.key"
        key=read_private_bytes(path)
        db.execute("CREATE TABLE IF NOT EXISTS dot_device_crypto_meta (id INTEGER PRIMARY KEY CHECK(id=1))")
        initialized=db.execute("SELECT 1 FROM dot_device_crypto_meta WHERE id=1").fetchone()
        if key is None:
            if initialized or db.execute("SELECT 1 FROM dot_device_jobs WHERE result_encrypted=1 LIMIT 1").fetchone():
                raise RuntimeError("Dot device result key missing; restore from backup")
            key=os.urandom(32)
            write_private_bytes_atomic(path,key)
        if len(key)!=32:
            raise RuntimeError("Invalid Dot device result key")
        self.cipher=AESGCM(key)
        db.execute("INSERT OR IGNORE INTO dot_device_crypto_meta(id) VALUES(1)")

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
