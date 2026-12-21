// Called synchronously by the current socket's onclose handler only. A
// delayed rejection for a previous binding cannot clear its replacement.
globalThis.recoverRejectedToken = async function recoverRejectedToken(owner) {
  clearTimeout(reconnectTimer);
  const current = await config();
  if (socket || current.clientId !== owner.clientId || current.clientToken !== owner.clientToken) return;
  await chrome.storage.local.set({
    clientId: "",
    clientToken: "",
    socketState: "unpaired",
    socketError: "Extension token was rejected. Pair the extension with the server again.",
  });
};
