import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../chrome_extension/content_multimodal_quota_v36.js", import.meta.url), "utf8");

const context = {
  console,
  Date,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  RegExp,
  Set,
  Element: class Element {},
  document: {
    documentElement: null,
    querySelectorAll() { return []; },
    querySelector() { return null; },
  },
  getComputedStyle() { return { display: "block", visibility: "visible" }; },
  MutationObserver: class MutationObserver {
    observe() {}
    disconnect() {}
  },
  chrome: {
    runtime: {
      onMessage: { addListener() {} },
      async sendMessage() { return { ok: true }; },
    },
  },
  queueMicrotask() {},
  setTimeout() { return 1; },
  setInterval() { return 1; },
  clearInterval() {},
};
context.globalThis = context;
vm.createContext(context);
vm.runInContext(source, context, { filename: "content_multimodal_quota_v36.js" });

const api = context.__CHAT2API_MULTIMODAL_QUOTA_V36__;
assert.ok(api, "quota detector API should be installed");
assert.equal(api.revision, 91);

const now = new Date(2026, 7, 24, 10, 0, 0, 0).getTime();
const inThirty = api.parseRecoveryAt(
  "You've reached the file upload limit. Try again in 30 minutes.",
  now,
);
assert.equal(inThirty, now + 30 * 60 * 1000);

const chinese = api.parseRecoveryAt(
  "图片上传额度已达到上限，请在下午 3:42 后重试。",
  now,
);
const expectedChinese = new Date(2026, 7, 24, 15, 42, 0, 0).getTime();
assert.equal(chinese, expectedChinese);

const screenshotModal = api.parseRecoveryAt(
  "升级以继续添加文件 你的免费版套餐文件上传次数已全部用完。立即升级以获取更多次数，或在 51分钟 内后重试",
  now,
);
assert.equal(screenshotModal, now + 51 * 60 * 1000);
assert.equal(
  api.quotaText('无法上传“ea3d3c3c-b9de-46e5-a7bd-024efd6ac8c6.PNG”。一次最多可上传 0 个文件'),
  true,
  "zero-upload toast must trip the circuit breaker even before a reset time is visible",
);
assert.equal(
  api.parseRecoveryAt('无法上传“demo.PNG”。一次最多可上传 0 个文件', now),
  null,
  "the detector may classify a quota toast without inventing a precise reset time",
);

const tomorrow = api.parseRecoveryAt(
  "You've reached the upload quota. It resets tomorrow at 8:15 AM.",
  now,
);
const expectedTomorrow = new Date(2026, 7, 25, 8, 15, 0, 0).getTime();
assert.equal(tomorrow, expectedTomorrow);

assert.equal(
  api.parseRecoveryAt("You've reached the file upload limit. Upgrade to continue.", now),
  null,
  "no precise cooldown may be invented by the parser when ChatGPT does not expose a reset time",
);
assert.equal(
  api.parseRecoveryAt("Your answer limit resets at 3:30 PM.", now),
  null,
  "non-upload quota text should not be classified as file upload quota",
);

console.log("mini multimodal quota parser v91 contract passed");


// Quota status is a decorator, never a producer of concrete model identity.
const background = fs.readFileSync(new URL("../chrome_extension/background_multimodal_quota_v36.js", import.meta.url), "utf8");
const first=background.indexOf("  function adaptModel(");
const last=background.indexOf("  const baseEnsureContent",first);
assert.ok(first>=0 && last>first);
let status={cooling:false,cooldown_until:null,cooldown_until_ms:0};
const metadataContext={
  ensureFresh:async()=>status,
  normalizedAccountType:value=>String(value||"").toLowerCase(),
  REVISION:91,
};
const adapt=vm.runInNewContext(background.slice(first,last)+"\nadaptStatusMetadata",metadataContext);
const empty=await adapt({account_type:"free",model_validation_state:"default-only",models:[],current_model:null});
assert.equal(empty.models.length,0,"unknown page default must stay unknown");
assert.equal(empty.current_model,null);
assert.equal(empty.file_upload_available,true);
const fake={id:"gpt-5.5-mini",free_default:true,selected:true};
const real={id:"gpt-future-model",validated:true,selected:false,capabilities:["text","vision","file-understanding"]};
const textOnly={id:"gpt-another-model",validated:true,capabilities:["text"]};
const live={account_type:"free",models:[fake,real,textOnly],current_model:null};
let updated=await adapt(live);
assert.deepEqual(Array.from(updated.models,x=>x.id),[real.id,textOnly.id]);
assert.equal(updated.models[0].selected,false);
assert.deepEqual(Array.from(updated.models[1].capabilities),["text"],"quota reset must not fabricate model capabilities");
status={cooling:true,cooldown_until:"later",cooldown_until_ms:1,reason:"quota"};
updated=await adapt(live);
assert.equal(updated.file_upload_available,false);
assert.deepEqual(Array.from(updated.models[0].capabilities),["text"]);
assert.deepEqual(real.capabilities,["text","vision","file-understanding"],"original evidence is not mutated");
const paid={account_type:"paid",models:[real]};
assert.equal((await adapt(paid)).models,paid.models);
assert.equal(background.includes('const MINI_MODEL ='),false);
console.log("quota metadata preserves model identity and evidence contract passed");
