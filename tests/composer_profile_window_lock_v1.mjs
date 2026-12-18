import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
import {randomUUID} from "node:crypto";

const source = readFileSync("chrome_extension/background_composer_window_coordinator_v1.js", "utf8");
const staggerSource = readFileSync("chrome_extension/background_window_open_stagger_v85.js", "utf8");
const sessionData = {};
let failingSessionWrites = 0;
const tabs = new Map([
  [11,{id:11,windowId:101,url:"https://chatgpt.com/"}],
  [12,{id:12,windowId:102,url:"https://chatgpt.com/"}],
  [22,{id:22,windowId:202,url:"https://chatgpt.com/"}],
]);
const runtimeListeners = [];
const removedTabListeners = [];
const removedWindowListeners = [];
function makeContext() {
  const chrome = {
    storage:{session:{
      get:async key => ({[key]:sessionData[key]}),
      set:async value => {
        if (failingSessionWrites) {
          failingSessionWrites -= 1;
          throw new Error("session storage write failed");
        }
        Object.assign(sessionData,value);
      },
    }},
    runtime:{onMessage:{addListener:listener=>runtimeListeners.push(listener)}},
    tabs:{
      get:async id => {
        const tab=tabs.get(Number(id));
        if(!tab) throw new Error("tab not found");
        return {...tab};
      },
      onRemoved:{addListener:listener=>removedTabListeners.push(listener)},
      onUpdated:{addListener:()=>{}},
    },
    windows:{
      getAll:async()=> {
        const grouped=new Map();
        for(const tab of tabs.values()){
          const id=Number(tab.windowId);
          if(!grouped.has(id)) grouped.set(id,[]);
          grouped.get(id).push({...tab});
        }
        return [...grouped].map(([id,items])=>({id,tabs:items}));
      },
      onRemoved:{addListener:listener=>removedWindowListeners.push(listener)},
    },
  };
  const context={chrome,crypto:{randomUUID},URL,Date,Promise,Map,Set,Number,String,Boolean,Math,Array,Object,RegExp,Error};
  vm.runInNewContext(source,context,{filename:"background_composer_window_coordinator_v1.js"});
  return context.globalThis?.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__
    || context.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__;
}
const coordinator=makeContext();
assert.ok(coordinator,"coordinator singleton must initialize");
const senderA={tab:{id:11,url:"https://chatgpt.com/"}};
const senderB={tab:{id:12,url:"https://chatgpt.com/"}};

const first=await coordinator.acquireMutationLease("req_writing_a","request-compose-submit",senderA);
assert.equal(first.ok,true);
const blockedWindow=await coordinator.tryAcquireWindowPermit("pool-standby");
assert.equal(blockedWindow.ok,false);
assert.equal(blockedWindow.reason,"composer_mutation_in_progress");
const blockedOtherTab=await coordinator.acquireMutationLease("req_writing_b","request-compose-submit",senderB);
assert.equal(blockedOtherTab.ok,false);
assert.deepEqual(JSON.parse(JSON.stringify(blockedOtherTab)), {
  ok:false, busy:true, reason:"another_tab_is_writing_composer", blocking_phase:"writing",
});

const reentrant=await coordinator.acquireMutationLease("req_writing_a","draft-cleanup",senderA);
assert.equal(reentrant.ok,true);
assert.equal(reentrant.token,first.token);
await coordinator.releaseMutationLease("req_writing_a",first.token,senderA);
assert.equal((await coordinator.tryAcquireWindowPermit("still-held")).busy,true,
  "a reentrant profile lease remains held until every local owner releases");
await coordinator.releaseMutationLease("req_writing_a",reentrant.token,senderA);

const permit=await coordinator.tryAcquireWindowPermit("pool-standby");
assert.equal(permit.ok,true);
const blockedDuringCreate=await coordinator.acquireMutationLease("req_writing_c","request-compose-submit",senderB);
assert.equal(blockedDuringCreate.busy,true);
assert.equal(blockedDuringCreate.reason,"window_creation_in_progress");
assert.equal(await coordinator.registerPendingWindow(permit.token,22,202,"pool-standby"),true);
assert.equal(await coordinator.releaseWindowPermit(permit.token),true);

const pendingSender={tab:tabs.get(22)};
const blockedUntilEmptyProof=await coordinator.acquireMutationLease("req_writing_c","request-compose-submit",pendingSender);
assert.equal(blockedUntilEmptyProof.busy,true);
assert.equal(blockedUntilEmptyProof.reason,"new_window_not_verified");
const nextWindow=await coordinator.tryAcquireWindowPermit("second-window");
assert.equal(nextWindow.ok,true,"a loading tab cannot prevent replenishment");
await coordinator.releaseWindowPermit(nextWindow.token);

const restarted=makeContext();
const restartedBusy=await restarted.acquireMutationLease("req_writing_c","request-compose-submit",pendingSender);
assert.equal(restartedBusy.busy,true);
const otherReady=await restarted.acquireMutationLease("req_writing_c","request-compose-submit",senderB);
assert.equal(otherReady.ok,true,"a verified neighbor can accept work during verification");
await restarted.releaseMutationLease("req_writing_c",otherReady.token,senderB);
assert.equal(restarted.snapshot().pending_window_verification,1,
  "pending new-window verification survives an MV3 service-worker restart");
assert.equal(await restarted.markWindowReady(22),true);
const afterReady=await restarted.acquireMutationLease("req_writing_c","request-compose-submit",senderB);
assert.equal(afterReady.ok,true);
await restarted.releaseMutationLease("req_writing_c",afterReady.token,senderB);

// Simulate the MV3 service worker stopping after Chrome created a new window
// but before registerPendingWindow could persist its tab ID.
const crashPermit=await restarted.tryAcquireWindowPermit("crash-during-create");
assert.equal(crashPermit.ok,true);
tabs.set(33,{id:33,windowId:303,url:"https://chatgpt.com/",status:"loading"});
const afterCreateCrash=makeContext();
const recoveredCreation=await afterCreateCrash.acquireMutationLease(
  "req_writing_d","request-compose-submit",{tab:tabs.get(33)},
);
assert.equal(recoveredCreation.busy,true);
assert.equal(recoveredCreation.reason,"new_window_not_verified");
assert.equal(afterCreateCrash.snapshot().pending_window_verification,1,
  "a window created immediately before an MV3 restart is rediscovered from the permit baseline");
assert.equal(await afterCreateCrash.markWindowReady(33),true);
const recoveredAfterCrash=await afterCreateCrash.acquireMutationLease(
  "req_writing_d","request-compose-submit",senderB,
);
assert.equal(recoveredAfterCrash.ok,true);
await afterCreateCrash.releaseMutationLease("req_writing_d",recoveredAfterCrash.token,senderB);

const persistedMutation=await afterCreateCrash.acquireMutationLease("req_writing_e","request-compose-submit",senderA);
assert.equal(persistedMutation.ok,true);
const afterMutationRestart=makeContext();
const blockedAfterMutationRestart=await afterMutationRestart.tryAcquireWindowPermit("pool-after-mv3-restart");
assert.equal(blockedAfterMutationRestart.busy,true,
  "an in-progress composer mutation remains protected across an MV3 service-worker restart");
assert.equal(blockedAfterMutationRestart.reason,"composer_mutation_in_progress");
await afterMutationRestart.releaseMutationLease("req_writing_e",persistedMutation.token,senderA);

// Text insertion is finished, but the unsent prompt still occupies the
// profile-shared composer. Keep the window-open exclusion until submit or cleanup releases the lease.
const sending=await afterMutationRestart.acquireMutationLease("req_sending","request-compose-submit",senderA);
assert.equal((await afterMutationRestart.renewMutationLease("req_sending",sending.token,senderB,"finished")).ok,false);
assert.equal(afterMutationRestart.snapshot().prompt_write_active,true);
assert.equal((await afterMutationRestart.renewMutationLease("req_sending",sending.token,senderA,"finished")).ok,true);
assert.equal((await afterMutationRestart.acquireMutationLease(
  "req_next_sender", "request-compose-submit", senderB,
)).blocking_phase,"awaiting_submit");
const awaitingProof=makeContext();
assert.equal((await awaitingProof.renewMutationLease("req_sending",sending.token,senderA)).ok,true);
assert.equal(awaitingProof.snapshot().prompt_write_active,false);
assert.equal(awaitingProof.snapshot().mutation_active,true);
const duringProof=await awaitingProof.tryAcquireWindowPermit("after-write-before-proof");
assert.equal(duringProof.ok,false,
  "verified text is still an unsent profile-shared composer; another window must not open before submit confirmation");
assert.equal(duringProof.reason,"composer_mutation_in_progress");
assert.equal(awaitingProof.snapshot().window_creation_blocked_by_composer,true);
const repairAfterWrite=await awaitingProof.renewMutationLease(
  "req_sending",sending.token,senderA,"repair",
);
assert.equal(repairAfterWrite.ok,true,
  "the same request owner may re-enter repair after text insertion has finished");
assert.equal(awaitingProof.snapshot().prompt_write_active,true);
assert.equal((await awaitingProof.tryAcquireWindowPermit("during-repair")).busy,true,
  "repairing the owned composer must continue to block creation of another window");
assert.equal((await awaitingProof.renewMutationLease("req_sending",sending.token,senderA,"finished")).ok,true);
assert.equal(awaitingProof.snapshot().prompt_write_active,false);
await awaitingProof.releaseMutationLease("req_sending",sending.token,senderA);
const afterSubmitConfirmed=await awaitingProof.tryAcquireWindowPermit("after-submit-confirmed");
assert.equal(afterSubmitConfirmed.ok,true,
  "window creation resumes only after the profile lease is released");
await awaitingProof.releaseWindowPermit(afterSubmitConfirmed.token);

assert.equal(await awaitingProof.markComposerDirty(11,"req_writing_f","submission-outcome-unconfirmed",42),true);
const dirtyRestart=makeContext();
const despiteDirty=await dirtyRestart.tryAcquireWindowPermit("recover-pool");
assert.equal(despiteDirty.ok,true);
assert.equal(dirtyRestart.snapshot().dirty_composer_tabs,1,
  "dirty composer quarantine survives an MV3 service-worker restart");
await dirtyRestart.releaseWindowPermit(despiteDirty.token);
const otherRequest=await dirtyRestart.acquireMutationLease("req_writing_g","request-compose-submit",senderB);
assert.equal(otherRequest.ok,true);
assert.equal((await dirtyRestart.tryAcquireWindowPermit("writing-elsewhere")).busy,true);
await dirtyRestart.releaseMutationLease("req_writing_g",otherRequest.token,senderB);
const blockedSameTabWrite=await dirtyRestart.acquireMutationLease("req_writing_h","request-compose-submit",senderA);
assert.equal(blockedSameTabWrite.busy,true,
  "a dirty tab cannot begin another prompt write before exact recovery");
const exactCleanup=await dirtyRestart.acquireMutationLease(
  "req_writing_f","draft-cleanup:request-failed-before-submit",senderA,
);
assert.equal(exactCleanup.ok,true,
  "the dirty tab may acquire the cleanup-only recovery lease for its exact prior request");
assert.equal((await dirtyRestart.acquireMutationLease(
  "req_next_sender", "request-compose-submit", senderB,
)).blocking_phase,"cleanup");
const duringCleanup=await dirtyRestart.tryAcquireWindowPermit("idle-cleanup");
assert.equal(duringCleanup.busy,true,
  "a cleanup that is clearing a shared composer must finish before another window is created");
await dirtyRestart.releaseMutationLease("req_writing_f",exactCleanup.token,senderA);
const afterCleanup=await dirtyRestart.tryAcquireWindowPermit("after-exact-cleanup");
assert.equal(afterCleanup.ok,true,
  "exact failed-draft cleanup must release the profile lease and resume window creation");
await dirtyRestart.releaseWindowPermit(afterCleanup.token);
assert.equal(await dirtyRestart.clearDirtyComposer(11),true);
const afterDirtyRecovery=await dirtyRestart.tryAcquireWindowPermit("safe-after-cleanup");
assert.equal(afterDirtyRecovery.ok,true);
await dirtyRestart.releaseWindowPermit(afterDirtyRecovery.token);

// A storage failure must not clear the in-memory dirty or mutation barrier.
assert.equal(await dirtyRestart.markComposerDirty(11,"req_writing_k","persistence-failure-test",12),true);
failingSessionWrites = 1;
assert.equal(await dirtyRestart.clearDirtyComposer(11),false);
assert.equal(dirtyRestart.snapshot().dirty_composer_tabs,1,
  "a failed dirty-marker write restores the fail-closed in-memory marker");
assert.equal((await dirtyRestart.acquireMutationLease("req_retry_k","request-compose-submit",senderA)).reason,
  "profile_composer_dirty","a failed durable cleanup cannot release this tab");
assert.equal(await dirtyRestart.clearDirtyComposer(11),true);

const transient=await dirtyRestart.acquireMutationLease("req_retry_release","request-compose-submit",senderB);
assert.equal(transient.ok,true);
const transientNested=await dirtyRestart.acquireMutationLease("req_retry_release","draft-cleanup",senderB);
assert.equal(transientNested.ok,true);
failingSessionWrites = 1;
const firstRelease=await dirtyRestart.releaseMutationLease("req_retry_release",transient.token,senderB);
assert.equal(firstRelease.ok,true,"one transient persistence failure must not strand the lease");
assert.equal(firstRelease.ref_count,1,"retrying the durable write must not release the nested holder");
assert.equal((await dirtyRestart.tryAcquireWindowPermit("nested-owner")).busy,true);
failingSessionWrites = 1;
const finalRelease=await dirtyRestart.releaseMutationLease("req_retry_release",transientNested.token,senderB);
assert.equal(finalRelease.ok,true);
assert.equal(finalRelease.released,true);
assert.equal(dirtyRestart.snapshot().mutation_active,false);
const observingRestart=makeContext();
const nextWriter=await observingRestart.acquireMutationLease("req_next_writer","request-compose-submit",senderA);
assert.equal(nextWriter.ok,true,"a restarted coordinator must observe the durable release");
await observingRestart.releaseMutationLease("req_next_writer",nextWriter.token,senderA);

const persistenceLease=await dirtyRestart.acquireMutationLease("req_writing_l","request-compose-submit",senderB);
assert.equal(persistenceLease.ok,true);
failingSessionWrites = 2;
assert.equal((await dirtyRestart.releaseMutationLease("req_writing_l",persistenceLease.token,senderB)).ok,false);
assert.equal(dirtyRestart.snapshot().mutation_active,true,
  "a failed release persistence keeps the in-memory composer lease held");
assert.equal((await dirtyRestart.tryAcquireWindowPermit("must-not-open-after-release-failure")).reason,
  "composer_mutation_in_progress");
assert.equal((await dirtyRestart.releaseMutationLease("req_writing_l",persistenceLease.token,senderB)).ok,true);

// During a window-create preflight, exact cleanup may run while ordinary
// prompt mutations remain blocked by the creation permit.
const preflightPermit=await dirtyRestart.tryAcquireWindowPermit("preflight-cleanup");
assert.equal(preflightPermit.ok,true);
const preflightCleanup=await dirtyRestart.acquireMutationLease(
  "req_writing_i","draft-cleanup:preflight-owned-draft",senderB,
);
assert.equal(preflightCleanup.ok,true);
const preflightNewWrite=await dirtyRestart.acquireMutationLease(
  "req_writing_j","request-compose-submit",senderB,
);
assert.equal(preflightNewWrite.busy,true);
await dirtyRestart.releaseMutationLease("req_writing_i",preflightCleanup.token,senderB);
await dirtyRestart.releaseWindowPermit(preflightPermit.token);

const invalidSender=await restarted.acquireMutationLease("req_bad","request-compose-submit",{tab:{id:12,url:"https://example.com/"}});
assert.equal(invalidSender.ok,false);
assert.equal(invalidSender.error,"invalid_composer_mutation_owner");

// Race both directions at the same time: the serialized coordinator must
// grant exactly one side of the composer-write/window-create exclusion.
const raceContext=makeContext();
const [raceMutation,raceWindow]=await Promise.all([
  raceContext.acquireMutationLease("req_writing_m","request-compose-submit",senderA),
  raceContext.tryAcquireWindowPermit("concurrent-window-open"),
]);
assert.equal(Number(raceMutation.ok===true)+Number(raceWindow.ok===true),1,
  "a concurrent prompt write and window creation cannot both acquire ownership");
if (raceMutation.ok) {
  await raceContext.releaseMutationLease("req_writing_m",raceMutation.token,senderA);
} else {
  await raceContext.releaseWindowPermit(raceWindow.token);
}
const [raceTabA,raceTabB]=await Promise.all([
  raceContext.acquireMutationLease("req_writing_n","request-compose-submit",senderA),
  raceContext.acquireMutationLease("req_writing_o","request-compose-submit",senderB),
]);
assert.equal(Number(raceTabA.ok===true)+Number(raceTabB.ok===true),1,
  "two tabs cannot concurrently own the shared composer mutation lease");
if (raceTabA.ok) await raceContext.releaseMutationLease("req_writing_n",raceTabA.token,senderA);
if (raceTabB.ok) await raceContext.releaseMutationLease("req_writing_o",raceTabB.token,senderB);

const order=[];
let permitHeld=false;
const staggerContext={
  chrome:{
    storage:{local:{set:async()=>{order.push("storage");}}},
    windows:{
      create:async options=>{assert.equal(permitHeld,true);order.push("create");return {id:303,tabs:[{id:33,windowId:303,url:options.url}]}},
      remove:async()=>{},
    },
    tabs:{query:async()=>[]},
  },
  Date,Promise,Map,Set,Number,String,Boolean,Math,Array,Object,RegExp,Error,
  setTimeout,
};
staggerContext.__CHAT2API_COMPOSER_WINDOW_COORDINATOR_V1__={
  tryAcquireWindowPermit:async reason=>{order.push("permit");permitHeld=true;return {ok:true,token:"permit-token"};},
  registerPendingWindow:async(token,tabId,windowId,reason)=>{assert.equal(permitHeld,true);order.push("pending");return true;},
  releaseWindowPermit:async token=>{assert.equal(permitHeld,true);order.push("release");permitHeld=false;return true;},
};
vm.runInNewContext(staggerSource,staggerContext,{filename:"background_window_open_stagger_v85.js"});
const opened=await staggerContext.chat2apiCreateWindowStaggered(
  {url:"https://chatgpt.com/",focused:false},
  {reason:"vm-test",trackComposerReady:true,beforeCreate:async()=>{assert.equal(permitHeld,true);order.push("beforeCreate");}},
);
assert.equal(opened.id,303);
assert.deepEqual(order,["permit","storage","beforeCreate","create","pending","release"]);

const listener=runtimeListeners.at(-1);
for(const type of ["mark-dirty","mark-clean"]){
  const result=await new Promise(resolve=>listener({
    type:"chat2api.composer-profile."+type,tabId:11,requestId:"req_own_tab"
  },senderA,resolve));
  assert.equal(result.ok,true,"marker RPC follows the content-side {ok} contract");
}
console.log("Window creation stays excluded until send confirmation or exact cleanup releases the profile lease; pending verification and dirty composers survive MV3 restarts.");
