"""Browser DOM regression of bounded Markdown display, using only local fixtures."""
from pathlib import Path

from playwright.sync_api import sync_playwright


RENDERER = Path(__file__).resolve().parents[1] / "app" / "chat_renderer_v2.js"


def test_bounded_markdown_display_in_chromium_firefox_webkit() -> None:
    # The fixture runs the checked-in renderer in a fresh isolated page. It
    # never starts a model request, reads a conversation, or accesses a real
    # account. A complete line is a positive control for each clipped case.
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            engine = getattr(playwright, engine_name)
            browser = engine.launch(
                headless=True,
                args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.set_content('<main id="fixture"></main>')
                page.add_script_tag(path=str(RENDERER))
                result = page.evaluate(r"""() => {
                  const renderer = window.Chat2APISafeRenderer;
                  const host = document.getElementById("fixture");
                  const render = (source) => {
                    host.replaceChildren();
                    renderer.renderMarkdown(host, source);
                    const count = selector => host.querySelectorAll(selector).length;
                    return {
                      tables: count("table"), rows: count("tbody tr"),
                      math: count(".math-block, .math-fallback"),
                      buttons: count("button"), code: count(".code-block"),
                      links: Array.from(host.querySelectorAll("a"), a => a.href),
                      literal: host.textContent,
                      body: host.firstElementChild?.textContent || "",
                      truncated: count(".render-truncated"),
                    };
                  };
                  const cut = (tail, suffix) =>
                    render("x".repeat(120000 - tail.length - 2) + "\n\n" + tail + suffix);
                  const table = "| one | two |\n| --- | --- |";
                  const row = "| a | b |";
                  const url = "See https://example.org/complete and https://example.org/par";
                  const fence = String.fromCharCode(96).repeat(3) + "py";
                  const snapshot = {
                    delimiterCut: cut(table, " literal continuation"),
                    delimiterComplete: cut(table, "\n" + row),
                    rowCut: cut(table + "\n" + row + "\n| partial |", " more |"),
                    formulaCut: cut("$$a+b$$", " continuation"),
                    formulaComplete: cut("$$a+b$$", "\nnext"),
                    unicodeCut: render("x".repeat(119999) + "😀" + "rest"),
                    urlCut: cut(url, "tial"),
                    urlComplete: cut(url, "\nnext"),
                    fenceCut: cut(fence, "thon\nprint(1)"),
                    fenceComplete: cut(fence, "\nprint(1)"),
                  };
                  host.replaceChildren();
                  const inert = renderer.renderInertTablePreview(
                    host, table + "\n| https://example.org/received | literal |"
                  );
                  snapshot.inert = {accepted: inert,
                    tables: host.querySelectorAll("table").length,
                    links: host.querySelectorAll("a").length,
                    actions: host.querySelectorAll("button,input,select,textarea").length};
                  // Return only assertion-sized results, not huge bodies.
                  for (const [key, value] of Object.entries(snapshot)) {
                    if ("literal" in value) {
                      value.tail = value.literal.slice(-180);
                      value.bodyLength = value.body.length;
                      value.unpairedEnd = /[\uD800-\uDBFF]$/.test(value.body);
                      delete value.literal;
                      delete value.body;
                    }
                  }
                  return snapshot;
                }""")
                assert result["delimiterCut"]["tables"] == 0, engine_name
                assert "| --- | --- |" in result["delimiterCut"]["tail"], engine_name
                assert result["delimiterComplete"]["tables"] == 1, engine_name
                assert result["rowCut"]["rows"] == 1, engine_name
                assert "| partial |" in result["rowCut"]["tail"], engine_name
                assert result["formulaCut"]["math"] == 0, engine_name
                assert "$$a+b$$" in result["formulaCut"]["tail"], engine_name
                assert result["formulaComplete"]["math"] == 1, engine_name
                assert result["unicodeCut"]["bodyLength"] == 119999, engine_name
                assert not result["unicodeCut"]["unpairedEnd"], engine_name
                assert result["urlCut"]["links"] == ["https://example.org/complete"], engine_name
                assert "https://example.org/par" in result["urlCut"]["tail"], engine_name
                assert result["urlComplete"]["links"] == [
                    "https://example.org/complete", "https://example.org/par"
                ], engine_name
                assert result["fenceCut"]["code"] == result["fenceCut"]["buttons"] == 0, engine_name
                assert "```py" in result["fenceCut"]["tail"], engine_name
                assert result["fenceComplete"]["code"] == 1, engine_name
                assert result["fenceComplete"]["buttons"] == 2, engine_name
                assert result["inert"] == {"accepted": True, "tables": 1, "links": 0, "actions": 0}, engine_name
                for key in ("delimiterCut", "rowCut", "formulaCut", "unicodeCut", "urlCut", "fenceCut"):
                    assert result[key]["truncated"] == 1, (engine_name, key)
            finally:
                browser.close()



def test_long_assistant_stream_storage_and_display_in_chromium_firefox_webkit() -> None:
    """Exercise both independent limits with the real client append and renderer."""
    client = (RENDERER.parent / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_ASSISTANT_MESSAGE_CHARS", "ASSISTANT_TRUNCATION_NOTICE"))
    limits = client[client.index("  function limitAssistantText("):
                    client.index("  function normalizeMessageContent(")]
    deltas = client[client.index("  function appendDelta("):
                    client.index("  class StreamResponseError")]
    source = constants + "\n" + limits + "\n" + deltas
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.route("**/*", lambda route: route.abort())
                page.set_content('<main id="fixture"></main>')
                page.add_script_tag(path=str(RENDERER))
                result = page.evaluate(r"""source => {
                  const {appendDelta,cap,notice} = Function(source +
                    "\nreturn {appendDelta,cap:MAX_ASSISTANT_MESSAGE_CHARS,notice:ASSISTANT_TRUNCATION_NOTICE};")();
                  const renderer = window.Chat2APISafeRenderer;
                  const host = document.getElementById("fixture");
                  const prefix = "长".repeat(119999) + "😀";
                  const available = cap - notice.length;
                  const run = (splitPair) => {
                    // One complete emoji straddles the renderer's own cutoff,
                    // a second is positioned at the independent stored-body limit.
                    const before = prefix + "长".repeat(available-prefix.length-(splitPair?1:2));
                    const row = {content:""};
                    appendDelta(row,before);
                    appendDelta(row,[{text:"😀"},{content:"后".repeat(notice.length+5)}]);
                    const expected = before + (splitPair?"\n":"😀") + notice;
                    const saved = row.content;
                    const afterAppend = row.content === expected;
                    for (const delta of ["尾","😀",[{text:"later"}]]) appendDelta(row,delta);
                    host.replaceChildren();
                    renderer.renderMarkdown(host,row.content);
                    const visible = host.firstElementChild?.textContent;
                    return {
                      capped: saved.length===cap, exact:afterAppend,
                      stable:row.content===saved, valid:!/[\uD800-\uDFFF]/u.test(saved),
                      displayedExact:visible==="长".repeat(119999),
                      truncated:host.querySelectorAll(".render-truncated").length,
                      truncatedText:host.querySelector(".render-truncated")?.textContent,
                      noMutation:row.content===saved,
                    };
                  };
                  const short = {content:""};
                  appendDelta(short,[{text:"开始"},{content:"😀结束"}]);
                  host.replaceChildren();
                  renderer.renderMarkdown(host,short.content);
                  const shortControl={exact:host.textContent==="开始😀结束",
                    truncated:host.querySelectorAll(".render-truncated").length};
                  return {cut:run(true),complete:run(false),short:shortControl};
                }""", source)
                for case in ("cut", "complete"):
                    assert result[case] == {
                        "capped": True, "exact": True, "stable": True, "valid": True,
                        "displayedExact": True, "truncated": 1,
                        "truncatedText": "[内容过长，已截断]", "noMutation": True,
                    }, (engine_name, case, result[case])
                assert result["short"] == {"exact": True, "truncated": 0}, engine_name
            finally:
                browser.close()



def test_visible_progress_history_roundtrip_in_chromium_firefox_webkit(tmp_path: Path) -> None:
    """Serialize public-facing progress, persist it in SQLite and render on reload."""
    from app.web_chat_conversations_v1 import WebChatConversationStoreV1

    client = (RENDERER.parent / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "ASSISTANT_TRUNCATION_NOTICE", "MAX_MESSAGES"))
    source = "\n".join([
        constants,
        client[client.index("  function limitAssistantText("):
               client.index("  function hasPersistableMessageContent(")],
        client[client.index("  function hasPersistableMessageContent("):
               client.index("  function loadHistory(")],
        client[client.index("  function serverConversationPayload("):
               client.index("  function hasPersistableConversation(")],
        client[client.index("  function normalizeMediaPlayback("):
               client.index("  function mergeConversation(")],
        client[client.index("  function createThinkingSummaryNode("):
               client.index("  function replyVariantGroups(")],
    ])
    summary = "Checked API v2.0 / file_7f 😀\x00\nOK\x7f"
    steps = ["Read src/main.js #123 \x01done", "核对 A-Z 0-9 / path\\name",
             "\x00\x7f", "<b>literal UI text</b>"]
    expected_summary = "Checked API v2.0 / file_7f 😀  OK"
    expected_steps = ["Read src/main.js #123  done", "核对 A-Z 0-9 / path\\name",
                      "<b>literal UI text</b>"]
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                writer = browser.new_page()
                writer.route("**/*", lambda route: route.abort())
                writer.set_content("<main></main>")
                payload = writer.evaluate(r"""({source,summary,steps})=>{
                  const api=Function("state",source+"\nreturn {serverConversationPayload};")({selectedModel:"fixture"});
                  const message={id:"fixture_progress_reply",role:"assistant",
                    content:"已有正文",requestId:"req_progress_fixture_1234",
                    pending:true,recoveryStatus:"recovering",lastEventId:7,
                    thinkingSummary:summary,thinkingSteps:steps,
                    createdAt:"2026-12-31T00:00:01Z"};
                  return api.serverConversationPayload({id:"fixture_progress_conversation",
                    title:"visible progress fixture",model:"fixture",createdAt:"2026-12-31T00:00:00Z",
                    updatedAt:"2026-12-31T00:00:01Z",messages:[message]});
                }""", {"source": source, "summary": summary, "steps": steps})
                assert payload["messages"][0]["thinkingSummary"] == expected_summary, engine_name
                assert payload["messages"][0]["thinkingSteps"] == expected_steps, engine_name
                writer.close()

                # Ordinary owner-scoped fixture store; reopen from disk just as
                # a second process would. Never access existing conversations.
                store = WebChatConversationStoreV1(tmp_path / engine_name)
                saved, row = store.upsert("usr_fixture_progress_owner", payload, 0)
                assert saved and row and row["revision"] == 1, engine_name
                reopened = WebChatConversationStoreV1(tmp_path / engine_name)
                assert reopened.list_for_user("usr_fixture_other") == [], engine_name
                rows = reopened.list_for_user("usr_fixture_progress_owner")
                assert len(rows) == 1, engine_name

                reader = browser.new_page()
                reader.route("**/*", lambda route: route.abort())
                reader.set_content('<main id="fixture"></main>')
                result = reader.evaluate(r"""({source,row})=>{
                  const api=Function("state",source+"\nreturn {normalizeConversationRow,createThinkingSummaryNode};")({selectedModel:"fixture"});
                  const message=api.normalizeConversationRow(row).messages[0];
                  const host=document.getElementById("fixture");
                  const read=()=>{
                    const details=api.createThinkingSummaryNode(message);
                    host.replaceChildren(details);
                    return {summary:details.querySelector(".message-thinking-summary-current").textContent,
                      steps:[...details.querySelectorAll(".message-thinking-summary-steps li")].map(x=>x.textContent),
                      open:details.open,heading:details.querySelector("summary").textContent,
                      nestedMarkup:details.querySelectorAll("b,a,script").length};
                  };
                  const pending=read();
                  const identity={content:message.content,request:message.requestId,cursor:message.lastEventId,
                    status:message.recoveryStatus,pending:message.pending};
                  message.pending=false;
                  return {pending,identity,closed:read()};
                }""", {"source": source, "row": rows[0]})
                assert result["identity"] == {
                    "content": "已有正文", "request": "req_progress_fixture_1234",
                    "cursor": 7, "status": "recovering", "pending": True,
                }, engine_name
                for phase, opened in (("pending", True), ("closed", False)):
                    assert result[phase] == {
                        "summary": expected_summary, "steps": expected_steps, "open": opened,
                        "heading": "思考摘要", "nestedMarkup": 0,
                    }, (engine_name, phase)
            finally:
                browser.close()


def test_interrupted_reply_actions_in_chromium_firefox_webkit() -> None:
    """Run the actual cancellation/failure render path in isolated browser DOMs."""
    root = RENDERER.parent
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")
    start = client.index("  function appendTabInterruptedPreview(")
    end = client.index("  function syncSidebarNav(", start)
    # Presentation and recovery functions use isolated fixtures. Network, model
    # access, native interaction dispatch and real accounts are unavailable.
    render_source = client[start:end]
    parser_start = client.index("  function consumeSseFrame(")
    parser_end = client.index("  function recoveryStatusLabel(", parser_start)
    recovery_start = client.index("  function makeRecoveryController(")
    recovery_end = client.index("  function assistantMessageForRequest(", recovery_start)
    limit_start = client.index("  function limitAssistantText(")
    limit_end = client.index("  function normalizeMessageContent(", limit_start)
    delta_start = client.index("  function appendDelta(")
    delta_end = client.index("  class StreamResponseError", delta_start)
    recovery_source = (client[limit_start:limit_end] + "\n" +
                       client[delta_start:delta_end] + "\n" +
                       client[parser_start:parser_end] + "\n" +
                       client[recovery_start:recovery_end])
    merge_source = (
        client[client.index("  function cleanToolReferenceText("):
               client.index("  function toolReferencesEqual(")] + "\n" +
        client[client.index("  function messageContentWeight("):
               client.index("  async function syncServerConversations(")]
    )
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True,
                args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.route("**/*", lambda route: route.abort())
                page.set_content('<main id="chatScreen"><section id="messages"></section></main>')
                page.add_script_tag(path=str(RENDERER))
                page.add_script_tag(path=str(root / "chat_native_renderer_v1.js"))
                page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                result = page.evaluate(r"""async ({source,recoverySource,mergeSource}) => {
                  const requestId = "req_fixture_cancelled_1234";
                  const text = "partial marker\n\n| Item | Result |\n| --- | --- |\n| A | OK |\n\n" +
                    String.fromCharCode(96).repeat(3) + "python\nx = 1\nprint(x)\n" +
                    String.fromCharCode(96).repeat(3) + "\n\n[unconfirmed link](https://example.org/preview)";
                  const tabText = "separate checkpoint\n" + text;
                  const message = {id:"reply",role:"assistant",requestId,pending:false,content:text};
                  const conversation = {id:"fixture",messages:[message]};
                  const state = {storageKey:"fixture-only",streaming:false,forceScrollToBottom:false};
                  let snapshot = null, renderedReferences = 0, dispatched = 0;
                  const names = ["state","$","shouldAutoScroll","currentConversation","showOnly",
                    "nativeSnapshotForMessage","referencesForMessage","nativePlaybackOptions",
                    "recoveryStatusLabel","interruptedTextCache","createThinkingSummaryNode",
                    "buildPluginResumeEvidence","renderToolActivity","renderStandaloneMessageReferences",
                    "localStorage","reconcileMessageArticles","ensureNativeSnapshotObserver",
                    "observeNativeSnapshotArticle","hydrateNativeSnapshotsNearViewport",
                    "bindNativeSnapshotScrollPruning","pruneActiveNativeSnapshots",
                    "nativeSnapshotCanDeferLayout","nativeSnapshotCanEvict","submitNativeInteraction"];
                  const values = [state,name=>document.getElementById(name),()=>false,()=>conversation,()=>{},
                    ()=>snapshot,()=>[],()=>null,status=>status,
                    (op,c,r)=>op==="read"&&c===conversation.id&&r===requestId?tabText:"",
                    ()=>null,()=>[],()=>{},body=>{renderedReferences++;const a=document.createElement("a");
                      a.textContent="unconfirmed reference";body.appendChild(a);},
                    {getItem:()=>null},(root,articles)=>root.replaceChildren(...articles),()=>null,
                    ()=>{},()=>{},()=>{},()=>false,()=>false,()=>false,
                    ()=>{dispatched++;throw Error("fixture must not dispatch native interactions");}];
                  const render = Function(...names, source + "\nreturn renderMessages;")(...values);
                  const inspect = () => {
                    const body = document.querySelector(".message-body");
                    const buttons = [...document.querySelectorAll(".message-actions button")]
                      .map(node=>node.getAttribute("aria-label")||node.textContent);
                    return {uncertain:body.textContent.includes("未确认完整"),
                      exactText:body.textContent.includes(text),
                      separate:body.textContent.includes(tabText),
                      links:body.querySelectorAll("a").length,
                      codeCopy:body.querySelectorAll(".code-copy,.native-code-copy").length,
                      code:body.querySelectorAll("pre").length,
                      buttons};
                  };
                  const out = {};
                  for (const status of ["cancelled","error","stalled","completed_without_text","not_found","request_mismatch","invalid_request"]) {
                    message.recoveryStatus=status; snapshot=null; render();
                    const fallback=inspect();
                    snapshot={version:1,revision:1,finality:"live-provisional",interrupted_preview:true,
                      assets:[],files:[],root:{tag:"div",children:[
                        {tag:"p",text:"separate checkpoint"},
                        {tag:"table",children:[{tag:"tbody",children:[
                          {tag:"tr",children:[{tag:"th",text:"Item"},{tag:"th",text:"Result"}]},
                          {tag:"tr",children:[{tag:"td",text:"A"},{tag:"td",text:"OK"}]},
                          {tag:"tr",children:[{tag:"td",text:"B"},{tag:"td",text:"Pending"}]}
                        ]}]},
                        {tag:"pre",children:[{tag:"code",text:"x = 1\nprint(x)"}]}]}};
                    render();
                    const projection=inspect();
                    // A real failed mixed-content sample contained a table,
                    // PRE/code and control labels. Its only permitted local
                    // reading control was wrap; it must not change the body,
                    // introduce new actions, or affect the unverified status.
                    const body=document.querySelector(".message-body");
                    const code=body.querySelector("pre code");
                    const wrap=body.querySelector(".native-code-wrap-toggle");
                    const cells=()=>[...body.querySelectorAll("table th,table td")].map(cell=>cell.textContent);
                    const readWrap=()=>({pressed:wrap?.getAttribute("aria-pressed"),
                      wrapped:body.querySelector("pre")?.classList.contains("native-code-wrap"),
                      codeText:code?.textContent,cells:cells(),
                      bodyActions:body.querySelectorAll("button").length,
                      copy:body.querySelectorAll(".native-code-copy,.code-copy").length,
                      links:body.querySelectorAll("a").length,
                      uncertain:body.textContent.includes("未确认完整")});
                    const before=readWrap();
                    wrap?.click();
                    const after=readWrap();
                    wrap?.click();
                    out[status]={fallback,projection,wrap:{before,after,restored:readWrap()}};
                  }
                  // A recovered but still-pending checkpoint may outlive
                  // an unavailable GET. It must keep only recovery actions;
                  // the fixture is local and never represents a final reply.
                  const retainedSnapshot=snapshot;
                  message.pending=true;
                  message.provisionalRecoveryText=true;
                  out.pendingFailures={};
                  for(const status of ["recovery_timeout","polling_stopped","auth_required","recovery_unavailable","invalid_response","recovery_failed","recovery_error"]){
                    message.recoveryStatus=status; snapshot=null; render();
                    const fallback=inspect();
                    snapshot=retainedSnapshot; render();
                    const projection=inspect();
                    out.pendingFailures[status]={fallback,projection,pending:message.pending};
                  }
                  const unconfirmedReferences=renderedReferences;
                  message.recoveryStatus="streaming"; snapshot=null; render();
                  out.activeProvisional=inspect();
                  message.provisionalRecoveryText=false;
                  message.recoveryStatus="recovery_timeout"; render();
                  out.activeWithoutProvenance=inspect();
                  message.pending=false; message.recoveryStatus="completed"; snapshot=null; render();
                  out.completed=inspect();
                  out.unconfirmedReferences=unconfirmedReferences;
                  out.dispatched=dispatched;

                  // Integrate the actual recovery controller, journal frame parser
                  // and actual render path. The remote transport is entirely
                  // isolated: only these fixture GETs can return, never a POST.
                  state.user={user_id:"fixture-owner"};
                  state.conversations=[conversation];
                  state.recoveryInFlight=new Set();
                  message.id="fixture_reply_1234";
                  const realRecovery=window.Chat2APIStreamRecoveryV1;
                  const emptyEvents=[
                    ["marker-only",null,null],
                    ["missing","delivery.delta",{}],
                    ["empty","delivery.delta",{delta:""}],
                    ["null","delivery.delta",{delta:null}],
                    ["choice-empty","message",{choices:[{delta:{content:""}}]}],
                    ["choice-null","message",{choices:[{delta:{content:null}}]}],
                    ["choice-array","message",{choices:[{delta:{content:[]}}]}],
                    ["choice-metadata","message",{choices:[{delta:{content:[{text:""},{type:"image",image_url:"fixture"}]}}]}],
                    ["choice-shadowed","message",{choices:[{delta:{content:[{text:"",content:"ignored"}]}}]}],
                  ];
                  out.replayCases={};
                  for(const [kind,event,payload] of emptyEvents){
                    message.content=text;
                    message.pending=true;
                    message.provisionalRecoveryText=true;
                    message.lastEventId=7;
                    message.recoveryStatus="recovering";
                    snapshot=null;
                    let phase="unavailable";
                    const requests=[];
                    const emptyFrame=event===null?"":"id: 8\nevent: "+event+"\ndata: "+JSON.stringify(payload)+"\n\n";
                    const recoveryWindow={Chat2APIStreamRecoveryV1:{create:config=>realRecovery.create({
                      ...config,maxDurationMs:1000,pollIntervalMs:250,
                      fetcher:async(url,options)=>{
                        requests.push([url,options.method,options.credentials]);
                        if(options.method!=="GET" || options.credentials!=="same-origin" ||
                            !url.includes(requestId))throw Error("unexpected fixture transport");
                        if(url.endsWith("/events?after=7"))return new Response(emptyFrame+
                          'id: 9\nevent: delivery.completed\ndata: {"text_chars":8}\n\n');
                        if(url.endsWith("/events?after=9"))return new Response("");
                        if(url.endsWith("/recovery"))return phase==="unavailable"
                          ? new Response("{",{status:200})
                          : new Response(JSON.stringify({request_id:requestId,status:"completed",terminal:true,
                              response_text_available:true,response_text:"authoritative final"}));
                        throw Error("unexpected fixture URL");
                      }
                    })}};
                    const recover=Function("state","window","currentConversation","saveHistory",
                      "renderMessages","resizeComposer","applyMessageReferences",
                      "MAX_ASSISTANT_MESSAGE_CHARS","ASSISTANT_TRUNCATION_NOTICE",
                      recoverySource+"\nreturn recoverPendingMessage;")(
                        state,recoveryWindow,()=>conversation,()=>{},render,()=>{},()=>{},120000,"");
                    const failed=await recover(conversation,message);
                    const marker={status:failed.status,pending:message.pending,provisional:message.provisionalRecoveryText,
                      cursor:message.lastEventId,bodyExact:message.content===text,view:inspect()};
                    phase="complete";
                    const completed=await recover(conversation,message);
                    const final={status:completed.status,pending:message.pending,provisional:message.provisionalRecoveryText,
                      exact:message.content==="authoritative final",view:inspect(),cursor:message.lastEventId};
                    out.replayCases[kind]={marker,final,requests,inFlight:state.recoveryInFlight.size};
                  }
                  // Real same-request history merge followed by the actual
                  // display path. A larger failed Markdown body is unverified,
                  // not an alternative completed reply. No live history or
                  // remote data access is used.
                  const merge=Function("MAX_MESSAGES",mergeSource+"\nreturn mergeConversation;")(100);
                  const confirmed={id:"fixture_merge_reply",role:"assistant",requestId,
                    pending:false,recoveryStatus:"completed",lastEventId:8,content:"确认正文😀"};
                  const stale={...confirmed,content:"unverified history body\n\n"+text,lastEventId:7};
                  const row=reply=>({id:conversation.id,messages:[reply],serverRevision:4});
                  const mergeView=(remote,local)=>{
                    snapshot=null;
                    const merged=merge(row(remote),row(local)).messages[0];
                    conversation.messages=[merged];
                    render();
                    const body=document.querySelector(".message-body");
                    return {content:merged.content,status:merged.recoveryStatus,pending:merged.pending,
                      cursor:merged.lastEventId,shown:body.firstElementChild?.textContent,
                      stale:body.textContent.includes("unverified history body"),
                      staleLink:[...body.querySelectorAll("a")].some(a=>a.href==="https://example.org/preview"),
                      code:body.querySelectorAll("pre").length,
                      codeCopy:body.querySelectorAll(".code-copy,.native-code-copy").length,
                      missingNative:body.querySelector(".native-delivery-state")?.textContent||"",
                      buttons:[...document.querySelectorAll(".message-actions button")]
                        .map(node=>node.getAttribute("aria-label")||node.textContent)};
                  };
                  out.historyMerge={};
                  for (const status of ["error","cancelled","stalled","completed_without_text",
                      "not_found","request_mismatch","invalid_request",""]) {
                    out.historyMerge[status]=mergeView({...stale,recoveryStatus:status},confirmed);
                  }
                  out.historyNativeOnly=mergeView({...stale,recoveryStatus:"error"},{...confirmed,content:""});
                  out.historyRemoteFinal=mergeView({...confirmed,content:"服务端确认正文"},confirmed);
                  out.historyPending=mergeView({...stale,pending:true,recoveryStatus:"recovering"},confirmed);
                  return out;
                }""", {"source": render_source, "recoverySource": recovery_source, "mergeSource": merge_source})
                normal_actions = {"复制", "赞同", "不赞同", "朗读", "分享回复"}
                for status in ("cancelled", "error", "stalled", "completed_without_text", "not_found", "request_mismatch", "invalid_request"):
                    fallback = result[status]["fallback"]
                    projection = result[status]["projection"]
                    assert fallback["uncertain"] and fallback["exactText"] and fallback["separate"], (engine_name, status)
                    assert fallback["links"] == fallback["codeCopy"] == 0, (engine_name, status)
                    assert projection["uncertain"] and projection["code"] == 1, (engine_name, status)
                    assert projection["links"] == projection["codeCopy"] == 0, (engine_name, status)
                    reading = result[status]["wrap"]
                    for phase, pressed, wrapped in (("before", "false", False),
                                                      ("after", "true", True),
                                                      ("restored", "false", False)):
                        view = reading[phase]
                        assert view["pressed"] == pressed and view["wrapped"] is wrapped, (engine_name, status, phase)
                        assert view["codeText"] == "x = 1\nprint(x)", (engine_name, status, phase)
                        assert view["cells"] == ["Item", "Result", "A", "OK", "B", "Pending"], (engine_name, status, phase)
                        assert view["bodyActions"] == 1 and view["copy"] == view["links"] == 0, (engine_name, status, phase)
                        assert view["uncertain"] is True, (engine_name, status, phase)
                    for display in (fallback, projection):
                        assert not normal_actions.intersection(display["buttons"]), (engine_name, status)
                        assert "重新生成此回复" in display["buttons"], (engine_name, status)
                for status, pending in result["pendingFailures"].items():
                    assert pending["pending"] is True, (engine_name, status)
                    assert pending["fallback"]["uncertain"] and pending["fallback"]["exactText"], (engine_name, status)
                    assert pending["projection"]["uncertain"] and pending["projection"]["code"] == 1, (engine_name, status)
                    for display in (pending["fallback"], pending["projection"]):
                        assert display["links"] == display["codeCopy"] == 0, (engine_name, status)
                        assert not normal_actions.intersection(display["buttons"]), (engine_name, status)
                        assert "恢复回复" in display["buttons"], (engine_name, status)
                        assert "重新生成此回复" not in display["buttons"], (engine_name, status)
                assert result["unconfirmedReferences"] == result["dispatched"] == 0, engine_name
                for control in ("activeProvisional", "activeWithoutProvenance"):
                    assert result[control]["codeCopy"] == 1 and "复制" in result[control]["buttons"], (engine_name, control)
                    assert "恢复回复" in result[control]["buttons"], (engine_name, control)
                assert result["completed"]["codeCopy"] == 1, engine_name
                assert normal_actions.issubset(result["completed"]["buttons"]), engine_name
                assert len(result["replayCases"]) == 9, engine_name
                for kind, case in result["replayCases"].items():
                    marker = case["marker"]
                    assert marker["status"] == "recovery_unavailable" and marker["pending"] is True, (engine_name, kind)
                    assert marker["provisional"] is True and marker["cursor"] == 9 and marker["bodyExact"], (engine_name, kind)
                    assert marker["view"]["uncertain"] and marker["view"]["exactText"], (engine_name, kind)
                    assert marker["view"]["links"] == marker["view"]["codeCopy"] == 0, (engine_name, kind)
                    assert not normal_actions.intersection(marker["view"]["buttons"]), (engine_name, kind)
                    assert "恢复回复" in marker["view"]["buttons"], (engine_name, kind)
                    final = case["final"]
                    assert final["status"] == "completed" and final["pending"] is False, (engine_name, kind)
                    assert final["provisional"] is False and final["exact"] and final["cursor"] == 9, (engine_name, kind)
                    assert not final["view"]["uncertain"], (engine_name, kind)
                    assert normal_actions.issubset(final["view"]["buttons"]), (engine_name, kind)
                    requests = case["requests"]
                    assert len(requests) == 4 and all(method == "GET" and credentials == "same-origin"
                                                      for _, method, credentials in requests), (engine_name, kind)
                    assert [url.rsplit("/",1)[1] for url,_,_ in requests] == [
                        "events?after=7", "recovery", "events?after=9", "recovery"], (engine_name, kind)
                    assert case["inFlight"] == 0, (engine_name, kind)
                assert len(result["historyMerge"]) == 8, engine_name
                for status, display in list(result["historyMerge"].items()) + [("pending", result["historyPending"])]:
                    assert display["content"] == display["shown"] == "确认正文😀", (engine_name, status)
                    assert display["status"] == "completed" and display["pending"] is False, (engine_name, status)
                    assert display["cursor"] == 8 and not display["stale"] and not display["staleLink"], (engine_name, status)
                    assert display["code"] == display["codeCopy"] == 0, (engine_name, status)
                    assert normal_actions.issubset(display["buttons"]), (engine_name, status)
                native_only = result["historyNativeOnly"]
                assert native_only["content"] == "" and native_only["status"] == "completed", engine_name
                assert native_only["missingNative"] == "没有可显示的文本 · 原生内容尚未到达", engine_name
                assert not native_only["stale"] and not native_only["staleLink"], engine_name
                assert native_only["code"] == native_only["codeCopy"] == 0, engine_name
                remote = result["historyRemoteFinal"]
                assert remote["content"] == remote["shown"] == "服务端确认正文", engine_name
                assert remote["status"] == "completed" and remote["cursor"] == 8, engine_name
            finally:
                browser.close()


def test_native_hydration_after_early_or_stale_404_in_chromium_firefox_webkit() -> None:
    """Exercise real owner-scoped hydration and native DOM on an isolated fixture."""
    root = RENDERER.parent
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")

    def section(start, end):
        begin = client.index("  function " + start + "(") if not start.startswith("async ") else client.index("  async function " + start[6:] + "(")
        finish = client.index("  function " + end + "(") if not end.startswith("async ") else client.index("  async function " + end[6:] + "(")
        return client[begin:finish]

    source = "\n".join([
        section("assistantMessageForRequest", "nativePlaybackOptions"),
        section("nativeSnapshotForMessage", "nativeVideoChannelListValid"),
        section("nativeSnapshotByteSize", "selectNativeSnapshotEvictions"),
        section("applyNativeSnapshot", "async submitNativeInteraction"),
    ])
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True,
                args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.route("**/*", lambda route: route.abort())
                page.set_content('<main id="fixture"></main>')
                page.add_script_tag(path=str(root / "chat_native_renderer_v1.js"))
                result = page.evaluate(r"""async source => {
                  const host=document.getElementById("fixture");
                  const renderer=window.Chat2APINativeRendererV1;
                  const ids=["req_fixture_pending_1234","req_fixture_stale_1234","req_fixture_absent_1234"];
                  const messages=ids.map((requestId,i)=>({role:"assistant",id:"fixture_message_"+i,
                    requestId,pending:i===0,recoveryStatus:i===0?"recovering":"completed",content:"received text"}));
                  const conversation={id:"fixture-conversation",messages};
                  const state={user:{user_id:"fixture-owner"},storageKey:"fixture-scope",
                    conversations:[conversation],nativeSnapshots:new Map(),nativeSnapshotNotFound:new Set(),
                    nativeInterruptedSnapshots:new WeakSet(),nativeSnapshotHydrationInFlight:new Set()};
                  const fixture={version:1,revision:2,finality:"verified-final",assets:[],files:[],
                    root:{tag:"div",children:[{tag:"table",children:[{tag:"tbody",children:[
                      {tag:"tr",children:[{tag:"th",text:"Item"},{tag:"th",text:"Count"}]},
                      {tag:"tr",children:[{tag:"td",text:"Apple"},{tag:"td",text:"2"}]}
                    ]}]}]}};
                  let selected=messages[0],phase="early",finishFetch=null;
                  const requests=[];
                  const fetcher=async(url,options)=>{
                    requests.push({url,method:options.method,owner:options.headers["X-Chat2API-User-ID"],
                      credentials:options.credentials});
                    if(options.method!=="GET" || !ids.some(id=>url.includes(id)))throw Error("unexpected fixture transport");
                    const preview=url.endsWith("/recovery-preview");
                    if(phase==="stale" && !preview)return new Promise(resolve=>{finishFetch=resolve;});
                    if(phase==="available" && !preview)return new Response(JSON.stringify(fixture));
                    return new Response("",{status:404});
                  };
                  let api;
                  const render=()=>{
                    host.replaceChildren();
                    const snapshot=api.nativeSnapshotForMessage(selected);
                    if(snapshot)renderer.renderNativeSnapshot(host,snapshot,[],null);
                  };
                  api=Function("state","currentConversation","renderMessages","fetch",
                    "MAX_NATIVE_SNAPSHOT_NOT_FOUND","startNativeVideoPreview","stopNativeVideoPreview",
                    source+"\nreturn {applyNativeSnapshot,hydrateNativeSnapshotOnce,refreshNativeSnapshot,nativeSnapshotForMessage};")(
                    state,()=>conversation,render,fetcher,256,()=>{throw Error("unexpected media");},()=>{});
                  const inspect=()=>({table:host.querySelectorAll("table").length,
                    cells:[...host.querySelectorAll("th,td")].map(el=>el.textContent),
                    verified:host.textContent.includes("终态快照已校验")});
                  const first=await api.hydrateNativeSnapshotOnce(ids[0]);
                  const earlyCached=state.nativeSnapshotNotFound.has(ids[0]);
                  selected.pending=false;selected.recoveryStatus="completed";phase="available";
                  const later=await api.hydrateNativeSnapshotOnce(ids[0]);
                  const earlyView=inspect();

                  selected=messages[1];phase="stale";
                  const outstanding=api.refreshNativeSnapshot(ids[1]);
                  const concurrent=api.applyNativeSnapshot(ids[1],fixture);
                  if(!finishFetch)throw Error("missing delayed fixture GET");
                  finishFetch(new Response("",{status:404}));
                  const staleResult=await outstanding;
                  const staleCached=state.nativeSnapshotNotFound.has(ids[1]);
                  const retained=inspect();
                  // Simulate the existing in-memory eviction; rehydrate normally
                  // using the same owner-bound request ID, never a new generation.
                  state.nativeSnapshots.delete(ids[1]);phase="available";
                  const restored=await api.hydrateNativeSnapshotOnce(ids[1]);
                  const restoredView=inspect();

                  selected=messages[2];phase="absent";
                  const absent=await api.hydrateNativeSnapshotOnce(ids[2]);
                  const absentCached=state.nativeSnapshotNotFound.has(ids[2]);
                  const callsBefore=requests.length;
                  const duplicate=await api.hydrateNativeSnapshotOnce(ids[2]);
                  return {first,earlyCached,later,earlyView,concurrent,staleResult,staleCached,retained,
                    restored,restoredView,absent,absentCached,duplicate,
                    duplicateRequests:requests.length-callsBefore,requests,
                    inFlight:state.nativeSnapshotHydrationInFlight.size};
                }""", source)
                assert result["first"] is False and result["earlyCached"] is False, engine_name
                assert result["later"] is True, engine_name
                assert result["concurrent"] is True and result["staleResult"] is False, engine_name
                assert result["staleCached"] is False and result["restored"] is True, engine_name
                for view in ("earlyView", "retained", "restoredView"):
                    assert result[view] == {"table": 1, "cells": ["Item", "Count", "Apple", "2"],
                                            "verified": True}, (engine_name, view)
                assert result["absent"] is False and result["absentCached"] is True, engine_name
                assert result["duplicate"] is False and result["duplicateRequests"] == 0, engine_name
                assert result["inFlight"] == 0, engine_name
                assert len(result["requests"]) == 8, engine_name
                assert all(row["method"] == "GET" and row["owner"] == "fixture-owner"
                           and row["credentials"] == "same-origin" for row in result["requests"]), engine_name
            finally:
                browser.close()


def test_clipped_provisional_cache_reload_in_chromium_firefox_webkit() -> None:
    """Use real localStorage, page reload and exact same-request SSE recovery."""
    client = (RENDERER.parent / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_CONVERSATIONS", "MAX_MESSAGES", "MAX_LOCAL_MESSAGES",
                                       "MAX_LOCAL_HISTORY_CHARS", "MAX_LOCAL_MESSAGE_CHARS",
                                       "MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "LOCAL_TRUNCATION_NOTICE", "ASSISTANT_TRUNCATION_NOTICE"))
    source = "\n".join([
        constants,
        client[client.index("  function id("):
               client.index("  const CLIENT_DIAGNOSTIC_DETAIL_KEYS")],
        client[client.index("  function limitAssistantText("):
               client.index("  async function syncServerConversations(")],
        client[client.index("  function appendDelta("):
               client.index("  function applyToolEvent(")],
        client[client.index("  function consumeSseFrame("):
               client.index("  function recoveryStatusLabel(")],
    ])
    setup = r"""({source,dirty,ordinary})=>{
      const state={storageKey:"fixture-owner-history",selectedModel:"fixture",conversations:[],
        activeConversationId:"active",dirtyConversationIds:new Set(dirty?["recovering"]:[]),
        user:{user_id:"fixture-owner"},outboxEntries:new Map()};
      const api=Function("state","toast",source+"\nreturn {persistHistorySnapshot,LOCAL_TRUNCATION_NOTICE};")
        (state,msg=>{throw Error("unexpected storage warning: "+msg);});
      const notice=api.LOCAL_TRUNCATION_NOTICE;
      // Actual 1.2M history limit with four newer full cache-size replies.
      const prefix=notice+"a".repeat(175999-notice.length);
      const content=prefix+"😀tail";
      const active={id:"active",updatedAt:"2027-01-02T00:00:02Z",messages:
        Array.from({length:4},(_,i)=>({id:"full-"+i,role:"assistant",content:"x".repeat(256000),
          pending:false,recoveryStatus:"completed"}))};
      const message={id:"partial",role:"assistant",requestId:"req_fixture_cache_1234",content,
        pending:!ordinary,provisionalRecoveryText:!ordinary,
        recoveryStatus:ordinary?"completed":"recovering",lastEventId:7};
      state.conversations=[active,{id:"recovering",updatedAt:"2027-01-02T00:00:01Z",messages:[message]}];
      api.persistHistorySnapshot();
      const raw=JSON.parse(localStorage.getItem(state.storageKey));
      const cached=raw.find(row=>row.id==="recovering").messages[0];
      return {unchanged:message.content===content,cachedPrefix:cached.content===prefix,
        ordinaryNotice:cached.content.endsWith(notice),bodyLength:cached.content.length,
        outboxes:Object.keys(localStorage).filter(key=>key.startsWith(state.storageKey+".pending.v1.")).length};
    }"""
    reload = r"""({source,dirty,ordinary})=>{
      const state={storageKey:"fixture-owner-history",selectedModel:"fixture",user:{user_id:"fixture-owner"}};
      const api=Function("state","toast",source+"\nreturn {loadHistory,consumeSseFrame,LOCAL_TRUNCATION_NOTICE};")
        (state,msg=>{throw Error("unexpected storage warning: "+msg);});
      const notice=api.LOCAL_TRUNCATION_NOTICE;
      const prefix=notice+"a".repeat(175999-notice.length);
      const full=prefix+"😀tail";
      const message=api.loadHistory().find(row=>row.id==="recovering").messages[0];
      const before={exact:message.content===(dirty?full:prefix),notice:message.content.endsWith(notice),
        request:message.requestId,cursor:message.lastEventId,pending:message.pending,
        provisional:message.provisionalRecoveryText===true,status:message.recoveryStatus,
        outbox:state.dirtyConversationIds.has("recovering")};
      if(ordinary) return {before};
      const frame=(id,event,data)=>"id: "+id+"\nevent: "+event+"\ndata: "+JSON.stringify(data)+"\n\n";
      const update=api.consumeSseFrame(frame(8,"recovery.partial.snapshot",
        {partial_text_unverified:true,partial_text:full+" more"}),message);
      const recovered=message.content===full+" more"&&message.provisionalRecoveryText===true&&
        message.pending===true&&message.lastEventId===8&&!update;
      api.consumeSseFrame(frame(9,"recovery.partial.snapshot",
        {partial_text_unverified:true,partial_text:"different "+full}),message);
      const divergent=message.content===full+" more"&&message.lastEventId===9;
      api.consumeSseFrame(frame(10,"delivery.delta",{delta:"canonical"}),message);
      return {before,recovered,divergent,
        canonical:message.content==="canonical"&&!message.provisionalRecoveryText&&message.lastEventId===10&&message.pending};
    }"""
    url = "https://webchat-cache-fixture.invalid/"
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                # Separate fresh contexts per control; only fixture document
                # navigation is fulfilled, all network requests are aborted.
                for dirty, ordinary in ((False, False), (True, False), (False, True)):
                    context = browser.new_context()
                    page = context.new_page()
                    page.route("**/*", lambda route: route.fulfill(
                        status=200, content_type="text/html", body="<main>fixture</main>"
                    ) if route.request.url == url and route.request.is_navigation_request() else route.abort())
                    page.goto(url)
                    args = {"source": source, "dirty": dirty, "ordinary": ordinary}
                    cached = page.evaluate(setup, args)
                    assert cached["unchanged"] and cached["outboxes"] == int(dirty), (engine_name, cached)
                    assert cached["cachedPrefix"] == (not ordinary), (engine_name, cached)
                    assert cached["ordinaryNotice"] == ordinary, (engine_name, cached)
                    assert cached["bodyLength"] == (176000 if ordinary else 175999), (engine_name, cached)
                    # Actual document reload, no in-memory fixture state.
                    page.reload()
                    result = page.evaluate(reload, args)
                    assert result["before"] == {
                        "exact": not ordinary, "notice": ordinary,
                        "request": "req_fixture_cache_1234", "cursor": 7,
                        "pending": not ordinary, "provisional": not ordinary,
                        "status": "completed" if ordinary else "recovering", "outbox": dirty,
                    }, (engine_name, dirty, ordinary, result)
                    if not ordinary:
                        assert result["recovered"] and result["divergent"] and result["canonical"], (engine_name, result)
                    context.close()
            finally:
                browser.close()


def test_canonical_pending_cache_reservation_reload_in_chromium_firefox_webkit() -> None:
    """Preserve complete consumed bodies across cache pressure and actual reload."""
    client = (RENDERER.parent / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_CONVERSATIONS", "MAX_MESSAGES", "MAX_LOCAL_MESSAGES",
                                       "MAX_LOCAL_HISTORY_CHARS", "MAX_LOCAL_MESSAGE_CHARS",
                                       "MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "LOCAL_TRUNCATION_NOTICE", "ASSISTANT_TRUNCATION_NOTICE"))
    source = "\n".join([
        constants,
        client[client.index("  function id("):
               client.index("  const CLIENT_DIAGNOSTIC_DETAIL_KEYS")],
        client[client.index("  function limitAssistantText("):
               client.index("  async function syncServerConversations(")],
        client[client.index("  function appendDelta("):
               client.index("  function applyToolEvent(")],
        client[client.index("  function consumeSseFrame("):
               client.index("  function recoveryStatusLabel(")],
    ])
    setup = r"""({source,count})=>{
      const state={storageKey:"fixture-owner-history",selectedModel:"fixture",conversations:[],
        activeConversationId:"active",dirtyConversationIds:new Set(),
        user:{user_id:"fixture-owner"},outboxEntries:new Map()};
      const api=Function("state","toast",source+"\nreturn {persistHistorySnapshot,LOCAL_TRUNCATION_NOTICE};")
        (state,msg=>{throw Error("unexpected storage warning: "+msg);});
      const active={id:"active",updatedAt:"2027-01-02T00:00:02Z",messages:
        Array.from({length:4},(_,i)=>({id:"full-"+i,role:"assistant",content:"x".repeat(256000),
          pending:false,recoveryStatus:"completed"}))};
      const pending=Array.from({length:count},(_,i)=>({
        id:"pending-"+i,role:"assistant",requestId:"req_fixture_canonical_"+i,
        content:String(i).repeat(239998)+"😀",pending:true,recoveryStatus:"recovering",lastEventId:7+i
      }));
      state.conversations=[active,{id:"recovering",updatedAt:"2027-01-02T00:00:01Z",messages:pending}];
      const before=JSON.stringify(state.conversations);
      api.persistHistorySnapshot();
      const raw=JSON.parse(localStorage.getItem(state.storageKey));
      const cached=raw.find(row=>row.id==="recovering").messages;
      return {unchanged:JSON.stringify(state.conversations)===before,
        exact:cached.length===pending.length&&cached.every((m,i)=>m.content===pending[i].content&&
          m.requestId===pending[i].requestId&&m.lastEventId===pending[i].lastEventId),
        ordinaryNotice:raw.find(row=>row.id==="active").messages.some(m=>m.content.endsWith(api.LOCAL_TRUNCATION_NOTICE)),
        aggregate:raw.flatMap(row=>row.messages).reduce((sum,m)=>sum+m.content.length,0),
        outboxes:Object.keys(localStorage).filter(key=>key.startsWith(state.storageKey+".pending.v1.")).length};
    }"""
    reload = r"""({source,count})=>{
      const state={storageKey:"fixture-owner-history",selectedModel:"fixture",user:{user_id:"fixture-owner"}};
      const api=Function("state","toast",source+"\nreturn {loadHistory,consumeSseFrame};")
        (state,msg=>{throw Error("unexpected storage warning: "+msg);});
      const messages=api.loadHistory().find(row=>row.id==="recovering").messages;
      return {count:messages.length,results:messages.map((m,i)=>{
        const body=String(i).repeat(239998)+"😀";
        const identity=m.id==="pending-"+i&&m.requestId==="req_fixture_canonical_"+i;
        const before=m.content===body&&m.lastEventId===7+i&&m.pending===true&&
          m.recoveryStatus==="recovering"&&m.provisionalRecoveryText!==true;
        const update=api.consumeSseFrame("id: "+(8+i)+"\nevent: delivery.delta\ndata: "+
          JSON.stringify({delta:" tail "+i})+"\n\n",m);
        return {identity,before,after:m.content===body+" tail "+i&&m.lastEventId===8+i&&
          m.pending===true&&m.provisionalRecoveryText!==true&&!update};
      }),outbox:state.dirtyConversationIds.has("recovering")};
    }"""
    url = "https://webchat-canonical-cache-fixture.invalid/"
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                # One body and four independent request bodies (960k) fit the
                # same 1.2M budget only if ordinary history yields space.
                for count in (1, 4):
                    context = browser.new_context()
                    try:
                        page = context.new_page()
                        page.route("**/*", lambda route: route.fulfill(
                            status=200, content_type="text/html", body="<main>fixture</main>"
                        ) if route.request.url == url and route.request.is_navigation_request() else route.abort())
                        page.goto(url)
                        args = {"source": source, "count": count}
                        cached = page.evaluate(setup, args)
                        assert cached == {"unchanged": True, "exact": True, "ordinaryNotice": True,
                                          "aggregate": 1200000, "outboxes": 0}, (engine_name, count, cached)
                        page.reload()
                        result = page.evaluate(reload, args)
                        assert result == {"count": count, "results": [
                            {"identity": True, "before": True, "after": True} for _ in range(count)
                        ], "outbox": False}, (engine_name, count, result)
                    finally:
                        context.close()
            finally:
                browser.close()


def test_active_recovery_poll_cursor_survives_browser_reload() -> None:
    """Exercise actual browser fetch, recovery callbacks, cache and replay."""
    import json
    from urllib.parse import parse_qs, urlsplit

    root = RENDERER.parent
    client = (root / "chat_client_v1.js").read_text(encoding="utf-8")
    constants = "\n".join(next(line for line in client.splitlines() if line.startswith("  const " + name + " ="))
                          for name in ("MAX_CONVERSATIONS", "MAX_MESSAGES", "MAX_LOCAL_MESSAGES",
                                       "MAX_LOCAL_HISTORY_CHARS", "MAX_LOCAL_MESSAGE_CHARS",
                                       "MAX_ASSISTANT_MESSAGE_CHARS", "MAX_USER_MESSAGE_CHARS",
                                       "LOCAL_TRUNCATION_NOTICE", "ASSISTANT_TRUNCATION_NOTICE"))
    source = "\n".join([
        constants,
        client[client.index("  function id("):client.index("  const CLIENT_DIAGNOSTIC_DETAIL_KEYS")],
        client[client.index("  function limitAssistantText("):client.index("  async function syncServerConversations(")],
        client[client.index("  function appendDelta("):client.index("  class StreamResponseError")],
        client[client.index("  function consumeSseFrame("):client.index("  function recoveryStatusLabel(")],
        client[client.index("  function makeRecoveryController("):client.index("  function assistantMessageForRequest(")],
    ])
    exercise = r"""async ({source,reload})=>{
      const state={user:{user_id:"fixture-owner"},storageKey:"fixture-owner-history",selectedModel:"fixture",
        activeConversationId:"conversation",conversations:[],dirtyConversationIds:new Set(),
        outboxEntries:new Map(),recoveryInFlight:new Set()};
      const realRecovery=window.Chat2APIStreamRecoveryV1;
      const recoveryWindow={crypto:window.crypto,location:window.location,Chat2APIStreamRecoveryV1:{
        create:options=>realRecovery.create({...options,pollIntervalMs:250,maxDurationMs:10000})
      }};
      const api=Function("state","window","toast",source+`
        function currentConversation(){return state.conversations[0];}
        function renderMessages(){}
        function resizeComposer(){}
        function applyMessageReferences(){}
        function saveHistory(){persistHistorySnapshot();}
        return {loadHistory,recoverPendingMessage};
      `)(state,recoveryWindow,msg=>{throw Error("unexpected warning "+msg);});
      const requestId="req_fixture_bodyless_542";
      const prefix="A😀";
      if(reload)state.conversations=api.loadHistory();
      else state.conversations=[{id:"conversation",updatedAt:"2027-01-02T00:00:01Z",
        messages:[{id:"message_fixture_542",role:"assistant",requestId,content:prefix,pending:true,
          recoveryStatus:"recovering",lastEventId:7}]}];
      const row=state.conversations[0],reply=row.messages[0];
      const inspect=()=>({identity:reply.id==="message_fixture_542"&&reply.requestId===requestId,
        content:reply.content,cursor:reply.lastEventId,pending:reply.pending,
        provisional:reply.provisionalRecoveryText===true});
      const before=inspect();
      const result=await api.recoverPendingMessage(row,reply);
      const cache=JSON.parse(localStorage.getItem(state.storageKey))[0].messages[0];
      return {before,after:inspect(),status:result.status,cached:cache.content===reply.content&&
        cache.lastEventId===reply.lastEventId&&cache.requestId===requestId&&cache.pending===reply.pending,
        inFlight:state.recoveryInFlight.size};
    }"""
    origin = "https://webchat-bodyless-recovery-fixture.invalid"
    request_id = "req_fixture_bodyless_542"
    base = origin + "/api/user/chat/requests/" + request_id
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            browser = getattr(playwright, engine_name).launch(
                headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                cases = [
                    {"status": "queued", "phase": "admission"},
                    {"status": "running", "phase": "finalizing"},
                    *({"status": "running", "phase": "generating", "partial_text_available": True,
                       "partial_text_unverified": True, "partial_text": text}
                      for text in ("A😀 B", "A😀", "A", "different longer snapshot")),
                ]
                for active in cases:
                    context = browser.new_context()
                    phase = "first"
                    polls = 0
                    calls = []

                    def route_fixture(route):
                        nonlocal polls
                        req = route.request
                        if req.url == origin + "/" and req.is_navigation_request():
                            return route.fulfill(status=200, content_type="text/html", body="<main>fixture</main>")
                        if req.method != "GET" or not req.url.startswith(base + "/"):
                            return route.abort()
                        calls.append((phase, req.url, req.method, req.headers.get("last-event-id")))
                        if req.url.startswith(base + "/events?"):
                            if phase == "first":
                                return route.fulfill(status=503, body="")
                            after = int(parse_qs(urlsplit(req.url).query)["after"][0])
                            frames = "".join(f"id: {i}\nevent: delivery.delta\ndata: "
                                             + json.dumps({"delta": text}) + "\n\n"
                                             for i, text in ((8, " B"), (9, " C")) if i > after)
                            return route.fulfill(status=200, content_type="text/event-stream", body=frames)
                        if req.url == base + "/recovery":
                            if phase == "final":
                                return route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"request_id": request_id, "status": "completed",
                                        "terminal": True, "response_text_available": True,
                                        "response_text": "A😀 B C final"}))
                            if phase == "first" and polls == 0:
                                polls += 1
                                return route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"request_id": request_id, "terminal": False, "active": True,
                                        "recoverable": True, "last_event_id": 9, "retry_after_ms": 250,
                                        "response_text": "", "response_text_available": False, **active}))
                            return route.fulfill(status=200, content_type="application/json", body="{")
                        return route.abort()

                    try:
                        page = context.new_page()
                        page.route("**/*", route_fixture)
                        # Load the exact checked-in controller after each real document load.
                        page.goto(origin + "/")
                        page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                        before = page.evaluate(exercise, {"source": source, "reload": False})
                        phase = "second"
                        page.reload()
                        page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                        after = page.evaluate(exercise, {"source": source, "reload": True})
                        phase = "final"
                        page.reload()
                        page.add_script_tag(path=str(root / "chat_stream_recovery_v1.js"))
                        final = page.evaluate(exercise, {"source": source, "reload": True})
                        initial = {"identity": True, "content": "A😀", "cursor": 7,
                                   "pending": True, "provisional": False}
                        recovered = {**initial, "content": "A😀 B C", "cursor": 9}
                        assert before == {"before": initial, "after": initial, "status": "invalid_response",
                                          "cached": True, "inFlight": 0}, (engine_name, active, before)
                        assert after == {"before": initial, "after": recovered, "status": "invalid_response",
                                         "cached": True, "inFlight": 0}, (engine_name, active, after)
                        assert final == {"before": recovered,
                                         "after": {**recovered, "content": "A😀 B C final", "pending": False},
                                         "status": "completed", "cached": True, "inFlight": 0}, (engine_name, active, final)
                        assert calls == [
                            ("first", base + "/events?after=7", "GET", "7"),
                            ("first", base + "/recovery", "GET", None),
                            ("first", base + "/recovery", "GET", None),
                            ("second", base + "/events?after=7", "GET", "7"),
                            ("second", base + "/recovery", "GET", None),
                            ("final", base + "/events?after=9", "GET", "9"),
                            ("final", base + "/recovery", "GET", None),
                        ], (engine_name, active, calls)
                    finally:
                        context.close()
            finally:
                browser.close()
