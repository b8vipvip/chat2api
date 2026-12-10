import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const mainCode=readFileSync("chrome_extension/native_file_main_v210.js","utf8");
const contentCode=readFileSync("chrome_extension/content_native_file_v210.js","utf8");
const request=readFileSync("chrome_extension/content_request_v6.js","utf8");
const manifest=JSON.parse(readFileSync("chrome_extension/manifest.json","utf8"));

async function harness({bytes=new Uint8Array([80,75,3,4,0,1]),
  precreated=false, typedButtonOnly=false, mime="", fileName="Bookkeeping.xlsx",
  fileNames=null, wrongFirstName=null}={}) {
  let clicked=0, next=0, precreatedUrl=null;
  const names=Array.isArray(fileNames)&&fileNames.length?fileNames:[fileName];
  const listeners=new Map();
  const pageOrigin="https://chatgpt.com";
  const window={
    addEventListener(type,fn){const set=listeners.get(type)||new Set();set.add(fn);listeners.set(type,set);},
    removeEventListener(type,fn){listeners.get(type)?.delete(fn);},
    postMessage(data){
      queueMicrotask(()=>{
        for(const fn of [...(listeners.get("message")||[])])
          fn({source:window,origin:pageOrigin,data});
      });
    },
  };
  class FakeAnchor {
    constructor(){this.download="";this.href="";}
    getAttribute(name){return name==="href"?this.href:this[name]||"";}
    hasAttribute(name){return name==="download"&&Boolean(this.download);}
    click(){}
  }
  class FakeURL extends URL {}
  FakeURL.createObjectURL=()=> "blob:"+pageOrigin+"/"+(++next);
  FakeURL.revokeObjectURL=()=>{};
  const buttons=names.map(currentFileName=>({
    disabled:false,getAttribute(name){return name==="aria-label"?"Download":"";},
    parentElement:{parentElement:null,innerText:currentFileName,querySelectorAll:()=>[]},
    getBoundingClientRect:()=>({width:140,height:40}),
    click(){
      clicked++;
      const uri=precreatedUrl || FakeURL.createObjectURL(new Blob([bytes],{type:mime}));
      if (typedButtonOnly) return;
      if (wrongFirstName) {
        // One UI action can invoke a sibling anchor before the matching one.
        const unrelated=new FakeAnchor();
        unrelated.download=wrongFirstName;unrelated.href=uri;unrelated.click();
      }
      const anchor=new FakeAnchor();
      anchor.download=currentFileName;anchor.href=uri;anchor.click();
    },
  }));
  const scope={
    isConnected:true,
    closest:()=>({}),
    querySelectorAll(selector){return selector==="button,[role='button'],a[href],a[download]"?buttons:[];},
  };
  const context={
    window,document:{addEventListener(){}},location:{origin:pageOrigin,href:pageOrigin+"/c/demo"},
    URL:FakeURL,HTMLAnchorElement:FakeAnchor,Blob,TextDecoder,TextEncoder,Uint8Array,
    crypto:{randomUUID:()=>"01234567-89ab-cdef-0123-456789abcdef"},
    btoa,atob,queueMicrotask,Date,Math,Set,Map,Array,Number,String,Object,
    setTimeout,clearTimeout,getComputedStyle:()=>({display:"block",visibility:"visible"}),
  };
  runInNewContext(mainCode,context);
  if (precreated) precreatedUrl=FakeURL.createObjectURL(new Blob([bytes]));
  runInNewContext(contentCode,context);
  return {content:context.__CHAT2API_NATIVE_FILE_V210__,scope,clicked:()=>clicked,buttons};
}

test("current reply native click returns signed XLSX bytes and no stale replay",async()=>{
  const h=await harness();
  const one=await h.content.capture(h.scope,"req_cfile1");
  assert.equal(one.count,1);
  assert.equal(one.bytes,6);
  assert.match(one.text,/!\[📎 Bookkeeping\.xlsx\]\(data:application\/vnd/);
  const two=await h.content.capture(h.scope,"req_cfile1");
  assert.equal(two.count,1);
  assert.equal(h.clicked(),1);
  assert.equal(h.content.stats("req_another").count,0);
});

test("unverified scope never initiates a browser download",async()=>{
  const h=await harness();
  const result=await h.content.capture({...h.scope,closest:()=>null},"req_cfile2");
  assert.equal(result.count,0);
  assert.equal(h.clicked(),0);
});

test("file signature guard does not accept HTML relabeled XLSX",async()=>{
  const h=await harness({bytes:new TextEncoder().encode("<html>hello</html>")});
  const result=await h.content.capture(h.scope,"req_cfile3");
  assert.equal(result.count,0);
  assert.equal(result.error,"native-download-not-observed");
  assert.equal(result.failure_stages.xlsx,"download-signature-invalid");
  assert.equal(h.clicked(),1);
});

test("native hook remains observational; v6 alone owns terminal and required files",()=>{
  assert.ok(!mainCode.includes("chat.completed")&&!contentCode.includes("chat.completed"));
  assert.match(request,/fileReplyBoundary\.replyScope, active\.requestId/);
  assert.match(request,/allRequiredFileTypesDelivered/);
  assert.match(request,/response_native_file_handoff/);
  assert.ok(manifest.content_scripts.some(item=>item.world==="MAIN"&&item.js.includes("native_file_main_v210.js")));
  assert.ok(manifest.content_scripts.some(item=>item.world!=="MAIN"&&item.js.includes("content_native_file_v210.js")));
});

test("verified current-reply Download can capture a Blob created before arm",async()=>{
  const h=await harness({precreated:true});
  const result=await h.content.capture(h.scope,"req_cfile_precreated");
  assert.equal(result.count,1);
  assert.equal(result.bytes,6);
  assert.equal(h.clicked(),1);
});

test("file failure reasons are categorized and never contain URLs or model text",async()=>{
  const h=await harness({bytes:new TextEncoder().encode("<html>not an Office file</html>")});
  const result=await h.content.capture(h.scope,"req_failure_reason");
  assert.equal(result.count,0);
  assert.equal(result.failure_stages.xlsx,"download-signature-invalid");
  assert.ok(!JSON.stringify(result.failure_stages).includes("https://"));
  assert.match(request,/media_native_file_failure_stages/);
});

test("Office Blob created by a verified Download button without a link is captured",async()=>{
  for(const [fileName,mime] of [
    ["Bookkeeping.xlsx","application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
    ["Bookkeeping.pptx","application/vnd.openxmlformats-officedocument.presentationml.presentation"],
  ]){
    const h=await harness({typedButtonOnly:true,fileName,mime});
    const result=await h.content.capture(h.scope,"req_justcreated_"+fileName);
    assert.equal(result.count,1);
    assert.equal(result.bytes,6);
    assert.equal(h.clicked(),1);
  }
});
test("verified JSON export captures UTF-8 typed and generic Blob bytes without an anchor",async()=>{
  const bytes=new TextEncoder().encode('{"schedule":[{"time":"09:00","volunteers":12}]}');
  for(const mime of ["application/json;charset=utf-8","text/plain;charset=utf-8","application/octet-stream"]){
    const h=await harness({typedButtonOnly:true,fileName:"schedule.json",mime,bytes});
    const result=await h.content.capture(h.scope,"req_json_"+mime);
    assert.equal(result.count,1,mime);
    const raw=Buffer.from(result.text.match(/base64,([^)]*)/)[1],"base64");
    assert.deepEqual(raw,Buffer.from(bytes),"export original JSON bytes without reconstruction");
    assert.equal(h.clicked(),1);
  }
});
test("generic Blob path never accepts invalid JSON as a file",async()=>{
  const h=await harness({typedButtonOnly:true,fileName:"schedule.json",mime:"text/plain;charset=utf-8",
    bytes:new TextEncoder().encode("<html>preview</html>")});
  const result=await h.content.capture(h.scope,"req_json_invalid");
  assert.equal(result.count,0);
  assert.equal(result.failure_stages.json,"new-blob-signature-invalid");
});
test("MIME-less Blob without an anchor cannot be fabricated as an XLSX",async()=>{
  const h=await harness({typedButtonOnly:true,mime:""});
  const result=await h.content.capture(h.scope,"req_ambiguous");
  assert.equal(result.count,0);
  assert.equal(result.failure_stages.xlsx,"no-native-download-event");
});


function workbookHeaderBytes(names=["[Content_Types].xml","xl/workbook.xml"]) {
  const bytes=[];
  for(const name of names){
    const title=Array.from(new TextEncoder().encode(name));
    const header=new Array(30).fill(0);
    header.splice(0,4,80,75,3,4);
    header[26]=title.length&255; header[27]=title.length>>8;
    bytes.push(...header,...title);
  }
  return new Uint8Array(bytes);
}

test("armed current-reply octet-stream workbook requires verified OOXML entries",async()=>{
  const good=await harness({typedButtonOnly:true,mime:"application/octet-stream",
    bytes:workbookHeaderBytes()});
  const captured=await good.content.capture(good.scope,"req_workbook_ooxml");
  assert.equal(captured.count,1);
  assert.equal(good.clicked(),1);
  assert.deepEqual(Array.from(captured.captured_types),["xlsx"]);
  const fakeZip=await harness({typedButtonOnly:true,mime:"application/octet-stream",
    bytes:workbookHeaderBytes(["other/file.txt"])});
  const rejected=await fakeZip.content.capture(fakeZip.scope,"req_fake_workbook");
  assert.equal(rejected.count,0);
  assert.equal(rejected.failure_stages.xlsx,"new-blob-workbook-structure-invalid");
});


test("an unrelated earlier anchor must not consume the current PPTX download arm",async()=>{
  for (const wrongFirstName of ["Budget.xlsx", "old-slide-deck.pptx"]) {
    const h=await harness({fileName:"actual-deck.pptx",wrongFirstName});
    const result=await h.content.capture(h.scope,"req_armed_pptx_cross_anchor");
    assert.equal(result.count,1,wrongFirstName);
    assert.equal(result.bytes,6);
    assert.deepEqual(Array.from(result.captured_types),["pptx"]);
    assert.match(result.text,/actual-deck\.pptx/);
    assert.doesNotMatch(result.text,/old-slide-deck|Budget\.xlsx/);
    assert.equal(h.clicked(),1,"do not generate repeated download side-effects");
  }
});



test("verified audio/video download cards capture only allowlisted container signatures",async()=>{
  const samples=[
    ["voice.mp3","audio/mpeg",new Uint8Array([73,68,51,4,0,0,0,0,0,0,1])],
    ["voice.wav","audio/wav",new Uint8Array([82,73,70,70,16,0,0,0,87,65,86,69,1])],
    ["voice.m4a","audio/mp4",new Uint8Array([0,0,0,24,102,116,121,112,77,52,65,32,0,0,0,0])],
    ["voice.ogg","audio/ogg",new Uint8Array([79,103,103,83,0,2,1])],
    ["voice.opus","audio/ogg",new Uint8Array([79,103,103,83,0,2,...new Array(20).fill(0),1,19,...new TextEncoder().encode("OpusHead"),...new Array(11).fill(0)])],
    ["voice.flac","audio/flac",new Uint8Array([102,76,97,67,0,0,0,34])],
    ["clip.mp4","video/mp4",new Uint8Array([0,0,0,24,102,116,121,112,105,115,111,109,0,0,2,0])],
    ["clip.webm","video/webm",new Uint8Array([0x1a,0x45,0xdf,0xa3,1,2,3])],
  ];
  for(const [fileName,mime,bytes] of samples){
    const h=await harness({typedButtonOnly:true,fileName,mime,bytes});
    const result=await h.content.capture(h.scope,"req_media_"+fileName);
    assert.equal(result.count,1,fileName);
    assert.deepEqual(Array.from(result.captured_types),[fileName.split(".").pop()]);
    assert.ok(result.text.includes("data:"+mime+";base64,"));
    assert.equal(h.clicked(),1);
  }
});

test("audio/video file names do not admit mismatched media bytes",async()=>{
  const h=await harness({typedButtonOnly:true,fileName:"fake.mp4",mime:"video/mp4",
    bytes:new TextEncoder().encode("not a media container")});
  const result=await h.content.capture(h.scope,"req_media_bad_signature");
  assert.equal(result.count,0);
  assert.equal(result.failure_stages.mp4,"new-blob-signature-invalid");
});


test("verified PNG/JPEG/WebP/GIF download cards preserve file MIME and signatures",async()=>{
  const samples=[
    ["design.png","image/png",new Uint8Array([137,80,78,71,13,10,26,10,1,2])],
    ["design.jpg","image/jpeg",new Uint8Array([255,216,255,224,0,1])],
    ["design.webp","image/webp",new TextEncoder().encode("RIFF0000WEBP")],
    ["design.gif","image/gif",new TextEncoder().encode("GIF89a01")],
  ];
  for(const [fileName,mime,bytes] of samples){
    const h=await harness({typedButtonOnly:true,fileName,mime,bytes});
    const result=await h.content.capture(h.scope,"req_image_file_"+fileName);
    assert.equal(result.count,1,fileName);
    assert.equal(result.bytes,bytes.length,fileName);
    assert.deepEqual(Array.from(result.captured_types),[fileName.split(".").pop()]);
    assert.ok(result.text.includes("data:"+mime+";base64,"),fileName);
    assert.equal(h.clicked(),1,fileName);
  }
});


test("two sibling PNG design cards are captured as two independent files",async()=>{
  const bytes=new Uint8Array([137,80,78,71,13,10,26,10,1,2]);
  const h=await harness({typedButtonOnly:true,
    fileNames:["design-a.png","design-b.png"],mime:"image/png",bytes});
  const result=await h.content.capture(h.scope,"req_png_design_pair");
  assert.equal(result.count,2);
  assert.equal(result.bytes,bytes.length*2);
  assert.ok(result.text.includes("![📎 design-a.png]"));
  assert.ok(result.text.includes("![📎 design-b.png]"));
  assert.equal(h.clicked(),2);
});
