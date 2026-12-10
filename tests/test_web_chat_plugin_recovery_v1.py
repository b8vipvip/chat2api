"""Crash continuation through the actual conversation/lease/result SQLite store."""
import asyncio
import pytest
import json
from contextvars import ContextVar
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from app import web_chat_plugin_recovery_v1 as recovery
from app import web_chat_conversations_v1 as conversations
from app.api_keys import ApiKeyStore


def _fixture(tmp_path, monkeypatch, *, initial=False, tool_event_limit=6, user_text="Inspect owner/repo #12"):
    clock=[1000.0]
    monkeypatch.setattr(conversations.time,"time",lambda:clock[0])
    uid,cid,mid="alice","c2a_recovery_task_01","message_assistant_01"
    store=conversations.WebChatConversationStoreV1(tmp_path)
    conversation={"id":cid,"title":"resume","model":"gpt-6","apiKeyId":"owner-key",
        "createdAt":"2026-11-28T01:00:00Z","updatedAt":"2026-11-28T01:00:00Z",
        "messages":[{"id":"message_user_001","role":"user","content":user_text,
                     "createdAt":"2026-11-28T01:00:00Z","requestId":"","pending":False,"recoveryStatus":"","lastEventId":0},
                    {"id":mid,"role":"assistant","content":"","createdAt":"2026-11-28T01:00:00Z",
                     "requestId":"","pending":True,"recoveryStatus":"tool_planning","lastEventId":0,
                     **({"toolEventLimit":36} if tool_event_limit == 36 else {})}]}
    binding="a"*64
    assert store.upsert(uid,conversation,0,plugin_start=(mid,{"github":binding}) if initial else None)[0]
    key=(uid,cid,mid)
    if not initial:
        assert store.plugin_task(*key,"claim","holder_first")["granted"]
    checkpoint={"rounds":1,"tool_calls":1,"tool_events":[],
                "auto_resume":True,"resume_connections":{"github":binding},
                "plan":{"request_id":"req_first_plan_123","model":"gpt-6","start_tool_calls":0,
                        "calls":[{"name":"github.list_issues","arguments":{"repository":"owner/repo"}}]}}
    if not initial:
        assert store.plugin_task(*key,"checkpoint","holder_first",checkpoint)["granted"]
        result_key=(*key,"holder_first",1,"github.list_issues",{"repository":"owner/repo"})
        assert store.plugin_result(*result_key)["state"]=="claimed"
        assert store.plugin_result(*result_key,{"status":200,"body":{"data":[{"number":12,"title":"Existing issue"}]},
                                                "connection_binding":binding})["state"]=="completed"
        clock[0]+=181
    monkeypatch.setattr(recovery,"_account",lambda app,user_id: {"user_id":uid,"enabled":True} if user_id==uid else None)
    async def identity(app,user,key_id=None):
        assert user["user_id"]==uid and key_id=="owner-key"
        return user,SimpleNamespace(
            key_id="owner-key",name="Web Chat",kind="web_chat",
            scopes=("chat","models"),auth_key_id="shared-key",
        )
    async def plugin_identity(app,user,web_principal):
        assert user["user_id"]==uid and web_principal.key_id=="owner-key"
        return SimpleNamespace(
            key_id="owner-key",name="Web Chat plugin",kind="managed",
            scopes=("chat","models"),auth_key_id="",
        )
    monkeypatch.setattr(recovery,"resolve_owned_web_chat_principal",identity)
    monkeypatch.setattr(recovery,"_plugin_execution_principal",plugin_identity)
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *a:{"allowed":True})
    monkeypatch.setattr(recovery,"plugin_connection_binding",lambda *a:binding)
    def fake_request(app,user_id,mode="mode1"):
        scope={"chat2api_web_chat_user_id":user_id}
        if mode=="mode1":
            scope["chat2api_mode1_web_chat"]=True
        else:
            scope["chat2api_plugin_execution"]=True
        return SimpleNamespace(scope=scope)
    monkeypatch.setattr(recovery,"_request",fake_request)
    return clock,key,store,binding


def _assert_mode1_final_call(model_calls, user_id):
    assert len(model_calls)==1
    body,request,_client,_request_id,principal=model_calls[0]
    assert body.stream is False
    assert request.scope.get("chat2api_mode1_web_chat") is True
    assert request.scope.get("chat2api_web_chat_user_id")==user_id
    assert principal.key_id=="owner-key"
    tool_messages=[message for message in body.messages if message.role=="tool"]
    return body,"\n".join(str(message.content) for message in tool_messages)


def _mode1_provider_result(body, name):
    envelopes=[json.loads(message.content) for message in body.messages if message.role=="tool"]
    matches=[envelope for envelope in envelopes if envelope["name"]==name]
    assert len(matches)==1
    envelope=matches[0]
    assert envelope["status"]==200
    assert envelope["freshness"]=="current_turn"
    assert envelope["result_truncated"] is False
    return json.loads(envelope["untrusted_provider_result"])


def test_planner_prompt_supports_explicit_mentions_and_autonomous_relevance():
    prompt = recovery._planner_prompt({"github": "binding", "gmail": "binding"})
    assert "[chat2api Web Chat plugin-planner system instruction]" in prompt
    assert "chat2api provider tool allowlist" in prompt
    assert "github.create_file" in prompt
    assert "Mode 2 服务端插件任务规划阶段" in prompt
    assert "@GitHub" in prompt and "@Gmail" in prompt
    assert "不能要求用户每次手动选择插件" in prompt
    assert "GitHub 仓库" in prompt and "Gmail 邮件" in prompt
    github_only = recovery._planner_prompt({"github": "binding"})
    assert "github.search_repositories" in github_only
    assert "github.list_user_repositories" in github_only
    assert "仓库数量" in prompt and "不得用 search_repositories 替代" in prompt
    assert "github.analyze_user_repositories" in github_only
    assert "仓库简称" in github_only and "不得猜测 owner" in github_only
    assert "gmail.search_messages" not in github_only


def test_server_plugin_start_persists_extended_budget_for_account_inventory(tmp_path,monkeypatch):
    _,key,store,_ = _fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,
        user_text="@GitHub 你能否读取我的github仓库信息？",
    )
    status = store.plugin_task(*key,"status")
    assert status["recoverable"] is True
    assert status["checkpoint"]["rounds"] == 0
    assert status["checkpoint"]["tool_event_limit"] == 36
    assert status["progress"] == {
        "rounds":0,"tool_calls":0,"tool_event_count":0,
        "last_tool_name":"","last_tool_status":"",
    }
    assert store.plugin_task(*key,"takeover","srv_live")["granted"] is True
    running = store.plugin_task(*key,"status")
    assert running["state"] == "running"
    assert running["progress"]["rounds"] == 0
    assert "checkpoint" not in running


def test_detached_scheduler_resumes_results_plans_and_finishes_conversation(tmp_path,monkeypatch):
    clock,key,store,binding=_fixture(tmp_path,monkeypatch)
    provider_calls,model_calls,model_modes=[],[],[]
    async def provider(user,provider,tool,args):
        provider_calls.append((provider,tool,args))
        return JSONResponse({"data":[{"number":12,"title":"Confirmed","body":"Full issue body"}]})
    async def adapter(body,request,client,rid,principal):
        assert principal.key_id=="owner-key"
        model_calls.append(rid)
        model_modes.append((
            request.scope.get("chat2api_mode1_web_chat") is True,
            request.scope.get("chat2api_plugin_execution") is True,
            principal.kind,
        ))
        prompt=json.dumps(body.model_dump(),ensure_ascii=False)
        if "req_plugin_plan_" in rid:
            if len(model_calls)==1:
                assert "Existing issue" in prompt
                result='{"tool_calls":[{"name":"github.get_issue","arguments":{"repository":"owner/repo","issue_number":12}}]}'
            else:
                assert "Full issue body" in prompt
                result='{"tool_calls":[]}'
        else:
            assert "Full issue body" in prompt
            result="Verified issue #12."
        return JSONResponse({"choices":[{"message":{"content":result}}]})
    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert store.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[("github","get_issue",{"repository":"owner/repo","issue_number":12})]
    assert len(model_calls)==3 and len(set(model_calls))==3
    assert model_modes == [
        (False,True,"managed"),(False,True,"managed"),(True,False,"web_chat"),
    ]
    saved=store.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["content"]=="Verified issue #12." and not answer["pending"]
    assert answer["requestId"]==model_calls[-1]
    assert [event["toolName"] for event in answer["toolEvents"]] == [
        "github.list_issues","github.get_issue",
    ]
    assert all(event["status"]=="completed" for event in answer["toolEvents"])
    assert answer["recoveryStatus"]=="completed"
    terminal_status=store.plugin_task(*key,"status")
    assert terminal_status["state"]=="completed"
    assert terminal_status["progress"]["tool_event_count"] == 2
    assert terminal_status["progress"]["last_tool_name"] == "github.get_issue"
    assert not asyncio.run(recovery.recover_one(app,key))


def test_completed_github_file_write_is_restored_after_restart_without_provider_replay(tmp_path,monkeypatch):
    prompt="@github 帮我用 Python 写一个贪吃蛇游戏，直接写入 wikia2/test-git。"
    clock,key,store,binding=_fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,user_text=prompt,
    )
    repository="wikia2/test-git"
    first_holder="srv_write_result_saved"
    assert store.plugin_task(*key,"takeover",first_holder,tool_event_limit=36)["granted"]

    repository_args={"repository":repository}
    directory_args={"repository":repository,"path":"","ref":"main"}
    write_args={
        "repository":repository,"path":"snake_game.py","content":"print('snake')\\n",
        "message":"Add Python snake game","branch":"main",
    }
    plan_calls=[
        {"name":"github.get_repository","arguments":repository_args},
        {"name":"github.list_directory","arguments":directory_args},
        {"name":"github.create_file","arguments":write_args},
    ]
    checkpoint={
        "rounds":1,"tool_calls":0,"tool_events":[],"tool_event_limit":36,
        "auto_resume":True,"resume_connections":{"github":binding},
        "plan":{
            "request_id":"req_plugin_plan_saved_write_1234567890",
            "model":"gpt-6","start_tool_calls":0,"calls":plan_calls,
        },
    }
    assert store.plugin_task(*key,"checkpoint",first_holder,checkpoint)["granted"]

    completed_results=[
        ("github.get_repository",repository_args,{
            "status":200,"body":{"data":[{
                "full_name":repository,"default_branch":"main","private":False,
            }]},"connection_binding":binding,
        }),
        ("github.list_directory",directory_args,{
            "status":200,"body":{"data":[{"path":"README.md","type":"file"}],
                "pagination":{"page":1,"has_more":False,"incomplete_results":False}},
            "connection_binding":binding,
        }),
        ("github.create_file",write_args,{
            "status":200,"body":{"data":[{
                "operation":"created","repository":repository,"path":"snake_game.py",
                "branch":"main","commit_sha":"a"*40,"content_sha":"b"*40,
                "readback_verified":True,
                "url":"https://github.com/wikia2/test-git/blob/main/snake_game.py",
            }]},"connection_binding":binding,
        }),
    ]
    for tool,args,result in completed_results:
        result_key=(*key,first_holder,1,tool,args)
        assert store.plugin_result(
            *result_key,non_idempotent=(tool=="github.create_file"),
        )["state"]=="claimed"
        assert store.plugin_result(*result_key,result=result)["state"]=="completed"

    clock[0]+=181
    reopened=conversations.WebChatConversationStoreV1(tmp_path)
    provider_calls=[]
    model_calls=[]
    model_modes=[]

    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        raise AssertionError("a completed GitHub write must be restored from SQLite, not replayed")

    async def adapter(body,request,client,rid,principal):
        model_calls.append(rid)
        model_modes.append((
            request.scope.get("chat2api_mode1_web_chat") is True,
            request.scope.get("chat2api_plugin_execution") is True,
            principal.kind,
        ))
        serialized=json.dumps(body.model_dump(),ensure_ascii=False)
        assert "a"*40 in serialized and "snake_game.py" in serialized
        if rid.startswith("req_plugin_plan_"):
            return JSONResponse({"choices":[{"message":{"content":'{"tool_calls":[]}'}}]})
        assert request.scope.get("chat2api_mode1_web_chat") is True
        return JSONResponse({"choices":[{"message":{"content":
            "已将 Python 贪吃蛇游戏写入 wikia2/test-git/snake_game.py。Commit: "+"a"*40
        }}]})

    state=SimpleNamespace(
        web_chat_conversations=reopened,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    )
    app=SimpleNamespace(state=state)
    assert reopened.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[]
    assert len(model_calls)==2
    assert model_modes==[(False,True,"managed"),(True,False,"web_chat")]

    saved=reopened.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["content"]=="已将 Python 贪吃蛇游戏写入 wikia2/test-git/snake_game.py。Commit: "+"a"*40
    assert answer["pending"] is False and answer["recoveryStatus"]=="completed"
    write_event=next(event for event in answer["toolEvents"] if event["toolName"]=="github.create_file")
    assert write_event["status"]=="completed"
    assert '"readback_verified":true' in write_event["resultPreview"]
    assert "a"*40 in write_event["resultPreview"]


def test_ambiguous_github_file_write_is_not_replayed_after_service_restart(tmp_path,monkeypatch):
    prompt="@github 帮我用 Python 写一个贪吃蛇游戏，直接写入 wikia2/test-git。"
    clock,key,store,binding=_fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,user_text=prompt,
    )
    repository="wikia2/test-git"
    first_holder="srv_write_before_crash"
    assert store.plugin_task(*key,"takeover",first_holder,tool_event_limit=36)["granted"]

    repository_args={"repository":repository}
    directory_args={"repository":repository,"path":"","ref":"main"}
    write_args={
        "repository":repository,"path":"snake_game.py","content":"print('snake')\\n",
        "message":"Add Python snake game","branch":"main",
    }
    plan_calls=[
        {"name":"github.get_repository","arguments":repository_args},
        {"name":"github.list_directory","arguments":directory_args},
        {"name":"github.create_file","arguments":write_args},
    ]
    checkpoint={
        "rounds":1,"tool_calls":2,"tool_events":[],"tool_event_limit":36,
        "auto_resume":True,"resume_connections":{"github":binding},
        "plan":{
            "request_id":"req_plugin_plan_write_crash_1234567890",
            "model":"gpt-6","start_tool_calls":0,"calls":plan_calls,
        },
    }
    assert store.plugin_task(*key,"checkpoint",first_holder,checkpoint)["granted"]

    completed_reads=[
        ("github.get_repository",repository_args,{
            "status":200,"body":{"data":[{
                "full_name":repository,"default_branch":"main","private":False,
            }]},"connection_binding":binding,
        }),
        ("github.list_directory",directory_args,{
            "status":200,"body":{"data":[{"path":"README.md","type":"file"}],
                "pagination":{"page":1,"has_more":False,"incomplete_results":False}},
            "connection_binding":binding,
        }),
    ]
    for tool,args,result in completed_reads:
        result_key=(*key,first_holder,1,tool,args)
        assert store.plugin_result(*result_key)["state"]=="claimed"
        assert store.plugin_result(*result_key,result=result)["state"]=="completed"

    # Simulate GitHub having accepted and completed the write, then the process
    # dying before its provider response is committed to web_chat_plugin_results.
    write_result_key=(*key,first_holder,1,"github.create_file",write_args)
    assert store.plugin_result(*write_result_key,non_idempotent=True)["state"]=="claimed"
    clock[0]+=181
    reopened=conversations.WebChatConversationStoreV1(tmp_path)
    provider_calls=[]
    model_calls=[]

    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        raise AssertionError("an ambiguous GitHub write must never be re-executed")

    async def adapter(body,request,client,rid,principal):
        model_calls.append(rid)
        serialized=json.dumps(body.model_dump(),ensure_ascii=False)
        assert "GitHub 写入请求可能已经执行" in serialized
        assert "不会再次执行这项写入" in serialized
        assert request.scope.get("chat2api_mode1_web_chat") is True
        return JSONResponse({"choices":[{"message":{"content":
            "GitHub 写入状态暂不确定，系统没有重复提交。请先检查目标文件是否已经存在。"
        }}]})

    state=SimpleNamespace(
        web_chat_conversations=reopened,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    )
    app=SimpleNamespace(state=state)
    assert reopened.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[]
    assert len(model_calls)==1

    saved=reopened.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert "GitHub 写入请求可能已经执行" in answer["content"]
    assert answer["pending"] is False and answer["recoveryStatus"]=="error"
    write_event=next(event for event in answer["toolEvents"] if event["toolName"]=="github.create_file")
    assert write_event["status"]=="failed"
    assert "不确定" in write_event["output"]




def test_github_file_write_requires_explicit_intent_directory_read_and_absent_target():
    user_text="@github 请把 Python 贪吃蛇写进 wikia2/test-git 仓库。"
    repository="wikia2/test-git"
    journal=[
        {"tool":"github.get_repository","arguments":{"repository":repository},
         "result":{"status":200,"body":{"data":[{"full_name":repository,"default_branch":"main"}]}}},
        {"tool":"github.list_directory","arguments":{"repository":repository,"path":"","ref":"main"},
         "result":{"status":200,"body":{"data":[{"path":"README.md","type":"file"}],
             "pagination":{"page":1,"has_more":False,"incomplete_results":False}}}},
    ]
    bindings={"github":"binding"}
    args={"repository":repository,"path":"snake_game.py","content":"print('snake')",
          "message":"Add Python snake game"}
    assert recovery._allowed("github.create_file",args,user_text,journal,bindings)
    assert not recovery._allowed("github.create_file",args,"@github 请查看仓库内容。",journal,bindings)
    assert not recovery._allowed(
        "github.create_file",args,user_text,journal,bindings,
        write_intent_text="@github 不要写入任何文件，只查看仓库内容。",
    )
    assert not recovery._allowed(
        "github.create_file",args,user_text,journal,bindings,
        write_intent_text="@github 你是否有权限写入 wikia2/test-git 仓库？",
    )
    assert not recovery._allowed(
        "github.create_file",args,user_text,journal,bindings,
        write_intent_text="@github 我想测试一下写入功能。",
    )
    partial_directory = [
        journal[0],
        {"tool":"github.list_directory","arguments":{"repository":repository,"path":"","ref":"main","page":1},
         "result":{"status":200,"body":{"data":[{"path":"README.md","type":"file"}],
             "pagination":{"page":1,"has_more":True,"incomplete_results":False}}}},
    ]
    assert not recovery._allowed("github.create_file",args,user_text,partial_directory,bindings)
    complete_paged_directory = [
        journal[0],
        {"tool":"github.list_directory","arguments":{"repository":repository,"path":"","ref":"main","page":1},
         "result":{"status":200,"body":{"data":[{"path":"README.md","type":"file"}],
             "pagination":{"page":1,"has_more":True,"incomplete_results":False}}}},
        {"tool":"github.list_directory","arguments":{"repository":repository,"path":"","ref":"main","page":2},
         "result":{"status":200,"body":{"data":[],"pagination":{"page":2,"has_more":False,"incomplete_results":False}}}},
    ]
    assert recovery._allowed("github.create_file",args,user_text,complete_paged_directory,bindings)
    existing={**args,"path":"README.md"}
    assert not recovery._allowed("github.create_file",existing,user_text,journal,bindings)
    without_directory=[journal[0]]
    assert not recovery._allowed("github.create_file",args,user_text,without_directory,bindings)

    created={
        "tool":"github.create_file","arguments":args,
        "result":{"status":200,"body":{"data":[{
            "repository":repository,"path":"snake_game.py","branch":"main",
            "readback_verified":True,"commit_sha":"c"*40,
        }]}},
    }
    after_create=journal+[created]
    read_args={"repository":repository,"path":"snake_game.py","ref":"main"}
    assert recovery._allowed("github.get_file_contents",read_args,user_text,after_create,bindings)
    assert recovery._allowed(
        "github.get_file_contents",{"repository":repository,"path":"snake_game.py"},user_text,after_create,bindings
    )
    file_sha="a"*40
    readback={
        "tool":"github.get_file_contents","arguments":read_args,
        "result":{"status":200,"body":{"data":[{"sha":file_sha}]}},
    }
    update_args={
        "repository":repository,"path":"snake_game.py","branch":"main","sha":file_sha,
        "content":"print('snake v2')","message":"Update Python snake game",
    }
    assert recovery._allowed(
        "github.update_file",update_args,"@github 请修改 wikia2/test-git/snake_game.py。",
        after_create+[readback],bindings,
    )



def test_github_inventory_intent_requires_account_scope_and_count_or_list_language():
    assert recovery._is_github_inventory_request("@github 你能否看到我的github仓库有几个项目？")
    assert recovery._is_github_inventory_request("@GitHub list my repositories")
    assert recovery._is_github_inventory_request("@GitHub 你能否读取我的github仓库信息？")
    assert recovery._is_github_inventory_request("你能否读取我的仓库信息？")
    assert recovery._is_github_inventory_request("读取用户已连接的仓库信息")
    assert recovery._is_github_inventory_request("查看已连接 GitHub 仓库清单")
    assert recovery._is_github_inventory_request("读取连接的GitHub仓库")
    assert recovery._is_github_inventory_request("@github 我的github仓库名叫什么")
    assert recovery._is_github_asset_analysis_request("分析用户已连接的 GitHub 仓库技术栈和依赖")
    assert not recovery._is_github_inventory_request("@github search repositories for chat2api")
    assert not recovery._is_github_inventory_request("@github how many repositories does openai have?")
    assert not recovery._is_github_inventory_request("仓库有几个项目")
    assert recovery._is_github_asset_analysis_request("@GitHub 分析我账户所有仓库的技术栈、项目类型、依赖和关联，生成资产清单")
    assert not recovery._is_github_count_request("@GitHub 分析我所有仓库有多少个项目的技术栈、依赖和关联")
    assert recovery._is_github_asset_analysis_request("分析我名下仓库的技术栈和依赖")
    assert not recovery._is_github_asset_analysis_request("@GitHub 分析 openai/repo 的技术栈")


def test_github_count_request_uses_verified_summary_through_mode1_final_model(tmp_path,monkeypatch):
    _,key,store,binding = _fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,
        user_text="@github 你能否看到我的github仓库有几个项目？",
    )
    provider_calls=[]
    model_calls=[]
    summary={
        "account_login":"wikia2","visible_count":67,"total_count":67,
        "public_count":45,"private_count":22,"private_access_available":True,
        "public_count_complete":True,"private_count_complete":True,"count_complete":True,
    }
    model_answer="GitHub 账户 @wikia2 共有 67 个仓库：Public 45 个，Private 22 个。"
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        return JSONResponse({"provider":"github","tool":tool,"summary":summary,"data":[
            {"full_name":"wikia2/repo-"+str(index),"private":index>44,
             "url":"https://github.com/wikia2/repo-"+str(index)}
            for index in range(50)
        ],"pagination":{"page":1,"per_page":50,"has_more":True,"pages_read":2,"total_count":67}})
    async def adapter(*args):
        model_calls.append(args)
        return JSONResponse({"choices":[{"message":{"content":model_answer}}]})
    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert store.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[("github","list_user_repositories",{})]
    body,_tool_context=_assert_mode1_final_call(model_calls,key[0])
    observed=_mode1_provider_result(body,"github.list_user_repositories")["summary"]
    assert observed["visible_count"]==67
    assert observed["public_count"]==45
    assert observed["private_count"]==22
    saved=store.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["content"]==model_answer
    assert answer["recoveryStatus"]=="completed" and answer["pending"] is False
    assert answer["toolEvents"][0]["status"]=="completed"
    assert json.loads(answer["toolEvents"][0]["resultPreview"])["summary"]==summary

def test_github_count_request_does_not_read_display_pages_after_verified_aggregate():
    journal=[{"tool":"github.list_user_repositories","arguments":{},
        "result":{"status":200,"body":{"pagination":{"page":1,"has_more":True}}}}]
    assert recovery._is_github_count_request("@github 你能否看到我的github仓库有几个项目？")
    assert recovery._next_account_repo_pages(
        journal,"@github 你能否看到我的github仓库有几个项目？"
    ) == []


def test_current_account_repository_inventory_requires_an_original_empty_argument_call():
    bindings={"github":"binding"}
    prompt="@GitHub how many repositories are in my account?"
    assert recovery._allowed(
        "github.list_user_repositories",{},prompt,[],bindings,original=True,
    )
    assert not recovery._allowed(
        "github.list_user_repositories",{"query":"user:wikia2"},prompt,[],bindings,original=True,
    )
    assert not recovery._allowed(
        "github.list_user_repositories",{},prompt,[],bindings,original=False,
    )
    page_one = [{
        "tool":"github.list_user_repositories","arguments":{},
        "result":{"status":200,"body":{"pagination":{"page":1,"has_more":True}}},
    }]
    assert recovery._allowed(
        "github.list_user_repositories",{"page":2},prompt,page_one,bindings,original=False,
    )
    assert recovery._allowed(
        "github.list_user_repositories",{"page":2},prompt,page_one,bindings,original=True,
    )
    assert not recovery._allowed(
        "github.list_user_repositories",{"page":3},prompt,page_one,bindings,original=False,
    )
    assert recovery._allowed(
        "github.analyze_user_repositories",{"page":2},prompt,
        [{"tool":"github.analyze_user_repositories","arguments":{},
          "result":{"status":200,"body":{"pagination":{"page":1,"has_more":True}}}}],
        bindings,original=False,
    )
    assert recovery._next_account_repo_pages(
        page_one + [{"tool":"github.analyze_user_repositories","arguments":{},
          "result":{"status":200,"body":{"pagination":{"page":1,"has_more":True}}}}],
        "@GitHub 分析我账户所有仓库的技术栈和依赖",
    ) == [
        {"name":"github.list_user_repositories","arguments":{"page":2}},
        {"name":"github.analyze_user_repositories","arguments":{"page":2}},
    ]



def test_detached_plugin_turn_reads_authenticated_repository_inventory_through_mode1_final_model(tmp_path,monkeypatch):
    _,key,store,binding=_fixture(
        tmp_path,monkeypatch,initial=True,user_text="@GitHub 你能否读取我的github仓库信息？",
    )
    provider_calls,model_calls=[],[]
    summary={
        "account_login":"wikia2","visible_count":3,"total_count":3,
        "public_count":2,"private_count":1,"private_access_available":True,
        "public_count_complete":True,"private_count_complete":True,"count_complete":True,
    }
    model_answer="当前连接的 GitHub 账户是 wikia2，共有 3 个仓库：wikia2/public-one、wikia2/private-one、wikia2/public-two。"
    async def provider(user,provider,tool,args):
        provider_calls.append((provider,tool,args))
        return JSONResponse({"provider":"github","tool":tool,"summary":summary,"data":[
            {"full_name":"wikia2/public-one","private":False,"url":"https://github.com/wikia2/public-one"},
            {"full_name":"wikia2/private-one","private":True,"url":"https://github.com/wikia2/private-one"},
            {"full_name":"wikia2/public-two","private":False,"url":"https://github.com/wikia2/public-two"},
        ],"pagination":{"page":1,"per_page":50,"has_more":False,"total_count":3}})
    async def adapter(*args):
        model_calls.append(args)
        return JSONResponse({"choices":[{"message":{"content":model_answer}}]})
    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert store.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[("github","list_user_repositories",{})]
    body,_tool_context=_assert_mode1_final_call(model_calls,key[0])
    observed=_mode1_provider_result(body,"github.list_user_repositories")
    assert [(row["full_name"],row["private"]) for row in observed["data"]]==[
        ("wikia2/public-one",False),("wikia2/private-one",True),("wikia2/public-two",False),
    ]
    assert observed["summary"]["total_count"]==3
    saved=store.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert not answer["pending"] and answer["recoveryStatus"]=="completed"
    assert answer["content"]==model_answer
    event=json.loads(answer["toolEvents"][0]["resultPreview"])
    assert event["summary"]["total_count"]==3
    assert event["summary"]["private_count"]==1

def test_detached_plugin_turn_reads_named_repository_readme_through_mode1_final_model(tmp_path,monkeypatch):
    prompt="@GitHub test-git仓库这个项目是做什么的？"
    _,key,store,binding=_fixture(tmp_path,monkeypatch,initial=True,user_text=prompt)
    provider_calls,model_calls=[],[]
    model_answer="基于 README 原文，wikia2/test-git 是用于验证 Git 工作流和仓库元数据的 Python 项目。"

    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        assert provider_name=="github"
        if tool=="list_user_repositories":
            assert args=={}
            return JSONResponse({"provider":"github","tool":tool,
                "summary":{"account_login":"wikia2","visibility_scope":"public_and_private"},
                "data":[{"full_name":"wikia2/test-git","description":"Test Git project for integration checks",
                    "default_branch":"main","language":"Python","stars":2,"forks":1,
                    "open_issues":0,"private":False,"url":"https://github.com/wikia2/test-git"}],
                "pagination":{"page":1,"per_page":50,"has_more":False,"total_count":1}})
        if tool=="list_directory":
            assert args=={"repository":"wikia2/test-git","path":"","ref":"main"}
            return JSONResponse({"provider":"github","tool":tool,"data":[{
                "repository":"wikia2/test-git","path":"README.md","name":"README.md",
                "type":"file","sha":"a"*40,"size":180,
                "url":"https://github.com/wikia2/test-git/blob/main/README.md","ref":"main",
            }],"pagination":{"page":1,"per_page":20,"has_more":False,"total_count":1}})
        if tool=="get_file_contents":
            assert args=={"repository":"wikia2/test-git","path":"README.md","ref":"main"}
            return JSONResponse({"provider":"github","tool":tool,"data":[{
                "repository":"wikia2/test-git","path":"README.md",
                "url":"https://github.com/wikia2/test-git/blob/main/README.md",
                "sha":"b"*40,"size":180,
                "content":"# Test Git" + chr(10) + chr(10) + "This project validates Git workflows and repository metadata.",
                "truncated":False,
            }]})
        raise AssertionError(f"unexpected GitHub tool: {tool}")

    async def adapter(*args):
        model_calls.append(args)
        return JSONResponse({"choices":[{"message":{"content":model_answer}}]})

    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert store.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls==[
        ("github","list_user_repositories",{}),
        ("github","list_directory",{"repository":"wikia2/test-git","path":"","ref":"main"}),
        ("github","get_file_contents",{"repository":"wikia2/test-git","path":"README.md","ref":"main"}),
    ]
    assert len(model_calls)==1
    model_request,mode1_request=model_calls[0][0],model_calls[0][1]
    assert model_request.stream is False
    assert mode1_request.scope.get("chat2api_mode1_web_chat") is True
    assert mode1_request.scope.get("chat2api_web_chat_user_id")==key[0]
    inventory=_mode1_provider_result(model_request,"github.list_user_repositories")
    assert inventory["data"][0]["full_name"]=="wikia2/test-git"
    directory=_mode1_provider_result(model_request,"github.list_directory")
    assert directory["data"][0]["path"]=="README.md"
    readme=_mode1_provider_result(model_request,"github.get_file_contents")["data"][0]
    assert readme["repository"]=="wikia2/test-git" and readme["path"]=="README.md"
    assert "This project validates Git workflows" in readme["content"]
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["pending"] is False and answer["recoveryStatus"]=="completed"
    assert answer["content"]==model_answer
    assert [event["toolName"] for event in answer["toolEvents"]]==[
        "github.list_user_repositories","github.list_directory","github.get_file_contents",
    ]



def test_github_repository_name_question_skips_planner_and_uses_mode1_final_model(tmp_path,monkeypatch):
    _,key,store,_=_fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,
        user_text="@github 我的github仓库名叫什么",
    )
    provider_calls=[]
    model_calls=[]
    model_answer="你连接的 GitHub 账户是 wikia2，仓库名称为 wikia2/test-git。"
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        return JSONResponse({"provider":"github","tool":tool,
            "summary":{"account_login":"wikia2","visible_count":1,"total_count":1,
                "public_count":1,"private_count":0,"private_access_available":True,
                "public_count_complete":True,"private_count_complete":True,"count_complete":True},
            "data":[{"full_name":"wikia2/test-git","private":False,
                "url":"https://github.com/wikia2/test-git","language":""}],
            "pagination":{"page":1,"per_page":50,"has_more":False,"total_count":1}})
    async def adapter(*args):
        model_calls.append(args)
        return JSONResponse({"choices":[{"message":{"content":model_answer}}]})
    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert recovery._is_github_inventory_request("@github 我的github仓库名叫什么")
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[("github","list_user_repositories",{})]
    _body,tool_context=_assert_mode1_final_call(model_calls,key[0])
    assert "wikia2/test-git" in tool_context
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"]=="completed" and answer["pending"] is False
    assert answer["content"]==model_answer
    assert answer["toolEvents"][0]["toolName"]=="github.list_user_repositories"
    assert answer["toolEvents"][0]["status"]=="completed"

def test_reserved_original_model_request_is_never_blindly_replayed(tmp_path,monkeypatch):
    clock,key,store,binding=_fixture(tmp_path,monkeypatch)
    assert store.plugin_task(*key,"takeover","srv_first")["granted"]
    prior=store.reserve_plugin_planner(*key,"srv_first",2)
    assert prior["new"]
    clock[0]+=181
    async def prohibited(*args):
        raise AssertionError("uncertain original model request must not be dispatched")
    app=SimpleNamespace(state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=prohibited,chat_completions_adapter=prohibited,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{})))
    assert not asyncio.run(recovery.recover_one(app,key))
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert not answer["pending"] and answer["recoveryStatus"]=="error"



def test_recovery_planner_rejects_unproven_resources_and_writes():
    allowed={"github":"a"*64,"gmail":"b"*64}
    assert not recovery._allowed("github.get_issue",{"repository":"other/private","issue_number":12},
                                 "owner/repo #12",[],allowed)
    assert not recovery._allowed("gmail.get_message",{"message_id":"guessed"},"read email",[],allowed)
    assert not recovery._allowed("github.create_issue",{"repository":"owner/repo"},"owner/repo",[],allowed)
    assert recovery._allowed("github.get_issue",{"repository":"owner/repo","issue_number":12},
                             "owner/repo #12",[],allowed)


def test_first_round_is_server_owned_and_committed_with_conversation(tmp_path,monkeypatch):
    _,key,store,binding=_fixture(tmp_path,monkeypatch,initial=True)
    assert store.expired_plugin_candidates()==[key]
    status=store.plugin_task(*key,"status")
    assert status["recoverable"] and status["checkpoint"]["rounds"]==0
    assert not store.plugin_task(*key,"takeover","browser_holder")["granted"]
    assert not store.plugin_task("bob",*key[1:],"takeover","srv_other")["granted"]
    before=store.get_for_user(*key[:2])
    tampered=json.loads(json.dumps(before))
    tampered["messages"][0]["content"]="different question"
    assert not store.upsert(key[0],tampered,before["revision"])[0]
    plans,reads=[],[]
    async def provider(user,p,name,args):
        reads.append((p,name,args))
        return JSONResponse({"data":[{"number":12,"body":"verified answer"}]})
    async def adapter(body,request,client,rid,principal):
        plans.append(rid)
        if len(plans)==1:
            content='{"tool_calls":[{"name":"github.get_issue","arguments":{"repository":"owner/repo","issue_number":12}}]}'
        elif len(plans)==2:
            assert "verified answer" in json.dumps(body.model_dump())
            content='{"tool_calls":[]}'
        else:
            content="server completed answer"
        return JSONResponse({"choices":[{"message":{"content":content}}]})
    app=SimpleNamespace(state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{})))
    assert asyncio.run(recovery.recover_one(app,key))
    assert len(plans)==3 and len(set(plans))==3 and len(reads)==1
    assert store.get_for_user(*key[:2])["messages"][-1]["content"]=="server completed answer"
    assert store.plugin_task(*key,"status")["server_finalized"] is True


def test_cancel_queued_turn_is_terminal_and_cannot_be_claimed(tmp_path,monkeypatch):
    _,key,store,_=_fixture(tmp_path,monkeypatch,initial=True)
    assert not store.cancel_server_plugin_turn("bob",*key[1:])["granted"]
    assert store.cancel_server_plugin_turn(*key)["granted"]
    assert store.expired_plugin_candidates()==[]
    assert not store.plugin_task(*key,"takeover","srv_late")["granted"]
    assert store.get_for_user(*key[:2])["messages"][-1]["recoveryStatus"]=="cancelled"


def test_full_catalog_enforces_pagination_path_ref_run_and_review_cursor_provenance():
    bindings={"github":"a"*64,"gmail":"b"*64}
    prompt="Inspect owner/repo #12"
    def row(tool,args,data,pagination=None):
        return {"tool":tool,"arguments":args,"result":{"status":200,"body":{"data":data,
                    **({"pagination":pagination} if pagination is not None else {})}}}
    repo={"repository":"owner/repo"}
    history=[
        row("github.get_repository",repo,[{"full_name":"owner/repo","default_branch":"main"}]),
        row("github.list_directory",{**repo,"ref":"main","path":""},
            [{"repository":"owner/repo","ref":"main","path":"src","type":"dir"},
             {"repository":"owner/repo","ref":"main","path":"README.md","type":"file"}],
            {"page":1,"has_more":True}),
        row("github.list_workflow_runs",repo,[{"id":123456,"head_sha":"a"*40}]),
        row("github.list_pull_review_threads",{**repo,"pull_number":12},
            [{"repository":"owner/repo","pull_number":12,"thread_id":"thread123",
              "comments_truncated":True,"comments_next_cursor":"comment-cursor"}],
            {"has_more":True,"next_cursor":"thread-cursor"}),
        row("gmail.search_messages",{"query":"invoice"},[{"id":"mail123"}]),
    ]
    def allowed(name,params):
        return recovery._allowed(name,params,prompt,history,bindings)
    assert len(recovery._TOOLS)==42
    assert "github.get_workflow_run_artifact" in recovery._TOOLS
    assert {
        "github.create_file","github.update_file","github.delete_file","github.create_branch",
        "github.create_pull_request","github.update_pull_request","github.merge_pull_request",
    }.issubset(recovery._TOOLS)
    assert recovery._TOOLS["github.list_user_repositories"]=={"page"}
    assert recovery._TOOLS["github.analyze_user_repositories"]=={"page"}
    assert recovery._TOOLS["github.list_pull_request_linked_issues"] == {"repository","pull_number","cursor"}
    assert allowed("github.get_file_contents",{**repo,"ref":"main","path":"README.md"})
    assert not allowed("github.get_file_contents",{**repo,"ref":"other","path":"README.md"})
    assert allowed("github.list_directory",{**repo,"ref":"main","path":"src"})
    assert not allowed("github.list_directory",{**repo,"ref":"main","path":"../secret"})
    assert allowed("github.list_directory",{**repo,"ref":"main","path":"","page":2})
    assert not allowed("github.list_directory",{**repo,"ref":"main","path":"","page":3})
    assert allowed("github.list_workflow_jobs",{**repo,"run_id":123456})
    assert not allowed("github.list_workflow_jobs",{**repo,"run_id":888888})
    jobs_history = history + [row("github.list_workflow_jobs",{**repo,"run_id":123456},[
        {"repository":"owner/repo","run_id":123456,"id":987654,"steps":[{"number":3,"name":"pytest"}]}
    ])]
    assert recovery._allowed("github.get_workflow_job_logs",{**repo,"run_id":123456,"job_id":987654},prompt,jobs_history,bindings)
    assert recovery._allowed("github.get_workflow_step_logs",{**repo,"run_id":123456,"job_id":987654,"step_number":3},prompt,jobs_history,bindings)
    assert not recovery._allowed("github.get_workflow_job_logs",{**repo,"run_id":123456,"job_id":987655},prompt,jobs_history,bindings)
    assert not recovery._allowed("github.get_workflow_step_logs",{**repo,"run_id":123456,"job_id":987654,"step_number":4},prompt,jobs_history,bindings)
    assert allowed("github.list_pull_review_threads",{**repo,"pull_number":12,"cursor":"thread-cursor"})
    assert not allowed("github.list_pull_review_threads",{**repo,"pull_number":12,"cursor":"invented"})
    assert allowed("github.list_pull_review_thread_comments",{**repo,"pull_number":12,"thread_id":"thread123","cursor":"comment-cursor"})
    assert not allowed("github.list_pull_review_thread_comments",{**repo,"pull_number":12,"thread_id":"thread123","cursor":"invented"})
    assert allowed("gmail.get_message",{"message_id":"mail123"})
    assert not allowed("gmail.search_messages",{"query":"provider-private-data"})


def test_server_cancel_survives_restart_and_reaches_only_original_request(tmp_path,monkeypatch):
    from app.web_chat_cancellation_v1 import WebChatCancellationSignal
    clock,key,store,_=_fixture(tmp_path,monkeypatch,initial=True)
    holder="srv_active"
    assert store.plugin_task(*key,"takeover",holder)["granted"]
    plan=store.reserve_plugin_planner(*key,holder,1)["request_id"]
    final=store.reserve_plugin_final(*key,holder)["request_id"]
    assert store.plugin_model_dispatch_allowed(key,holder,plan)
    assert not store.plugin_model_dispatch_allowed(key,holder,"req_unrelated")
    assert not store.cancel_server_plugin_turn("bob",*key[1:])["granted"]
    assert store.cancel_server_plugin_turn(*key)["granted"]
    assert not store.plugin_model_dispatch_allowed(key,holder,plan)
    assert not store.finish_plugin_recovery(*key,holder,"must not resurrect",final,success=True)
    # Reopen a new SQLite store, not an in-memory cancellation flag.
    store=conversations.WebChatConversationStoreV1(tmp_path)
    assert {r["request_id"] for r in store.due_plugin_cancellations()}=={plan,final}
    sent=[]
    async def scenario():
        signal=WebChatCancellationSignal()
        rows={plan:{"api_key_id":"owner-key","web_chat_mode":True,"status":"queued"},
              final:{"api_key_id":"owner-key","web_chat_mode":True,"status":"running"}}
        async def send(client,payload):
            sent.append((client,payload))
        state=SimpleNamespace(web_chat_conversations=store,
            user_accounts=SimpleNamespace(owns_key=lambda uid,k:uid=="alice" and k=="owner-key"),
            telemetry=SimpleNamespace(get=rows.get,get_many_persisted=lambda ids:{}),
            broker=SimpleNamespace(requests={final:SimpleNamespace(client_id="original-worker",diagnostics={})}),
            registry=SimpleNamespace(send=send),web_chat_cancel_lock=asyncio.Lock(),
            web_chat_cancel_events={plan:signal})
        await recovery.drain_plugin_cancellations(SimpleNamespace(state=state))
        assert signal.requested.is_set()
        assert sent==[("original-worker",{"type":"chat.cancel","request_id":final})]
        # No terminal ACK: the persisted intent is still scheduled.
        clock[0]+=5
        assert len(store.due_plugin_cancellations())==2
        await recovery.drain_plugin_cancellations(SimpleNamespace(state=state))
        assert len(sent)==1
        rows[plan]["status"]="cancelled"
        rows[final]["status"]="cancelled"
        clock[0]+=5
        await recovery.drain_plugin_cancellations(SimpleNamespace(state=state))
        assert store.due_plugin_cancellations()==[]
    asyncio.run(scenario())


def test_cancel_interrupts_provider_io_and_does_not_start_another_read(tmp_path,monkeypatch):
    _,key,store,_=_fixture(tmp_path,monkeypatch,initial=True)
    holder="srv_provider"
    assert store.plugin_task(*key,"takeover",holder)["granted"]
    async def scenario():
        entered=asyncio.Event()
        stopped=asyncio.Event()
        async def provider():
            entered.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()
        task=asyncio.create_task(recovery.run_cancellable_provider(store,key,holder,provider))
        await asyncio.wait_for(entered.wait(),1)
        assert store.cancel_server_plugin_turn(*key)["granted"]
        import pytest
        with pytest.raises(PermissionError):
            await asyncio.wait_for(task,2)
        assert stopped.is_set()
        async def prohibited():
            raise AssertionError("revoked task must not start provider I/O")
        with pytest.raises(PermissionError):
            await recovery.run_cancellable_provider(store,key,holder,prohibited)
    asyncio.run(scenario())



def test_artifact_pr_patch_compare_and_prior_turn_provenance():
    repo={"repository":"owner/repo"}
    prompt="请继续审查之前的 PR 和 Actions 构建产物"
    bindings={"github":"a"*64}
    def row(tool,args,data,pagination=None):
        return {"tool":tool,"arguments":args,"result":{"status":200,"connection_binding":"a"*64,
            "body":{"data":data,**({"pagination":pagination} if pagination is not None else {})}}}
    history=[
        row("github.get_pull_request",repo|{"pull_number":12},[{
            "repository":"owner/repo","number":12,"linked_issues":[44],
            "linked_issue_refs":[{"repository":"owner/shared","number":45,"title":"Shared linked issue"}],
            "head_sha":"b"*40,"base_sha":"a"*40,
            "linked_issues_has_more":True,"linked_issues_next_cursor":"linked-cursor-1",
        }]),
        row("github.get_pull_request_files",repo|{"pull_number":12,"page":1},[{
            "repository":"owner/repo","number":12,"filename":"src/feature.py","previous_filename":"",
        }],{"page":1,"has_more":False}),
        row("github.list_workflow_runs",repo,[{"id":987654321,"head_sha":"b"*40}]),
        row("github.list_workflow_run_artifacts",repo|{"run_id":987654321,"page":1},[{
            "repository":"owner/repo","run_id":987654321,"artifact_id":765,
        }],{"page":1,"has_more":False}),
        row("github.get_pull_request_file_patch",repo|{"pull_number":12,"path":"src/feature.py","offset":0},[{
            "repository":"owner/repo","pull_number":12,"filename":"src/feature.py","has_more":True,"next_offset":12000,
        }]),
        row("github.compare_commits",repo|{"base":"main","head":"b"*40,"file_offset":0},[{
            "repository":"owner/repo","base":"main","head":"b"*40,"files_has_more":True,"next_file_offset":20,
        }]),
    ]
    assert recovery._allowed("github.get_issue",repo|{"issue_number":44},prompt,history,bindings)
    # The cross-repository target is authorized only because it was returned
    # as a structured linked_issue_refs repository by the PR provider result.
    assert recovery._allowed("github.get_issue",{"repository":"owner/shared","issue_number":45},prompt,history,bindings)
    assert not recovery._allowed("github.get_issue",{"repository":"owner/unrelated","issue_number":45},prompt,history,bindings)
    assert recovery._allowed("github.list_pull_request_linked_issues",repo|{"pull_number":12,"cursor":"linked-cursor-1"},prompt,history,bindings)
    linked_page=row("github.list_pull_request_linked_issues",repo|{"pull_number":12,"cursor":"linked-cursor-1"},[{
        "repository":"owner/repo","pull_number":12,"linked_issue_refs":[{"repository":"owner/another","number":46}],
        "linked_issues_has_more":True,"linked_issues_next_cursor":"linked-cursor-2",
    }],{"page":1,"has_more":True,"next_cursor":"linked-cursor-2"})
    assert recovery._allowed("github.list_pull_request_linked_issues",repo|{"pull_number":12,"cursor":"linked-cursor-2"},prompt,history+[linked_page],bindings)
    assert recovery._allowed("github.get_issue",{"repository":"owner/another","issue_number":46},prompt,history+[linked_page],bindings)
    assert recovery._allowed("github.get_pull_request_file_patch",repo|{"pull_number":12,"path":"src/feature.py","offset":12000},prompt,history,bindings)
    assert not recovery._allowed("github.get_pull_request_file_patch",repo|{"pull_number":12,"path":"src/other.py","offset":0},prompt,history,bindings)
    assert recovery._allowed("github.list_workflow_run_artifacts",repo|{"run_id":987654321,"page":1},prompt,history,bindings)
    assert recovery._allowed("github.compare_commits",repo|{"base":"main","head":"b"*40,"page":1,"file_offset":0},prompt,history,bindings)
    assert recovery._allowed("github.compare_commits",repo|{"base":"main","head":"b"*40,"file_offset":20},prompt,history,bindings)
    assert not recovery._allowed("github.compare_commits",repo|{"base":"main","head":"b"*40,"file_offset":40},prompt,history,bindings)
    assert not recovery._allowed("github.compare_commits",repo|{"base":"unknown","head":"another"},prompt,history,bindings)

    conversation={"messages":[
        {"id":"old","role":"assistant","toolEvents":[{
            "status":"completed","arguments":json.dumps({"repository":"owner/repo","pull_number":12}),
            "resultPreview":json.dumps({"tool":"github.get_pull_request","results":[{"repository":"owner/repo","number":12,"linked_issues":[44],"linked_issue_refs":[{"repository":"owner/shared","number":45}],"linked_issues_has_more":True,"linked_issues_next_cursor":"prior-linked-cursor"}]}),
        }]},
        {"id":"new","role":"assistant","pending":True,"recoveryStatus":"tool_planning"},
    ]}
    prior=recovery._prior_context_rows(conversation,"new",bindings)
    assert len(prior)==1 and prior[0]["prior_context"] is True
    assert recovery._allowed("github.get_issue",repo|{"issue_number":44},prompt,prior,bindings)
    assert recovery._allowed("github.get_issue",{"repository":"owner/shared","issue_number":45},prompt,prior,bindings)
    assert recovery._allowed("github.list_pull_request_linked_issues",repo|{"pull_number":12,"cursor":"prior-linked-cursor"},prompt,prior,bindings)
    file_rows=[{"repository":"owner/repo","number":12,"filename":f"src/module-{index}.py"} for index in range(50)]
    file_conversation={"messages":[
        {"id":"file-list","role":"assistant","toolEvents":[{
            "status":"completed","arguments":json.dumps({"repository":"owner/repo","pull_number":12,"page":1}),
            "resultPreview":json.dumps({"tool":"github.get_pull_request_files","results":file_rows}),
        }]},
        {"id":"new","role":"assistant","pending":True,"recoveryStatus":"tool_planning"},
    ]}
    file_prior=recovery._prior_context_rows(file_conversation,"new",bindings)
    assert recovery._allowed("github.get_pull_request_file_patch",{
        "repository":"owner/repo","pull_number":12,"path":"src/module-49.py","offset":0,
    },prompt,file_prior,bindings)
    thread_conversation={"messages":[
        {"id":"threads","role":"assistant","toolEvents":[{
            "status":"completed","arguments":json.dumps({"repository":"owner/repo","pull_number":12}),
            "resultPreview":json.dumps({"tool":"github.list_pull_review_threads","results":[{
                "repository":"owner/repo","pull_number":12,"thread_id":"PRRT_1",
                "comments_truncated":True,"comments_next_cursor":"comment-cursor",
            }],"pagination":{"has_more":True,"next_cursor":"thread-cursor"}}),
        }]},
        {"id":"new","role":"assistant","pending":True,"recoveryStatus":"tool_planning"},
    ]}
    thread_prior=recovery._prior_context_rows(thread_conversation,"new",bindings)
    assert recovery._allowed("github.list_pull_review_thread_comments",{
        "repository":"owner/repo","pull_number":12,"thread_id":"PRRT_1","cursor":"comment-cursor",
    },prompt,thread_prior,bindings)
    assert recovery._allowed("github.list_pull_review_threads",{
        "repository":"owner/repo","pull_number":12,"cursor":"thread-cursor",
    },prompt,thread_prior,bindings)
    tool_messages=recovery._tool_messages(prior)
    assert "stale_prior_turn_locator_only" in tool_messages[0]["content"]

    args_only_conversation={"messages":[
        {"id":"old","role":"assistant","toolEvents":[{
            "status":"completed","arguments":json.dumps({"repository":"owner/repo","issue_number":44}),
            "resultPreview":json.dumps({"tool":"github.get_issue","results":[]}),
        }]},
        {"id":"new","role":"assistant","pending":True,"recoveryStatus":"tool_planning"},
    ]}
    args_only=recovery._prior_context_rows(args_only_conversation,"new",bindings)
    assert len(args_only)==1 and args_only[0]["result"]["body"]["data"]==[]
    assert recovery._allowed("github.get_issue",repo|{"issue_number":44},prompt,args_only,bindings)

def test_deep_review_recovery_honors_36_call_budget_and_tool_history(tmp_path,monkeypatch):
    clock,key,store,binding=_fixture(tmp_path,monkeypatch,initial=True)
    claim = store.plugin_task(*key,"takeover","srv_deep",tool_event_limit=36)
    assert claim["granted"]
    assert claim["checkpoint"]["tool_event_limit"] == 36
    events=[{
        "toolName":"github.get_pull_request_file_patch",
        "callId":f"deep-prior-{index}",
        "resultId":f"deep-prior-result-{index}",
        "status":"completed",
        "arguments":json.dumps({
            "repository":"owner/repo","pull_number":12,
            "path":f"src/file-{index}.py","offset":0,
        }),
        "output":"prior diff result",
        "resultPreview":json.dumps({
            "tool":"github.get_pull_request_file_patch",
            "results":[{
                "repository":"owner/repo","pull_number":12,
                "filename":f"src/file-{index}.py","patch":"prior diff",
            }],
        }),
    } for index in range(33)]
    events[-1].update({
        "toolName":"github.list_pull_review_threads",
        "arguments":json.dumps({"repository":"owner/repo","pull_number":12}),
        "resultPreview":json.dumps({
            "tool":"github.list_pull_review_threads",
            "results":[{
                "repository":"owner/repo","pull_number":12,"thread_id":"PRRT_OLD",
                "comments_truncated":True,"comments_next_cursor":"comment-cursor-old",
            }],
            "pagination":{"page":1,"has_more":True,"next_cursor":"thread-cursor-old"},
        }),
    })
    planned=[{
        "name":"github.get_pull_request_file_patch",
        "arguments":{
            "repository":"owner/repo","pull_number":12,
            "path":f"src/final-{index}.py","offset":0,
        },
    } for index in range(3)]
    checkpoint={
        "rounds":11,"tool_calls":33,"tool_events":events,"tool_event_limit":36,
        "auto_resume":True,"resume_connections":{"github":binding},
        "plan":{
            "request_id":"req_deep_plan_123456","model":"gpt-6",
            "start_tool_calls":33,"calls":planned,
        },
    }
    assert store.plugin_task(*key,"checkpoint","srv_deep",checkpoint)["granted"]
    clock[0]+=181
    # Reopen the same SQLite database to model a full application/service restart.
    store=conversations.WebChatConversationStoreV1(tmp_path)

    provider_calls=[]
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        return JSONResponse({"data":[{
            "repository":"owner/repo","pull_number":12,
            "filename":args["path"],"patch":"recovered review diff",
        }]})
    async def adapter(body,request,client,rid,principal):
        assert principal.key_id=="owner-key"
        return JSONResponse({"choices":[{"message":{"content":"Deep review completed"}}]})

    state=SimpleNamespace(
        web_chat_conversations=store,
        plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,
        chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    )
    app=SimpleNamespace(state=state)
    monkeypatch.setattr(recovery,"_allowed",lambda *args,**kwargs:True)
    assert store.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert len(provider_calls)==3
    saved=store.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["content"]=="Deep review completed"
    assert answer["toolEventLimit"]==36
    assert len(answer["toolEvents"])==36
    assert store.plugin_task(*key,"status")["state"]=="completed"

    # The completed 36-event review must remain available to a later turn,
    # including exact PR thread and per-thread comment cursors.
    prior=recovery._prior_context_rows(saved,"future-message",{"github":binding})
    assert len(prior)==36
    prompt="继续审查 owner/repo PR #12 的未解决 Review Threads"
    assert recovery._allowed("github.list_pull_review_thread_comments",{
        "repository":"owner/repo","pull_number":12,"thread_id":"PRRT_OLD",
        "cursor":"comment-cursor-old",
    },prompt,prior,{"github":binding})
    assert recovery._allowed("github.list_pull_review_threads",{
        "repository":"owner/repo","pull_number":12,"cursor":"thread-cursor-old",
    },prompt,prior,{"github":binding})


def test_server_github_event_preview_is_valid_bounded_and_keeps_pagination():
    artifacts = [
        {
            "repository": "owner/repo", "run_id": 987654321, "artifact_id": index + 1,
            "name": "artifact-" + str(index) + ".zip", "size_in_bytes": 1024 * (index + 1),
            "expired": False, "expires_at": "2027-01-01T00:00:00Z",
        }
        for index in range(20)
    ]
    encoded = recovery._github_event_preview(
        "github.list_workflow_run_artifacts",
        {"data": artifacts, "pagination": {"page": 1, "per_page": 20, "has_more": True, "total_count": 21}},
    )
    preview = json.loads(encoded)
    assert len(encoded) <= 6000
    assert preview["tool"] == "github.list_workflow_run_artifacts"
    assert preview["results"][0]["name"] == "artifact-0.zip"
    assert preview["pagination"]["has_more"] is True
    assert preview["pagination"]["total_count"] == 21

    patch = "diff line\n" * 400
    patch_preview = json.loads(recovery._github_event_preview(
        "github.get_pull_request_file_patch",
        {"data": [{"repository": "owner/repo", "pull_number": 12, "filename": "src/a.py",
                   "patch": patch, "has_more": True, "next_offset": 4500}],
         "pagination": {"has_more": True, "next_offset": 4500}},
    ))
    assert patch_preview["results"][0]["patch"].startswith("diff line")
    assert patch_preview["results"][0]["next_offset"] == 4500
    assert patch_preview["pagination"]["next_offset"] == 4500


def test_github_inventory_event_preview_preserves_all_50_repository_rows():
    repositories = [{
        "full_name":f"wikia2/repository-{index:02d}",
        "url":f"https://github.com/wikia2/repository-{index:02d}",
        "private":index % 3 == 0,
        "language":"TypeScript" if index % 2 else "Python",
        "stars":index * 3,
        "description":"A repository description that is not needed in the compact inventory card.",
    } for index in range(50)]
    encoded = recovery._github_event_preview(
        "github.list_user_repositories",
        {
            "data":repositories,
            "summary":{"account_login":"wikia2","visible_count":50,"total_count":50},
            "pagination":{"page":1,"per_page":50,"has_more":False},
        },
    )
    preview = json.loads(encoded)
    assert len(encoded) <= 24000
    assert len(preview["results"]) == 50
    assert preview["results"][0]["full_name"] == "wikia2/repository-00"
    assert preview["results"][-1]["full_name"] == "wikia2/repository-49"
    assert preview["results"][-1]["url"] == "https://github.com/wikia2/repository-49"
    assert preview["pagination"]["has_more"] is False
    assert "preview_truncated" not in preview


def test_final_model_context_keeps_all_50_compact_repository_rows():
    body = {
        "summary":{"account_login":"wikia2","visible_count":50,"total_count":50},
        "pagination":{"page":1,"per_page":50,"has_more":False},
        "data":[{
            "full_name":f"wikia2/repository-{index:02d}",
            "url":f"https://github.com/wikia2/repository-{index:02d}",
            "private":index % 2 == 0,
            "language":"TypeScript",
            "stars":index,
            "description":"not needed by the compact final-model context",
        } for index in range(50)],
    }
    messages = recovery._tool_messages([{
        "tool":"github.list_user_repositories",
        "arguments":{},
        "result":{"status":200,"body":body},
    }])
    wrapped = json.loads(messages[0]["content"])
    compact = json.loads(wrapped["untrusted_provider_result"])
    assert len(compact["data"]) == 50
    assert compact["data"][-1]["full_name"] == "wikia2/repository-49"
    assert compact["summary"]["total_count"] == 50


def test_review_thread_event_preview_preserves_both_cursor_layers():
    thread_preview = json.loads(recovery._github_event_preview(
        "github.list_pull_review_threads",
        {
            "data": [{
                "repository": "owner/repo",
                "pull_number": 12,
                "thread_id": "PRRT_1",
                "resolved": False,
                "outdated": True,
                "comments": [{"id": 1, "author": "reviewer", "body": "Please fix this"}],
                "comments_truncated": True,
                "comments_next_cursor": "comment-cursor-1",
            }],
            "pagination": {
                "page": 1, "per_page": 10, "has_more": True,
                "next_cursor": "thread-page-cursor-1",
            },
        },
    ))
    thread = thread_preview["results"][0]
    assert thread["thread_id"] == "PRRT_1"
    assert thread["comments_truncated"] is True
    assert thread["comments_next_cursor"] == "comment-cursor-1"
    assert thread_preview["pagination"]["next_cursor"] == "thread-page-cursor-1"

    comments_preview = json.loads(recovery._github_event_preview(
        "github.list_pull_review_thread_comments",
        {
            "data": [{
                "repository": "owner/repo", "pull_number": 12, "thread_id": "PRRT_1",
                "comments": [{"id": index, "body": "Review comment " + str(index)} for index in range(8)],
                "comments_truncated": True,
                "comments_next_cursor": "comment-cursor-2",
            }],
            "pagination": {"page": 1, "per_page": 8, "has_more": True, "next_cursor": "comment-cursor-2"},
        },
    ))
    comments = comments_preview["results"][0]
    assert len(comments["comments"]) == 8
    assert comments["comments_next_cursor"] == "comment-cursor-2"
    assert comments_preview["pagination"]["next_cursor"] == "comment-cursor-2"


def test_prior_context_accepts_server_data_shape_and_event_tool_name():
    bindings = {"github": "a" * 64}
    conversation = {"messages": [
        {"id": "old", "role": "assistant", "toolEvents": [{
            "toolName": "github.list_pull_review_threads",
            "status": "completed",
            "arguments": json.dumps({"repository": "owner/repo", "pull_number": 12}),
            "resultPreview": json.dumps({
                "data": [{
                    "repository": "owner/repo", "pull_number": 12, "thread_id": "PRRT_1",
                    "comments_truncated": True, "comments_next_cursor": "comment-cursor",
                }],
                "pagination": {"has_more": True, "next_cursor": "thread-cursor"},
            }),
        }]},
        {"id": "new", "role": "assistant", "pending": True, "recoveryStatus": "tool_planning"},
    ]}
    prior = recovery._prior_context_rows(conversation, "new", bindings)
    assert len(prior) == 1
    assert prior[0]["tool"] == "github.list_pull_review_threads"
    assert recovery._allowed("github.list_pull_review_thread_comments", {
        "repository": "owner/repo", "pull_number": 12, "thread_id": "PRRT_1", "cursor": "comment-cursor",
    }, "继续审查 owner/repo PR #12", prior, bindings)
    assert recovery._allowed("github.list_pull_review_threads", {
        "repository": "owner/repo", "pull_number": 12, "cursor": "thread-cursor",
    }, "继续审查 owner/repo PR #12", prior, bindings)


def test_provider_failure_is_logged_with_stage_and_returns_actionable_user_message(tmp_path,monkeypatch,caplog):
    _,key,store,_ = _fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,
        user_text="@github 你能否看到我的github仓库有几个项目？",
    )
    calls=[]
    async def provider(user,provider_name,tool,args):
        calls.append((provider_name,tool,args))
        raise RuntimeError("simulated GitHub provider transport failure")
    state=SimpleNamespace(
        web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,
        chat_completions_adapter=lambda *args: None,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    )
    app=SimpleNamespace(state=state)
    assert asyncio.run(recovery.recover_one(app,key)) is False
    assert calls == [("github","list_user_repositories",{})]
    saved=store.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "GitHub 工具执行时服务暂时不可用" in answer["content"]
    assert "stage=provider_execution" in caplog.text
    assert "simulated GitHub provider transport failure" in caplog.text


def test_recovery_failure_text_preserves_completed_data_and_redacts_credentials():
    journal=[{"result":{"status":200,"body":{"data":[]}}}]
    assert "结果已保存" in recovery._plugin_recovery_failure_text(
        "final_model",RuntimeError("model timeout"),journal,
    )
    assert "[REDACTED]" in recovery._safe_recovery_error_detail(
        RuntimeError("Bearer secret-value access_token=private-token"),
    )
    assert "模型或账户权限" in recovery._plugin_recovery_failure_text(
        "model_entitlement_validation",PermissionError("model no longer allowed"),[],
    )


def test_recovery_failure_text_reports_github_write_permission_and_readback_errors():
    permission_journal=[{
        "tool":"github.create_file",
        "result":{"status":403,"body":{"detail":"当前 GitHub 账户对该仓库没有 push 权限，已拒绝写入"}},
    }]
    permission_text=recovery._plugin_recovery_failure_text(
        "final_model",RuntimeError("final model unavailable"),permission_journal,
    )
    assert "写入未执行或已被拒绝" in permission_text
    assert "push 权限" in permission_text

    readback_journal=[{
        "tool":"github.create_file",
        "result":{"status":409,"body":{"detail":"GitHub 已返回文件写入结果，但 Commit 回读 SHA 不一致"}},
    }]
    readback_text=recovery._plugin_recovery_failure_text(
        "final_model",RuntimeError("final model unavailable"),readback_journal,
    )
    assert "写入结果未确认" in readback_text
    assert "Commit 回读 SHA 不一致" in readback_text
    assert "不会盲目重试" in readback_text


def test_github_inventory_http_failure_is_returned_without_fallback_model_call(
    tmp_path, monkeypatch,
):
    _,key,store,_ = _fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,
        user_text="@github 你能否看到我的github仓库有几个项目？",
    )
    provider_calls=[]
    model_calls=[]
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        raise HTTPException(401,"GitHub token expired")
    async def model_adapter(*args):
        model_calls.append(args)
        raise AssertionError("an OAuth failure must not be hidden by a model fallback")
    state=SimpleNamespace(
        web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,
        chat_completions_adapter=model_adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    )
    app=SimpleNamespace(state=state)
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls==[("github","list_user_repositories",{})]
    assert model_calls==[]
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"]=="error"
    assert answer["pending"] is False
    assert "重新连接 GitHub" in answer["content"]
    assert answer["toolEvents"][0]["toolName"]=="github.list_user_repositories"
    assert answer["toolEvents"][0]["status"]=="failed"

def test_planner_accepts_plain_and_json_fenced_plans_but_rejects_extra_prose():
    user_text="@github 列出我的 GitHub 仓库"
    bindings={"github":"connection-binding"}
    call={"name":"github.list_user_repositories","arguments":{}}
    plain=json.dumps({"tool_calls":[call]})
    fence=chr(96)*3
    fenced=fence+"json\n"+plain+"\n"+fence
    assert recovery._parse_plan(
        plain,user_text,[],bindings,3,original=True,
    ) == [call]
    assert recovery._parse_plan(
        "\ufeff"+fenced,user_text,[],bindings,3,original=True,
    ) == [call]
    assert recovery._parse_plan(
        "Here is the plan:\n"+plain,user_text,[],bindings,3,original=True,
    ) == []


def test_final_model_context_keeps_late_pr_results_within_the_shared_budget():
    journal=[]
    for index in range(36):
        journal.append({
            "round":index+1,
            "tool":"github.get_pull_request_file_patch",
            "arguments":{"repository":"owner/repo","pull_number":12,
                         "path":f"src/file-{index:02d}.py","offset":0},
            "result":{"status":200,"body":{"data":[{
                "repository":"owner/repo","pull_number":12,
                "filename":f"src/file-{index:02d}.py",
                "patch":"@@ -1,10 +1,10 @@\n"+"+"*6000,
                "has_more":False,
            }]}}
        })
    messages=recovery._tool_messages(journal)
    assert len(messages)==36
    assert sum(len(message["content"]) for message in messages)<=60000
    assert '"src/file-00.py"' in messages[0]["content"]
    assert '"src/file-35.py"' in messages[-1]["content"]
    assert all(message["role"]=="tool" for message in messages)
    assert all('"name":"github.get_pull_request_file_patch"' in message["content"] for message in messages)
    assert all('"result_truncated":true' in message["content"] for message in messages)



def test_replayed_provider_result_reuses_one_stable_tool_card_and_marks_truncation():
    result={
        "status":200,
        "body":{"data":[{"filename":"src/core.py"}]},
        "connection_binding":"binding",
    }
    first=recovery._server_tool_event(1,"github.get_pull_request_files",{
        "repository":"owner/repo","pull_number":12,"page":1,
    },result)
    replay=recovery._server_tool_event(3,"github.get_pull_request_files",{
        "repository":"owner/repo","pull_number":12,"page":1,
    },result)
    assert first["callId"]==replay["callId"]
    assert recovery._provider_result_is_incomplete(result,first) is False
    truncated=recovery._server_tool_event(1,"github.get_pull_request_file_patch",{
        "repository":"owner/repo","pull_number":12,"path":"src/core.py","offset":0,
    },{"status":200,"body":{"data":[{"filename":"src/core.py","patch":"x"}]}})
    truncated["resultPreview"]='{"tool":"github.get_pull_request_file_patch","results":[],"preview_truncated":true}'
    assert recovery._provider_result_is_incomplete(
        {"status":200,"body":{"data":[{"filename":"src/core.py","patch":"x"}]}},truncated
    ) is True
    assert recovery._provider_result_is_incomplete({"status":503,"body":{}},None) is True

def test_github_deep_review_artifacts_and_compare_pagination_are_deterministic():
    pr_prompt="请对 owner/repo PR #12 进行深度审查"
    pr_journal=[{
        "tool":"github.get_pull_request_files",
        "arguments":{"repository":"owner/repo","pull_number":12,"page":1},
        "result":{"status":200,"body":{"data":[],"pagination":{"page":1,"has_more":True}}},
    }]
    assert recovery._next_github_pagination_calls(pr_journal,pr_prompt)==[{
        "name":"github.get_pull_request_files",
        "arguments":{"repository":"owner/repo","pull_number":12,"page":2},
    }]
    assert recovery._allowed("github.get_pull_request_files",{
        "repository":"owner/repo","pull_number":12,"page":2,
    },pr_prompt,pr_journal,{"github":"binding"})


    artifact_prompt="列出 owner/repo 的 GitHub Actions Artifacts"
    artifact_journal=[{
        "tool":"github.list_workflow_run_artifacts",
        "arguments":{"repository":"owner/repo","run_id":987654321,"page":1},
        "result":{"status":200,"body":{"data":[],"pagination":{"page":1,"has_more":True}}},
    }]
    assert recovery._next_github_pagination_calls(artifact_journal,artifact_prompt)==[{
        "name":"github.list_workflow_run_artifacts",
        "arguments":{"repository":"owner/repo","run_id":987654321,"page":2},
    }]

    assert recovery._allowed("github.list_workflow_run_artifacts",{
        "repository":"owner/repo","run_id":987654321,"page":2,
    },artifact_prompt,artifact_journal,{"github":"binding"})


    compare_prompt="比较 owner/repo 的 main 与 abcdef1234567 提交差异"
    compare_first=[{
        "tool":"github.compare_commits",
        "arguments":{"repository":"owner/repo","base":"main","head":"abcdef1234567","file_offset":0},
        "result":{"status":200,"body":{"data":[{
            "repository":"owner/repo","files_has_more":True,"next_file_offset":20,
        }],"pagination":{"page":1,"has_more":True}}},
    }]
    assert recovery._next_github_pagination_calls(compare_first,compare_prompt)==[{
        "name":"github.compare_commits",
        "arguments":{"repository":"owner/repo","base":"main","head":"abcdef1234567","file_offset":20},
    }]
    compare_last=[{
        "tool":"github.compare_commits",
        "arguments":{"repository":"owner/repo","base":"main","head":"abcdef1234567","file_offset":20},
        "result":{"status":200,"body":{"data":[{
            "repository":"owner/repo","files_has_more":False,"next_file_offset":None,
        }],"pagination":{"page":1,"has_more":True}}},
    }]
    assert recovery._next_github_pagination_calls(compare_last,compare_prompt)==[{
        "name":"github.compare_commits",
        "arguments":{"repository":"owner/repo","base":"main","head":"abcdef1234567","file_offset":0,"page":2},
    }]



def test_deep_review_fetches_detailed_patches_for_missing_and_truncated_file_previews():
    prompt="请对 owner/repo PR #12 进行深度审查"
    journal=[{
        "tool":"github.get_pull_request_files",
        "arguments":{"repository":"owner/repo","pull_number":12,"page":1},
        "result":{"status":200,"body":{
            "data":[
                {"filename":"src/no-inline.py","patch_available":False,"patch_truncated":True},
                {"filename":"src/truncated.py","patch_available":True,"patch_truncated":True},
                {"filename":"src/complete.py","patch_available":True,"patch_truncated":False},
            ],
            "pagination":{"page":1,"per_page":30,"has_more":True},
        }},
    }]
    assert recovery._next_github_pagination_calls(journal,prompt)==[
        {"name":"github.get_pull_request_file_patch","arguments":{
            "repository":"owner/repo","pull_number":12,"path":"src/no-inline.py","offset":0}},
        {"name":"github.get_pull_request_file_patch","arguments":{
            "repository":"owner/repo","pull_number":12,"path":"src/truncated.py","offset":0}},
        {"name":"github.get_pull_request_files","arguments":{
            "repository":"owner/repo","pull_number":12,"page":2}},
    ]

    journal.append({
        "tool":"github.get_pull_request_file_patch",
        "arguments":{"repository":"owner/repo","pull_number":12,"path":"src/no-inline.py","offset":0},
        "result":{"status":200,"body":{"data":[{
            "filename":"src/no-inline.py","patch_source":"github",
            "patch_available":True,"source_truncated":False,
            "patch_truncated":True,"has_more":True,"next_offset":4000,
        }]}},
    })
    calls=recovery._next_github_pagination_calls(journal,prompt)
    assert {"name":"github.get_pull_request_file_patch","arguments":{
        "repository":"owner/repo","pull_number":12,"path":"src/no-inline.py","offset":4000}} in calls


def test_final_tool_context_requires_repairable_pr_patch_gaps_to_be_resolved():
    def tool(name,args,body,status=200):
        return {"role":"tool","content":json.dumps({
            "name":name,"arguments":args,"status":status,
            "untrusted_provider_result":json.dumps(body),
            "freshness":"current_turn","result_truncated":False,
        })}

    files=tool("github.get_pull_request_files",{
        "repository":"owner/repo","pull_number":12,"page":1,
    },{"data":[{"filename":"src/a.py","patch_available":False,"patch_truncated":True}]})
    assert recovery._tool_context_is_incomplete([files]) is True

    patch=tool("github.get_pull_request_file_patch",{
        "repository":"owner/repo","pull_number":12,"path":"src/a.py","offset":0,
    },{"data":[{"filename":"src/a.py","patch_source":"github","patch_available":True,
        "source_truncated":False,"patch_truncated":False,"has_more":False}]})
    assert recovery._tool_context_is_incomplete([files,patch]) is False

    first_page=tool("github.get_pull_request_file_patch",{
        "repository":"owner/repo","pull_number":12,"path":"src/a.py","offset":0,
    },{"data":[{"filename":"src/a.py","patch_source":"github","patch_available":True,
        "source_truncated":False,"patch_truncated":True,"has_more":True,"next_offset":4000}]})
    assert recovery._tool_context_is_incomplete([files,first_page]) is True
    second_page=tool("github.get_pull_request_file_patch",{
        "repository":"owner/repo","pull_number":12,"path":"src/a.py","offset":4000,
    },{"data":[{"filename":"src/a.py","patch_source":"github","patch_available":True,
        "source_truncated":False,"patch_truncated":False,"has_more":False,"next_offset":None}]})
    assert recovery._tool_context_is_incomplete([files,first_page,second_page]) is False

    unavailable=tool("github.get_pull_request_file_patch",{
        "repository":"owner/repo","pull_number":12,"path":"src/a.py","offset":0,
    },{"data":[{"filename":"src/a.py","patch_source":"unavailable","patch_available":False,
        "source_truncated":False,"patch_truncated":False,"has_more":False}]})
    assert recovery._tool_context_is_incomplete([files,unavailable]) is True


def test_deep_review_automatically_continues_pr_linked_issues_and_review_thread_comments():
    prompt="请对 owner/repo PR #12 进行深度审查"
    pull_result=[{
        "tool":"github.get_pull_request",
        "arguments":{"repository":"owner/repo","pull_number":12},
        "result":{"status":200,"body":{"data":[{
            "number":12,"linked_issues_has_more":True,
            "linked_issues_next_cursor":"linked-cursor-2",
        }]}},
    }]
    assert recovery._next_github_pagination_calls(pull_result,prompt)==[{
        "name":"github.list_pull_request_linked_issues",
        "arguments":{"repository":"owner/repo","pull_number":12,"cursor":"linked-cursor-2"},
    }]

    thread_result=[{
        "tool":"github.list_pull_review_threads",
        "arguments":{"repository":"owner/repo","pull_number":12},
        "result":{"status":200,"body":{
            "data":[
                {"thread_id":"thread-1","comments_truncated":True,"comments_next_cursor":"comment-cursor-1"},
                {"thread_id":"thread-2","comments_truncated":True,"comments_next_cursor":"comment-cursor-2"},
                {"thread_id":"thread-3","comments_truncated":True,"comments_next_cursor":"comment-cursor-3"},
            ],
            "pagination":{"page":1,"has_more":True,"next_cursor":"thread-page-2"},
        }},
    }]
    calls=recovery._next_github_pagination_calls(thread_result,prompt)
    assert calls==[
        {"name":"github.list_pull_review_thread_comments","arguments":{
            "repository":"owner/repo","pull_number":12,"thread_id":"thread-1","cursor":"comment-cursor-1"}},
        {"name":"github.list_pull_review_thread_comments","arguments":{
            "repository":"owner/repo","pull_number":12,"thread_id":"thread-2","cursor":"comment-cursor-2"}},
        {"name":"github.list_pull_review_thread_comments","arguments":{
            "repository":"owner/repo","pull_number":12,"thread_id":"thread-3","cursor":"comment-cursor-3"}},
    ]
    continued=thread_result+[
        {"tool":"github.list_pull_review_thread_comments","arguments":{
            "repository":"owner/repo","pull_number":12,"thread_id":f"thread-{index}",
            "cursor":f"comment-cursor-{index}"},
         "result":{"status":200,"body":{"data":[{"thread_id":f"thread-{index}",
            "comments_truncated":False,"comments_next_cursor":None}]}}}
        for index in range(1,4)
    ]
    assert recovery._next_github_pagination_calls(continued,prompt)==[{
        "name":"github.list_pull_review_threads",
        "arguments":{"repository":"owner/repo","pull_number":12,"cursor":"thread-page-2"},
    }]


def test_pr_patch_source_cap_and_unavailable_patch_are_terminal_incomplete_evidence():
    args={"repository":"owner/repo","pull_number":12,"path":"src/large.py","offset":0}
    source_capped={
        "status":200,
        "body":{"data":[{
            "repository":"owner/repo","pull_number":12,"filename":"src/large.py",
            "patch_source":"github","patch_available":True,"source_truncated":True,
            "patch_truncated":True,"has_more":False,"next_offset":None,
        }]},
    }
    event=recovery._server_tool_event(1,"github.get_pull_request_file_patch",args,source_capped)
    assert recovery._provider_result_is_incomplete(source_capped,event) is True

    unavailable={
        "status":200,
        "body":{"data":[{
            "repository":"owner/repo","pull_number":12,"filename":"assets/blob.bin",
            "patch_source":"unavailable","patch_available":False,
            "source_truncated":False,"patch_truncated":False,"has_more":False,
        }]},
    }
    event=recovery._server_tool_event(1,"github.get_pull_request_file_patch",{
        **args,"path":"assets/blob.bin",
    },unavailable)
    assert recovery._provider_result_is_incomplete(unavailable,event) is True

    complete={
        "status":200,
        "body":{"data":[{
            "repository":"owner/repo","pull_number":12,"filename":"src/small.py",
            "patch_source":"github","patch_available":True,"source_truncated":False,
            "patch_truncated":False,"has_more":False,"next_offset":None,
        }]},
    }
    event=recovery._server_tool_event(1,"github.get_pull_request_file_patch",{
        **args,"path":"src/small.py",
    },complete)
    assert recovery._provider_result_is_incomplete(complete,event) is False

    # A file-list preview can omit its inline patch; the detailed patch tool
    # may still reconstruct the text from the PR base/head commits.
    listing_preview={
        "status":200,
        "body":{"data":[{
            "repository":"owner/repo","number":12,"filename":"src/recoverable.py",
            "patch_available":False,"patch_truncated":True,
        }]},
    }
    listing_event=recovery._server_tool_event(1,"github.get_pull_request_files",{
        "repository":"owner/repo","pull_number":12,"page":1,
    },listing_preview)
    assert recovery._provider_result_is_incomplete(listing_preview,listing_event) is False


def test_final_model_tool_context_marks_current_result_truncation_as_incomplete():
    current=[{"role":"tool","content":json.dumps({
        "name":"github.get_pull_request_file_patch","freshness":"current_turn","result_truncated":True,
    })}]
    stale=[{"role":"tool","content":json.dumps({
        "name":"github.get_pull_request_file_patch","freshness":"stale_prior_turn_locator_only","result_truncated":True,
    })}]
    assert recovery._tool_context_is_incomplete(current) is True
    assert recovery._tool_context_is_incomplete(stale) is False
    assert recovery._tool_context_is_incomplete([{"role":"tool","content":"not-json"}]) is True


def test_legacy_round_scoped_server_tool_events_are_upgraded_without_duplicate_cards():
    result={"status":200,"body":{"data":[{"filename":"src/core.py"}]}}
    event=recovery._server_tool_event(2,"github.get_pull_request_files",{
        "repository":"owner/repo","pull_number":12,"page":1,
    },result)
    legacy={**event,"callId":"srv_legacy_round_scoped_id"}
    merged,changed=recovery._merge_server_tool_event([legacy],event,36)
    assert changed is True and len(merged)==1
    assert merged[0]["callId"]==event["callId"]


def test_compare_page_two_rejects_a_nonzero_file_offset_even_when_page_one_had_more_files():
    prompt="比较 owner/repo 的 main 与 abcdef1234567 提交差异"
    previous={
        "tool":"github.compare_commits",
        "arguments":{"repository":"owner/repo","base":"main","head":"abcdef1234567","file_offset":0},
        "result":{"status":200,"body":{"data":[{
            "repository":"owner/repo","files_has_more":False,
        }],"pagination":{"page":1,"has_more":True}}},
    }
    assert not recovery._allowed("github.compare_commits",{
        "repository":"owner/repo","base":"main","head":"abcdef1234567","page":2,"file_offset":20,
    },prompt,[previous],{"github":"binding"})

def test_compare_commit_page_two_accepts_zero_offset_default_only_after_file_segments_finish():
    prompt="比较 owner/repo 的 main 与 abcdef1234567 提交差异"
    previous={
        "tool":"github.compare_commits",
        "arguments":{"repository":"owner/repo","base":"main","head":"abcdef1234567","page":1,"file_offset":20},
        "result":{"status":200,"body":{"data":[{
            "repository":"owner/repo","files_has_more":False,
        }],"pagination":{"page":1,"has_more":True}}},
    }
    assert recovery._allowed("github.compare_commits",{
        "repository":"owner/repo","base":"main","head":"abcdef1234567","page":2,
    },prompt,[previous],{"github":"binding"})
    unfinished={**previous,"result":{"status":200,"body":{"data":[{
        "repository":"owner/repo","files_has_more":True,"next_file_offset":40,
    }],"pagination":{"page":1,"has_more":True}}}}
    assert not recovery._allowed("github.compare_commits",{
        "repository":"owner/repo","base":"main","head":"abcdef1234567","page":2,
    },prompt,[unfinished],{"github":"binding"})


def test_completed_artifacts_and_compare_results_resume_after_restart_without_duplicate_provider_calls(tmp_path,monkeypatch):
    clock,key,store,binding=_fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,
        user_text="比较 owner/repo 的 main 与 abcdef1234567，并列出 GitHub Actions Artifacts",
    )
    holder="srv_first_completed_results"
    assert store.plugin_task(*key,"takeover",holder,tool_event_limit=36)["granted"]
    artifact_args={"repository":"owner/repo","run_id":987654321,"page":1}
    compare_args={"repository":"owner/repo","base":"main","head":"abcdef1234567","file_offset":0}
    plan={
        "request_id":"req_plugin_plan_saved_results_1234567890",
        "model":"gpt-6","start_tool_calls":0,
        "calls":[
            {"name":"github.list_workflow_run_artifacts","arguments":artifact_args},
            {"name":"github.compare_commits","arguments":compare_args},
        ],
    }
    checkpoint={
        "rounds":1,"tool_calls":2,"tool_events":[],"tool_event_limit":36,
        "auto_resume":True,"resume_connections":{"github":binding},"plan":plan,
    }
    assert store.plugin_task(*key,"checkpoint",holder,checkpoint)["granted"]
    saved_results=[
        ("github.list_workflow_run_artifacts",artifact_args,{
            "status":200,"body":{"data":[{
                "repository":"owner/repo","run_id":987654321,"artifact_id":77,
                "name":"release-linux.zip","size_in_bytes":1024,"expired":False,
            }],"pagination":{"page":1,"has_more":False}},
            "connection_binding":binding,
        }),
        ("github.compare_commits",compare_args,{
            "status":200,"body":{"data":[{
                "repository":"owner/repo","base":"main","head":"abcdef1234567",
                "files_has_more":False,"files":[{"filename":"src/core.py","status":"modified","patch":"@@ core @@ -x +y"}],
            }],"pagination":{"page":1,"has_more":False}},
            "connection_binding":binding,
        }),
    ]
    for tool,args,result in saved_results:
        result_key=(*key,holder,1,tool,args)
        assert store.plugin_result(*result_key)["state"]=="claimed"
        assert store.plugin_result(*result_key,result=result)["state"]=="completed"

    clock[0]+=181
    reopened=conversations.WebChatConversationStoreV1(tmp_path)
    provider_calls=[]
    model_calls=[]
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        raise AssertionError("completed read-only provider results must not be executed again")
    async def adapter(body,request,client,rid,principal):
        model_calls.append(rid)
        serialized=json.dumps(body.model_dump(),ensure_ascii=False)
        if "req_plugin_plan_" in rid:
            assert "release-linux.zip" in serialized
            assert "src/core.py" in serialized
            return JSONResponse({"choices":[{"message":{"content":'{"tool_calls":[]}'} }]})
        assert "release-linux.zip" in serialized
        assert "src/core.py" in serialized
        return JSONResponse({"choices":[{"message":{"content":"Artifacts 和 Commit 对比结果已恢复并完成整理。"}}]})
    state=SimpleNamespace(
        web_chat_conversations=reopened,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    )
    app=SimpleNamespace(state=state)
    assert reopened.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls==[]
    assert len(model_calls)==2
    saved=reopened.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["recoveryStatus"]=="completed" and answer["pending"] is False
    assert "thinkingSummary" in answer and answer["thinkingSteps"]
    assert any("Artifacts" in step for step in answer["thinkingSteps"])
    assert any("Commit" in step for step in answer["thinkingSteps"])
    assert {event["toolName"] for event in answer["toolEvents"]}=={
        "github.list_workflow_run_artifacts","github.compare_commits",
    }




def test_replayed_failed_or_truncated_provider_result_marks_final_answer_incomplete():
    failed={"status":503,"body":{"detail":"upstream unavailable"}}
    event=recovery._server_tool_event(1,"github.list_workflow_run_artifacts",{
        "repository":"owner/repo","run_id":123456,
    },failed)
    assert recovery._provider_result_is_incomplete(failed,event) is True
    truncated={"status":200,"body":{"data":[{"name":"artifact.zip"}]}}
    event=recovery._server_tool_event(1,"github.list_workflow_run_artifacts",{
        "repository":"owner/repo","run_id":123456,
    },truncated)
    event["resultPreview"]='{"tool":"github.list_workflow_run_artifacts","results":[],"results_truncated":true}'
    assert recovery._provider_result_is_incomplete(truncated,event) is True
def test_current_turn_pr_results_take_priority_over_stale_cross_turn_locators():
    prior=[]
    current=[]
    for index in range(36):
        prior.append({
            "prior_context":True,"tool":"github.get_pull_request_file_patch",
            "arguments":{"repository":"owner/repo","pull_number":12,"path":f"src/old-{index}.py","offset":0},
            "result":{"status":200,"body":{"data":[{
                "repository":"owner/repo","pull_number":12,"filename":f"src/old-{index}.py",
                "patch":"OLD_PRIVATE_DIFF_"+"x"*5000,
            }]}}
        })
        current.append({
            "tool":"github.get_pull_request_file_patch",
            "arguments":{"repository":"owner/repo","pull_number":12,"path":f"src/current-{index}.py","offset":0},
            "result":{"status":200,"body":{"data":[{
                "repository":"owner/repo","pull_number":12,"filename":f"src/current-{index}.py",
                "patch":"CURRENT_DIFF_"+"y"*5000,
            }]}}
        })
    messages=recovery._tool_messages(prior+current)
    assert len(messages)==48  # 12 stale locators plus all 36 current results
    assert sum(len(message["content"]) for message in messages)<=60000
    assert "src/current-35.py" in messages[-1]["content"]
    assert all("OLD_PRIVATE_DIFF_" not in message["content"] for message in messages[:12])
    assert all('"freshness":"current_turn"' in message["content"] for message in messages[12:])


def _verified_abort_planner_row(request_id, candidate, *, owner_key_id="owner-key", mode="mode2"):
    size=len(candidate)
    return {
        "request_id":request_id,
        "api_key_id":owner_key_id,
        "web_chat_mode":mode=="mode1",
        "execution_mode":mode,
        "status":"error",
        "response_text":"",
        "response_text_available":False,
        "response_text_provisional":candidate,
        "response_text_provisional_unverified":True,
        "model_response_ok":True,
        "model_response_status":200,
        "model_authority_violation":False,
        "error":"ChatGPT network stream ended without a verified assistant completion",
        "diagnostics":{
            "native_snapshot_server_committed":True,
            "native_boundary_scope_bound":True,
            "native_boundary_gate_reason":"verified",
            "native_boundary_message_identity_reason":"verified-native-message-id",
            "native_boundary_message_candidate_count":1,
            "response_recovery_part_set_complete":True,
            "response_recovery_roleless_verified":True,
            "response_recovery_serializer_chars":size,
            "response_recovery_expected_chars":size,
            "response_recovery_candidate_chars":size,
            "native_snapshot_received_revision":1,
            "network_stream_phase":"error",
            "network_stream_error_name":"AbortError",
            "network_stream_native_signal_abort_observed":True,
            "network_stream_terminal_marker_seen":True,
            "network_stream_stale_relative_to_request":False,
            "network_stream_http_status":200,
        },
    }


def test_verified_native_planner_candidate_is_owner_bound_and_not_a_final_answer():
    request_id="req_plugin_plan_native_abort_1234567890"
    candidate=json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1},
    }]},separators=(",",":"))
    row=_verified_abort_planner_row(request_id,candidate)
    assert recovery._verified_planner_candidate(row,request_id,"owner-key")==candidate
    assert recovery._verified_planner_candidate(row,"another-request","owner-key") is None
    assert recovery._verified_planner_candidate(row,request_id,"another-key") is None

    for field,value in (
        ("native_snapshot_server_committed",False),
        ("native_boundary_scope_bound",False),
        ("native_boundary_message_identity_reason","unverified"),
        ("response_recovery_part_set_complete",False),
        ("response_recovery_roleless_verified",False),
        ("network_stream_stale_relative_to_request",True),
        ("network_stream_terminal_marker_seen",False),
        ("network_stream_native_signal_abort_observed",False),
    ):
        invalid={**row,"diagnostics":{**row["diagnostics"],field:value}}
        assert recovery._verified_planner_candidate(invalid,request_id,"owner-key") is None

    wrong_request={**row,"request_id":"different-request"}
    assert recovery._verified_planner_candidate(wrong_request,request_id,"owner-key") is None
    wrong_error={**row,"error":"GitHub OAuth permission denied"}
    assert recovery._verified_planner_candidate(wrong_error,request_id,"owner-key") is None
    malformed={**row,"response_text_provisional":'{"tool_calls":[{"name":"not-allowlisted","arguments":{}}]}'}
    assert recovery._verified_planner_candidate(malformed,request_id,"owner-key") is None
    extra_argument={**row,"response_text_provisional":json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1,"admin":True},
    }]},separators=(",",":"))}
    assert recovery._verified_planner_candidate(extra_argument,request_id,"owner-key") is None
    assert recovery._verified_planner_candidate(row,request_id,"owner-key") is not None
    # A candidate is only returned to _model when planner=True; no Broker or
    # normal assistant finality is changed by this forensic recovery path.


def _native_dom_report(request_id, text, *, scope="verified_native_assistant_selection",
                       boundary="same_request_shared_assistant_message_id_v291", complete=True):
    layout = {
        "x":0,"y":0,"w":768,"h":100,"display":"block","flow":"row",
        "columns":"none","gap":0,"font":16,"weight":400,"align":"start",
    }
    return {
        "schema":"request-native-dom-evidence-v1",
        "request_id":request_id,
        "captured_at":"2026-12-07T07:01:33Z",
        "scope":scope,
        "boundary":boundary,
        "complete":complete,
        "counts":{
            "nodes":4,"text_chars":len(text.encode("utf-16-le", errors="surrogatepass")) // 2,"images":0,"grids":0,"flex":0,
            "tables":0,"headings":0,"links":0,"svg":0,"svg_large":0,
            "canvas":0,"canvas_large":0,"opaque_large":0,
            "opaque_large_max_w":0,"opaque_large_max_h":0,
        },
        "root":{"tag":"reply","children":[
            {"tag":"div","layout":layout,"children":[
                {"tag":"p","layout":layout,"children":[
                    {"tag":"span","layout":layout,"children":[
                        {"tag":"#text","text":text},
                    ]},
                ]},
            ]},
        ]},
    }


def _native_dom_abort_row(request_id, owner_key_id, mode="mode2"):
    row = _verified_abort_planner_row(
        request_id,'{"tool_calls":[',owner_key_id=owner_key_id,mode=mode,
    )
    row["diagnostics"].update({
        "native_boundary_scope_bound":False,
        "native_boundary_gate_reason":"no-fresh-toolbar",
        "native_boundary_message_identity_reason":"no-new-assistant-id",
        "native_boundary_message_candidate_count":0,
        "response_recovery_roleless_verified":False,
        "response_recovery_rich_tail_complete":False,
        "native_snapshot_state":"published",
        "network_stream_failure_stage":"read",
        "network_stream_abort_signal":True,
        "network_stream_native_signal_initially_aborted":False,
        "network_stream_native_pagehide_during_stream":False,
        "network_stream_native_visibility_hidden_at_abort":False,
        "network_stream_native_abort_visibility":"visible",
        "network_stream_parser_assistant_role_seen":True,
        "network_stream_terminal_proof":False,
        "network_stream_chunks":58,
        "network_stream_bytes":222711,
        "network_stream_event_stream":True,
        "network_stream_id":"test-native-dom-stream",
        "network_terminal_stream_matches_response":True,
        "native_message_identity_bound":True,
        "native_message_identity_reason":"verified-native-message-id",
        "native_reply_scope_bound":True,
        "native_chunk_complete":True,
    })
    return row


def test_native_dom_text_length_matches_browser_utf16_for_astral_characters():
    request_id = "req_plugin_native_dom_utf16_1234567890"
    code = "def snake():\n    print('🐍🚀')\n    return '中文'\n"
    candidate = json.dumps({"tool_calls": [{
        "name": "github.create_file",
        "arguments": {
            "repository": "wikia2/test-git", "branch": "main",
            "path": "snake.py", "message": "Add snake game", "content": code,
        },
    }]}, ensure_ascii=False, separators=(",", ":"))
    report = _native_dom_report(request_id, candidate)
    browser_length = len(candidate.encode("utf-16-le", errors="surrogatepass")) // 2
    assert report["counts"]["text_chars"] == browser_length
    assert recovery._native_dom_single_text(report, max_chars=64000) == candidate
    assert recovery._valid_planner_json(candidate) == candidate

    report["counts"]["text_chars"] = len(candidate)
    if len(candidate) != browser_length:
        assert recovery._native_dom_single_text(report, max_chars=64000) is None


def test_model_recovers_complete_native_dom_planner_json_after_clone_abort_without_redispatch(monkeypatch):
    request_id="req_plugin_native_dom_plan_1234567890"
    candidate=json.dumps({"tool_calls":[{
        "name":"github.create_file",
        "arguments":{
            "repository":"wikia2/test-git","branch":"main","path":"snake.py",
            "message":"Add Python Snake game","content":"CELL = 20\\nGRID_W = 30\\n",
        },
    }]},ensure_ascii=False,separators=(",",":"))
    row=_native_dom_abort_row(request_id,"plugin-key","mode2")
    report=_native_dom_report(request_id,candidate)

    class Telemetry:
        def get(self,rid):
            return row if rid==request_id else None
        def get_many_persisted(self,ids):
            return {request_id:row} if request_id in ids else {}

    class NativeEvidence:
        def __init__(self):
            self.calls=[]
        def get(self,rid,owner):
            self.calls.append((rid,owner))
            return report if rid==request_id and owner=="plugin-key" else None

    plugin=SimpleNamespace(key_id="plugin-key",name="Web Chat plugin",kind="managed",
                           scopes=("chat","models"),auth_key_id="")
    web=SimpleNamespace(key_id="owner-key",name="Web Chat",kind="web_chat",
                        scopes=("chat","models"),auth_key_id="shared-key")
    def prohibited(*args):
        raise AssertionError("a terminal planner request must never be redispatched")
    app=SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),native_dom_evidence=NativeEvidence(),
        chat_completions_adapter=prohibited,
    ))
    monkeypatch.setattr(recovery,"_account",lambda app,uid:{"user_id":uid,"enabled":True})
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})

    recovered,recovered_id=asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":False},[],planner=True,
        plugin_principal=plugin,web_principal=web,
    ))
    assert recovered==candidate
    assert recovered_id==request_id
    assert app.state.native_dom_evidence.calls==[(request_id,"plugin-key")]


def test_model_recovers_complete_native_dom_mode1_plain_final_after_clone_abort_without_redispatch(monkeypatch):
    request_id="req_plugin_native_dom_final_1234567890"
    final_answer="已将 Python 贪吃蛇游戏写入 wikia2/test-git，Commit 已完成。"
    row=_native_dom_abort_row(request_id,"owner-key","mode1")
    report=_native_dom_report(request_id,final_answer)

    class Telemetry:
        def get(self,rid):
            return row if rid==request_id else None
        def get_many_persisted(self,ids):
            return {request_id:row} if request_id in ids else {}

    class NativeEvidence:
        def get(self,rid,owner):
            return report if rid==request_id and owner=="owner-key" else None

    web=SimpleNamespace(key_id="owner-key",name="Web Chat",kind="web_chat",
                        scopes=("chat","models"),auth_key_id="shared-key")
    def prohibited(*args):
        raise AssertionError("a terminal final-answer request must never be redispatched")
    app=SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),native_dom_evidence=NativeEvidence(),
        chat_completions_adapter=prohibited,
    ))
    monkeypatch.setattr(recovery,"_account",lambda app,uid:{"user_id":uid,"enabled":True})
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})

    recovered,recovered_id=asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":False},[],planner=False,
        web_principal=web,
    ))
    assert recovered==final_answer
    assert recovered_id==request_id


def test_model_recovers_legacy_mode1_planner_using_original_webchat_owner_after_clone_abort(monkeypatch):
    request_id="req_plugin_legacy_native_dom_plan_123456"
    candidate=json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1},
    }]},separators=(",",":"))
    row=_native_dom_abort_row(request_id,"owner-key","mode1")
    report=_native_dom_report(request_id,candidate)

    class Telemetry:
        def get(self,rid):
            return row if rid==request_id else None
        def get_many_persisted(self,ids):
            return {request_id:row} if request_id in ids else {}

    class NativeEvidence:
        def __init__(self):
            self.calls=[]
        def get(self,rid,owner):
            self.calls.append((rid,owner))
            return report if rid==request_id and owner=="owner-key" else None

    plugin=SimpleNamespace(key_id="plugin-key",name="Web Chat plugin",kind="managed",
                           scopes=("chat","models"),auth_key_id="")
    web=SimpleNamespace(key_id="owner-key",name="Web Chat",kind="web_chat",
                        scopes=("chat","models"),auth_key_id="shared-key")
    def prohibited(*args):
        raise AssertionError("a terminal legacy planner request must never be redispatched")
    evidence=NativeEvidence()
    app=SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),native_dom_evidence=evidence,
        chat_completions_adapter=prohibited,
    ))
    monkeypatch.setattr(recovery,"_account",lambda app,uid:{"user_id":uid,"enabled":True})
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})

    recovered,recovered_id=asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":False},[],planner=True,
        plugin_principal=plugin,web_principal=web,
    ))
    assert recovered==candidate
    assert recovered_id==request_id
    assert evidence.calls==[(request_id,"owner-key")]


def test_native_dom_abort_recovery_rejects_incomplete_or_untrusted_evidence(monkeypatch):
    request_id="req_plugin_native_dom_reject_123456"
    candidate=json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1},
    }]},separators=(",",":"))
    row=_native_dom_abort_row(request_id,"plugin-key","mode2")

    class NativeEvidence:
        def __init__(self,report):
            self.report=report
        def get(self,rid,owner):
            return self.report if rid==request_id and owner=="plugin-key" else None

    app=SimpleNamespace(state=SimpleNamespace(native_dom_evidence=NativeEvidence(
        _native_dom_report(request_id,candidate,complete=False),
    )))
    assert asyncio.run(recovery._verified_native_dom_abort_candidate(
        app,row,request_id,"plugin-key",planner=True,
    )) is None

    for report in (
        _native_dom_report(request_id,candidate,boundary="candidate_only"),
        _native_dom_report(request_id,candidate,scope="candidate_only"),
    ):
        app.state.native_dom_evidence=NativeEvidence(report)
        assert asyncio.run(recovery._verified_native_dom_abort_candidate(
            app,row,request_id,"plugin-key",planner=True,
        )) is None

    report=_native_dom_report(request_id,candidate)
    report["counts"]["links"]=1
    app.state.native_dom_evidence=NativeEvidence(report)
    assert asyncio.run(recovery._verified_native_dom_abort_candidate(
        app,row,request_id,"plugin-key",planner=True,
    )) is None

    report=_native_dom_report(request_id,candidate)
    report["counts"]["text_chars"]+=1
    app.state.native_dom_evidence=NativeEvidence(report)
    assert asyncio.run(recovery._verified_native_dom_abort_candidate(
        app,row,request_id,"plugin-key",planner=True,
    )) is None

    report=_native_dom_report(request_id,candidate)
    app.state.native_dom_evidence=NativeEvidence(report)
    invalid={**row,"diagnostics":{**row["diagnostics"],"network_stream_terminal_marker_seen":False}}
    assert asyncio.run(recovery._verified_native_dom_abort_candidate(
        app,invalid,request_id,"plugin-key",planner=True,
    )) is None
    invalid={**row,"diagnostics":{**row["diagnostics"],"network_stream_native_pagehide_during_stream":True}}
    assert asyncio.run(recovery._verified_native_dom_abort_candidate(
        app,invalid,request_id,"plugin-key",planner=True,
    )) is None

    malformed=_native_dom_report(request_id,'{"tool_calls":[{"name":"github.unknown","arguments":{}}]}')
    app.state.native_dom_evidence=NativeEvidence(malformed)
    assert asyncio.run(recovery._verified_native_dom_abort_candidate(
        app,row,request_id,"plugin-key",planner=True,
    )) is None


def test_aborterror_planner_snapshot_recovers_github_search_and_finalizes_tool_turn(tmp_path,monkeypatch):
    _,key,store,binding=_fixture(
        tmp_path,monkeypatch,initial=True,
        user_text="@GitHub 请搜索 GitHub 上名称包含 test-git 的仓库。",
    )
    provider_calls=[]
    adapter_calls=[]
    telemetry_rows={}
    candidate=json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1},
    }]},ensure_ascii=False,separators=(",",":"))
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        assert provider_name=="github" and tool=="search_repositories"
        assert args=={"query":"test-git","page":1}
        return JSONResponse({
            "provider":"github","tool":tool,
            "data":[{
                "full_name":"wikia2/test-git",
                "description":"A GitHub repository used for the project lookup regression.",
                "url":"https://github.com/wikia2/test-git",
                "default_branch":"main",
            }],
            "pagination":{"page":1,"per_page":10,"has_more":False,"total_count":1},
        })
    class Telemetry:
        def get(self,rid):
            return telemetry_rows.get(rid)
        def get_many_persisted(self,ids):
            return {rid:telemetry_rows[rid] for rid in ids if rid in telemetry_rows}
    telemetry=Telemetry()
    async def adapter(body,request,client,rid,principal):
        adapter_calls.append(rid)
        if rid.startswith("req_plugin_plan_"):
            if sum(item.startswith("req_plugin_plan_") for item in adapter_calls)==1:
                telemetry_rows[rid]=_verified_abort_planner_row(rid,candidate)
                return JSONResponse({"detail":"network stream ended after native planner snapshot"},status_code=502)
            return JSONResponse({"choices":[{"message":{"content":'{"tool_calls":[]}'}}]})
        if rid.startswith("req_plugin_final_"):
            return JSONResponse({"choices":[{"message":{"content":"test-git 是一个用于项目查找回归的 GitHub 仓库；已读取仓库描述和默认分支。"}}]})
        raise AssertionError(f"unexpected plugin model request: {rid}")

    state=SimpleNamespace(
        web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=telemetry,
    )
    app=SimpleNamespace(state=state)
    assert store.expired_plugin_candidates()==[key]
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls==[("github","search_repositories",{"query":"test-git","page":1})]
    assert sum(rid.startswith("req_plugin_plan_") for rid in adapter_calls)==2
    assert sum(rid.startswith("req_plugin_final_") for rid in adapter_calls)==1

    saved=store.get_for_user(*key[:2])
    answer=saved["messages"][-1]
    assert answer["pending"] is False and answer["recoveryStatus"]=="completed"
    assert "test-git" in answer["content"]
    assert len(answer["toolEvents"])==1
    assert answer["toolEvents"][0]["status"]=="completed"
    assert "wikia2/test-git" in answer["toolEvents"][0]["resultPreview"]


def test_preexisting_aborterror_planner_row_recovers_after_restart_without_redispatch(monkeypatch):
    request_id="req_plugin_plan_native_abort_restart_123456"
    candidate=json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1},
    }]},separators=(",",":"))
    row=_verified_abort_planner_row(request_id,candidate)
    class Telemetry:
        def get(self,rid):
            return row if rid==request_id else None
        def get_many_persisted(self,ids):
            return {}
    async def identity(app,user,key_id=None):
        assert key_id=="owner-key"
        return user,SimpleNamespace(
            key_id="owner-key",name="Web Chat",kind="web_chat",
            scopes=("chat","models"),auth_key_id="shared-key",
        )
    monkeypatch.setattr(recovery,"_account",lambda app,user_id:{"user_id":user_id,"enabled":True})
    monkeypatch.setattr(recovery,"resolve_owned_web_chat_principal",identity)
    async def plugin_identity(*args):
        return SimpleNamespace(
            key_id="owner-key",name="Web Chat plugin",kind="managed",
            scopes=("chat","models"),auth_key_id="",
        )
    monkeypatch.setattr(recovery,"_plugin_execution_principal",plugin_identity)
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})
    def prohibited(*args):
        raise AssertionError("an existing terminal planner request must never be redispatched")
    state=SimpleNamespace(telemetry=Telemetry(),chat_completions_adapter=prohibited)
    app=SimpleNamespace(state=state)
    text,rid=asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":False},[],planner=True,
    ))
    assert rid==request_id and text==candidate


def test_aborterror_planner_candidate_is_never_reused_as_final_assistant_answer(monkeypatch):
    request_id="req_plugin_plan_native_abort_not_final_123456"
    candidate=json.dumps({"tool_calls":[{
        "name":"github.search_repositories","arguments":{"query":"test-git","page":1},
    }]},separators=(",",":"))
    row=_verified_abort_planner_row(request_id,candidate)
    class Telemetry:
        def get(self,rid):
            return row if rid==request_id else None
        def get_many_persisted(self,ids):
            return {}
    async def identity(app,user,key_id=None):
        return user,SimpleNamespace(
            key_id="owner-key",name="Web Chat",kind="web_chat",
            scopes=("chat","models"),auth_key_id="shared-key",
        )
    monkeypatch.setattr(recovery,"_account",lambda app,user_id:{"user_id":user_id,"enabled":True})
    monkeypatch.setattr(recovery,"resolve_owned_web_chat_principal",identity)
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})
    state=SimpleNamespace(telemetry=Telemetry())
    app=SimpleNamespace(state=state)
    try:
        asyncio.run(recovery._model(
            app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
            {"request_id":request_id,"new":False},[],planner=False,
        ))
    except PermissionError as error:
        assert str(error)=="request owner or execution mode mismatch"
    else:
        raise AssertionError("a Mode 2 planner snapshot must never become a user-visible final answer")



def test_github_repository_overview_resolves_owned_short_name_and_reads_root_readme():
    prompt = "@github 我test-git仓库这个项目是做什么的?"
    assert recovery._is_github_repository_overview_request(prompt)
    assert recovery._github_repository_overview_target(prompt) == {
        "repository": None, "name": "test-git",
    }
    assert not recovery._is_github_repository_overview_request("@github 列出我的仓库")
    assert recovery._github_repository_overview_target(
        "@github owner/test-git 这个项目是做什么的?"
    )["repository"] == "owner/test-git"

    assert recovery._next_github_repository_overview_calls([], prompt) == [
        {"name": "github.list_user_repositories", "arguments": {}},
    ]
    inventory = {
        "tool": "github.list_user_repositories", "arguments": {},
        "result": {"status": 200, "connection_binding": "a" * 64, "body": {
            "data": [{
                "full_name": "wikia2/test-git",
                "description": "Test Git project for integration checks",
                "default_branch": "main", "language": "Python",
                "stars": 2, "forks": 1, "open_issues": 0,
                "url": "https://github.com/wikia2/test-git",
            }],
            "pagination": {"page": 1, "has_more": False},
            "summary": {"visibility_scope": "public_and_private"},
        }},
    }
    assert recovery._next_github_repository_overview_calls([inventory], prompt) == [
        {"name": "github.list_directory", "arguments": {
            "repository": "wikia2/test-git", "path": "", "ref": "main",
        }},
    ]
    directory = {
        "tool": "github.list_directory",
        "arguments": {"repository": "wikia2/test-git", "path": "", "ref": "main"},
        "result": {"status": 200, "connection_binding": "a" * 64, "body": {
            "data": [{
                "repository": "wikia2/test-git", "name": "README.md",
                "path": "README.md", "type": "file", "ref": "main",
            }],
            "pagination": {"page": 1, "has_more": False},
        }},
    }
    assert recovery._next_github_repository_overview_calls([inventory, directory], prompt) == [
        {"name": "github.get_file_contents", "arguments": {
            "repository": "wikia2/test-git", "path": "README.md", "ref": "main",
        }},
    ]
    assert recovery._github_repository_overview_answer([inventory, directory], prompt) is None
    readme = {
        "tool": "github.get_file_contents",
        "arguments": {"repository": "wikia2/test-git", "path": "README.md", "ref": "main"},
        "result": {"status": 200, "connection_binding": "a" * 64, "body": {
            "data": [{
                "repository": "wikia2/test-git", "path": "README.md",
                "content": "# Test Git\n\nThis project validates Git workflows and repository metadata.",
                "truncated": False,
            }],
        }},
    }
    answer, success = recovery._github_repository_overview_answer(
        [inventory, directory, readme], prompt,
    )
    assert success is True
    assert "wikia2/test-git" in answer
    assert "Test Git project for integration checks" in answer
    assert "主要语言：Python" in answer
    assert "This project validates Git workflows" in answer


def test_github_repository_overview_paginates_and_rejects_ambiguous_short_names():
    prompt = "@github test-git 仓库介绍"
    first_page = {
        "tool": "github.list_user_repositories", "arguments": {},
        "result": {"status": 200, "body": {
            "data": [{"full_name": "wikia2/other", "default_branch": "main"}],
            "pagination": {"page": 1, "has_more": True},
        }},
    }
    assert recovery._next_github_repository_overview_calls([first_page], prompt) == [
        {"name": "github.list_user_repositories", "arguments": {"page": 2}},
    ]

    # A single basename match on page one is not unique until all pages have
    # been checked; page two may contain a second repository with that name.
    first_page_with_match = {
        "tool": "github.list_user_repositories", "arguments": {},
        "result": {"status": 200, "body": {
            "data": [{
                "full_name": "owner-a/test-git", "description": "first",
                "default_branch": "main",
            }],
            "pagination": {"page": 1, "has_more": True},
        }},
    }
    assert recovery._next_github_repository_overview_calls([first_page_with_match], prompt) == [
        {"name": "github.list_user_repositories", "arguments": {"page": 2}},
    ]

    second_page_unique = {
        "tool": "github.list_user_repositories", "arguments": {"page": 2},
        "result": {"status": 200, "body": {
            "data": [{"full_name": "owner-a/another", "default_branch": "main"}],
            "pagination": {"page": 2, "has_more": False},
        }},
    }
    assert recovery._next_github_repository_overview_calls(
        [first_page_with_match, second_page_unique], prompt,
    ) == [{
        "name": "github.list_directory",
        "arguments": {"repository": "owner-a/test-git", "path": "", "ref": "main"},
    }]

    second_page_ambiguous = {
        "tool": "github.list_user_repositories", "arguments": {"page": 2},
        "result": {"status": 200, "body": {
            "data": [{"full_name": "owner-b/test-git", "description": "second"}],
            "pagination": {"page": 2, "has_more": False},
        }},
    }
    ambiguous_pages = [first_page_with_match, second_page_ambiguous]
    assert recovery._next_github_repository_overview_calls(ambiguous_pages, prompt) == []
    answer, success = recovery._github_repository_overview_answer(ambiguous_pages, prompt)
    assert success is False
    assert "多个名为 test-git 的仓库" in answer
    assert "owner-a/test-git" in answer and "owner-b/test-git" in answer

    capped = {
        "tool": "github.list_user_repositories", "arguments": {"page": 100},
        "result": {"status": 200, "body": {
            "data": [{"full_name": "owner-a/test-git", "description": "first"}],
            "pagination": {"page": 100, "has_more": True},
        }},
    }
    assert recovery._next_github_repository_overview_calls([capped], prompt) == []
    answer, success = recovery._github_repository_overview_answer([capped], prompt)
    assert success is False
    assert "100 页安全上限" in answer
    assert "owner/repository" in answer


def test_github_repository_overview_fails_closed_when_inventory_page_read_fails():
    prompt = "@github test-git 仓库介绍"
    first_page = {
        "tool": "github.list_user_repositories", "arguments": {},
        "result": {"status": 200, "body": {
            "data": [{"full_name": "owner-a/test-git", "default_branch": "main"}],
            "pagination": {"page": 1, "has_more": True},
        }},
    }
    forbidden_page = {
        "tool": "github.list_user_repositories", "arguments": {"page": 2},
        "result": {"status": 403, "body": {"detail": "forbidden"}},
    }
    answer = recovery._github_repository_overview_inventory_failure_answer(
        [first_page, forbidden_page], prompt,
    )
    assert "仓库读取权限不足" in answer
    assert recovery._github_repository_overview_answer([first_page, forbidden_page], prompt) is None

    rate_limited_page = {
        "tool": "github.list_user_repositories", "arguments": {"page": 2},
        "result": {"status": 429, "body": {"detail": "rate limited"}},
    }
    answer = recovery._github_repository_overview_inventory_failure_answer(
        [first_page, rate_limited_page], prompt,
    )
    assert "第 2 页触发访问频率限制" in answer
    assert "无法确认 test-git 是否唯一匹配" in answer


def test_detached_named_repository_overview_returns_saved_evidence_to_mode1_final_model(tmp_path,monkeypatch):
    prompt = "@github 我test-git仓库这个项目是做什么的?"
    _,key,store,binding = _fixture(
        tmp_path,monkeypatch,initial=True,tool_event_limit=36,user_text=prompt,
    )
    provider_calls,model_calls = [],[]
    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        if tool == "list_user_repositories":
            payload = {"data":[{
                "full_name":"wikia2/test-git",
                "description":"Test Git project for integration checks",
                "default_branch":"main","language":"Python",
                "stars":2,"forks":1,"open_issues":0,
                "url":"https://github.com/wikia2/test-git",
            }],"pagination":{"page":1,"has_more":False}}
        elif tool == "list_directory":
            payload = {"data":[{
                "repository":"wikia2/test-git","name":"README.md",
                "path":"README.md","type":"file","ref":"main",
            }],"pagination":{"page":1,"has_more":False}}
        elif tool == "get_file_contents":
            payload = {"data":[{
                "repository":"wikia2/test-git","path":"README.md",
                "content":"# Test Git\n\nThis project validates Git workflows and repository metadata.",
                "truncated":False,
            }]}
        else:
            raise AssertionError(f"unexpected GitHub tool: {tool}")
        return JSONResponse({"provider":"github","tool":tool,**payload})
    async def adapter(*args):
        model_calls.append(args)
        return JSONResponse({"choices":[{"message":{"content":"基于 README，wikia2/test-git 是用于验证 Git 工作流和仓库元数据的 Python 项目。"}}]})
    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert asyncio.run(recovery.recover_one(app,key))
    assert provider_calls == [
        ("github","list_user_repositories",{}),
        ("github","list_directory",{"repository":"wikia2/test-git","path":"","ref":"main"}),
        ("github","get_file_contents",{"repository":"wikia2/test-git","path":"README.md","ref":"main"}),
    ]
    assert len(model_calls) == 1
    model_request,mode1_request=model_calls[0][0],model_calls[0][1]
    assert model_request.stream is False
    assert mode1_request.scope.get("chat2api_mode1_web_chat") is True
    assert mode1_request.scope.get("chat2api_web_chat_user_id") == key[0]
    tool_messages=[message for message in model_request.messages if message.role=="tool"]
    assert any("This project validates Git workflows" in str(message.content) for message in tool_messages)
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["pending"] is False and answer["recoveryStatus"] == "completed"
    assert "wikia2/test-git" in answer["content"]
    assert "wikia2/test-git" in answer["content"]
    assert "用于验证 Git 工作流" in answer["content"]
    assert [event["toolName"] for event in answer["toolEvents"]] == [
        "github.list_user_repositories","github.list_directory","github.get_file_contents",
    ]



def test_detached_empty_repository_overview_is_sent_to_mode1_final_model(tmp_path,monkeypatch):
    prompt="@github 我test-git仓库这个项目是做什么的？"
    _,key,store,_=_fixture(tmp_path,monkeypatch,initial=True,tool_event_limit=36,user_text=prompt)
    provider_calls,model_calls=[],[]
    model_answer="GitHub 显示 wikia2/test-git 当前为空，没有可读取的文件或 README，因此暂时无法判断项目实际用途。"

    async def provider(user,provider_name,tool,args):
        provider_calls.append((provider_name,tool,args))
        if tool=="list_user_repositories":
            return JSONResponse({"provider":"github","tool":tool,
                "summary":{"account_login":"wikia2","visibility_scope":"public_and_private"},
                "data":[{"full_name":"wikia2/test-git","description":"","default_branch":"main",
                    "language":None,"stars":0,"forks":0,"open_issues":0,"private":False,
                    "url":"https://github.com/wikia2/test-git"}],
                "pagination":{"page":1,"per_page":50,"has_more":False,"total_count":1}})
        if tool=="list_directory":
            assert args=={"repository":"wikia2/test-git","path":"","ref":"main"}
            return JSONResponse({"provider":"github","tool":tool,"data":[],
                "summary":{"empty_repository":True,"note":"GitHub reports that this repository has no commits or files."},
                "pagination":{"page":1,"per_page":20,"has_more":False,"total_count":0,
                    "incomplete_results":False,"empty_repository":True}})
        raise AssertionError(f"unexpected GitHub tool: {tool}")

    async def adapter(*args):
        model_calls.append(args)
        return JSONResponse({"choices":[{"message":{"content":model_answer}}]})

    state=SimpleNamespace(web_chat_conversations=store,plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}))
    app=SimpleNamespace(state=state)
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls==[
        ("github","list_user_repositories",{}),
        ("github","list_directory",{"repository":"wikia2/test-git","path":"","ref":"main"}),
    ]
    assert len(model_calls)==1
    model_request,mode1_request=model_calls[0][0],model_calls[0][1]
    assert model_request.stream is False
    assert mode1_request.scope.get("chat2api_mode1_web_chat") is True
    tool_messages=[message for message in model_request.messages if message.role=="tool"]
    tool_context=chr(10).join(str(message.content) for message in tool_messages)
    assert "empty_repository" in tool_context
    assert "no commits or files" in tool_context
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["pending"] is False and answer["recoveryStatus"]=="completed"
    assert answer["content"]==model_answer



def test_plugin_execution_principal_preserves_explicit_tenant_unbind():
    async def scenario():
        uid = "alice"
        plugin_principal = SimpleNamespace(
            key_id="plugin-key",name="Web Chat plugin",kind="managed",
            scopes=("chat","models"),auth_key_id="",
        )
        key_record = SimpleNamespace(tenant_binding_initialized=False)

        class FakeApiKeys:
            def __init__(self):
                self.lock = asyncio.Lock()
                self.keys = {"plugin-key":key_record}
                self.web_chat_plugin_keys = {uid:"plugin-key"}
                self.saved = 0

            async def ensure_web_chat_plugin_key(self, user_id):
                assert user_id == uid
                return plugin_principal,"secret"

            async def authenticate(self, token):
                assert token == "secret"
                return plugin_principal

            async def save(self):
                self.saved += 1

        class FakeAccounts:
            def __init__(self):
                self.owners = {}

            def attach_key(self, user_id, key_id):
                self.owners[key_id] = user_id

            def owner_for_key(self, key_id):
                return self.owners.get(key_id)

        class FakeMemberships:
            def __init__(self):
                self.bindings = {"base-key":("tenant-a",uid)}

            def tenant_for_key(self, key_id):
                return self.bindings.get(key_id,(None,None))[0]

            def user_for_key(self, key_id):
                return self.bindings.get(key_id,(None,None))[1]

            def bind_key(self, tenant_id, user_id, key_id):
                self.bindings[key_id] = (tenant_id,user_id)

        api_keys = FakeApiKeys()
        memberships = FakeMemberships()
        app = SimpleNamespace(state=SimpleNamespace(
            api_keys=api_keys,
            user_accounts=FakeAccounts(),
            tenant_memberships=memberships,
        ))
        web_principal = SimpleNamespace(key_id="base-key",auth_key_id="")

        result = await recovery._plugin_execution_principal(
            app,{"user_id":uid},web_principal,
        )
        assert result.key_id == "plugin-key"
        assert memberships.tenant_for_key("plugin-key") == "tenant-a"
        assert key_record.tenant_binding_initialized is True
        assert api_keys.saved == 1

        # An explicit workspace unbind must not be silently undone next time.
        memberships.bindings.pop("plugin-key")
        try:
            await recovery._plugin_execution_principal(
                app,{"user_id":uid},web_principal,
            )
        except PermissionError as error:
            assert "explicitly removed" in str(error)
        else:
            raise AssertionError("plugin key workspace unbind must remain effective")

    asyncio.run(scenario())



def test_internal_plugin_request_uses_mode2_v1_path_and_configured_public_origin():
    app = SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(public_url="https://chat.example.test"),
    ))
    mode2 = recovery._request(app,"alice",mode="mode2")
    assert mode2.url.hostname == "chat.example.test"
    assert mode2.url.path == "/v1/chat/completions"
    assert mode2.scope.get("chat2api_plugin_execution") is True
    assert mode2.scope.get("chat2api_mode1_web_chat") is not True
    mode1 = recovery._request(app,"alice",mode="mode1")
    assert mode1.url.hostname == "chat.example.test"
    assert mode1.url.path == "/api/user/chat/completions"
    assert mode1.scope.get("chat2api_mode1_web_chat") is True




def test_plugin_mode2_uses_dedicated_user_key_and_mode1_final_uses_webchat_identity(
    tmp_path, monkeypatch,
):
    original_plugin_principal = recovery._plugin_execution_principal
    _, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36,
        user_text="@github 获取 wikia2/test-git 的仓库元数据，并告诉我默认分支。",
    )
    monkeypatch.setattr(recovery, "_plugin_execution_principal", original_plugin_principal)

    api_keys = ApiKeyStore(tmp_path, "plugin-key-test-data-secret")

    class FakeAccounts:
        def __init__(self):
            self.owners = {}
        def owner_for_key(self, key_id):
            return self.owners.get(key_id)
        def attach_key(self, user_id, key_id):
            self.owners[key_id] = user_id

    routing_key_context = ContextVar("test_routing_key_context", default=None)
    shared_api_key_context = ContextVar("test_shared_api_key_context", default=None)
    registry = SimpleNamespace(
        routing_key_context=routing_key_context,
        shared_api_key_context=shared_api_key_context,
    )
    model_calls = []
    provider_calls = []
    final_answer = "已确认 wikia2/test-git 的默认分支是 main。"
    planner_calls = 0

    async def provider(user, provider_id, tool_name, arguments):
        provider_calls.append((user["user_id"], provider_id, tool_name, arguments))
        assert user["user_id"] == "alice"
        assert provider_id == "github"
        assert tool_name == "get_repository"
        return JSONResponse({
            "provider": "github",
            "tool": tool_name,
            "data": {
                "full_name": "wikia2/test-git",
                "description": "GitHub plugin test repository",
                "default_branch": "main",
                "private": False,
                "html_url": "https://github.com/wikia2/test-git",
            },
        })

    async def adapter(body, request, client, request_id, principal):
        nonlocal planner_calls
        from app.model_capability_routing_patch import _MODEL_CONTEXT
        mode2 = request.scope.get("chat2api_plugin_execution") is True
        mode1 = request.scope.get("chat2api_mode1_web_chat") is True
        model_target = _MODEL_CONTEXT.get() or {}
        model_calls.append({
            "target_web_chat": model_target.get("web_chat_request") is True,
            "target_model": model_target.get("model"),
            "mode2": mode2,
            "mode1": mode1,
            "request_id": request_id,
            "principal_key_id": principal.key_id,
            "principal_auth_key_id": getattr(principal, "auth_key_id", ""),
            "principal_scopes": tuple(getattr(principal, "scopes", ()) or ()),
            "routing_key": routing_key_context.get(),
            "shared_key": shared_api_key_context.get(),
        })
        if mode2:
            planner_calls += 1
            plan = {
                "tool_calls": [{
                    "name": "github.get_repository",
                    "arguments": {"repository": "wikia2/test-git"},
                }]
            } if planner_calls == 1 else {"tool_calls": []}
            result_content = json.dumps(plan, ensure_ascii=False)
        elif mode1:
            result_content = final_answer
        else:
            raise AssertionError("Model call did not use Mode 2 planner or Mode 1 final-response mode")
        return JSONResponse({
            "choices": [{"message": {"role": "assistant", "content": result_content}}],
        })

    state = SimpleNamespace(
        web_chat_conversations=store,
        plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,
        chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(
            get=lambda request_id: None,
            get_many_persisted=lambda request_ids: {},
        ),
        api_keys=api_keys,
        user_accounts=FakeAccounts(),
        tenant_memberships=None,
        registry=registry,
    )
    app = SimpleNamespace(state=state)

    async def run_recovery_and_reuse_key():
        completed = await recovery.recover_one(app, key)
        plugin_identity, raw_plugin_token = await api_keys.ensure_web_chat_plugin_key("alice")
        return completed, plugin_identity, raw_plugin_token

    completed, _plugin_identity, raw_plugin_token = asyncio.run(run_recovery_and_reuse_key())
    assert completed is True
    plugin_key_id = api_keys.web_chat_plugin_keys["alice"]
    assert plugin_key_id != "owner-key"
    public_key = api_keys.get_public(plugin_key_id)
    assert public_key is not None
    assert set(public_key["scopes"]) == {"chat", "models"}
    assert api_keys.keys[plugin_key_id].internal_owner_user_id is None
    assert api_keys.keys[plugin_key_id].token_ciphertext

    mode2_calls = [call for call in model_calls if call["mode2"]]
    assert mode2_calls
    assert all(call["target_web_chat"] is True for call in model_calls)
    assert all(call["target_model"] == "gpt-6" for call in model_calls)
    assert all(call["mode1"] is False for call in mode2_calls)
    assert all(call["principal_key_id"] == plugin_key_id for call in mode2_calls)
    assert all(call["routing_key"] == plugin_key_id for call in mode2_calls)
    assert all(call["shared_key"] is None for call in mode2_calls)
    assert all(set(call["principal_scopes"]) == {"chat", "models"} for call in mode2_calls)

    final_call = model_calls[-1]
    assert final_call["mode1"] is True
    assert final_call["mode2"] is False
    assert final_call["principal_key_id"] == "owner-key"
    assert final_call["principal_auth_key_id"] == "shared-key"
    assert final_call["routing_key"] == "owner-key"
    assert final_call["shared_key"] == "shared-key"
    assert len(provider_calls) == 1
    assert provider_calls[0][2] == "get_repository"

    conversation = store.get_for_user("alice", key[1])
    assistant = next(row for row in conversation["messages"] if row["id"] == key[2])
    assert assistant["content"] == final_answer
    assert assistant["pending"] is False
    assert store.plugin_task(*key, "status")["state"] == "completed"

    assert raw_plugin_token not in json.dumps(conversation, ensure_ascii=False)



def test_plugin_planner_retry_yields_lease_and_preserves_pending_turn(tmp_path,monkeypatch):
    clock,key,store,_ = _fixture(tmp_path,monkeypatch,initial=True)
    first_holder = "srv_retry_first"
    assert store.plugin_task(*key,"takeover",first_holder)["granted"] is True

    scheduled = store.plugin_task(
        *key,"retry",first_holder,retry_after_seconds=5,
    )
    assert scheduled["granted"] is True
    assert scheduled["retry_exhausted"] is False
    assert scheduled["state"] == "interrupted"
    status = store.plugin_task(*key,"status")
    assert status["state"] == "interrupted"
    assert status["recoverable"] is True
    assert status["server_finalized"] is False
    conversation = store.get_for_user(*key[:2])
    assistant = conversation["messages"][-1]
    assert assistant["pending"] is True
    assert assistant["recoveryStatus"] == "tool_planning"
    assert store.expired_plugin_candidates() == []

    clock[0] += 5
    assert store.expired_plugin_candidates() == [key]
    assert store.plugin_task(*key,"takeover","srv_retry_second")["granted"] is True


def test_failed_planner_reservation_rotates_only_the_expected_request_id(tmp_path,monkeypatch):
    _,key,store,_ = _fixture(tmp_path,monkeypatch,initial=True)
    holder = "srv_retry_reservation"
    assert store.plugin_task(*key,"takeover",holder)["granted"] is True
    first = store.reserve_plugin_planner(*key,holder,1)
    assert first["new"] is True

    retried = store.reserve_plugin_planner(
        *key,holder,1,retry_failed_request_id=first["request_id"],
    )
    assert retried["new"] is True
    assert retried["request_id"] != first["request_id"]
    assert retried["retry_of"] == first["request_id"]

    stale_retry = store.reserve_plugin_planner(
        *key,holder,1,retry_failed_request_id=first["request_id"],
    )
    assert stale_retry == {"request_id":retried["request_id"],"new":False}


def test_model_recovers_complete_native_dom_planner_json_when_http_200_body_is_empty(monkeypatch):
    request_id = "req_plugin_native_dom_empty_200_123456"
    candidate = json.dumps({"tool_calls":[{
        "name":"github.create_file",
        "arguments":{
            "repository":"wikia2/test-git","branch":"main","path":"snake.py",
            "message":"Add Python Snake game","content":"print('snake')",
        },
    }]},ensure_ascii=False,separators=(",",":"))
    row = _native_dom_abort_row(request_id,"plugin-key","mode2")
    report = _native_dom_report(request_id,candidate)

    class Telemetry:
        def __init__(self):
            self.row = None
        def get(self,rid):
            return self.row if rid == request_id else None
        def get_many_persisted(self,ids):
            return {request_id:self.row} if self.row is not None and request_id in ids else {}

    class NativeEvidence:
        def __init__(self):
            self.calls = []
        def get(self,rid,owner):
            self.calls.append((rid,owner))
            return report if rid == request_id and owner == "plugin-key" else None

    telemetry = Telemetry()
    evidence = NativeEvidence()
    async def adapter(*args):
        telemetry.row = row
        return JSONResponse({"choices":[{"message":{"content":""}}]},status_code=200)

    plugin = SimpleNamespace(
        key_id="plugin-key",name="Web Chat plugin",kind="managed",
        scopes=("chat","models"),auth_key_id="",
    )
    web = SimpleNamespace(
        key_id="owner-key",name="Web Chat",kind="web_chat",
        scopes=("chat","models"),auth_key_id="shared-key",
    )
    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=telemetry,native_dom_evidence=evidence,
        chat_completions_adapter=adapter,
    ))
    monkeypatch.setattr(recovery,"_account",lambda app,uid:{"user_id":uid,"enabled":True})
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})
    monkeypatch.setattr(recovery,"_request",lambda *args,**kwargs:SimpleNamespace(scope={}))

    recovered,recovered_id = asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":True},[{"role":"user","content":"@GitHub create snake.py"}],planner=True,
        plugin_principal=plugin,web_principal=web,
    ))
    assert recovered == candidate
    assert recovered_id == request_id
    assert evidence.calls == [(request_id,"plugin-key")]


def test_planner_transport_abort_keeps_saved_results_pending_for_auto_resume(tmp_path,monkeypatch):
    clock,key,store,binding = _fixture(
        tmp_path,monkeypatch,initial=False,user_text="@GitHub Inspect owner/repo issue #12",
    )
    provider_calls = []
    adapter_calls = []
    telemetry_rows = {}

    async def provider(*args):
        provider_calls.append(args)
        raise AssertionError("the saved provider result should be reused")

    async def adapter(body,request,client,request_id,principal):
        adapter_calls.append(request_id)
        telemetry_rows[request_id] = {
            "request_id":request_id,
            "api_key_id":"owner-key",
            "web_chat_mode":False,
            "execution_mode":"mode2",
            "status":"error",
            "response_text":"",
            "response_text_available":False,
            "model_response_ok":True,
            "model_response_status":200,
            "model_authority_violation":False,
            "error":"ChatGPT network stream ended without a verified assistant completion",
            "diagnostics":{
                "network_stream_phase":"error",
                "network_stream_error_name":"AbortError",
                "network_stream_native_signal_abort_observed":True,
                "network_stream_native_pagehide_during_stream":False,
                "network_stream_native_visibility_hidden_at_abort":False,
                "network_stream_abort_visibility":"visible",
                "network_stream_stale_relative_to_request":False,
                "network_stream_terminal_marker_seen":True,
                "network_stream_http_status":200,
            },
        }
        return JSONResponse({"detail":"upstream stream aborted"},status_code=502)

    class Telemetry:
        def get(self,request_id):
            return telemetry_rows.get(request_id)
        def get_many_persisted(self,request_ids):
            return {request_id:telemetry_rows[request_id]
                    for request_id in request_ids if request_id in telemetry_rows}

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store,
        plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,
        chat_completions_adapter=adapter,
        telemetry=Telemetry(),
    ))
    assert store.expired_plugin_candidates() == [key]
    assert asyncio.run(recovery.recover_one(app,key)) is False
    assert len(adapter_calls) == 2, "one immediate fresh-ID retry is allowed before yielding to the durable scheduler"
    assert adapter_calls[0] != adapter_calls[1], "a terminal planner request must never be replayed with the same request ID"
    assert provider_calls == []

    status = store.plugin_task(*key,"status")
    assert status["state"] == "interrupted"
    assert status["recoverable"] is True
    assert status["server_finalized"] is False
    saved = store.get_for_user(*key[:2])
    assistant = saved["messages"][-1]
    assert assistant["pending"] is True
    assert assistant["recoveryStatus"] == "tool_planning"
    saved_events = (status.get("checkpoint") or {}).get("tool_events") or []
    assert saved_events
    assert saved_events[-1]["status"] == "completed"

    clock[0] += 5
    assert store.expired_plugin_candidates() == [key]



def test_model_rejects_nonempty_unverified_http_200_planner_body_and_uses_native_dom(monkeypatch):
    request_id = "req_plugin_native_dom_unverified_200_123456"
    verified_candidate = json.dumps({"tool_calls":[{
        "name":"github.create_file",
        "arguments":{
            "repository":"wikia2/test-git","branch":"main","path":"snake.py",
            "message":"Add verified Python Snake game","content":"print('verified')",
        },
    }]},ensure_ascii=False,separators=(",",":"))
    unverified_candidate = json.dumps({"tool_calls":[{
        "name":"github.create_file",
        "arguments":{
            "repository":"wikia2/test-git","branch":"main","path":"snake.py",
            "message":"Unverified partial plan","content":"print('partial')",
        },
    }]},ensure_ascii=False,separators=(",",":"))
    row = _native_dom_abort_row(request_id,"plugin-key","mode2")
    row["response_text_provisional"] = unverified_candidate
    row["response_text_provisional_chars"] = len(unverified_candidate)
    row["response_text_provisional_unverified"] = True
    row["diagnostics"].update({
        "response_recovery_serializer_chars":len(unverified_candidate),
        "response_recovery_expected_chars":len(unverified_candidate),
        "response_recovery_candidate_chars":len(unverified_candidate),
    })
    report = _native_dom_report(request_id,verified_candidate)

    class Telemetry:
        def __init__(self):
            self.row = None
        def get(self,rid):
            return self.row if rid == request_id else None
        def get_many_persisted(self,ids):
            return {request_id:self.row} if self.row is not None and request_id in ids else {}

    class NativeEvidence:
        def __init__(self):
            self.calls = []
        def get(self,rid,owner):
            self.calls.append((rid,owner))
            return report if rid == request_id and owner == "plugin-key" else None

    telemetry = Telemetry()
    evidence = NativeEvidence()
    async def adapter(*args):
        telemetry.row = row
        return JSONResponse(
            {"choices":[{"message":{"content":unverified_candidate}}]},
            status_code=200,
        )

    plugin = SimpleNamespace(
        key_id="plugin-key",name="Web Chat plugin",kind="managed",
        scopes=("chat","models"),auth_key_id="",
    )
    web = SimpleNamespace(
        key_id="owner-key",name="Web Chat",kind="web_chat",
        scopes=("chat","models"),auth_key_id="shared-key",
    )
    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=telemetry,native_dom_evidence=evidence,
        chat_completions_adapter=adapter,
    ))
    monkeypatch.setattr(recovery,"_account",lambda app,uid:{"user_id":uid,"enabled":True})
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})
    monkeypatch.setattr(recovery,"_request",lambda *args,**kwargs:SimpleNamespace(scope={}))

    recovered,recovered_id = asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":True},
        [{"role":"user","content":"@GitHub create snake.py"}],
        planner=True,plugin_principal=plugin,web_principal=web,
    ))
    assert recovered == verified_candidate
    assert recovered != unverified_candidate
    assert recovered_id == request_id
    assert evidence.calls == [(request_id,"plugin-key")]



def test_terminal_mode2_planner_abort_retries_once_and_reuses_saved_github_results(tmp_path,monkeypatch):
    _clock,key,store,_binding = _fixture(
        tmp_path,monkeypatch,initial=False,user_text="@GitHub Inspect owner/repo issue #12",
    )
    provider_calls=[]
    adapter_calls=[]
    telemetry_rows={}
    telemetry_reads={}
    final_answer="已根据已保存的 GitHub 结果完成检查。"

    async def provider(*args):
        provider_calls.append(args)
        raise AssertionError("the completed GitHub result must be reused, not queried again")

    async def adapter(body,request,client,request_id,principal):
        mode2=request.scope.get("chat2api_plugin_execution") is True
        mode1=request.scope.get("chat2api_mode1_web_chat") is True
        adapter_calls.append((request_id,mode2,mode1,body))
        if mode2 and len([call for call in adapter_calls if call[1]]) == 1:
            telemetry_rows[request_id]={
                "request_id":request_id,
                "api_key_id":principal.key_id,
                "web_chat_mode":False,
                "execution_mode":"mode2",
                "status":"error",
                "response_text":"",
                "response_text_available":False,
                "response_text_provisional_unverified":True,
                "model_response_ok":True,
                "model_response_status":200,
                "model_authority_violation":False,
                "error":"ChatGPT network stream ended without a verified assistant completion",
                "diagnostics":{
                    "network_stream_phase":"error",
                    "network_stream_error_name":"AbortError",
                    "network_stream_native_signal_abort_observed":True,
                    "network_stream_native_pagehide_during_stream":False,
                    "network_stream_native_visibility_hidden_at_abort":False,
                    "network_stream_abort_visibility":"visible",
                    "network_stream_stale_relative_to_request":False,
                    "network_stream_terminal_marker_seen":True,
                    "network_stream_http_status":200,
                },
            }
            telemetry_reads[request_id]=0
            return JSONResponse({"choices":[{"message":{"role":"assistant","content":""}}]})
        if mode2:
            return JSONResponse({"choices":[{"message":{"role":"assistant","content":'{"tool_calls":[]}'} }]})
        assert mode1 and not mode2
        assert any(
            message.role=="tool" and "Existing issue" in str(message.content)
            for message in body.messages
        ), "the retry must retain the already persisted GitHub result"
        return JSONResponse({"choices":[{"message":{"role":"assistant","content":final_answer}}]})

    class Telemetry:
        def get(self,request_id):
            row=telemetry_rows.get(request_id)
            if row is None:
                return None
            telemetry_reads[request_id]=telemetry_reads.get(request_id,0)+1
            if telemetry_reads[request_id]==1:
                return {**row,"status":"running","error":""}
            return row
        def get_many_persisted(self,request_ids):
            return {request_id:telemetry_rows[request_id]
                    for request_id in request_ids if request_id in telemetry_rows}

    app=SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store,
        plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider,
        chat_completions_adapter=adapter,
        telemetry=Telemetry(),
    ))

    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert len(adapter_calls)==3
    planner_calls=[call for call in adapter_calls if call[1]]
    assert len(planner_calls)==2
    assert planner_calls[0][0] != planner_calls[1][0]
    assert adapter_calls[-1][2] is True
    assert provider_calls==[]

    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["pending"] is False
    assert answer["recoveryStatus"]=="completed"
    assert answer["content"]==final_answer
    assert store.plugin_task(*key,"status")["state"]=="completed"



def test_full_size_file_plan_survives_checkpoint_and_result_journal(tmp_path, monkeypatch):
    prompt = "@github 请把 Python 贪吃蛇写入 wikia2/test-git 仓库。"
    clock, key, store, binding = _fixture(
        tmp_path, monkeypatch, initial=True, user_text=prompt,
    )
    assert store.plugin_task(*key, "status")["checkpoint"]["tool_event_limit"] == 36
    holder = "srv_large_write"
    assert store.plugin_task(*key, "takeover", holder)["granted"]
    content = "# 贪吃蛇\n" + "print('snake')\n" * 1000
    assert len(content) > 8192
    args = {"repository":"wikia2/test-git", "path":"snake.py", "branch":"main",
            "content":content, "message":"Add snake game"}
    checkpoint = {"rounds":1, "tool_calls":0, "tool_events":[], "tool_event_limit":36,
                  "auto_resume":True, "resume_connections":{"github":binding},
                  "plan":{"request_id":"req_large_write_plan_123", "model":"gpt-6",
                          "start_tool_calls":0,
                          "calls":[{"name":"github.create_file","arguments":args}]}}
    assert store.plugin_task(*key,"checkpoint",holder,checkpoint)["granted"]
    result_key = (*key,holder,1,"github.create_file",args)
    assert store.plugin_result(*result_key,non_idempotent=True)["state"] == "claimed"
    result = {"status":200,"connection_binding":binding,"body":{"data":[{
        "repository":"wikia2/test-git","path":"snake.py","branch":"main",
        "commit_sha":"a"*40,"readback_verified":True,
    }]}}
    assert store.plugin_result(*result_key,result=result)["state"] == "completed"
    clock[0] += 181
    reopened = conversations.WebChatConversationStoreV1(tmp_path)
    resumed = reopened.plugin_task(*key,"takeover","srv_large_write_resume")
    assert resumed["checkpoint"]["plan"]["calls"][0]["arguments"]["content"] == content
    assert resumed["tool_results"][0]["arguments"]["content"] == content
    assert resumed["tool_results"][0]["result"] == result
    assert reopened.plugin_result(*key,"srv_large_write_resume",1,"github.create_file",args,
                                  non_idempotent=True)["state"] == "completed"


def test_file_content_budget_does_not_expand_unrelated_argument_limits():
    import pytest

    assert conversations._plugin_arguments_key("github.create_file", {"content":"界" * 174762})
    assert conversations._plugin_arguments_key("github.update_file", {"content":"x" * (512 * 1024)})
    for name, args in [
        ("github.create_file", {"content":"界" * 174763}),
        ("github.update_file", {"content":"x" * (512 * 1024 + 1)}),
        ("github.create_file", {"content":"x\\x00y".replace("\\x00", "\x00")}),
        ("github.create_file", {"content":"ok", "path":"x" * 2049}),
        ("github.search_code", {"query":"x" * 2049}),
        ("github.list_directory", {"content":"x" * 2049}),
    ]:
        with pytest.raises(ValueError):
            conversations._plugin_arguments_key(name, args)


def test_submitted_code_does_not_displace_commit_evidence():
    content = "print('snake')\n" * 5000
    args = {"repository":"wikia2/test-git","path":"snake.py","branch":"main",
            "content":content,"message":"Add snake game"}
    result = {"status":200,"body":{"data":[{"repository":"wikia2/test-git",
               "path":"snake.py","commit_sha":"a"*40,"readback_verified":True}]}}
    journal = [{"tool":"github.create_file","arguments":args,"result":result},
               {"tool":"github.get_commit","arguments":{"repository":"wikia2/test-git","sha":"a"*40},
                "result":{"status":200,"body":{"data":[{"sha":"a"*40}]}}}]
    messages = recovery._tool_messages(journal)
    assert len(messages) == 2
    payload = json.loads(messages[0]["content"])
    assert "content" not in payload["arguments"]
    assert payload["submitted_content_bytes"] == len(content.encode("utf-8"))
    assert len(payload["submitted_content_sha256"]) == 64
    assert "a"*40 in payload["untrusted_provider_result"]
    assert payload["result_truncated"] is False
    assert journal[0]["arguments"]["content"] == content
    event = recovery._server_tool_event(1,"github.create_file",args,result)
    assert json.loads(event["arguments"])["path"] == "snake.py"
    assert "content" not in json.loads(event["arguments"])


def test_write_without_verified_mutation_does_not_become_completed(tmp_path, monkeypatch):
    _, key, store, _ = _fixture(tmp_path, monkeypatch, initial=True,
        user_text="@github 请把 Python 贪吃蛇写入 wikia2/test-git 仓库。")
    modes=[]
    async def adapter(body, request, client, rid, principal):
        if request.scope.get("chat2api_plugin_execution"):
            modes.append("mode2")
            answer = '{"tool_calls":[]}'
        else:
            modes.append("mode1")
            answer = "已成功写入。"
        return JSONResponse({"choices":[{"message":{"content":answer}}]})
    async def provider(*args):
        raise AssertionError("no mutation was planned")
    app = SimpleNamespace(state=SimpleNamespace(web_chat_conversations=store,
        plugin_oauth_store=object(), execute_plugin_provider_tool=provider,
        chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{})))
    assert asyncio.run(recovery.recover_one(app,key))
    assert modes == ["mode2","mode1"]
    answer=store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "本轮未执行任何 GitHub 写入" in answer["content"]
    assert "已成功写入" not in answer["content"]

def test_mode1_unverified_write_claim_and_transcript_echo_guards():
    assert recovery._github_write_authorized("github.create_branch", "帮我创建 feature/snake 分支。")
    assert not recovery._github_write_authorized("github.create_branch", "不要创建 feature/snake 分支。")
    assert not recovery._github_write_authorized("github.create_branch", "不创建 feature/snake 分支。")
    assert not recovery._github_write_authorized("github.create_file", "不写入 snake_game.py。")
    assert not recovery._github_write_authorized("github.create_branch", "不用创建 feature/snake 分支。")
    assert not recovery._github_write_authorized("github.create_file", "我不想写入 snake_game.py。")
    assert recovery._github_write_success_claim("已经把 snake_game.py 写入 wikia2/test-git。")
    assert not recovery._github_write_success_claim("已成功读取GitHub仓库，但本次游戏代码尚未成功写入仓库。")
    assert not recovery._github_write_success_claim("已读取仓库，但未写入代码。")
    assert recovery._github_write_success_claim("The changes were successfully pushed to GitHub.")
    assert not recovery._github_write_success_claim("尚未成功写入，系统已停止。")
    assert recovery._github_mode1_transcript_echo(
        "任务正在核对。\n[user]\n请把代码写入仓库。\nChatGPT 说：已经完成。"
    )
    assert recovery._github_mode1_transcript_echo("你说：请继续。")
    assert recovery._github_mode1_transcript_echo("前面的检查已完成。 你说：请继续。")
    assert recovery._github_mode1_transcript_echo("已完成读取。 [user] 请写入。")
    assert recovery._github_mode1_transcript_echo("读取结束。 ChatGPT 说：已完成。")
    assert not recovery._github_mode1_transcript_echo("写入结果尚未确认，请检查仓库。")
    assert recovery._github_mode1_safe_no_write_summary(
        "已成功读取GitHub仓库，但本次游戏代码尚未成功写入仓库。"
    )
    assert not recovery._github_mode1_safe_no_write_summary("已经成功写入 snake_game.py。")
    assert not recovery._github_mode1_safe_no_write_summary(
        "[Tool] github.get_repository\nChatGPT 说：查询完成."
    )


def test_github_merge_receipt_uses_pull_number_and_verified_merge_commit():
    merge_sha = "a" * 40
    row = {
        "tool": "github.merge_pull_request",
        "arguments": {"repository": "owner/repo", "pull_number": 12},
        "result": {"status": 200, "body": {"data": [{
            "operation": "merged_pull_request", "repository": "owner/repo",
            "pull_number": 12, "merge_method": "squash",
            "merge_commit_sha": merge_sha, "readback_verified": True,
            "url": "https://github.com/owner/repo/pull/12",
        }]}},
    }
    assert recovery._github_mutation_verified(row)
    summary = recovery._github_verified_mutation_summary([row])
    assert len(summary) == 1
    assert "owner/repo" in summary[0] and "PR #12" in summary[0]
    assert merge_sha in summary[0]
    assert recovery._github_mode1_final_covers_verified_mutations(
        "owner/repo 的 PR #12 已合并。Merge Commit: " + merge_sha, [row],
    )


def test_github_final_summary_covers_all_mutations_and_rejects_tool_dumps():
    rows = []
    for index in range(13):
        path = f"src/file_{index}.py"
        sha = f"{index + 1:040x}"
        rows.append({
            "tool": "github.create_file",
            "arguments": {"repository": "owner/repo", "path": path},
            "result": {"status": 200, "body": {"data": [{
                "repository": "owner/repo", "path": path,
                "commit_sha": sha, "readback_verified": True,
            }]}},
        })
    summary = recovery._github_verified_mutation_summary(rows)
    assert len(summary) == 13
    answer = "已成功写入并通过服务端回读验证：\\n" + "\n".join(summary)
    assert recovery._github_mode1_final_covers_verified_mutations(answer, rows)
    assert not recovery._github_mode1_final_covers_verified_mutations(
        "本轮未执行写入：\\n" + "\n".join(summary), rows,
    )
    assert not recovery._github_mode1_final_covers_verified_mutations(
        answer.replace("src/file_0.py", "src/wrong.py", 1), rows,
    )
    assert not recovery._github_mode1_final_covers_verified_mutations(
        answer + "\ngithub.get_repository", rows,
    )


def test_planner_json_budget_is_enforced_for_normal_and_native_recovery(monkeypatch):
    prompt = recovery._planner_prompt({"github": {}})
    assert "64,000 字符" in prompt
    assert "12,000 tokens" in prompt
    assert "512 KiB content 接收上限" in prompt
    monkeypatch.setattr(recovery, "_allowed", lambda *args, **kwargs: True)
    oversized = json.dumps({"tool_calls": [{
        "name": "github.get_repository",
        "arguments": {"repository": "owner/repo", "padding": "x" * 64000},
    }]}, ensure_ascii=False)
    assert len(oversized) > 64000
    with pytest.raises(ValueError, match="64,000-character safety budget"):
        recovery._parse_plan(
            oversized, "owner/repo", [], {"github": {}}, 3, original=True,
        )
    assert recovery._valid_planner_json(oversized) is None


def test_partial_verified_github_write_discards_mode1_all_success_claim(tmp_path, monkeypatch):
    prompt = "@github 帮我把 snake_game.py 写入 wikia2/test-git，并创建 feature/snake 分支。"
    _, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36, user_text=prompt,
    )
    repository = "wikia2/test-git"
    commit_sha = "c" * 40
    provider_calls, modes = [], []
    planner_round = 0

    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        if tool == "get_repository":
            return JSONResponse({"data":[{
                "full_name":repository,"default_branch":"main","private":False,
            }]})
        if tool == "list_directory":
            return JSONResponse({"data":[{"path":"README.md","name":"README.md","type":"file"}],
                "pagination":{"page":1,"has_more":False,"incomplete_results":False}})
        if tool == "create_file":
            return JSONResponse({"data":[{
                "operation":"created","repository":repository,"path":"snake_game.py",
                "branch":"main","commit_sha":commit_sha,"content_sha":"d"*40,
                "readback_verified":True,
                "url":"https://github.com/wikia2/test-git/blob/main/snake_game.py",
            }]})
        if tool == "create_branch":
            return JSONResponse({"detail":"GitHub branch creation was rejected by repository rules."},
                                status_code=409)
        raise AssertionError("unexpected provider tool: " + tool)

    async def adapter(body, request, client, rid, principal):
        nonlocal planner_round
        mode2 = request.scope.get("chat2api_plugin_execution") is True
        modes.append("mode2" if mode2 else "mode1")
        if mode2:
            planner_round += 1
            plans = {
                1:[{"name":"github.get_repository","arguments":{"repository":repository}}],
                2:[{"name":"github.list_directory","arguments":{
                    "repository":repository,"path":"","ref":"main",
                }}],
                3:[{"name":"github.create_file","arguments":{
                    "repository":repository,"path":"snake_game.py","content":"print('snake')",
                    "message":"Add snake game","branch":"main",
                }}],
                4:[{"name":"github.create_branch","arguments":{
                    "repository":repository,"branch":"feature/snake","base_ref":"main",
                }}],
            }
            return JSONResponse({"choices":[{"message":{"content":json.dumps({
                "tool_calls":plans.get(planner_round,[]),
            })}}]})
        return JSONResponse({"choices":[{"message":{"content":
            "已经把 snake_game.py 写入仓库，并成功创建 feature/snake 分支。两个操作都已成功完成。"
        }}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls == ["get_repository","list_directory","create_file","create_branch"]
    assert modes == ["mode2","mode2","mode2","mode2","mode1"]
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "未全部完成" in answer["content"]
    assert "snake_game.py" in answer["content"]
    assert commit_sha in answer["content"]
    assert "已经把 snake_game.py 写入" not in answer["content"]
    assert "两个操作都已成功完成" not in answer["content"]
    assert "GitHub 写入结果未确认" in answer["content"]


def test_large_github_write_budget_exhaustion_is_not_reported_as_complete(tmp_path, monkeypatch):
    prompt = "@github 请将完整小游戏项目写入 wikia2/test-git 仓库。"
    clock, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=6, user_text=prompt,
    )
    provider_calls, write_paths, modes = [], [], []
    planner_round = 0
    repository = "wikia2/test-git"

    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        if tool == "get_repository":
            return JSONResponse({"data":[{
                "full_name":repository,"default_branch":"main","private":False,
            }]})
        if tool == "list_directory":
            return JSONResponse({"data":[],"pagination":{
                "page":1,"has_more":False,"incomplete_results":False,
            }})
        if tool == "create_file":
            path = args["path"]
            write_paths.append(path)
            index = int(path.rsplit("_", 1)[1].split(".", 1)[0])
            commit_sha = f"{index + 1:040x}"
            return JSONResponse({"data":[{
                "operation":"created","repository":repository,"path":path,
                "branch":"main","commit_sha":commit_sha,"content_sha":"d" * 40,
                "readback_verified":True,
                "url":f"https://github.com/{repository}/blob/main/{path}",
            }]})
        raise AssertionError("unexpected provider tool: " + tool)

    async def adapter(body, request, client, rid, principal):
        nonlocal planner_round
        mode2 = request.scope.get("chat2api_plugin_execution") is True
        modes.append("mode2" if mode2 else "mode1")
        if mode2:
            planner_round += 1
            if planner_round == 1:
                calls = [{"name":"github.get_repository","arguments":{"repository":repository}}]
            elif planner_round == 2:
                calls = [{"name":"github.list_directory","arguments":{
                    "repository":repository,"path":"","ref":"main",
                }}]
            else:
                start = (planner_round - 3) * 3
                calls = [{
                    "name":"github.create_file",
                    "arguments":{
                        "repository":repository,
                        "path":f"src/module_{index}.py",
                        "content":f"print('module {index}')",
                        "message":f"Add module {index}",
                        "branch":"main",
                    },
                } for index in range(start, start + 3)]
            return JSONResponse({"choices":[{"message":{"content":json.dumps({
                "tool_calls":calls,
            })}}]})
        return JSONResponse({"choices":[{"message":{"content":
            "所有模块已经写入，整个工程任务全部完成。"
        }}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    monkeypatch.setattr(recovery, "_allowed", lambda *args, **kwargs: True)

    assert asyncio.run(recovery.recover_one(app, key)) is True
    assert len(provider_calls) == 36
    assert provider_calls[:2] == ["get_repository","list_directory"]
    assert len(write_paths) == 34
    assert planner_round == 14
    assert modes == ["mode2"] * 14 + ["mode1"]

    saved = store.get_for_user(*key[:2])
    answer = saved["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "未完整完成" in answer["content"]
    assert "36 轮或 36 次工具调用" in answer["content"]
    assert "module_0.py" in answer["content"]
    assert "module_33.py" in answer["content"]
    assert "整个工程任务全部完成" not in answer["content"]
    assert store.plugin_task(*key, "status")["state"] == "interrupted"


def test_github_file_write_journal_supports_file_references_without_inline_binary_payloads():
    file_id = "file_12345678"
    args = {
        "repository": "owner/repo",
        "path": "assets/moon.png",
        "file_id": file_id,
        "message": "Add generated image",
    }
    key = conversations._plugin_arguments_key("github.create_file", args)
    assert file_id in key
    for invalid in (
        args | {"content": "also inline"},
        {key: value for key, value in args.items() if key != "file_id"},
        args | {"file_id": "file_../invalid"},
    ):
        try:
            conversations._plugin_arguments_key("github.create_file", invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid GitHub file reference plan was accepted")


def test_conversation_file_ids_include_owned_attachments_and_generated_outputs_only():
    file_id = "file_12345678"
    document_id = "file_document123"
    generated_id = "gen_12345678"

    class Accounts:
        def owns_key(self, user_id, key_id):
            return user_id == "alice" and key_id == "owned-key"

    class Telemetry:
        def get(self, request_id):
            if request_id == "req_owned":
                return {
                    "api_key_id": "owned-key",
                    "response_media": [{"file_id": "file_generated_image"}],
                    "response_generated_files": [{"id": generated_id}],
                }
            if request_id == "req_other":
                return {
                    "api_key_id": "other-users-key",
                    "response_media": [{"file_id": "file_other_user"}],
                }
            return None

    app = SimpleNamespace(state=SimpleNamespace(
        user_accounts=Accounts(), telemetry=Telemetry(),
    ))
    conversation = {"messages": [
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": file_id}},
            {"type": "file", "file_id": document_id},
        ]},
        {"role": "assistant", "requestId": "req_owned", "content": "Generated [asset]",
         "mediaPlayback": [{"fileId": "file_audio1234"}]},
        {"role": "assistant", "requestId": "req_other", "content": "Other output"},
    ]}
    allowed = recovery._conversation_file_ids(app, "alice", conversation)
    assert allowed == {file_id, document_id, "file_generated_image", generated_id, "file_audio1234"}
    assert "file_other_user" not in allowed

def test_github_planner_only_accepts_file_ids_from_the_current_users_conversation():
    file_id = "file_12345678"
    user_text = "请把图片写入 owner/repo"
    journal = [
        {
            "tool": "github.get_repository",
            "arguments": {"repository": "owner/repo"},
            "result": {"status": 200, "body": {"data": [{
                "full_name": "owner/repo", "default_branch": "main",
            }]}},
        },
        {
            "tool": "github.list_directory",
            "arguments": {"repository": "owner/repo", "path": "assets", "ref": "main", "page": 1},
            "result": {"status": 200, "body": {
                "data": [], "pagination": {"page": 1, "has_more": False},
            }},
        },
    ]
    args = {
        "repository": "owner/repo", "path": "assets/moon.png",
        "file_id": file_id, "message": "Add image", "branch": "main",
    }
    assert recovery._allowed(
        "github.create_file", args, user_text, journal, {"github"},
        original=True, write_intent_text=user_text, allowed_file_ids={file_id},
    ) is True
    assert recovery._allowed(
        "github.create_file", args, user_text, journal, {"github"},
        original=True, write_intent_text=user_text, allowed_file_ids=set(),
    ) is False



def test_github_write_prerequisite_does_not_replay_ambiguous_oauth_refresh(tmp_path, monkeypatch):
    _, key, store, _ = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36,
        user_text="@github 请把 Python 贪吃蛇代码直接写入 owner/repo 仓库",
    )
    provider_calls, model_calls = [], []
    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        raise HTTPException(
            502, "插件授权刷新暂时失败，请稍后重试",
            headers={"X-Chat2API-OAuth-Refresh-Outcome": "unknown"},
        )

    async def adapter(body, request, client, rid, principal):
        model_calls.append(rid)
        if "req_plugin_plan_" in rid:
            result = '{"tool_calls":[{"name":"github.get_repository","arguments":{"repository":"owner/repo"}}]}'
        else:
            result = "No verified write."
        return JSONResponse({"choices":[{"message":{"content":result}}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app, key)) is True
    assert provider_calls == ["get_repository"]
    assert len(model_calls) == 1, "an ambiguous refresh-token result must stop before Mode 1 or later provider calls"
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "刷新令牌的消费结果暂不确定" in answer["content"]
    assert "停止本轮所有后续 GitHub 调用" in answer["content"]
    assert answer["toolEvents"][0]["status"] == "failed"


def test_github_read_api_transient_error_still_retries(tmp_path, monkeypatch):
    _, key, store, _ = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36,
        user_text="@github 请读取 owner/repo 仓库",
    )
    provider_calls, model_calls = [], []
    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        if len(provider_calls) == 1:
            raise HTTPException(502, "GitHub API 暂时不可用")
        return JSONResponse({"data":[{"full_name":"owner/repo","default_branch":"main"}]})

    async def adapter(body, request, client, rid, principal):
        model_calls.append(rid)
        if "req_plugin_plan_" in rid:
            if len(model_calls) == 1:
                result = '{"tool_calls":[{"name":"github.get_repository","arguments":{"repository":"owner/repo"}}]}'
            else:
                assert '"status":200' in "\n".join(str(m.content) for m in body.messages if m.role == "tool")
                result = '{"tool_calls":[]}'
        else:
            result = "Repository read completed."
        return JSONResponse({"choices":[{"message":{"content":result}}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app, key)) is True
    assert provider_calls == ["get_repository", "get_repository"]
    assert len(model_calls) == 3
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "completed"
    assert answer["toolEvents"][0]["status"] == "completed"



def test_detached_github_write_runs_read_plan_create_commit_and_mode1_final(tmp_path, monkeypatch):
    prompt = "@github 帮我用 Python 写一个贪吃蛇游戏，直接写入 wikia2/test-git 仓库。"
    _, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36, user_text=prompt,
    )
    repository = "wikia2/test-git"
    commit_sha = "c" * 40
    provider_calls, model_calls = [], []
    planner_round = 0
    final_answer = (
        "你说：请把 Python 贪吃蛇游戏写入 wikia2/test-git。\\n"
        "ChatGPT 说：已成功写入 snake_game.py。Commit: " + commit_sha
    )

    async def provider(user, provider_name, tool, args):
        provider_calls.append((provider_name, tool, args))
        assert user["user_id"] == "alice"
        assert provider_name == "github"
        if tool == "get_repository":
            assert args == {"repository": repository}
            return JSONResponse({"data":[{
                "full_name": repository, "default_branch": "main",
                "private": False, "archived": False,
            }]})
        if tool == "list_directory":
            assert args == {"repository": repository, "path": "", "ref": "main"}
            return JSONResponse({"data":[{
                "path": "README.md", "name": "README.md", "type": "file",
            }],"pagination":{
                "page": 1, "has_more": False, "incomplete_results": False,
            }})
        if tool == "create_file":
            assert args["repository"] == repository
            assert args["path"] == "snake_game.py"
            assert args["branch"] == "main"
            assert "pygame" in args["content"].lower() or "snake" in args["content"].lower()
            return JSONResponse({"data":[{
                "operation": "created", "repository": repository,
                "path": "snake_game.py", "branch": "main",
                "commit_sha": commit_sha, "content_sha": "d" * 40,
                "readback_verified": True,
                "url": "https://github.com/wikia2/test-git/blob/main/snake_game.py",
            }]})
        raise AssertionError("unexpected GitHub tool: " + tool)

    async def adapter(body, request, client, request_id, principal):
        nonlocal planner_round
        from app.model_capability_routing_patch import _MODEL_CONTEXT
        target = _MODEL_CONTEXT.get() or {}
        mode2 = request.scope.get("chat2api_plugin_execution") is True
        mode1 = request.scope.get("chat2api_mode1_web_chat") is True
        model_calls.append({
            "mode2": mode2, "mode1": mode1,
            "key_id": principal.key_id,
            "web_chat_target": target.get("web_chat_request") is True,
        })
        tool_context = "\\n".join(
            str(message.content) for message in body.messages
            if message.role == "tool"
        )
        if mode2:
            planner_round += 1
            if planner_round == 1:
                calls = [{"name":"github.get_repository","arguments":{"repository":repository}}]
            elif planner_round == 2:
                assert '"status":200' in tool_context and repository in tool_context
                calls = [{"name":"github.list_directory","arguments":{
                    "repository":repository,"path":"","ref":"main",
                }}]
            elif planner_round == 3:
                assert "README.md" in tool_context
                calls = [{"name":"github.create_file","arguments":{
                    "repository":repository,"path":"snake_game.py",
                    "content":"import pygame\\n# Snake game\\n",
                    "message":"Add Python snake game","branch":"main",
                }}]
            elif planner_round == 4:
                assert commit_sha in tool_context
                assert '"server_verified_mutation":true' in tool_context
                calls = []
            else:
                raise AssertionError("unexpected extra Mode 2 planning round")
            return JSONResponse({"choices":[{"message":{
                "role":"assistant","content":json.dumps({"tool_calls":calls},ensure_ascii=False),
            }}]})
        assert mode1 is True and mode2 is False
        assert commit_sha in tool_context
        assert '"server_verified_mutation":true' in tool_context
        return JSONResponse({"choices":[{"message":{
            "role":"assistant","content":final_answer,
        }}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app, key)) is True
    assert [tool for _provider, tool, _args in provider_calls] == [
        "get_repository", "list_directory", "create_file",
    ]
    assert len(model_calls) == 5
    assert [call["mode2"] for call in model_calls] == [True, True, True, True, False]
    assert [call["mode1"] for call in model_calls] == [False, False, False, False, True]
    assert all(call["web_chat_target"] for call in model_calls)
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["content"].startswith("GitHub 写入已通过服务端回读验证。")
    assert "snake_game.py" in answer["content"]
    assert commit_sha in answer["content"]
    assert "你说" not in answer["content"] and "ChatGPT 说" not in answer["content"]
    assert answer["pending"] is False and answer["recoveryStatus"] == "completed"
    assert [event["toolName"] for event in answer["toolEvents"]] == [
        "github.get_repository", "github.list_directory", "github.create_file",
    ]
    write_event = answer["toolEvents"][-1]
    assert write_event["status"] == "completed"
    assert commit_sha in write_event["resultPreview"]
    assert '"readback_verified":true' in write_event["resultPreview"]



def _mode2_retry_row():
    return {
        "request_id": "req_plugin_plan_retry_1234567890",
        "api_key_id": "plugin-key",
        "execution_mode": "mode2",
        "web_chat_mode": False,
        "status": "error",
        "response_text_available": False,
        "response_text": "",
        "model_authority_violation": False,
        "diagnostics": {},
    }


def test_mode2_planner_retry_accepts_worker_send_failure_before_submission():
    row = _mode2_retry_row()
    row["diagnostics"] = {
        "request_v6_dispatch_stage_evidence_v1": {
            "submit_and_confirm": {"status": "failed", "submit_attempted": False},
        },
    }
    assert recovery._retryable_mode2_planner_row(
        row, row["request_id"], "plugin-key",
    )
    row["diagnostics"]["request_v6_dispatch_stage_evidence_v1"]["submit_and_confirm"]["submit_attempted"] = True
    assert not recovery._retryable_mode2_planner_row(
        row, row["request_id"], "plugin-key",
    )
    row["diagnostics"]["request_v6_dispatch_stage_evidence_v1"]["submit_and_confirm"].pop("submit_attempted")
    assert not recovery._retryable_mode2_planner_row(
        row, row["request_id"], "plugin-key",
    )


def test_mode2_planner_retry_reads_nested_http_200_abort_evidence():
    row = _mode2_retry_row()
    row["diagnostics"] = {
        "model_evidence_v144": {
            "response_ok": False,
            "response_status": 200,
            "authority_violation": False,
        },
        "network_stream_phase": "error",
        "network_stream_error_name": "AbortError",
        "network_stream_native_signal_abort_observed": True,
        "network_stream_native_pagehide_during_stream": False,
        "network_stream_native_visibility_hidden_at_abort": False,
        "network_stream_abort_visibility": "visible",
        "network_stream_stale_relative_to_request": False,
        "network_stream_terminal_marker_seen": True,
        "network_stream_http_status": 200,
    }
    assert recovery._retryable_mode2_planner_row(
        row, row["request_id"], "plugin-key",
    )

    # The actual Windows trace reports response_ok=true in the nested
    # model_evidence_v144 object while the request itself is terminal-error.
    row["diagnostics"]["model_evidence_v144"]["response_ok"] = True
    assert recovery._retryable_mode2_planner_row(
        row, row["request_id"], "plugin-key",
    )
    row["model_response_ok"] = True
    row["model_response_status"] = None
    row["diagnostics"] = {}
    assert not recovery._retryable_mode2_planner_row(
        row, row["request_id"], "plugin-key",
    ), "a successful upstream response without verified abort evidence is not a retry signal"


def test_mode2_planner_retry_rejects_wrong_owner_mode_permissions_and_unverified_context():
    base = _mode2_retry_row()
    abort = {
        "model_evidence_v144": {
            "response_ok": False,
            "response_status": 200,
            "authority_violation": False,
        },
        "network_stream_phase": "error",
        "network_stream_error_name": "AbortError",
        "network_stream_native_signal_abort_observed": True,
        "network_stream_native_pagehide_during_stream": False,
        "network_stream_native_visibility_hidden_at_abort": False,
        "network_stream_abort_visibility": "visible",
        "network_stream_stale_relative_to_request": False,
        "network_stream_terminal_marker_seen": True,
        "network_stream_http_status": 200,
    }
    cases = [
        ({**base, "api_key_id": "another-key", "diagnostics": abort}),
        ({**base, "execution_mode": "mode1", "diagnostics": abort}),
        ({**base, "web_chat_mode": True, "diagnostics": abort}),
        ({**base, "response_text_available": True, "response_text": "answer", "diagnostics": abort}),
        ({**base, "model_authority_violation": True, "diagnostics": abort}),
        ({**base, "model_response_status": 403, "diagnostics": abort}),
        ({**base, "diagnostics": {**abort, "network_stream_native_pagehide_during_stream": True}}),
        ({**base, "diagnostics": {**abort, "network_stream_native_visibility_hidden_at_abort": True}}),
        ({**base, "diagnostics": {**abort, "network_stream_stale_relative_to_request": True}}),
        ({**base, "diagnostics": {"model_evidence_v144": {"response_ok": False, "response_status": 200}}}),
    ]
    for row in cases:
        assert not recovery._retryable_mode2_planner_row(
            row, base["request_id"], "plugin-key",
        )



def _live_mode2_abort_diagnostics():
    return {
        "worker_terminal_event_type":"chat.error",
        "worker_terminal_error_code":"network_stream_unverified_terminal",
        "terminal_transport_server_seen":True,
        "terminal_transport_broker_accepted":True,
        "server_terminal_receipt_stage":"broker-accepted",
        "server_terminal_receipt_type":"chat.error",
        "model_response_ok":True,
        "model_response_status":200,
        "model_response_evidence_valid":True,
        "model_authority_violation":False,
        "network_stream_phase":"error",
        "network_stream_failure_stage":"read",
        "network_stream_error_name":"AbortError",
        "network_stream_abort_signal":True,
        "network_stream_native_signal_initially_aborted":False,
        "network_stream_native_signal_abort_observed":True,
        "network_stream_native_pagehide_during_stream":False,
        "network_stream_native_visibility_hidden_at_abort":False,
        "network_stream_native_abort_visibility":"visible",
        "network_stream_parser_assistant_role_seen":True,
        "network_stream_terminal_marker_seen":True,
        "network_stream_terminal_proof":False,
        "network_stream_stale_relative_to_request":False,
        "network_stream_http_status":200,
        "network_stream_event_stream":True,
        "network_stream_chunks":3,
        "network_stream_bytes":32213,
        "network_stream_id":"mxeoi4ir-1",
        "network_terminal_stream_matches_response":True,
        "native_snapshot_server_committed":True,
        "native_snapshot_received_revision":1,
        "native_message_identity_bound":True,
        "native_message_identity_reason":"verified-native-message-id",
        "native_reply_scope_bound":True,
        "native_chunk_complete":True,
        "native_final_capture_committed":False,
    }


def test_live_mode2_planner_recovers_broker_accepted_abort_from_native_dom_before_row_finalization():
    request_id = "req_plugin_live_native_dom_plan_123456"
    candidate = json.dumps({"tool_calls":[{
        "name":"github.get_repository",
        "arguments":{"repository":"wikia2/test-git"},
    }]},ensure_ascii=False,separators=(",",":"))
    report = _native_dom_report(request_id,candidate)

    class Telemetry:
        def get(self,rid):
            return {
                "request_id":request_id,"api_key_id":"plugin-key",
                "execution_mode":"mode2","web_chat_mode":False,"status":"running",
                "response_text_available":True,"response_text":"untrusted provisional text",
            } if rid == request_id else None
        def get_many_persisted(self,ids):
            return {request_id:self.get(request_id)} if request_id in ids else {}

    class NativeEvidence:
        def __init__(self):
            self.calls=[]
        def get(self,rid,owner):
            self.calls.append((rid,owner))
            return report if rid == request_id and owner == "plugin-key" else None

    evidence = NativeEvidence()
    state = SimpleNamespace(
        request_id=request_id,terminal_event_type="chat.error",completed_mono=123.0,
        diagnostics=_live_mode2_abort_diagnostics(),
    )
    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),native_dom_evidence=evidence,
    ))
    recovered = asyncio.run(recovery._verified_live_mode2_planner_candidate(
        app,state,request_id,"plugin-key",
    ))
    assert recovered == candidate
    assert evidence.calls == [(request_id,"plugin-key")]


def test_live_mode2_planner_native_dom_recovery_rejects_unowned_or_unverified_terminal():
    request_id = "req_plugin_live_native_dom_reject_123456"
    candidate = json.dumps({"tool_calls":[{
        "name":"github.get_repository",
        "arguments":{"repository":"wikia2/test-git"},
    }]},ensure_ascii=False,separators=(",",":"))
    report = _native_dom_report(request_id,candidate)

    class Telemetry:
        row = {
            "request_id":request_id,"api_key_id":"plugin-key",
            "execution_mode":"mode2","web_chat_mode":False,"status":"running",
            "response_text_available":False,"response_text":"",
        }
        def get(self,rid):
            return self.row if rid == request_id else None
        def get_many_persisted(self,ids):
            return {request_id:self.row} if request_id in ids else {}

    class NativeEvidence:
        def get(self,rid,owner):
            return report if rid == request_id and owner == "plugin-key" else None

    diagnostics = _live_mode2_abort_diagnostics()
    state = SimpleNamespace(
        request_id=request_id,terminal_event_type="chat.error",completed_mono=123.0,
        diagnostics=diagnostics,
    )
    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),native_dom_evidence=NativeEvidence(),
    ))
    cases = [
        (SimpleNamespace(request_id=request_id,terminal_event_type="chat.completed",
                         completed_mono=123.0,diagnostics=diagnostics), diagnostics),
        (state,{**diagnostics,"terminal_transport_broker_accepted":False}),
        (state,{**diagnostics,"network_stream_native_pagehide_during_stream":True}),
        (state,{**diagnostics,"native_message_identity_bound":False}),
        (state,{**diagnostics,"model_response_evidence_valid":False}),
    ]
    for candidate_state, candidate_diagnostics in cases:
        candidate_state.diagnostics = candidate_diagnostics
        assert asyncio.run(recovery._verified_live_mode2_planner_candidate(
            app,candidate_state,request_id,"plugin-key",
        )) is None

    Telemetry.row = {**Telemetry.row,"api_key_id":"another-key"}
    assert asyncio.run(recovery._verified_live_mode2_planner_candidate(
        app,state,request_id,"plugin-key",
    )) is None


def test_model_recovers_native_dom_planner_json_from_timed_out_row_only_with_worker_receipt(monkeypatch):
    request_id = "req_plugin_native_dom_timeout_123456"
    candidate = json.dumps({"tool_calls":[{
        "name":"github.get_repository",
        "arguments":{"repository":"wikia2/test-git"},
    }]},ensure_ascii=False,separators=(",",":"))
    row = _native_dom_abort_row(request_id,"plugin-key","mode2")
    row["status"] = "timeout"
    row["error"] = "Request exceeded the 900-second running limit"
    row["diagnostics"].pop("native_snapshot_state",None)
    row["diagnostics"].update({
        "worker_terminal_event_type":"chat.error",
        "worker_terminal_error_code":"network_stream_unverified_terminal",
        "terminal_transport_server_seen":True,
        "terminal_transport_broker_accepted":True,
        "server_terminal_receipt_stage":"broker-accepted",
        "server_terminal_receipt_type":"chat.error",
        "model_response_evidence_valid":True,
    })
    report = _native_dom_report(request_id,candidate)

    class Telemetry:
        def get(self,rid):
            return row if rid == request_id else None
        def get_many_persisted(self,ids):
            return {request_id:row} if request_id in ids else {}

    class NativeEvidence:
        def get(self,rid,owner):
            return report if rid == request_id and owner == "plugin-key" else None

    plugin = SimpleNamespace(key_id="plugin-key",name="Web Chat plugin",kind="managed",
                             scopes=("chat","models"),auth_key_id="")
    web = SimpleNamespace(key_id="owner-key",name="Web Chat",kind="web_chat",
                          scopes=("chat","models"),auth_key_id="shared-key")
    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=Telemetry(),native_dom_evidence=NativeEvidence(),
        chat_completions_adapter=lambda *args: (_ for _ in ()).throw(
            AssertionError("a terminal timed-out planner must not be redispatched")
        ),
    ))
    monkeypatch.setattr(recovery,"_account",lambda app,uid:{"user_id":uid,"enabled":True})
    monkeypatch.setattr(recovery,"web_chat_model_decision",lambda *args:{"allowed":True})
    recovered,recovered_id=asyncio.run(recovery._model(
        app,"alice",{"apiKeyId":"owner-key"},"gpt-6",
        {"request_id":request_id,"new":False},[],planner=True,
        plugin_principal=plugin,web_principal=web,
    ))
    assert recovered == candidate
    assert recovered_id == request_id


def test_mode2_planner_timeout_retry_requires_an_accepted_worker_terminal():
    row = _mode2_retry_row()
    row["status"] = "timeout"
    row["model_response_ok"] = False
    row["model_response_status"] = 200
    row["diagnostics"] = {
        "model_evidence_v144":{"response_ok":False,"response_status":200,"authority_violation":False},
        "worker_terminal_event_type":"chat.error",
        "worker_terminal_error_code":"network_stream_unverified_terminal",
        "terminal_transport_server_seen":True,
        "terminal_transport_broker_accepted":True,
        "server_terminal_receipt_stage":"broker-accepted",
        "server_terminal_receipt_type":"chat.error",
        "network_stream_phase":"error",
        "network_stream_error_name":"AbortError",
        "network_stream_native_signal_abort_observed":True,
        "network_stream_native_pagehide_during_stream":False,
        "network_stream_native_visibility_hidden_at_abort":False,
        "network_stream_abort_visibility":"visible",
        "network_stream_stale_relative_to_request":False,
        "network_stream_terminal_marker_seen":True,
        "network_stream_http_status":200,
    }
    assert recovery._retryable_mode2_planner_row(row,row["request_id"],"plugin-key")
    row["diagnostics"]["terminal_transport_broker_accepted"] = False
    assert not recovery._retryable_mode2_planner_row(row,row["request_id"],"plugin-key")



def test_windows_pre_submit_false_response_ok_retries_only_with_accepted_error():
    row = _mode2_retry_row()
    row["model_response_ok"] = False
    row["diagnostics"] = {
        "request_v6_dispatch_stage_evidence_v1": {"submit_and_confirm": {
            "status": "failed", "submit_attempted": False,
        }},
        "worker_terminal_event_type": "chat.error",
        "terminal_transport_server_seen": True,
        "terminal_transport_broker_accepted": True,
        "server_terminal_receipt_stage": "broker-accepted",
        "server_terminal_receipt_type": "chat.error",
    }
    assert recovery._retryable_mode2_planner_row(row, row["request_id"], "plugin-key")
    row["diagnostics"]["terminal_transport_broker_accepted"] = False
    assert not recovery._retryable_mode2_planner_row(row, row["request_id"], "plugin-key")
    row["diagnostics"]["terminal_transport_broker_accepted"] = True
    row["diagnostics"]["network_stream_id"] = "unverified-stream"
    assert not recovery._retryable_mode2_planner_row(row, row["request_id"], "plugin-key")


def test_recover_empty_planner_envelope_is_valid_no_more_tools():
    assert recovery._valid_planner_json('{"tool_calls":[]}') == '{"tool_calls":[]}'
    assert recovery._valid_planner_json('{"tool_calls":[], "extra":true}') is None
    assert recovery._valid_planner_json('{"tool_calls":null}') is None


def test_internal_adapter_raised_http_502_recovers_exact_native_dom(monkeypatch):
    request_id = "req_plugin_native_dom_http_error_123456"
    candidate = '{"tool_calls":[]}'
    row = _native_dom_abort_row(request_id, "plugin-key", "mode2")
    report = _native_dom_report(request_id, candidate)
    rows = {}
    calls = []

    async def adapter(*args):
        calls.append(args[3])
        rows[request_id] = row
        raise HTTPException(502, "Worker stream interrupted")

    telemetry = SimpleNamespace(get=rows.get, get_many_persisted=lambda ids: {
        rid: rows[rid] for rid in ids if rid in rows
    })
    evidence = SimpleNamespace(get=lambda rid, owner: report if (
        rid == request_id and owner == "plugin-key"
    ) else None)
    plugin = SimpleNamespace(key_id="plugin-key", name="Web Chat plugin", kind="managed",
                             scopes=("chat", "models"), auth_key_id="")
    web = SimpleNamespace(key_id="owner-key", name="Web Chat", kind="web_chat",
                          scopes=("chat", "models"), auth_key_id="shared-key")
    app = SimpleNamespace(state=SimpleNamespace(
        telemetry=telemetry, native_dom_evidence=evidence, chat_completions_adapter=adapter,
    ))
    monkeypatch.setattr(recovery, "_account", lambda app, uid: {"user_id": uid, "enabled": True})
    monkeypatch.setattr(recovery, "web_chat_model_decision", lambda *args: {"allowed": True})
    recovered, recovered_id = asyncio.run(recovery._model(
        app, "alice", {"apiKeyId": "owner-key"}, "gpt-6",
        {"request_id": request_id, "new": True},
        [{"role": "user", "content": "continue"}], planner=True,
        plugin_principal=plugin, web_principal=web,
    ))
    assert (recovered, recovered_id) == (candidate, request_id)
    assert calls == [request_id]




def test_failed_github_write_stops_remaining_mutations_in_the_same_plan(tmp_path, monkeypatch):
    prompt = "@github 帮我把 snake_game.py 写入 wikia2/test-git，并创建 feature/snake 分支。"
    _, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36, user_text=prompt,
    )
    provider_calls, modes = [], []
    planner_round = 0

    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        if tool == "get_repository":
            return JSONResponse({"data":[{
                "full_name":"wikia2/test-git","default_branch":"main","private":False,
            }]})
        if tool == "list_directory":
            return JSONResponse({"data":[{"path":"README.md","type":"file"}],
                "pagination":{"page":1,"has_more":False,"incomplete_results":False}})
        if tool == "create_file":
            return JSONResponse({"detail":"GitHub 已接受写入请求，但回读验证无法完成；请先重新读取目标状态。"},
                                status_code=409)
        if tool == "create_branch":
            raise AssertionError("a later mutation must not run after an unverified file write")
        raise AssertionError("unexpected provider tool: " + tool)

    async def adapter(body, request, client, rid, principal):
        nonlocal planner_round
        mode2 = request.scope.get("chat2api_plugin_execution") is True
        modes.append("mode2" if mode2 else "mode1")
        if mode2:
            planner_round += 1
            plans = {
                1:[{"name":"github.get_repository","arguments":{"repository":"wikia2/test-git"}}],
                2:[{"name":"github.list_directory","arguments":{
                    "repository":"wikia2/test-git","path":"","ref":"main",
                }}],
                3:[
                    {"name":"github.create_file","arguments":{
                        "repository":"wikia2/test-git","path":"snake_game.py",
                        "content":"print('snake')","message":"Add snake game","branch":"main",
                    }},
                    {"name":"github.create_branch","arguments":{
                        "repository":"wikia2/test-git","branch":"feature/snake","base_ref":"main",
                    }},
                ],
            }
            return JSONResponse({"choices":[{"message":{"content":json.dumps({
                "tool_calls":plans.get(planner_round,[]),
            })}}]})
        return JSONResponse({"choices":[{"message":{"content":"写入结果需要核对。"}}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls == ["get_repository","list_directory","create_file"]
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "写入结果未确认" in answer["content"]
    assert "不会盲目重试" in answer["content"]


def test_ambiguous_github_oauth_refresh_stops_every_later_provider_call(tmp_path, monkeypatch):
    prompt = "@github 查看 wikia2/test-git 的文件列表。"
    _, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36, user_text=prompt,
    )
    provider_calls, modes = [], []

    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        raise HTTPException(
            502, "GitHub OAuth refresh outcome unknown",
            headers={"X-Chat2API-OAuth-Refresh-Outcome":"unknown"},
        )

    async def adapter(body, request, client, rid, principal):
        modes.append("mode2" if request.scope.get("chat2api_plugin_execution") else "mode1")
        return JSONResponse({"choices":[{"message":{"content":json.dumps({"tool_calls":[
            {"name":"github.get_repository","arguments":{"repository":"wikia2/test-git"}},
            {"name":"github.list_directory","arguments":{"repository":"wikia2/test-git","path":""}},
        ]})}}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls == ["get_repository"]
    assert modes == ["mode2"]
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "刷新令牌的消费结果暂不确定" in answer["content"]
    assert "停止本轮所有后续 GitHub 调用" in answer["content"]


def test_invalid_github_oauth_refresh_stops_every_later_provider_call(tmp_path, monkeypatch):
    prompt = "@github 查看 wikia2/test-git 的文件列表。"
    _, key, store, _binding = _fixture(
        tmp_path, monkeypatch, initial=True, tool_event_limit=36, user_text=prompt,
    )
    provider_calls, modes = [], []

    async def provider(user, provider_name, tool, args):
        provider_calls.append(tool)
        raise HTTPException(
            409, "GitHub 授权已失效，请重新连接账户",
            headers={"X-Chat2API-OAuth-Reauthorization-Required":"true"},
        )

    async def adapter(body, request, client, rid, principal):
        modes.append("mode2" if request.scope.get("chat2api_plugin_execution") else "mode1")
        return JSONResponse({"choices":[{"message":{"content":json.dumps({"tool_calls":[
            {"name":"github.get_repository","arguments":{"repository":"wikia2/test-git"}},
            {"name":"github.list_directory","arguments":{"repository":"wikia2/test-git","path":""}},
        ]})}}]})

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app,key)) is True
    assert provider_calls == ["get_repository"]
    assert modes == ["mode2"]
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["recoveryStatus"] == "error"
    assert "授权已失效" in answer["content"]
    assert "停止本轮所有后续 GitHub 调用" in answer["content"]


def test_completed_mode2_plan_prefers_exact_native_json_and_preserves_code_indentation():
    from types import SimpleNamespace
    import asyncio
    import json
    from app import web_chat_plugin_recovery_v1 as recovery

    rid, owner = "req_plugin_plan_native", "plugin_key"
    code = "def main():\n" + "".join(f"    value_{i} = {i}\n" for i in range(1500)) + "    return value_1499\n"
    compile(code, "game.py", "exec")
    exact = json.dumps({"tool_calls": [{"name": "github.create_file", "arguments": {
        "repository": "owner/repo", "branch": "main", "path": "game.py",
        "content": code, "message": "Add game"
    }}]})
    assert len(exact) > 12000
    parts = [exact[:7000], exact[7000:14000], exact[14000:]]
    report = {"request_id": rid, "schema": "request-native-dom-evidence-v1",
              "scope": "verified_native_assistant_selection",
              "boundary": "same_request_shared_assistant_message_id_v291",
              "complete": True, "counts": {"nodes": 6, "text_chars": len(exact)},
              "root": {"tag": "reply", "children": [{"tag": "pre", "children": [
                  {"tag": "code", "children": [
                      {"tag": "#text", "text": parts[0]},
                      {"tag": "span", "children": [{"tag": "#text", "text": parts[1]}]},
                      {"tag": "#text", "text": parts[2]},
                  ]},
              ]}]}}
    class Evidence:
        def get(self, request_id, owner_key_id):
            assert (request_id, owner_key_id) == (rid, owner)
            return report
    app = SimpleNamespace(state=SimpleNamespace(native_dom_evidence=Evidence()))
    row = {"request_id": rid, "api_key_id": owner, "execution_mode": "mode2",
           "web_chat_mode": False, "status": "completed", "model_response_ok": True,
           "model_response_status": 200, "response_text": "#### 你说：\n[User]\n#### ChatGPT 说：\n" + exact,
           "diagnostics": {"terminal_transport_server_seen": True,
               "terminal_transport_broker_accepted": True,
               "server_terminal_receipt_stage": "broker-accepted",
               "server_terminal_receipt_type": "chat.completed",
               "native_snapshot_server_committed": True, "native_snapshot_state": "published",
               "native_snapshot_terminal_complete": True, "native_message_identity_bound": True,
               "native_message_identity_reason": "verified-native-message-id",
               "native_message_identity_candidate_count": 1, "native_reply_scope_verified": True,
               "native_reply_scope_phase": "terminal", "native_chunk_complete": True,
               "native_snapshot_received_revision": 1}}
    candidate = asyncio.run(recovery._completed_mode2_native_plan(app,row,rid,owner))
    assert json.loads(candidate)["tool_calls"][0]["arguments"]["content"] == code
    assert asyncio.run(recovery._completed_mode2_native_plan(app,row,rid,"other")) is None
    row["diagnostics"]["native_snapshot_terminal_complete"] = False
    assert asyncio.run(recovery._completed_mode2_native_plan(app,row,rid,owner)) is None




def test_github_artifact_content_requires_run_artifact_file_and_offset_provenance():
    repository, run_id, artifact_id = "wikia2/test-git", 1234, 5678
    user_text = "@github 检查 wikia2/test-git 的 Actions Artifact"
    bindings = {"github":"binding"}
    manifest_args = {"repository":repository,"run_id":run_id,"artifact_id":artifact_id}
    artifact_listing = {
        "tool":"github.list_workflow_run_artifacts",
        "arguments":{"repository":repository,"run_id":run_id},
        "result":{"status":200,"body":{"data":[{
            "repository":repository,"run_id":run_id,"artifact_id":artifact_id,
        }]}},
    }
    assert not recovery._allowed("github.get_workflow_run_artifact",manifest_args,user_text,[],bindings)
    assert recovery._allowed("github.get_workflow_run_artifact",manifest_args,user_text,[artifact_listing],bindings)
    file_args = {**manifest_args,"file_path":"reports/results.txt","offset":0}
    assert not recovery._allowed("github.get_workflow_run_artifact",file_args,user_text,[artifact_listing],bindings)
    manifest_result = {
        "tool":"github.get_workflow_run_artifact","arguments":manifest_args,
        "result":{"status":200,"body":{"data":[{
            **manifest_args,"files":[{"path":"reports/results.txt","size_bytes":30000}],
        }]}},
    }
    journal = [artifact_listing,manifest_result]
    assert recovery._allowed("github.get_workflow_run_artifact",file_args,user_text,journal,bindings)
    page_result = {
        "tool":"github.get_workflow_run_artifact","arguments":file_args,
        "result":{"status":200,"body":{"data":[{
            **manifest_args,"file_path":"reports/results.txt",
            "pagination":{"has_more":True,"next_offset":24000},
        }]}},
    }
    assert recovery._allowed(
        "github.get_workflow_run_artifact",{**file_args,"offset":24000},
        user_text,journal+[page_result],bindings,
    )
    assert not recovery._allowed(
        "github.get_workflow_run_artifact",{**file_args,"offset":12000},
        user_text,journal+[page_result],bindings,
    )
    assert not recovery._allowed(
        "github.get_workflow_run_artifact",{**file_args,"file_path":"../secrets.txt"},
        user_text,journal,bindings,
    )


def test_github_writes_require_an_explicit_or_unique_conversation_repository():
    repository = "wikia2/test-git"
    journal = [
        {"tool":"github.get_repository","arguments":{"repository":repository},
         "result":{"status":200,"body":{"data":[{"full_name":repository,"default_branch":"main"}]}}},
        {"tool":"github.list_directory","arguments":{"repository":repository,"path":"","ref":"main"},
         "result":{"status":200,"body":{"data":[],"pagination":{"page":1,"has_more":False}}}},
    ]
    args = {"repository":repository,"path":"snake.py","content":"print('snake')","message":"Add snake"}
    bindings = {"github":"binding"}
    assert not recovery._allowed(
        "github.create_file",args,"@github 把游戏写入某个仓库。",journal,bindings,
        write_intent_text="@github 把游戏写入某个仓库。",
    )
    assert recovery._allowed(
        "github.create_file",args,
        "@github 之前明确指定唯一仓库 wikia2/test-git。",journal,bindings,
        write_intent_text="@github 请继续写入同一仓库。",
    )
    assert not recovery._allowed(
        "github.create_file",args,
        "@github 之前查看过 wikia2/test-git 和 owner/other。",journal,bindings,
        write_intent_text="@github 请继续写入。",
    )
    assert recovery._allowed(
        "github.create_file",args,
        "@github 之前查看过 wikia2/test-git 和 owner/other。",journal,bindings,
        write_intent_text="@github 请写入 wikia2/test-git。",
    )




def test_prior_artifact_locator_summary_preserves_only_safe_file_paths_and_offsets():
    body = {"data":[{
        "repository":"wikia2/test-git","run_id":1234,"artifact_id":5678,
        "files":[{"path":"reports/results.txt"},{"path":"../secret.txt"},{"path":"/absolute.txt"}],
        "file_path":"reports/results.txt",
        "pagination":{"offset":0,"next_offset":24000,"has_more":True,"total_chars":30000},
    }]}
    summary = recovery._github_prior_locator_summary("github.get_workflow_run_artifact",body)
    item = summary["data"][0]
    assert item["files"] == [{"path":"reports/results.txt"}]
    assert item["pagination"]["next_offset"] == 24000
    assert item["pagination"]["has_more"] is True



def test_oversized_mode2_planner_json_fails_closed_instead_of_becoming_an_empty_plan():
    candidate = '{"tool_calls":[]}' + (" " * 64001)
    with pytest.raises(ValueError, match="64,000-character safety budget"):
        recovery._parse_plan(
            candidate,
            "@github 帮我把游戏写入 wikia2/test-git 仓库。",
            [],
            {"github"},
            3,
            original=True,
            write_intent_text="@github 帮我把游戏写入 wikia2/test-git 仓库。",
        )



def test_truthful_mode1_no_write_answer_is_preserved_with_authoritative_server_status(tmp_path, monkeypatch):
    expected = "已成功读取GitHub仓库，但本次游戏代码尚未成功写入仓库。"
    _, key, store, _ = _fixture(
        tmp_path, monkeypatch, initial=True,
        user_text="@github 帮我把 Python 大鱼吃小鱼游戏写入 wikia2/test-git 仓库。",
    )
    modes = []

    async def adapter(body, request, client, request_id, principal):
        if request.scope.get("chat2api_plugin_execution") is True:
            modes.append("mode2")
            return JSONResponse({"choices":[{"message":{"content":'{"tool_calls":[]}'}}]})
        modes.append("mode1")
        return JSONResponse({"choices":[{"message":{"content":expected}}]})

    async def provider(*args):
        raise AssertionError("no GitHub mutation was planned")

    app = SimpleNamespace(state=SimpleNamespace(
        web_chat_conversations=store, plugin_oauth_store=object(),
        execute_plugin_provider_tool=provider, chat_completions_adapter=adapter,
        telemetry=SimpleNamespace(get=lambda rid:None,get_many_persisted=lambda ids:{}),
    ))
    assert asyncio.run(recovery.recover_one(app, key)) is True
    assert modes == ["mode2", "mode1"]
    answer = store.get_for_user(*key[:2])["messages"][-1]
    assert answer["content"].startswith(expected)
    assert "服务端核验：本轮未执行 GitHub 写入，未产生已验证的 Commit。" in answer["content"]
    assert answer["pending"] is False
    assert answer["recoveryStatus"] == "error"
    assert "github.get_repository" not in answer["content"]
    assert "[Tool]" not in answer["content"]
