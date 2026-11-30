import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const script=fs.readFileSync(new URL("../app/dot_v1.js",import.meta.url),"utf8");
// Load the production decision helper without starting browser polling.
const context=vm.createContext({});
vm.runInContext(script.slice(0,script.indexOf("(() => {")),context);
const decide=context.dotRtcRecoveryMode;
const task={id:"a",provider:"desktop_session",status:"paused",has_frame:true,stop_requested:false};
const preview={taskId:"a",relay:false,attempt:0,started:1000};
test("recovery checks current task and never repeats TURN grants",()=>{
  assert.equal(decide(task,preview,true,true,true,2000),"rtc");
  assert.equal(decide(task,{...preview,attempt:1},true,true,true,2000),"mjpeg");
  assert.equal(decide(task,{...preview,relay:true},true,true,true,2000),"mjpeg");
  assert.equal(decide(task,preview,true,true,false,2000),"mjpeg");
});
test("hidden, different account, stopped, expired or stale task forbids recovery",()=>{
  assert.equal(decide(task,preview,false,true,true,2000),"stop");
  assert.equal(decide(task,preview,true,false,true,2000),"stop");
  assert.equal(decide({...task,stop_requested:true},preview,true,true,true,2000),"stop");
  assert.equal(decide({...task,status:"manual"},preview,true,true,true,2000),"stop");
  assert.equal(decide({...task,id:"b"},preview,true,true,true,2000),"stop");
  assert.equal(decide(task,preview,true,true,true,1621001),"stop");
});

test("recovery remains available through the extended bounded preview window",()=>{
  assert.equal(decide(task,preview,true,true,true,1620000),"rtc");
});
