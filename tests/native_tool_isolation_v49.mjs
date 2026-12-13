import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(
  new URL("../chrome_extension/content_native_tool_stream_v63.js", import.meta.url),
  "utf8",
);

function harness() {
  const events = [];
  let listener = null;
  let stopClicked = false;
  const active = {requestId:"req_native_tool_guard_1",cancelled:false};
  const stopButton = {
    disabled:false,
    getAttribute:() => null,
    click() { stopClicked = true; },
  };
  const context = {
    chrome:{
      runtime:{
        sendMessage:async message => {
          if (message?.type === "chat2api.event") events.push(message.event);
          return {ok:true};
        },
      },
    },
    document:{
      querySelector:() => stopButton,
    },
    addEventListener(type, callback) {
      if (type === "message") listener = callback;
    },
    __CHAT2API_REQUEST_CONTENT_V6__:{active},
  };
  vm.createContext(context);
  vm.runInContext(source, context, {filename:"content_native_tool_stream_v63.js"});
  const globalObject = vm.runInContext("globalThis", context);
  return {
    events, active,
    get stopClicked() { return stopClicked; },
    dispatch(detail) {
      assert.equal(typeof listener, "function");
      listener({source:globalObject,data:{
        source:"chat2api-native-tool-stream-v63",
        revision:63,
        ...detail,
      }});
    },
  };
}

test("native GitHub tool call aborts the Worker request and emits an audit event", async () => {
  const h = harness();
  h.dispatch({
    phase:"tool-call",
    tool_name:"github.search_repositories",
    call_id:"native-call-1",
    arguments:"{}",
    status:"running",
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.active.cancelled, true);
  assert.equal(h.stopClicked, true);
  assert.equal(h.active.nativeExternalToolViolation.provider, "github");
  const audit = h.events.find(event => event?.type === "chat.diagnostics");
  assert.ok(audit);
  assert.equal(audit.diagnostics.native_external_tool_violation, true);
  assert.equal(audit.diagnostics.native_external_tool_abort_requested, true);
  assert.equal(audit.diagnostics.native_external_tool_prevented_before_execution, false);
});

test("ordinary built-in web tools are not blocked by the external-account guard", async () => {
  const h = harness();
  h.dispatch({
    phase:"tool-call",
    tool_name:"web.run",
    call_id:"web-call-1",
    arguments:"{}",
    status:"running",
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(h.active.cancelled, false);
  assert.equal(h.stopClicked, false);
  assert.equal(h.events.some(event => event?.type === "chat.diagnostics"), false);
  assert.equal(h.events.some(event => event?.type === "chat.tool.call"), true);
});


// A composer layout wrapper or editable draft is not an integration chip.
// Real selected provider controls remain blocked.
const isolationSource=fs.readFileSync(new URL("../chrome_extension/content_tool_isolation_v49.js", import.meta.url),"utf8");
test("ordinary composer wrappers do not masquerade as selected connected apps",()=>{
  const start=isolationSource.indexOf("  function isSelectedAppControl(");
  const end=isolationSource.indexOf("  function selectedAppControls(",start);
  const ctx={
    visible:()=>true,
    labelOf:node=>node.label||"",
    attributesOf:node=>Object.values(node.attrs).join(" "),
    providerLabel:/github|gmail|slack/i,
    integrationContext:/plugin|connector|app|integration/i,
  };
  vm.createContext(ctx);
  const classify=vm.runInContext(isolationSource.slice(start,end)+"\nisSelectedAppControl",ctx);
  const node=(tagName,attrs,label="",id="")=>({tagName,attrs,label,id,getAttribute:key=>attrs[key]||null});
  assert.equal(classify(node("DIV",{class:"composer-wrapper", "data-testid":"composer-wrapper"},"Plugin policy Github")),false);
  assert.equal(classify(node("DIV",{contenteditable:"true",class:"ProseMirror app-wrapper"},"GitHub","prompt-textarea")),false);
  assert.equal(classify(node("BUTTON",{"aria-pressed":"true",class:"app-chip"},"GitHub")),true);
  assert.equal(classify(node("DIV",{class:"connector-pill"},"Gmail")),true);
  assert.equal(classify(node("BUTTON",{},"GitHub")),true);
  assert.equal(classify(node("BUTTON",{"aria-pressed":"true",class:"think-mode"},"Think")),false);
});

test("Worker preflight requires a composer and no unresolved connected app surfaces", () => {
  const start = isolationSource.indexOf("  function inspectSurfaces(");
  const end = isolationSource.indexOf("  function scan(", start);
  assert.ok(start >= 0 && end > start);
  let composer = null, controls = [], dialogs = [];
  const inspect = vm.runInNewContext(isolationSource.slice(start, end) + "\ninspectSurfaces", {
    composerRoot: () => composer,
    selectedAppControls: () => controls,
    candidateRoots: () => dialogs,
    classify: root => root.isConnectionDialog,
  });
  assert.equal(inspect().composer_present, false);
  assert.equal(inspect().safe_to_dispatch, false, "missing composer must block dispatch");
  composer = {};
  assert.equal(inspect().safe_to_dispatch, true, "a clean composer is ready");
  controls = [{}];
  assert.equal(inspect().selected_app_controls, 1);
  assert.equal(inspect().safe_to_dispatch, false, "selected app control must block dispatch");
  controls = [];
  dialogs = [{isConnectionDialog:true}];
  assert.equal(inspect().unresolved_connection_dialogs, 1);
  assert.equal(inspect().safe_to_dispatch, false, "unresolved connection dialog must block dispatch");
});


test("alternate composer structures retain full connected-app isolation", () => {
  const start=isolationSource.indexOf("  function composerRoot(");
  const end=isolationSource.indexOf("  function isSelectedAppControl(",start);
  assert.ok(start>=0 && end>start);
  const loginSource=fs.readFileSync(new URL("../chrome_extension/content_login_v27.js",import.meta.url),"utf8");
  const resolveStart=loginSource.indexOf("  const COMPOSER_SELECTORS");
  const resolveEnd=loginSource.indexOf("  function composer()",resolveStart);
  assert.ok(resolveStart>=0 && resolveEnd>resolveStart);
  const inspectStart=isolationSource.indexOf("  function inspectSurfaces(");
  const inspectEnd=isolationSource.indexOf("  function scan(",inspectStart);
  function fixture({id="",kind="lexical",control=true,semantic=false,hiddenControl=false,explicit=false,hidden=false,dialog=false,chip=false,layoutless=false,hiddenScope=false,deepForm=false,formControl=false}={}){
    const empty=()=>[];
    const body={tagName:"BODY",querySelectorAll:empty}, docRoot={tagName:"HTML",querySelectorAll:empty};
    const root={tagName:"DIV",parentElement:body,layoutless,closest:()=>hiddenScope?{}:null,querySelectorAll:selector=>control && (!semantic || selector.includes("Start voice mode"))?[{hidden:hiddenControl}]:[],contains:()=>true};
    const form=deepForm?{tagName:"FORM",parentElement:body,closest:()=>null,contains:()=>true,
      querySelectorAll:()=>formControl?[{hidden:hiddenControl}]:[]}:null;
    let wrapper={tagName:"DIV",parentElement:root,querySelectorAll:empty};
    if(deepForm){
      wrapper=form;
      for(let i=0;i<9;i++)wrapper={tagName:"DIV",parentElement:wrapper,querySelectorAll:empty};
    }
    const editor={tagName:kind==="textarea"?"TEXTAREA":"DIV",id,parentElement:wrapper,hidden,querySelectorAll:empty,closest(selector){
      if(selector.includes("role='dialog'"))return dialog?{}:null;
      if(selector.includes("aria-hidden"))return hiddenScope?{}:null;
      if(selector.includes("unified-composer"))return explicit?root:null;
      return selector==="form"?(form||(id==="prompt-textarea"?root:null)):null;
    }};
    const document={body,documentElement:docRoot,querySelectorAll(selector){
      if(id==="prompt-textarea")return selector==="#prompt-textarea"?[editor]:[];
      if(kind==="textarea")return selector==="textarea[placeholder]"?[editor]:[];
      return selector.includes("data-lexical-editor")?[editor]:[];
    }};
    const context={document,visible:n=>!n.hidden&&!n.layoutless,getComputedStyle:n=>({display:n.layoutless?"contents":"block",visibility:"visible",opacity:"1"}),selectedAppControls:r=>r&&chip?[{}]:[],
      candidateRoots:()=>[],classify:()=>null};
    return vm.runInNewContext(loginSource.slice(resolveStart,resolveEnd)+
      "\nglobalThis.__CHAT2API_LOGIN_DETECTOR_V27__={resolveComposer};\n"+
      isolationSource.slice(start,end)+isolationSource.slice(inspectStart,inspectEnd)+"\ninspectSurfaces()",context);
  }
  assert.equal(fixture({id:"prompt-textarea",control:false}).safe_to_dispatch,true);
  assert.equal(fixture({explicit:true,control:false}).safe_to_dispatch,true);
  assert.equal(fixture().safe_to_dispatch,true,"visible Lexical editor with chat controls");
  assert.equal(fixture({kind:"textarea"}).safe_to_dispatch,true,"alternate textarea with chat controls");
  assert.equal(fixture({semantic:true}).safe_to_dispatch,true,"idle alternate editor with semantic voice control");
  assert.equal(fixture({hiddenControl:true}).safe_to_dispatch,false,"hidden chat controls cannot prove generic editor");
  assert.equal(fixture({control:false}).safe_to_dispatch,false,"generic editor alone is not chat composer");
  const deep=fixture({deepForm:true,control:false,formControl:true});
  assert.equal(deep.safe_to_dispatch,true,"recognized chat control in actual form beyond bounded ancestor walk");
  assert.equal(deep.composer_probe.form_control_matches,1);
  assert.equal(fixture({deepForm:true,control:false}).safe_to_dispatch,false,"deep arbitrary form without chat control remains blocked");
  assert.equal(fixture({deepForm:true,control:false,formControl:true,hiddenControl:true}).safe_to_dispatch,false,"hidden deep form control cannot authorize dispatch");
  assert.equal(fixture({deepForm:true,control:false,formControl:true,chip:true}).safe_to_dispatch,false,"deep form with selected app still blocks");
  assert.equal(fixture({kind:"textarea",control:false}).safe_to_dispatch,false,"search or login fields cannot qualify");
  assert.equal(fixture({hidden:true}).safe_to_dispatch,false);
  assert.equal(fixture({dialog:true}).safe_to_dispatch,false);
  assert.equal(fixture({chip:true}).safe_to_dispatch,false,"alternate composer still blocks provider chips");
  assert.equal(fixture({explicit:true,layoutless:true,control:false}).safe_to_dispatch,true,"visible editor inside layoutless explicit scope");
  assert.equal(fixture({id:"prompt-textarea",layoutless:true,control:false}).safe_to_dispatch,true,"canonical form needs no layout box");
  assert.equal(fixture({layoutless:true}).safe_to_dispatch,true,"visible chat controls inside layoutless wrapper");
  assert.equal(fixture({explicit:true,layoutless:true,chip:true}).safe_to_dispatch,false,"layoutless scope still scans provider chips");
  assert.equal(fixture({explicit:true,layoutless:true,hiddenScope:true}).safe_to_dispatch,false,"hidden or inert scope cannot qualify");
});


// Minimal DOM contract transcribed from the reported responsive home composer.
// No account data, page text, generated IDs, or dynamic classes are retained.
test("responsive home Composer recognizes markdown editor plus localized-independent controls",()=>{
  const loginSource=fs.readFileSync(new URL("../chrome_extension/content_login_v27.js",import.meta.url),"utf8");
  const a=loginSource.indexOf("  const COMPOSER_SELECTORS");
  const b=loginSource.indexOf("  function composer()",a);
  const c=isolationSource.indexOf("  function composerRoot(");
  const d=isolationSource.indexOf("  function isSelectedAppControl(",c);
  const e=isolationSource.indexOf("  function inspectSurfaces(");
  const f=isolationSource.indexOf("  function scan(",e);
  assert.ok(a>=0&&b>a&&c>=0&&d>c&&e>=0&&f>e);
  function fixture({control=true,hiddenControl=false,hiddenEditor=false,hiddenFooter=false,dialog=false,chip=false,duplicate=false,markdown=true,input=true,form=true}={}){
    const no=()=>null;
    const empty=()=>[];
    const body={tagName:"BODY",querySelectorAll:empty};
    const docRoot={tagName:"HTML",querySelectorAll:empty};
    const formNode={tagName:"FORM",parentElement:body,closest:no,contains:()=>true,querySelectorAll:empty};
    const footer={tagName:"DIV",parentElement:formNode,hidden:hiddenFooter,closest:()=>null,contains:()=>true,querySelectorAll:selector=>{
      if(selector.includes("data-composer-markdown"))return duplicate?[editor,other]:[editor];
      if(selector.includes("data-composer-voice-start"))return control?[voice,add]:[];
      return [];
    }};
    const inputNode={tagName:"DIV",parentElement:footer,contains:()=>true,querySelectorAll:empty};
    const makeEditor=()=>({tagName:"DIV",id:"",parentElement:inputNode,hidden:hiddenEditor,querySelectorAll:empty,
      matches:selector=>selector.includes("data-composer-markdown")?markdown:selector===".ProseMirror",
      closest:selector=>{
        if(selector==="[data-composer-footer-responsive]")return footer;
        if(selector==="[data-composer-input]")return input?inputNode:null;
        if(selector==="form")return form?formNode:null;
        if(selector.includes("role='dialog'"))return dialog?{}:null;
        if(selector.includes("aria-hidden"))return hiddenFooter?{}:null;
        return null;
      }});
    const editor=makeEditor(),other=makeEditor();
    const voice={tagName:"BUTTON",hidden:hiddenControl,closest:no};
    const add={tagName:"BUTTON",hidden:hiddenControl,closest:no};
    const document={body,documentElement:docRoot,querySelectorAll:selector=>
      selector.includes("ProseMirror")||selector.includes("role='textbox'")?(duplicate?[editor,other]:[editor]):[]};
    const context={document,visible:n=>!n.hidden,getComputedStyle:n=>({display:"block",visibility:"visible",opacity:"1"}),
      selectedAppControls:r=>r&&chip?[{}]:[],candidateRoots:()=>[],classify:()=>null};
    return vm.runInNewContext(loginSource.slice(a,b)+"\nglobalThis.__CHAT2API_LOGIN_DETECTOR_V27__={resolveComposer};\n"+
      isolationSource.slice(c,d)+isolationSource.slice(e,f)+"\ninspectSurfaces()",context);
  }
  const good=fixture();
  assert.equal(good.composer_probe.strategy,"responsive_composer");
  assert.equal(good.composer_probe.unique_editor_count,1,"ProseMirror and textbox selectors identify the same editor");
  assert.equal(good.composer_probe.responsive_structure_matches,1);
  assert.equal(good.safe_to_dispatch,true);
  for(const options of [{control:false},{hiddenControl:true},{hiddenEditor:true},{hiddenFooter:true},{dialog:true},{duplicate:true},{markdown:false},{input:false},{form:false},{chip:true}]){
    assert.equal(fixture(options).safe_to_dispatch,false,JSON.stringify(options));
  }
});


// Captured state sequence: empty → typed → disabled Stop → disabled/busy
// voice-start → idle voice-start. Use only structural allowlisted evidence.
test("responsive Composer busy evidence survives stop-to-voice transition",()=>{
  const login=fs.readFileSync(new URL("../chrome_extension/content_login_v27.js",import.meta.url),"utf8");
  const request=fs.readFileSync(new URL("../chrome_extension/content_request_v6.js",import.meta.url),"utf8");
  const draft=fs.readFileSync(new URL("../chrome_extension/content_draft_ownership_v43.js",import.meta.url),"utf8");
  const slice=(s,a,b)=>{const i=s.indexOf(a),j=s.indexOf(b,i+1);assert.ok(i>=0&&j>i);return s.slice(i,j);};
  const control=(attrs,disabled=false,hidden=false)=>({
    disabled,hidden,getAttribute:key=>attrs[key]??null,
    matches:selector=>selector==="[data-composer-voice-start='true']"&&attrs["data-composer-voice-start"]==="true",
    closest:()=>null
  });
  let controls=[],resolved=true;
  const footer={querySelectorAll:()=>controls};
  const scope={contains:node=>node===footer};
  const editor={closest:()=>footer};
  const ctx={resolveComposer:()=>resolved?{editor,scope}:nullResolution(),
    RESPONSIVE_FOOTER:"[data-composer-footer-responsive]",HIDDEN_SCOPE:"hidden",DIALOG_SCOPE:"dialog",
    visible:node=>!node.hidden,document:{querySelectorAll:()=>[]},stopButton:()=>null};
  function nullResolution(){return {editor:null,scope:null};}
  vm.createContext(ctx);
  vm.runInContext(slice(login,"  function composerGenerationBusy(","  function composer()")+
    "\nglobalThis.__CHAT2API_LOGIN_DETECTOR_V27__={composerGenerationBusy};\n"+
    slice(request,"  const isGenerating =","  // A redesigned ChatGPT page")+
    slice(draft,"  function generating()","  function removeAutomationAttachmentChips(")+
    "\nglobalThis.probe=()=>[composerGenerationBusy(),isGenerating(),generating()];",ctx);
  const verify=(nodes,expected)=>{controls=nodes;assert.deepEqual(Array.from(ctx.probe()),[expected,expected,expected]);};
  verify([],false);
  verify([control({"aria-label":"停止","aria-busy":"true"},true)],true);
  verify([control({"data-composer-voice-start":"true","aria-busy":"true","aria-disabled":"true"},true)],true);
  verify([control({"data-composer-voice-start":"true"})],false);
  verify([control({"data-composer-voice-start":"true","aria-busy":"true"})],false);
  verify([control({"aria-label":"停止"},true,true)],false);
  resolved=false;
  verify([control({"aria-label":"停止"},true)],false);
});
