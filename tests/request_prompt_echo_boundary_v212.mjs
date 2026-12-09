import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync("chrome_extension/content_request_v6.js", "utf8");
const start = source.indexOf("  function assistantOnlyReplyText(");
const end = source.indexOf("\n  async function emit(", start);
assert.ok(start > 0 && end > start, "single Worker output boundary is present");
const context = {
  normalize(value) {
    return String(value || "").replace(/[\u200B-\u200D\uFEFF]/g, "")
      .replace(/\s+/g, " ").trim().normalize("NFC");
  }
};
vm.runInNewContext(source.slice(start, end) + "\nthis.inspect = assistantOnlyReplyText;", context);
const inspect = context.inspect;

const prompt = "External account-connected apps are disabled.\n\n[User]\n请交付真实的 XLSX、PPTX、JSON 和 ZIP 文件。";
const active = { promptNormalized: context.normalize(prompt) };
const assistant = "# 交付成果\n\n[📎 budget.xlsx](https://example.invalid/generated/a)\n\n答复完成。";
const transcript = "#### You said:\n\n" + prompt + "\n\n#### ChatGPT said:\n\n" + assistant;
const result = inspect(active, transcript);
assert.equal(result.text, assistant, "assistant answer and links remain intact");
assert.equal(result.stripped, true, "matching user input is removed");
assert.equal(result.pending, false, "verified answer is deliverable");

const partial = inspect(active, "#### You said:\n\n" + prompt.slice(0, 45));
assert.equal(partial.pending, true, "partial echoed prompt must not leak as a delta");
assert.equal(partial.text, "");
const submittedOnly = inspect(active, "#### You said:\n\n" + prompt);
assert.equal(submittedOnly.pending, true, "user-only surface must not become a completion");
const unusualWhitespace = inspect(active, "You said:\n\n" + prompt.replace("\n\n", "   ") + "\n\nChatGPT said:\n\n" + assistant);
assert.equal(unusualWhitespace.text, assistant, "rendered whitespace can vary");
const authorTranscript = "You said:\n\nHere's an example\n\nChatGPT said:\n\nSome example output";
const genuine = inspect(active, authorTranscript);
assert.equal(genuine.text, authorTranscript, "unrelated user-authored transcript stays intact");
assert.equal(genuine.stripped, false);
assert.equal(inspect(active, assistant).text, assistant, "normal assistant body passes unchanged");
assert.match(source, /const bounded = assistantOnlyReplyText\(active, text\)/, "deltas use sanitized full candidate");
assert.match(source, /if \(active && \["chat\.completed", "chat\.snapshot"\]\.includes\(event\?\.type\)\)/, "terminal and snapshots are filtered at request-v6 egress");
assert.match(source, /response_boundary_prompt_echo_removed: true/, "diagnostics attribute the trim");
assert.doesNotMatch(source, /\.replace\(\/\^#### You said:/, "old adjacent-heading-only trim removed");
console.log("request prompt echo boundary v212 passed");

const localized = "#### 你说：\n\n" + prompt + "\n\n#### ChatGPT 说：\n\n" + assistant;
assert.equal(inspect(active, localized).text, assistant);
assert.equal(inspect(active, localized).stripped, true);
assert.equal(inspect(active, "#### 你说：\n\n" + prompt.slice(0, 45)).pending, true);
assert.equal(inspect(active, "#### 你说：\n\nUnrelated rendered content\n\n#### ChatGPT 说：\n\n" + assistant).pending, true);
const bracketed = "[user]\n" + prompt + "\n[assistant]\n" + assistant;
const bracketedResult = inspect(active, bracketed);
assert.equal(bracketedResult.text, assistant, "exact [user]/[assistant] transcript wrappers are removed");
assert.equal(bracketedResult.stripped, true);
assert.equal(bracketedResult.pending, false);
const bracketedLocalized = "[user]\n" + prompt + "\nChatGPT 说：\n" + assistant;
assert.equal(inspect(active, bracketedLocalized).text, assistant);
assert.equal(inspect(active, "[user]\n" + prompt.slice(0, 45)).pending, true,
  "partial bracketed prompt echoes remain quarantined");
const authoredBracketed = "[user]\nUnrelated rendered content\n[assistant]\nSome example output";
assert.equal(inspect(active, authoredBracketed).text, authoredBracketed,
  "unrelated user-authored bracketed transcripts are never stripped");
const serializedToolPrompt = "External account-connected apps are disabled.\n\n[User]\n请把代码写入 wikia2/test-git。\n\n[Tool]\n{\"name\":\"github.get_repository\",\"status\":200}\n\n[Tool]\n{\"name\":\"github.list_directory\",\"status\":200}";
const serializedToolActive = {promptNormalized: context.normalize(serializedToolPrompt)};
const serializedToolTranscript = serializedToolPrompt + "\n\nChatGPT 说：\n\n" + assistant;
const serializedToolResult = inspect(serializedToolActive, serializedToolTranscript);
assert.equal(serializedToolResult.text, assistant,
  "an exact full prompt echo containing multiple [Tool] blocks is stripped before delivery");
assert.equal(serializedToolResult.stripped, true);
assert.equal(serializedToolResult.pending, false);
const incompleteSerializedToolEcho = inspect(serializedToolActive, serializedToolPrompt);
assert.equal(incompleteSerializedToolEcho.pending, true,
  "a full prompt echo without a verified assistant boundary must remain pending");
const planStart=source.indexOf("  function exactNativePlannerText(");
const planEnd=source.indexOf("  function finalNodeText(",planStart);
assert.ok(planStart>0 && planEnd>planStart);
vm.runInNewContext(source.slice(planStart,planEnd)+"\nthis.exactPlan=exactNativePlannerText;",context);
const exactCode="def game():\n    print('fish')\n";
const rawPlan=JSON.stringify({tool_calls:[{name:"github.create_file",arguments:{content:exactCode}}]});
const markdown={textContent:rawPlan};
const scope={isConnected:true,querySelector:()=>markdown,contains:n=>n===markdown};
const planner={prompt:"[chat2api Web Chat plugin-planner system instruction]"};
assert.equal(context.exactPlan(planner,scope),rawPlan);
assert.equal(JSON.parse(context.exactPlan(planner,scope)).tool_calls[0].arguments.content,exactCode);
const longCode="def main():\n"+Array.from({length:1200},(_,i)=>"    value_"+i+" = "+i+"\n").join("")+"    return value_1199\n";
const longPlan=JSON.stringify({tool_calls:[{name:"github.create_file",arguments:{content:longCode}}]});
assert.ok(longPlan.length>12000 && longPlan.length<64000);
markdown.textContent=longPlan;
assert.equal(context.exactPlan(planner,scope),longPlan);
assert.equal(JSON.parse(context.exactPlan(planner,scope)).tool_calls[0].arguments.content,longCode);
assert.equal(context.exactPlan(active,scope),"");
markdown.textContent="#### 你说：\n"+rawPlan;
assert.equal(context.exactPlan(planner,scope),"");

const fallbackStart=source.indexOf("  function verifiedPlainRolelessCaptureFallback(");
const fallbackEnd=source.indexOf("\n  function shortAbortGateEvidence",fallbackStart);
assert.ok(fallbackStart>0 && fallbackEnd>fallbackStart);
const fallbackContext={
  normalize:context.normalize,
  transientText:()=>false,
  internalToolPayload:()=>false,
  renderedResponseBoundaryEvidence:()=>({
    scan_overflow:false,independent_count:0,independent_chars:0,max_independent_chars:0,
  }),
  rolelessRichCaptureComplete:()=>true,
  shortRolelessSourceOverlap:()=>true,
};
vm.runInNewContext(
  source.slice(fallbackStart,fallbackEnd)+"\nthis.plainFallback=verifiedPlainRolelessCaptureFallback;",
  fallbackContext,
);
const fallbackNode={
  isConnected:true,innerText:longPlan,textContent:longPlan,querySelector:()=>null,
};
const fallbackRendered={
  rolelessRichVerified:true,node:fallbackNode,replyScope:{isConnected:true},text:longPlan,
};
assert.equal(
  fallbackContext.plainFallback({baselineRenderedText:true,prompt:planner.prompt},fallbackRendered,""),
  longPlan,
  "the roleless fallback must preserve large planner JSON within the 64 KiB budget",
);
const recoveredLongPlan=fallbackContext.plainFallback(
  {baselineRenderedText:true,prompt:planner.prompt},fallbackRendered,"",
);
assert.ok(recoveredLongPlan.includes("\\n    value_0 = 0\\n    value_1 = 1"),
  "JSON string indentation must remain byte-for-byte intact");
assert.equal(
  fallbackContext.plainFallback({baselineRenderedText:true,prompt:"ordinary chat"},fallbackRendered,""),
  null,
  "the larger fallback budget is limited to explicit Mode 2 planner requests",
);
