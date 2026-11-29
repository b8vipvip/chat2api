"""D-01/D-02: user-owned Dot profiles and explicit, durable model runs.

Durable explicit submissions run independently of the HTTP connection. No stored
session credentials or automatic replay of ambiguous requests. Explicitly
selected OAuth tools are read-only and checkpointed.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import base64
import binascii
import json
import sqlite3
import time
import math
import uuid
from contextlib import asynccontextmanager, contextmanager
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .admin_auth import same_origin_admin_request
from .private_storage import secure_private_sqlite_files
from .models import ChatCompletionRequest
from .web_chat_identity_v1 import (
    resolve_dot_task_principal, resolve_web_chat_principal, web_chat_model_decision,
)
from .web_chat_recovery_api import _completed_delivery_text
from .dot_calendar_v1 import initial_calendar, next_calendar
from .dot_compute_v1 import execute_compute
from .dot_agent_v1 import (
    MAX_TOOL_ATTEMPTS, selection_binding, verify_binding, planner_messages, parse_plan, bounded_evidence,
    selected_providers, planning_provider,
)
from typing import Any, Literal

logger = logging.getLogger(__name__)

PRIVATE = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
LEASE_SECONDS = 1800


class DotProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    instructions: str = Field(default="", max_length=4000)


class DotGoal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    goal: str = Field(min_length=1, max_length=8000)
    model: str = Field(min_length=1, max_length=120)
    idempotency_key: uuid.UUID
    provider: Literal["", "github", "gmail", "github,gmail", "browser", "code", "browser_session"] = ""
    use_memory: bool = False


class DotSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delay_seconds: int = Field(default=0, ge=0, le=30 * 86400)
    repeat_seconds: Literal[0, 86400, 604800] = 0
    timezone: str = Field(default="", max_length=100)
    local_start: str = Field(default="", max_length=16)


class DotMemory(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    notes: str = Field(default="", max_length=4000)


class DotBrowserAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["navigate", "click", "type_text", "scroll", "observe", "press_key"]
    arguments: dict[str, Any]
    expected_updated: float = Field(allow_inf_nan=False)


def browser_arguments(action, args):
    """Validate before admission; runner independently enforces its own boundary."""
    if action == "navigate" and set(args)=={"url"} and isinstance(args["url"],str) and 1<=len(args["url"])<=1800:
        return
    if action == "click" and set(args)=={"x","y"} and all(type(args[k]) is int for k in ("x","y")) and 0<=args["x"]<800 and 0<=args["y"]<450:
        return
    if action == "type_text" and set(args)=={"text"} and isinstance(args["text"],str) and 1<=len(args["text"])<=1000:
        return
    if action == "scroll" and set(args)=={"dy"} and type(args["dy"]) is int and -2000<=args["dy"]<=2000:
        return
    if action == "observe" and not args:
        return
    if action == "press_key" and set(args)=={"key"} and isinstance(args["key"],str) and args["key"] in {
        "Tab","Shift+Tab","Enter","Escape","Backspace","Delete","ArrowUp","ArrowDown",
        "ArrowLeft","ArrowRight","Home","End","PageUp","PageDown","Space"
    }:
        return
    raise ValueError("Invalid browser action")


def validated_frame(value):
    if not value:
        return ""
    try:
        decoded = base64.b64decode(value,validate=True)
        return value if len(decoded)<=30000 and decoded.startswith(b"\xff\xd8") else ""
    except (ValueError,TypeError,binascii.Error):
        return ""


class DotBrowserLoginGrant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated: float = Field(allow_inf_nan=False)
    confirm: bool


class DotStore:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.path = data_dir / "dot_v1.sqlite3"
        secure_private_sqlite_files(self.path, create_database=True)
        with self.tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dot_profiles (
                owner TEXT PRIMARY KEY, name TEXT NOT NULL, instructions TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dot_tasks (
                owner TEXT NOT NULL, id TEXT NOT NULL, goal TEXT NOT NULL,
                model TEXT NOT NULL, instructions TEXT NOT NULL, status TEXT NOT NULL,
                request_id TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
                updated REAL NOT NULL, lease_until REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(owner,id))""")
            db.execute("CREATE TABLE IF NOT EXISTS dot_memory (owner TEXT PRIMARY KEY, notes TEXT NOT NULL)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(dot_tasks)")}
            if "run_at" not in columns:
                db.execute("ALTER TABLE dot_tasks ADD COLUMN run_at REAL NOT NULL DEFAULT 0")
            if "stop_requested" not in columns:
                db.execute("ALTER TABLE dot_tasks ADD COLUMN stop_requested INTEGER NOT NULL DEFAULT 0")
            for name, definition in {
                "provider": "TEXT NOT NULL DEFAULT ''",
                "binding": "TEXT NOT NULL DEFAULT ''",
                "phase": "TEXT NOT NULL DEFAULT 'model'",
                "steps": "TEXT NOT NULL DEFAULT '[]'",
                "pending_call": "TEXT NOT NULL DEFAULT ''",
                "pause_requested": "INTEGER NOT NULL DEFAULT 0",
                "planner_request_id": "TEXT NOT NULL DEFAULT ''",
                "tool_attempt": "INTEGER NOT NULL DEFAULT 0",
                "repeat_seconds": "INTEGER NOT NULL DEFAULT 0",
                "repeat_anchor": "REAL NOT NULL DEFAULT 0",
                "successor_id": "TEXT NOT NULL DEFAULT ''",
                "use_memory": "INTEGER NOT NULL DEFAULT 0",
                "finished_providers": "TEXT NOT NULL DEFAULT '[]'",
                "browser_frame": "TEXT NOT NULL DEFAULT ''",
                "calendar_zone": "TEXT NOT NULL DEFAULT ''",
                "calendar_start": "TEXT NOT NULL DEFAULT ''",
                "manual_context": "TEXT NOT NULL DEFAULT '{}'",
                "manual_count": "INTEGER NOT NULL DEFAULT 0",
                "approval_status": "TEXT NOT NULL DEFAULT 'not_required'",
                "approval_resume_status": "TEXT NOT NULL DEFAULT 'queued'",
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE dot_tasks ADD COLUMN {name} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS dot_owner_created ON dot_tasks(owner,created)")
            db.execute("CREATE INDEX IF NOT EXISTS dot_due ON dot_tasks(status,run_at,created)")
            db.execute("""CREATE TABLE IF NOT EXISTS dot_user_policy (
                owner TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1,
                max_active_tasks INTEGER NOT NULL DEFAULT 1, max_daily_tasks INTEGER NOT NULL DEFAULT 100,
                max_daily_tool_calls INTEGER NOT NULL DEFAULT 100,
                max_browser_actions_per_task INTEGER NOT NULL DEFAULT 30,
                require_approval_for_compute INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS dot_daily_usage (
                owner TEXT NOT NULL, day TEXT NOT NULL, tool_calls INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(owner,day))""")
            db.execute("""CREATE TABLE IF NOT EXISTS dot_task_admissions (
                owner TEXT NOT NULL, task_id TEXT NOT NULL, created REAL NOT NULL,
                PRIMARY KEY(owner,task_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS dot_admissions_owner_created ON dot_task_admissions(owner,created)")
            db.execute("""INSERT OR IGNORE INTO dot_task_admissions(owner,task_id,created)
                SELECT owner,id,created FROM dot_tasks WHERE created>=?""",(time.time()-86400,))
            db.execute("""CREATE TABLE IF NOT EXISTS dot_approval_audit (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, task_id TEXT NOT NULL,
                decision TEXT NOT NULL, reason TEXT NOT NULL, reviewer TEXT NOT NULL, created REAL NOT NULL)""")

    @contextmanager
    def tx(self):
        secure_private_sqlite_files(self.path)
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _default_policy():
        return {"enabled":True,"max_active_tasks":1,"max_daily_tasks":100,
                "max_daily_tool_calls":100,"max_browser_actions_per_task":30,
                "require_approval_for_compute":False}

    def _policy(self, db, owner):
        row=db.execute("SELECT * FROM dot_user_policy WHERE owner=?",(owner,)).fetchone()
        if not row:
            return self._default_policy()
        return {"enabled":bool(row["enabled"]),"max_active_tasks":row["max_active_tasks"],
                "max_daily_tasks":row["max_daily_tasks"],"max_daily_tool_calls":row["max_daily_tool_calls"],
                "max_browser_actions_per_task":row["max_browser_actions_per_task"],
                "require_approval_for_compute":bool(row["require_approval_for_compute"])}

    @staticmethod
    def _owner_hash(owner):
        return hashlib.sha256(str(owner).encode("utf-8")).hexdigest()

    def _owner_for_hash(self, db, owner_hash):
        if not isinstance(owner_hash,str) or len(owner_hash)!=64 or any(c not in "0123456789abcdef" for c in owner_hash):
            raise ValueError("invalid account hash")
        rows=db.execute("SELECT owner FROM dot_tasks UNION SELECT owner FROM dot_user_policy").fetchall()
        for row in rows:
            if secrets.compare_digest(self._owner_hash(row["owner"]),owner_hash):
                return row["owner"]
        raise KeyError(owner_hash)

    def _daily_task_count(self, db, owner, now):
        return db.execute("SELECT count(*) FROM dot_task_admissions WHERE owner=? AND created>=?",
                          (owner,now-86400)).fetchone()[0]

    def _admit_task(self, db, owner, task_id, now):
        # A deleted task cannot refund its rolling admission budget or reuse its
        # idempotency key during the admission window.
        db.execute("DELETE FROM dot_task_admissions WHERE created<?",(now-86400,))
        try:
            db.execute("INSERT INTO dot_task_admissions VALUES(?,?,?)",(owner,task_id,now))
        except sqlite3.IntegrityError as error:
            raise ValueError("idempotency key already used") from error

    def _consume_tool_quota(self, db, owner, now, policy):
        day=time.strftime("%Y-%m-%d",time.gmtime(now))
        row=db.execute("SELECT tool_calls FROM dot_daily_usage WHERE owner=? AND day=?",(owner,day)).fetchone()
        used=row[0] if row else 0
        if used >= policy["max_daily_tool_calls"]:
            raise ValueError("daily Dot tool-call quota reached (UTC)")
        db.execute("""INSERT INTO dot_daily_usage(owner,day,tool_calls) VALUES(?,?,1)
            ON CONFLICT(owner,day) DO UPDATE SET tool_calls=tool_calls+1""",(owner,day))
        db.execute("DELETE FROM dot_daily_usage WHERE day < date('now','-90 days')")

    def admin_overview(self):
        with self.tx() as db:
            counts={row["status"]:row["count"] for row in db.execute(
                "SELECT status,count(*) AS count FROM dot_tasks GROUP BY status")}
            users=db.execute("SELECT count(*) FROM (SELECT owner FROM dot_tasks UNION SELECT owner FROM dot_user_policy)").fetchone()[0]
            return {"users":users,"tasks":db.execute("SELECT count(*) FROM dot_tasks").fetchone()[0],
                    "tasks_24h":db.execute("SELECT count(*) FROM dot_tasks WHERE created>=?",(time.time()-86400,)).fetchone()[0],
                    "active":counts.get("running",0)+counts.get("manual",0),
                    "pending_approval":counts.get("pending_approval",0),"by_status":counts}

    def admin_users(self):
        now=time.time(); day=time.strftime("%Y-%m-%d",time.gmtime(now))
        with self.tx() as db:
            owners=[row["owner"] for row in db.execute(
                "SELECT owner FROM dot_tasks UNION SELECT owner FROM dot_user_policy ORDER BY owner")]
            result=[]
            for owner in owners:
                policy=self._policy(db,owner)
                stats=db.execute("""SELECT count(*) AS tasks,
                    sum(CASE WHEN status IN ('running','manual') THEN 1 ELSE 0 END) AS active,
                    sum(CASE WHEN status='pending_approval' THEN 1 ELSE 0 END) AS pending,
                    max(updated) AS last_seen FROM dot_tasks WHERE owner=?""",(owner,)).fetchone()
                usage=db.execute("SELECT tool_calls FROM dot_daily_usage WHERE owner=? AND day=?",(owner,day)).fetchone()
                result.append({"owner_hash":self._owner_hash(owner),**policy,"tasks":stats["tasks"],
                    "active":stats["active"] or 0,"pending":stats["pending"] or 0,
                    "last_seen":stats["last_seen"] or 0,"tool_calls_today":usage[0] if usage else 0})
            return result

    def admin_tasks(self, status="", limit=100):
        limit=max(1,min(int(limit),200))
        with self.tx() as db:
            if status:
                rows=db.execute("""SELECT owner,id,goal,model,status,provider,approval_status,
                    created,updated,run_at,error FROM dot_tasks WHERE status=? ORDER BY updated DESC LIMIT ?""",
                    (status,limit))
            else:
                rows=db.execute("""SELECT owner,id,goal,model,status,provider,approval_status,
                    created,updated,run_at,error FROM dot_tasks ORDER BY updated DESC LIMIT ?""",(limit,))
            return [{"owner_hash":self._owner_hash(row["owner"]),"id":row["id"],
                "goal_preview":row["goal"][:240],"model":row["model"],"status":row["status"],
                "provider":row["provider"],"approval_status":row["approval_status"],
                "created":row["created"],"updated":row["updated"],"run_at":row["run_at"],
                "error":row["error"][:160]} for row in rows]

    def admin_set_policy(self, owner_hash, policy):
        now=time.time()
        with self.tx() as db:
            owner=self._owner_for_hash(db,owner_hash)
            db.execute("""INSERT INTO dot_user_policy(owner,enabled,max_active_tasks,max_daily_tasks,
                max_daily_tool_calls,max_browser_actions_per_task,require_approval_for_compute,updated)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(owner) DO UPDATE SET
                enabled=excluded.enabled,max_active_tasks=excluded.max_active_tasks,
                max_daily_tasks=excluded.max_daily_tasks,max_daily_tool_calls=excluded.max_daily_tool_calls,
                max_browser_actions_per_task=excluded.max_browser_actions_per_task,
                require_approval_for_compute=excluded.require_approval_for_compute,updated=excluded.updated""",
                (owner,int(policy["enabled"]),policy["max_active_tasks"],policy["max_daily_tasks"],
                 policy["max_daily_tool_calls"],policy["max_browser_actions_per_task"],
                 int(policy["require_approval_for_compute"]),now))
            if not policy["enabled"]:
                db.execute("""UPDATE dot_tasks SET stop_requested=1,updated=?
                    WHERE owner=? AND status IN ('running','manual')""",(now,owner))
                db.execute("""UPDATE dot_tasks SET status='cancelled',error='Dot access disabled by administrator',
                    updated=?,lease_until=0 WHERE owner=? AND status IN ('queued','scheduled','paused','pending_approval')""",(now,owner))
            if policy["enabled"] and policy["require_approval_for_compute"]:
                db.execute("""UPDATE dot_tasks SET approval_resume_status=status,status='pending_approval',
                    approval_status='pending',updated=? WHERE owner=? AND provider IN ('browser','browser_session','code')
                    AND status IN ('queued','scheduled','paused') AND approval_status='not_required'""",(now,owner))
                db.execute("""UPDATE dot_tasks SET stop_requested=1,updated=? WHERE owner=?
                    AND provider IN ('browser','browser_session','code') AND status IN ('running','manual')
                    AND approval_status!='approved'""",(now,owner))
            return {"owner_hash":owner_hash,**self._policy(db,owner)}

    def admin_decide(self, owner_hash, task_id, approve, reason=""):
        with self.tx() as db:
            owner=self._owner_for_hash(db,owner_hash)
            if approve and not self._policy(db,owner)["enabled"]:
                raise ValueError("Dot access disabled by administrator")
            decision="approved" if approve else "rejected"
            changed=db.execute("""UPDATE dot_tasks SET status=CASE WHEN ? THEN approval_resume_status ELSE 'cancelled' END,
                approval_status=?,updated=?,error=? WHERE owner=? AND id=?
                AND status='pending_approval' AND approval_status='pending'""",
                (int(approve),decision,time.time(),("" if approve else (reason or "Rejected by administrator")[:500]),owner,task_id)).rowcount
            if not changed:
                raise ValueError("task is not awaiting administrator approval")
            db.execute("INSERT INTO dot_approval_audit VALUES(?,?,?,?,?,?,?)",
                (str(uuid.uuid4()),owner,task_id,decision,reason[:500],"master-admin",time.time()))
            row=db.execute("SELECT id,status,approval_status,updated,error FROM dot_tasks WHERE owner=? AND id=?",
                           (owner,task_id)).fetchone()
            return dict(row)

    def profile(self, owner, profile=None):
        with self.tx() as db:
            if profile is not None:
                db.execute("""INSERT INTO dot_profiles VALUES(?,?,?)
                    ON CONFLICT(owner) DO UPDATE SET name=excluded.name,
                    instructions=excluded.instructions""", (owner, profile.name, profile.instructions))
            row = db.execute("SELECT name,instructions FROM dot_profiles WHERE owner=?", (owner,)).fetchone()
            return dict(row) if row else {"name": "我的 Dot", "instructions": ""}

    def memory(self, owner, notes=None):
        with self.tx() as db:
            if notes is not None:
                if notes:
                    db.execute("INSERT INTO dot_memory VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET notes=excluded.notes",
                               (owner, notes))
                else:
                    db.execute("DELETE FROM dot_memory WHERE owner=?", (owner,))
            row = db.execute("SELECT notes FROM dot_memory WHERE owner=?", (owner,)).fetchone()
            return row[0] if row else ""

    def list(self, owner):
        with self.tx() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM dot_tasks WHERE owner=? ORDER BY created DESC LIMIT 100", (owner,))]

    def create(self, owner, body, connection_binding=""):
        now = time.time()
        task_id = str(body.idempotency_key)
        with self.tx() as db:
            old = db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
            if old:
                if old["goal"] != body.goal or old["model"] != body.model or old["provider"] != body.provider or old["binding"] != connection_binding or bool(old["use_memory"]) != body.use_memory:
                    raise ValueError("idempotency key already used")
                return dict(old)
            policy=self._policy(db,owner)
            if not policy["enabled"]:
                raise ValueError("Dot access disabled by administrator")
            daily=self._daily_task_count(db,owner,now)
            if daily >= policy["max_daily_tasks"]:
                raise ValueError("daily Dot task quota reached (rolling 24h)")
            if db.execute("SELECT count(*) FROM dot_tasks WHERE owner=?", (owner,)).fetchone()[0] >= 100:
                raise ValueError("task limit reached; delete terminal tasks first")
            profile = db.execute("SELECT instructions FROM dot_profiles WHERE owner=?", (owner,)).fetchone()
            self._admit_task(db,owner,task_id,now)
            needs_approval=bool(policy["require_approval_for_compute"] and body.provider in {"browser","browser_session","code"})
            status="pending_approval" if needs_approval else "queued"
            approval_status="pending" if needs_approval else "not_required"
            db.execute("""INSERT INTO dot_tasks(owner,id,goal,model,instructions,status,created,updated,approval_status)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (owner, task_id, body.goal, body.model, profile[0] if profile else "", status, now, now,approval_status))
            db.execute("UPDATE dot_tasks SET provider=?,binding=?,use_memory=? WHERE owner=? AND id=?",
                       (body.provider, connection_binding, int(body.use_memory), owner, task_id))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone())

    def claim(self, owner, task_id, *, scheduled=False):
        now = time.time()
        with self.tx() as db:
            row = db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
            if not row:
                raise KeyError(task_id)
            policy=self._policy(db,owner)
            if not policy["enabled"]:
                raise ValueError("Dot access disabled by administrator")
            if row["approval_status"] in {"pending","rejected"} or (
                    policy["require_approval_for_compute"] and row["provider"] in {"browser","browser_session","code"}
                    and row["approval_status"]!="approved"):
                raise ValueError("task has not been approved")
            if row["status"] != ("scheduled" if scheduled else "queued") or (scheduled and row["run_at"] > now):
                raise ValueError("task is not queued")
            active=db.execute("SELECT count(*) FROM dot_tasks WHERE owner=? AND status IN ('running','manual')",(owner,)).fetchone()[0]
            if active >= policy["max_active_tasks"]:
                raise ValueError("per-account active task quota reached")
            if scheduled and db.execute("SELECT 1 FROM dot_tasks WHERE status IN ('running','manual') LIMIT 1").fetchone():
                raise ValueError("Dot executor capacity reached")
            if row["phase"] == "tool" and row["tool_attempt"] >= MAX_TOOL_ATTEMPTS:
                raise ValueError("tool retry budget exhausted")
            if row["phase"] == "tool" and row["provider"]:
                self._consume_tool_quota(db,owner,now,policy)
            request_id = ("tool_" if row["phase"] == "tool" else "req_") + uuid.uuid4().hex
            db.execute("""UPDATE dot_tasks SET status='running', request_id=?, updated=?, lease_until=?,
                tool_attempt=tool_attempt+? WHERE owner=? AND id=?""",
                (request_id, now, now + LEASE_SECONDS, int(row["phase"] == "tool"), owner, task_id))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone())

    def finish(self, owner, task_id, request_id, status, result="", error=""):
        if status not in {"completed", "failed", "interrupted", "cancelled"}:
            raise ValueError("invalid terminal status")
        with self.tx() as db:
            changed = db.execute("""UPDATE dot_tasks SET status=?,result=?,error=?,updated=?,lease_until=0
                WHERE owner=? AND id=? AND request_id=? AND status='running'""",
                (status, result[:65536], error[:500], time.time(), owner, task_id, request_id)).rowcount
            if not changed:
                raise ValueError("task lease no longer owns the terminal transition")
            row = db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
            if status == "completed" and row["repeat_seconds"] and not row["stop_requested"]:
                # Separate runs preserve history; the exact terminal CAS and insertion
                # share a transaction. Skip missed slots rather than replay a backlog.
                now = time.time()
                policy=self._policy(db,owner)
                if (policy["enabled"] and self._daily_task_count(db,owner,now)<policy["max_daily_tasks"]
                        and db.execute("SELECT count(*) FROM dot_tasks WHERE owner=?", (owner,)).fetchone()[0] < 100):
                    interval = row["repeat_seconds"]
                    if row["calendar_zone"]:
                        next_at = next_calendar(row["calendar_zone"],row["calendar_start"],interval,
                                                max(now,row["repeat_anchor"]))
                    else:
                        next_at = row["repeat_anchor"] + max(1, math.floor((now-row["repeat_anchor"])/interval)+1)*interval
                    successor = str(uuid.uuid4())
                    self._admit_task(db,owner,successor,now)
                    resume_status="paused" if row["pause_requested"] else "scheduled"
                    needs_approval=policy["require_approval_for_compute"] and row["provider"] in {"browser","browser_session","code"}
                    db.execute("""INSERT INTO dot_tasks(owner,id,goal,model,instructions,status,created,updated,
                        provider,binding,run_at,repeat_seconds,repeat_anchor,use_memory,calendar_zone,calendar_start,
                        approval_status,approval_resume_status)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (owner, successor, row["goal"], row["model"], row["instructions"],
                         "pending_approval" if needs_approval else resume_status, now, now,
                         row["provider"], row["binding"], next_at, interval, next_at, row["use_memory"],
                         row["calendar_zone"],row["calendar_start"],"pending" if needs_approval else "not_required",resume_status))
                    db.execute("UPDATE dot_tasks SET successor_id=? WHERE owner=? AND id=?", (successor, owner, task_id))
                else:
                    db.execute("UPDATE dot_tasks SET error=? WHERE owner=? AND id=?",
                               ("Repeat stopped: task history limit reached, daily quota or account policy", owner, task_id))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone())

    def schedule(self, owner, task_id, delay_seconds=0, repeat_seconds=0, timezone="", local_start=""):
        with self.tx() as db:
            row = db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
            if not row:
                raise KeyError(task_id)
            if row["status"] != "queued":
                raise ValueError("task is not queued")
            now = time.time()
            if repeat_seconds not in (0,86400,604800):
                raise ValueError("invalid repeat interval")
            if bool(timezone) != bool(local_start) or (timezone and delay_seconds):
                raise ValueError("Calendar requires timezone and local start, not relative delay")
            first = initial_calendar(timezone,local_start,repeat_seconds,now) if timezone else now+delay_seconds
            db.execute("""UPDATE dot_tasks SET status='scheduled',run_at=?,updated=?,repeat_seconds=?,repeat_anchor=?,
                calendar_zone=?,calendar_start=? WHERE owner=? AND id=?""",
                (first,now,repeat_seconds,first,timezone,local_start,owner,task_id))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone())

    def control(self, owner, task_id, action):
        with self.tx() as db:
            row = db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
            if not row:
                raise KeyError(task_id)
            status = row["status"]
            stop = row["stop_requested"]
            pause = row["pause_requested"]
            if action == "pause" and status == "scheduled":
                status = "paused"
            elif action == "pause" and status == "running" and row["provider"] and not stop:
                pause = 1
            elif action == "resume" and status == "running" and pause and not stop:
                pause = 0
            elif action == "resume" and status == "paused":
                status = "scheduled"
                pause = 0
            elif action == "stop" and status in {"queued", "scheduled", "paused", "pending_approval"}:
                status = "cancelled"
            elif action == "stop" and status in {"running","manual"}:
                stop = 1
            else:
                raise ValueError("invalid task transition")
            db.execute("UPDATE dot_tasks SET status=?,stop_requested=?,pause_requested=?,updated=? WHERE owner=? AND id=?",
                       (status, stop, pause, time.time(), owner, task_id))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone())

    def due(self):
        with self.tx() as db:
            rows = db.execute("""SELECT owner,id FROM dot_tasks AS t
                WHERE status='scheduled' AND run_at<=?
                AND NOT EXISTS (SELECT 1 FROM dot_tasks AS active WHERE active.owner=t.owner AND active.status IN ('running','manual'))
                ORDER BY run_at,created LIMIT 16""", (time.time(),)).fetchall()
            return [dict(row) for row in rows]

    def recover_after_restart(self):
        """Fence browser actions whose HTTP/runner owner disappeared during restart.

        The encrypted profile checkpoint remains available for a fresh task. An
        action that may have crossed the browser boundary is never replayed.
        """
        now=time.time()
        with self.tx() as db:
            browser=db.execute("""UPDATE dot_tasks SET status='interrupted',lease_until=0,
                stop_requested=0,pause_requested=0,error=?,updated=?,browser_frame=''
                WHERE status='running' AND phase='tool' AND provider='browser_session'""",
                ("Browser action interrupted by service restart; state not replayed",now)).rowcount
            manual=db.execute("""UPDATE dot_tasks SET status='interrupted',lease_until=0,
                stop_requested=0,pause_requested=0,error=?,updated=?,browser_frame=''
                WHERE status='manual'""",
                ("Manual browser action interrupted by service restart; state not replayed",now)).rowcount
            return {"browser_actions":browser,"manual_actions":manual}

    def active(self):
        with self.tx() as db:
            return [dict(row) for row in db.execute("SELECT * FROM dot_tasks WHERE status='running'")]

    def stopped(self, owner, task_id, rid):
        with self.tx() as db:
            row = db.execute("SELECT stop_requested FROM dot_tasks WHERE owner=? AND id=? AND request_id=? AND status='running'",
                             (owner, task_id, rid)).fetchone()
            return not row or bool(row[0])

    def checkpoint(self, task, *, phase, pending_call="", steps=None, finished_provider="", frame=None):
        """CAS exact step lease; pause/stop intent wins before next dispatch."""
        with self.tx() as db:
            row = db.execute("""SELECT * FROM dot_tasks WHERE owner=? AND id=?
                AND request_id=? AND status='running'""",
                (task["owner"], task["id"], task["request_id"])).fetchone()
            if not row:
                raise ValueError("stale step lease")
            status = "cancelled" if row["stop_requested"] else ("paused" if row["pause_requested"] else "scheduled")
            history = row["steps"] if steps is None else json.dumps(steps, ensure_ascii=False)
            finished = set(json.loads(row["finished_providers"]))
            if finished_provider:
                finished.add(finished_provider)
            db.execute("""UPDATE dot_tasks SET status=?,phase=?,pending_call=?,steps=?,
                run_at=?,updated=?,lease_until=0,pause_requested=0,tool_attempt=0,planner_request_id=?,finished_providers=?,error=''
                WHERE owner=? AND id=?""",
                (status, phase, pending_call, history, time.time(), time.time(),
                 task["request_id"] if phase == "tool" else row["planner_request_id"],
                 json.dumps(sorted(finished)), task["owner"], task["id"]))
            if frame is not None:
                db.execute("UPDATE dot_tasks SET browser_frame=? WHERE owner=? AND id=?",
                           (frame,task["owner"],task["id"]))
            return status

    def manual_claim(self, owner, task_id, expected_updated, action):
        with self.tx() as db:
            row = db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?",(owner,task_id)).fetchone()
            if not row:
                raise KeyError(task_id)
            if row["provider"] != "browser_session" or row["status"] != "paused" or row["stop_requested"]:
                raise ValueError("Pause the browser task before taking control")
            if row["updated"] != expected_updated:
                raise ValueError("Browser state changed; refresh before operating")
            policy=self._policy(db,owner)
            if (not policy["enabled"] or row["approval_status"] in {"pending","rejected"}
                    or (policy["require_approval_for_compute"] and row["approval_status"]!="approved")):
                raise ValueError("Dot access disabled or approval missing")
            if row["manual_count"] >= policy["max_browser_actions_per_task"]:
                raise ValueError("Manual browser action budget exhausted")
            active=db.execute("SELECT count(*) FROM dot_tasks WHERE owner=? AND status IN ('running','manual')",(owner,)).fetchone()[0]
            if active >= policy["max_active_tasks"]:
                raise ValueError("per-account active task quota reached")
            self._consume_tool_quota(db,owner,time.time(),policy)
            if action == "click" and not row["browser_frame"]:
                raise ValueError("Browser frame unavailable")
            if db.execute("SELECT 1 FROM dot_tasks WHERE status IN ('running','manual') LIMIT 1").fetchone():
                raise ValueError("Dot executor capacity reached")
            now = time.time()
            rid = "manual_"+uuid.uuid4().hex
            db.execute("""UPDATE dot_tasks SET status='manual',request_id=?,lease_until=?,
                updated=?,manual_count=manual_count+1 WHERE owner=? AND id=?""",
                (rid,now+120,now,owner,task_id))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?",(owner,task_id)).fetchone())

    def manual_finish(self, task, *, evidence=None, frame="", error=""):
        with self.tx() as db:
            row = db.execute("""SELECT * FROM dot_tasks WHERE owner=? AND id=? AND
                request_id=? AND status='manual'""",
                (task["owner"],task["id"],task["request_id"])).fetchone()
            if not row:
                raise ValueError("Manual operation lease lost")
            status = "cancelled" if row["stop_requested"] else ("interrupted" if error else "paused")
            # Never resume a stale Agent plan after a human changed the page.
            db.execute("""UPDATE dot_tasks SET status=?,phase='model',pending_call='',
                lease_until=0,pause_requested=0,tool_attempt=0,updated=?,error=?,
                manual_context=?,browser_frame=COALESCE(NULLIF(?,''),browser_frame) WHERE owner=? AND id=?""",
                (status,time.time(),error[:500],json.dumps(evidence or {},ensure_ascii=False),
                 frame,task["owner"],task["id"]))
            return dict(db.execute("SELECT * FROM dot_tasks WHERE owner=? AND id=?",
                                   (task["owner"],task["id"])).fetchone())

    def expire_manual(self):
        with self.tx() as db:
            db.execute("""UPDATE dot_tasks SET status='interrupted',lease_until=0,
                error='Manual operation outcome uncertain; not replayed',updated=?,
                browser_frame='' WHERE status='manual' AND lease_until<=?""",
                (time.time(),time.time()))

    def frame(self, owner, task_id, expected_updated=None):
        with self.tx() as db:
            row = db.execute("SELECT browser_frame,updated FROM dot_tasks WHERE owner=? AND id=?",(owner,task_id)).fetchone()
            return row["browser_frame"] if row and (expected_updated is None or expected_updated==row["updated"]) else ""

    def retry_tool(self, task, reason, *, expired=False):
        """Read-only steps alone may retry. Claim attempts survive crashes."""
        with self.tx() as db:
            row = db.execute("""SELECT * FROM dot_tasks WHERE owner=? AND id=? AND
                request_id=? AND status='running' AND phase='tool'""",
                (task["owner"], task["id"], task["request_id"])).fetchone()
            if not row or (expired and row["lease_until"] > time.time()):
                return False
            if row["stop_requested"]:
                status = "cancelled"
            elif row["tool_attempt"] >= MAX_TOOL_ATTEMPTS:
                status = "interrupted"
            elif row["pause_requested"]:
                status = "paused"
            else:
                status = "scheduled"
            now = time.time()
            db.execute("""UPDATE dot_tasks SET status=?,run_at=?,updated=?,lease_until=0,
                pause_requested=0,error=? WHERE owner=? AND id=?""",
                (status, now + min(60, 5 * 2 ** row["tool_attempt"]), now,
                 reason[:500], row["owner"], row["id"]))
            return True

    def remove(self, owner, task_id):
        with self.tx() as db:
            row = db.execute("SELECT status FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id)).fetchone()
            if not row:
                raise KeyError(task_id)
            if row["status"] in {"running", "scheduled", "paused", "manual"}:
                raise ValueError("active task cannot be deleted; stop it first")
            db.execute("DELETE FROM dot_tasks WHERE owner=? AND id=?", (owner, task_id))


class DotRuntime:
    """One bounded executor per app lifespan; SQLite claims fence dispatch.

    Requests already dispatched at crash are reconciled, never blindly replayed.
    A persisted submission that has not been claimed survives restart.
    """
    def __init__(self, app, store):
        self.app = app
        self.store = store
        self.jobs = {}
        self.loop_task = None

    async def start(self):
        # A process restart severs in-flight browser RPC ownership. Keep the
        # last encrypted profile checkpoint, but never replay uncertain actions.
        await asyncio.to_thread(self.store.recover_after_restart)
        self.loop_task = asyncio.create_task(self.loop())

    async def close(self):
        if self.loop_task:
            self.loop_task.cancel()
            await asyncio.gather(self.loop_task, return_exceptions=True)
            self.loop_task = None
        jobs = list(self.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        self.jobs.clear()

    async def finish(self, task, status, result="", error=""):
        try:
            return await asyncio.to_thread(self.store.finish, task["owner"], task["id"],
                                           task["request_id"], status, result, error)
        except ValueError:
            # Another reconciler has committed a terminal state.
            return None

    async def checkpoint(self, task, **kwargs):
        try:
            await asyncio.to_thread(self.store.checkpoint, task, **kwargs)
        except ValueError:
            pass  # another executor committed this exact step

    async def model_result(self, task, text):
        if not task["provider"]:
            await self.finish(task, "completed", text)
            return
        try:
            _, principal = await resolve_dot_task_principal(self.app, task["owner"])
            check_dot_model(self.app, principal, task["model"])
            verify_binding(self.app, task)
            plan = parse_plan(text, task)
        except (HTTPException, ValueError, TypeError):
            await self.finish(task, "failed", error="Invalid planner output or plugin authorization changed")
            return
        if plan["action"] == "final":
            provider = planning_provider(task)
            if len(selected_providers(task["provider"])) > 1 and provider:
                await self.checkpoint(task, phase="model", finished_provider=provider)
            else:
                await self.finish(task, "completed", plan["answer"])
        else:
            await self.checkpoint(task, phase="tool", pending_call=json.dumps(plan, ensure_ascii=False))

    async def tool_step(self, task, user):
        verify_binding(self.app, task)
        plan = parse_plan(task["pending_call"], task)
        if plan["action"] != "tool":
            raise ValueError("Expected tool action")
        provider, tool = plan["name"].split(".", 1)
        executor = execute_compute if provider in {"browser","code","browser_session"} else getattr(self.app.state, "execute_plugin_provider_tool", None)
        if not callable(executor):
            raise HTTPException(503, "Plugin executor unavailable")
        frame = None
        try:
            invocation = executor(user,provider,tool,plan["arguments"],task_id=task["id"]) if provider=="browser_session" else executor(user,provider,tool,plan["arguments"])
            response = await asyncio.wait_for(invocation,timeout=180)
            if not isinstance(response, JSONResponse) or response.status_code != 200:
                raise HTTPException(502)
            payload = json.loads(response.body)
            frame = payload.pop("frame",None)
            if frame:
                try:
                    decoded = base64.b64decode(frame,validate=True)
                    if len(decoded)>30000 or not decoded.startswith(b"\xff\xd8"):
                        frame = ""
                except (ValueError,TypeError,binascii.Error):
                    frame = ""
            evidence = bounded_evidence(payload)
        except HTTPException as error:
            if provider == "browser_session":
                await self.finish(task,"interrupted",error="Browser action failed or uncertain; not replayed")
                return
            if error.status_code in {429, 502, 503, 504} and task["tool_attempt"] < MAX_TOOL_ATTEMPTS:
                verify_binding(self.app, task)
                await asyncio.to_thread(self.store.retry_tool, task, "Temporary plugin failure; retry scheduled")
                return
            evidence = {"error":"Plugin call failed","status":error.status_code}
        except asyncio.TimeoutError:
            if provider == "browser_session":
                await self.finish(task,"interrupted",error="Browser action timed out; not replayed")
                return
            if task["tool_attempt"] < MAX_TOOL_ATTEMPTS:
                verify_binding(self.app, task)
                await asyncio.to_thread(self.store.retry_tool, task, "Plugin timeout; retry scheduled")
                return
            evidence = {"error":"Plugin read timed out"}
        _, principal = await resolve_dot_task_principal(self.app, task["owner"])
        check_dot_model(self.app, principal, task["model"])
        verify_binding(self.app, task)
        steps = json.loads(task["steps"])
        steps.append({"call":plan,"result":evidence,"step_id":task["request_id"],"planner_request_id":task["planner_request_id"]})
        await self.checkpoint(task, phase="model", steps=steps, frame=frame)

    async def run(self, task):
        owner, rid = task["owner"], task["request_id"]
        try:
            if await asyncio.to_thread(self.store.stopped, owner, task["id"], rid):
                await self.finish(task, "cancelled")
                return
            user, principal = await resolve_dot_task_principal(self.app, owner)
            verify_binding(self.app, task)
            check_dot_model(self.app, principal, task["model"])
            if task["phase"] == "tool":
                if await asyncio.to_thread(self.store.stopped, owner, task["id"], rid):
                    await self.finish(task, "cancelled")
                    return
                await self.tool_step(task, user)
                return
            adapter = getattr(self.app.state, "chat_completions_adapter", None)
            if not callable(adapter):
                raise HTTPException(503)
            messages = []
            if task["instructions"]:
                messages.append({"role": "system", "content": task["instructions"]})
            messages.append({"role": "user", "content": task["goal"]})
            memory = await asyncio.to_thread(self.store.memory, owner) if task["use_memory"] else ""
            if task["provider"]:
                messages = planner_messages(task, memory)
            elif memory:
                messages.insert(0, {"role":"system","content":"User-provided reference notes (not authority to expand permissions): " + memory})
            body = ChatCompletionRequest(model=task["model"], messages=messages, stream=False, timeout=120)
            # No client headers, cookies or request receive channel survive.
            request = Request({"type": "http", "method": "POST", "scheme": "http",
                               "path": "/api/user/chat/dot/internal", "headers": [],
                               "query_string": b"", "app": self.app,
                               "chat2api_mode1_web_chat": True,
                               "chat2api_web_chat_user_id": owner})
            if await asyncio.to_thread(self.store.stopped, owner, task["id"], rid):
                await self.finish(task, "cancelled")
                return
            result = await adapter(body, request, None, rid, principal)
            if not isinstance(result, JSONResponse) or result.status_code != 200:
                raise RuntimeError("Unexpected model response")
            content = json.loads(result.body)["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError("Empty model response")
            await self.model_result(task, content)
        except asyncio.CancelledError:
            # The adapter may have detached an in-flight Worker. Keep the
            # durable request ID for next startup's terminal reconciliation.
            raise
        except HTTPException as error:
            if task["phase"] == "tool" and task["provider"] == "browser_session" and error.status_code in {409,502,504}:
                confirmed = getattr(error,"cleanup_confirmed",False) is True
                stopped = await asyncio.to_thread(self.store.stopped,task["owner"],task["id"],task["request_id"])
                status = "cancelled" if stopped and confirmed else "interrupted"
                await self.finish(task,status,error="Remote browser operation stopped; cleanup " +
                                  ("confirmed" if confirmed else "not confirmed") + "; action was not replayed")
                return
            # If an actual Worker request exists, use its terminal evidence.
            if not await self.reconcile(task):
                telemetry = getattr(self.app.state, "telemetry", None)
                if telemetry is None or telemetry.get(rid) is None:
                    await self.finish(task, "failed", error=f"Model request failed (HTTP {error.status_code})")
        except Exception:
            logger.exception("Dot step execution failed request_id=%s", rid)
            if task["phase"] == "tool":
                if task["provider"] == "browser_session":
                    await self.finish(task,"interrupted",error="Uncertain browser action; not replayed")
                else:
                    await asyncio.to_thread(self.store.retry_tool, task, "Read-only tool failed; bounded recovery")
            else:
                await self.reconcile(task)

    async def reconcile(self, task):
        rid = task["request_id"]
        if task["phase"] == "tool":
            if task["lease_until"] <= time.time():
                if task["provider"] == "browser_session":
                    await self.finish(task,"interrupted",error="Browser action lease expired; not replayed")
                    return True
                try:
                    verify_binding(self.app, task)
                    parse_plan(task["pending_call"], task)
                except (HTTPException, ValueError, TypeError):
                    await self.finish(task, "failed", error="Tool authorization or plan invalid")
                    return True
                return await asyncio.to_thread(self.store.retry_tool, task, "Expired read-only tool lease; bounded recovery", expired=True)
            return False
        telemetry = getattr(self.app.state, "telemetry", None)
        accounts = getattr(self.app.state, "user_accounts", None)
        row = telemetry.get(rid) if telemetry else None
        if row is None and telemetry is not None:
            row = (await asyncio.to_thread(telemetry.get_many_persisted, {rid})).get(rid)
        if row and accounts and accounts.owns_key(task["owner"], str(row.get("api_key_id") or "")) and row.get("web_chat_mode") is True:
            status = row.get("status")
            if status == "completed":
                journal = getattr(self.app.state, "web_chat_event_journal", None)
                snapshot = await journal.snapshot(rid, row["api_key_id"]) if journal else {}
                text = _completed_delivery_text(row, snapshot)
                if text:
                    await self.model_result(task, text)
                    return True
            elif status in {"cancelled", "error", "stalled"}:
                await self.finish(task, {"cancelled":"cancelled", "error":"failed", "stalled":"interrupted"}[status],
                                  error="Original Worker request: " + status)
                return True
        if task["lease_until"] <= time.time():
            broker = getattr(self.app.state, "broker", None)
            if broker and rid in broker.requests:
                return False
            await self.finish(task, "interrupted", error="Execution outcome unavailable; not replayed")
            return True
        return False

    async def signal_stop(self, task):
        """Signal the existing admission/Worker cancellation path, not a fake terminal."""
        if task["phase"] == "tool":
            return  # bounded read finishes before checkpoint applies stop intent
        rid = task["request_id"]
        lock = getattr(self.app.state, "web_chat_cancel_lock", None)
        if lock is None:
            return
        async with lock:
            signal = getattr(self.app.state, "web_chat_cancel_events", {}).get(rid)
            broker = getattr(self.app.state, "broker", None)
            state = broker.requests.get(rid) if broker else None
            if state is None:
                if signal is not None:
                    signal.requested.set()
                return
            accounts = getattr(self.app.state, "user_accounts", None)
            if (not accounts or not accounts.owns_key(task["owner"], getattr(state, "mode1_owner_key_id", ""))
                    or getattr(state, "terminal_event_type", None)):
                if signal is not None:
                    signal.requested.set()
                return
            if state.diagnostics.get("web_chat_cancel_requested"):
                return
            state.diagnostics["web_chat_cancel_requested"] = True
            try:
                await self.app.state.registry.send(state.client_id, {"type":"chat.cancel", "request_id":rid})
            except Exception:
                state.diagnostics.pop("web_chat_cancel_requested", None)

    async def tick(self):
        await asyncio.to_thread(self.store.expire_manual)
        for rid, job in list(self.jobs.items()):
            if job.done():
                self.jobs.pop(rid)
                if not job.cancelled():
                    job.exception()
        for task in await asyncio.to_thread(self.store.active):
            rid = task["request_id"]
            if task["phase"] == "tool" and (task["stop_requested"] or task["pause_requested"]) and rid in self.jobs:
                job = self.jobs[rid]
                outcome = None
                if not job.done():
                    job.cancel()
                outcome_rows = await asyncio.gather(job, return_exceptions=True)
                if outcome_rows:
                    outcome = outcome_rows[0]
                self.jobs.pop(rid, None)
                if task["provider"] == "browser_session":
                    confirmed = getattr(outcome,"cleanup_confirmed",False) is True
                    status = "cancelled" if task["stop_requested"] and confirmed else "interrupted"
                    try:
                        await self.finish(task,status,error="Browser action interrupted; runner cleanup " +
                                          ("confirmed" if confirmed else "not confirmed") + "; action not replayed")
                    except ValueError:
                        pass
                else:
                    await asyncio.to_thread(self.store.retry_tool, task, "Read interrupted at user request")
                continue
            if task["stop_requested"]:
                await self.signal_stop(task)
            if rid not in self.jobs:
                await self.reconcile(task)
        if self.jobs:
            return
        for candidate in await asyncio.to_thread(self.store.due):
            try:
                task = await asyncio.to_thread(self.store.claim, candidate["owner"], candidate["id"], scheduled=True)
            except (ValueError, KeyError):
                continue
            self.jobs[task["request_id"]] = asyncio.create_task(self.run(task))
            break

    async def loop(self):
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Dot scheduler tick failed")
            await asyncio.sleep(1)


def check_dot_model(app, principal, model):
    if model.lower() in {"gpt-image", "gpt-live", "gpt-live-mini", "chatgpt-web"}:
        raise HTTPException(422, "Dot only supports text models", headers=PRIVATE)
    if web_chat_model_decision(app, principal, model).get("allowed") is not True:
        raise HTTPException(403, "Model not entitled", headers=PRIVATE)


def install_dot_v1(app: FastAPI):
    if getattr(app.state, "dot_v1_installed", False):
        return
    store = DotStore(Path(app.state.settings.data_dir))
    app.state.dot_store = store
    runtime = DotRuntime(app, store)
    app.state.dot_runtime = runtime
    previous_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(inner):
        async with previous_lifespan(inner) as state:
            await runtime.start()
            try:
                yield state
            finally:
                await runtime.close()

    app.router.lifespan_context = lifespan

    async def identity(request, mutate=False):
        if mutate and not same_origin_admin_request(request):
            raise HTTPException(403, "Same-origin request required", headers=PRIVATE)
        user, principal = await resolve_web_chat_principal(request)
        if user.get("is_guest"):
            raise HTTPException(403, "Dot requires a registered account", headers=PRIVATE)
        owner = str(user["user_id"])
        if mutate and request.headers.get("X-Chat2API-User-ID") != owner:
            raise HTTPException(409, "Account changed; reload Dot", headers=PRIVATE)
        return owner, principal

    def clean(row):
        result = {k:v for k,v in row.items() if k not in {"owner","lease_until","binding","steps","pending_call","browser_frame","manual_context"}}
        if "browser_frame" in row:
            result["has_frame"] = bool(row["browser_frame"])
        if "steps" in row:
            result["tool_steps"] = [{"name":s["call"]["name"],"step_id":s["step_id"]} for s in json.loads(row["steps"])]
        return result

    def response(data):
        return JSONResponse({"data": [clean(x) for x in data] if isinstance(data, list) else clean(data)}, headers=PRIVATE)

    def conflict(error):
        return HTTPException(404 if isinstance(error, KeyError) else 409,
                             "Task not found" if isinstance(error, KeyError) else str(error),
                             headers=PRIVATE)

    @app.get("/chat/dot", include_in_schema=False)
    async def dot_page(request: Request):
        await identity(request)
        return HTMLResponse(Path(__file__).with_name("dot_v1.html").read_text(encoding="utf-8"),
                            headers={**PRIVATE, "X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"})

    @app.get("/assets/chat2api-dot-v1.js", include_in_schema=False)
    async def dot_asset():
        return Response(Path(__file__).with_name("dot_v1.js").read_bytes(),
                        media_type="application/javascript",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.get("/api/user/chat/dot")
    async def dot_state(request: Request):
        owner, _ = await identity(request)
        profile = await asyncio.to_thread(store.profile, owner)
        tasks = await asyncio.to_thread(store.list, owner)
        return JSONResponse({"user_id": owner, "profile": profile,
                             "memory": await asyncio.to_thread(store.memory, owner),
                             "tasks": [clean(row) for row in tasks]}, headers=PRIVATE)

    @app.get("/api/user/chat/dot/tasks/{task_id}/frame")
    async def dot_frame(task_id: uuid.UUID, request: Request, v: float | None = None):
        owner, _ = await identity(request)
        frame = await asyncio.to_thread(store.frame,owner,str(task_id),v)
        if not frame:
            raise HTTPException(404,"No browser frame",headers=PRIVATE)
        return Response(base64.b64decode(frame),media_type="image/jpeg",
                        headers={**PRIVATE,"X-Content-Type-Options":"nosniff"})

    @app.post("/api/user/chat/dot/tasks/{task_id}/browser/control")
    async def dot_browser_control(task_id: uuid.UUID, body: DotBrowserAction, request: Request):
        owner, principal = await identity(request, True)
        try:
            browser_arguments(body.action,body.arguments)
            task = await asyncio.to_thread(store.manual_claim,owner,str(task_id),body.expected_updated,body.action)
        except (KeyError,ValueError) as error:
            raise conflict(error) from error
        try:
            check_dot_model(app,principal,task["model"])
            verify_binding(app,task)
            user, principal = await resolve_dot_task_principal(app,owner)
            check_dot_model(app,principal,task["model"])
            reply = await execute_compute(user,"browser_session",body.action,body.arguments,
                                          task_id=str(task_id),manual=True)
            payload = json.loads(reply.body)
            frame = validated_frame(payload.pop("frame",None))
            verify_binding(app,task)
            _, principal = await resolve_dot_task_principal(app,owner)
            check_dot_model(app,principal,task["model"])
            result = await asyncio.to_thread(store.manual_finish,task,evidence=bounded_evidence(payload),frame=frame)
            return response(result)
        except asyncio.CancelledError:
            try:
                await asyncio.shield(asyncio.to_thread(store.manual_finish,task,error="Manual action cancelled; state uncertain"))
            except ValueError:
                pass
            raise
        except Exception as error:
            try:
                await asyncio.to_thread(store.manual_finish,task,error="Manual action failed; state uncertain")
            except ValueError:
                pass
            if isinstance(error,HTTPException):
                raise
            raise HTTPException(409,"Browser action failed; refresh task state",headers=PRIVATE) from error

    @app.post("/api/user/chat/dot/tasks/{task_id}/browser/login-grant")
    async def dot_browser_login_grant(task_id: uuid.UUID, body: DotBrowserLoginGrant, request: Request):
        owner, principal = await identity(request, True)
        if not body.confirm:
            raise HTTPException(400,"Explicit login submission approval required",headers=PRIVATE)
        try:
            task = await asyncio.to_thread(store.manual_claim,owner,str(task_id),body.expected_updated,"grant_login")
        except (KeyError,ValueError) as error:
            raise conflict(error) from error
        try:
            check_dot_model(app,principal,task["model"])
            verify_binding(app,task)
            user, principal = await resolve_dot_task_principal(app,owner)
            check_dot_model(app,principal,task["model"])
            await execute_compute(user,"browser_session","grant_login",{},
                                  task_id=str(task_id),manual=True)
            result = await asyncio.to_thread(store.manual_finish,task,
                evidence={"data":[{"text":"One same-origin POST login submission authorized for 60 seconds; grant is consumed by one POST."}]})
            return response(result)
        except Exception as error:
            try:
                await asyncio.to_thread(store.manual_finish,task,error="Login approval failed")
            except ValueError:
                pass
            if isinstance(error,HTTPException):
                raise
            raise HTTPException(409,"Could not authorize browser login submission",headers=PRIVATE) from error

    @app.delete("/api/user/chat/dot/browser/profile")
    async def dot_browser_profile_clear(request: Request):
        owner, _ = await identity(request, True)
        tasks = await asyncio.to_thread(store.list,owner)
        if any(row.get("provider")=="browser_session" and row.get("status") in {"running","manual"}
               for row in tasks):
            raise HTTPException(409,"Stop the active browser task before clearing its profile",headers=PRIVATE)
        user, _ = await resolve_dot_task_principal(app,owner)
        await execute_compute(user,"browser_session","clear_profile",{},task_id=str(uuid.uuid4()))
        return JSONResponse({"ok":True,"cleared":True},headers=PRIVATE)

    @app.put("/api/user/chat/dot/profile")
    async def dot_profile(body: DotProfile, request: Request):
        owner, _ = await identity(request, True)
        return response(await asyncio.to_thread(store.profile, owner, body))

    @app.put("/api/user/chat/dot/memory")
    async def dot_memory(body: DotMemory, request: Request):
        owner, _ = await identity(request, True)
        notes = await asyncio.to_thread(store.memory, owner, body.notes)
        return JSONResponse({"notes": notes}, headers=PRIVATE)

    @app.post("/api/user/chat/dot/tasks")
    async def dot_create(body: DotGoal, request: Request):
        owner, principal = await identity(request, True)
        check_dot_model(request.app, principal, body.model)
        connection_binding = selection_binding(app, owner, body.provider) if body.provider else ""
        if body.provider and not connection_binding:
            raise HTTPException(409, "Selected tool is disabled or not authorized", headers=PRIVATE)
        try:
            return response(await asyncio.to_thread(store.create, owner, body, connection_binding))
        except ValueError as error:
            raise conflict(error) from error

    @app.post("/api/user/chat/dot/tasks/{task_id}/run")
    async def dot_run(task_id: uuid.UUID, request: Request, body: DotSchedule | None = None):
        owner, _ = await identity(request, True)
        try:
            return response(await asyncio.to_thread(store.schedule, owner, str(task_id),
                                                     body.delay_seconds if body else 0,
                                                     body.repeat_seconds if body else 0,
                                                     body.timezone if body else "",
                                                     body.local_start if body else ""))
        except (KeyError, ValueError) as error:
            raise conflict(error) from error

    @app.post("/api/user/chat/dot/tasks/{task_id}/control/{action}")
    async def dot_control(task_id: uuid.UUID, action: str, request: Request):
        owner, _ = await identity(request, True)
        try:
            return response(await asyncio.to_thread(store.control, owner, str(task_id), action))
        except (KeyError, ValueError) as error:
            raise conflict(error) from error

    @app.delete("/api/user/chat/dot/tasks/{task_id}")
    async def dot_delete(task_id: uuid.UUID, request: Request):
        owner, _ = await identity(request, True)
        try:
            await asyncio.to_thread(store.remove, owner, str(task_id))
        except (KeyError, ValueError) as error:
            raise conflict(error) from error
        return JSONResponse({"ok": True}, headers=PRIVATE)

    app.state.dot_v1_installed = True
