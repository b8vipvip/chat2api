import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";

const source = readFileSync("chrome_extension/background_request_hygiene_v42.js", "utf8");
const listeners = [];
const context = {
  chrome: {
    storage: {local: {get: async defaults => ({...defaults, boundTabId: 44, chatgptExternalWarmTabIdV28: 55})}},
    runtime: {onMessage: {addListener: listener => listeners.push(listener)}},
  },
  __CHAT2API_CONVERSATION_ROUTING_V1__: {routes: {}},
  __CHAT2API_CONVERSATION_WARM_POOL_V2__: {warmSlots: new Map()},
  __CHAT2API_RESERVE_POOL_V29__: {reserveSlots: new Map()},
  __CHAT2API_CONVERSATION_DISPATCH_V1__: {requestTabs: new Map()},
};
context.globalThis = context;
vm.runInNewContext(source, context);
const state = context.__CHAT2API_BACKGROUND_REQUEST_HYGIENE_V42__;
assert.equal((await state.managedTab(44)).managed, true);
assert.equal((await state.managedTab(44)).source, "bound");
assert.equal((await state.managedTab(55)).source, "external-warm");
assert.equal((await state.managedTab(66)).managed, false);
assert.equal(listeners.length, 1);
console.log("bound Worker tabs are managed; ordinary tabs remain unowned");
