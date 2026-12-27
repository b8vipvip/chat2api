import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";

const code = readFileSync("chrome_extension/content_native_content_v1.js","utf8");
const sent = [];
class Element {
  constructor(tagName, children=[], attributes={}) { this.tagName=tagName; this.childNodes=children;
    this.attributes=attributes;
    this.style={getPropertyValue(name){return String(this[name] || "");}};
    this.dispatchedEvents=[];
    this.isConnected=true; this.parentElement=null;
    for(const c of children) if(c instanceof Element)c.parentElement=this;
  }
  getRootNode(){return this.ownerDocument || (this.parentElement?.getRootNode?.() || this);}
  getAttribute(name){return Object.prototype.hasOwnProperty.call(this.attributes,name)?this.attributes[name]:null;}
  dispatchEvent(event){(this.dispatchedEvents??=[]).push(event.type);return true;}
  setAttribute(name,value){this.attributes[name]=String(value);}
  removeAttribute(name){delete this.attributes[name];}
  click(){
    if(this.type==="checkbox")this.checked=!this.checked;
    else if(this.type==="radio")this.checked=true;
    this.dispatchEvent({type:"click"});
    this.dispatchEvent({type:"change"});
  }
  getBoundingClientRect(){return {width:100,height:100};}
  matches(s){return false;}
  contains(node){return this===node || this.childNodes.some(child=>child===node || child instanceof Element && child.contains(node));}
  closest(s){
    const selector=String(s);
    if(selector.includes("[role='menu']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="menu")return node;
    }
    if(selector.includes("[role='dialog']") || selector.includes("[role='alertdialog']")){
      for(let node=this;node;node=node.parentElement)
        if(["dialog","alertdialog"].includes(node.getAttribute?.("role")))return node;
    }
    if(selector.split(",").map(value=>value.trim().toLowerCase()).includes("dialog")){
      for(let node=this;node;node=node.parentElement)
        if(node.tagName==="DIALOG")return node;
    }
    if(selector.includes("[role='radiogroup']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="radiogroup")return node;
    }
    if(selector.includes("[role='tablist']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="tablist")return node;
    }
    if(selector.includes("[role='treegrid']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="treegrid")return node;
    }
    if(selector.includes("[role='grid']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="grid")return node;
    }
    if(selector.includes("[role='row']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="row")return node;
    }
    if(selector.includes("[role='tree']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="tree")return node;
    }
    if(selector.includes("[role='listbox']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="listbox")return node;
    }
    if(selector.includes("[role='option']")){
      for(let node=this;node;node=node.parentElement)
        if(node.getAttribute?.("role")==="option")return node;
    }
    if(selector.includes("form")){
      for(let node=this;node;node=node.parentElement)if(node.tagName==="FORM")return node;
    }
    return null;
  }
  querySelectorAll(selector){
    const out=[];
    const walk=node=>{
      for(const child of node.childNodes||[]){
        if(child instanceof Element){
          if(selector.split(",").map(v=>v.trim().toUpperCase()).includes(child.tagName))out.push(child);
          walk(child);
        }
      }
    };
    walk(this);
    return out;
  }
}
const text={nodeType:3,nodeValue:"Hello safe rich text"};
const img=new Element("IMG");
const node=new Element("DIV",[text,img]);
const ctx={Element,Node:{TEXT_NODE:3},Date,setTimeout,clearTimeout,TextEncoder,URL,
 getComputedStyle:()=>({display:"flex",visibility:"visible",flexDirection:"row",
    gap:"8px",color:"rgb(0, 0, 0)",backgroundImage:"url(https://secret.example/token)"}),
 chrome:{runtime:{sendMessage:async m=>{sent.push(m);return {ok:true,committed:true}}}},
};
runInNewContext(code,ctx);
const capture=ctx.__CHAT2API_NATIVE_CONTENT_V1__;
assert.ok(capture);
const active={requestId:"req_native1234567",submitStartedAt:Date.now(),lastCandidateNode:node};
await capture.capture(active,true);
assert.equal(sent.length,1);
const payload=sent[0].event;
assert.equal(payload.type,"chat.native.snapshot");
assert.equal(payload.snapshot.root.children[0].text,"Hello safe rich text");
assert.equal(payload.snapshot.root.children[1].media_index,0);
assert.ok(!JSON.stringify(payload).includes("secret.example"));
// The full reply can consist of several sibling cards while the request-v6
// candidate points only at a paragraph in the first card. A verified fresh
// assistant heading scope must include all sibling cards and their images.
const scopedSent=[];
const scopeNode=new Element("DIV",[
  new Element("DIV",[{nodeType:3,nodeValue:"GameFlow category card"}]),
  new Element("IMG"),
  new Element("DIV",[{nodeType:3,nodeValue:"Second game example"}]),
]);
const scopedCtx={...ctx,__CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{
  replyRoots:()=>({scope:"roleless_reply_siblings",roots:[scopeNode],boundary:"end_of_reply_parent"})
},chrome:{runtime:{sendMessage:async m=>{scopedSent.push(m);return {ok:true,committed:true};}}}};
delete scopedCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,scopedCtx);
const scopedCandidate=scopeNode.childNodes[0];
await scopedCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture({
  requestId:"req_scopedrich12345",submitStartedAt:Date.now(),lastCandidateNode:scopedCandidate
},true);
assert.equal(scopedSent.length,1);
const scopedRoot=scopedSent[0].event.snapshot.root;
assert.equal(scopedRoot.children[0].children.length,3,
  "sibling groups and images cannot be omitted just because the candidate is a nested paragraph");
assert.equal(scopedRoot.children[0].children[1].media_index,0);
// Modern ChatGPT layout may have no "ChatGPT said" H4. request-v6 can
// positively verify this request's own container by its finish toolbar.
// The visual sidecar must use exactly the same trusted scope as the DOM
// evidence recorder, otherwise the latter sees images but MV3C gets none.
const verifiedSent=[];
const verifiedCtx={...ctx,__CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{
  replyRoots:()=>({scope:"verified_reply_container",
    roots:[scopeNode],boundary:"same_request_verified_finish_action"}),
},chrome:{runtime:{sendMessage:async msg=>{verifiedSent.push(msg);return {ok:true,committed:true}}}}};
delete verifiedCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,verifiedCtx);
await verifiedCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture({
  requestId:"req_verifiedrich12345",submitStartedAt:Date.now(),
  lastCandidateNode:scopeNode.childNodes[0],
},true);
assert.equal(verifiedSent.length,1);
assert.equal(verifiedSent[0].event.snapshot.root.children[0].children.length,3);
assert.equal(verifiedSent[0].event.snapshot.root.children[0].children[1].media_index,0);

// Browser computed styles may pass more than the server's 32-key safe limit.
// Preserve color/grid first and ensure a safe snapshot is still published.
const styleCtx={...ctx,getComputedStyle:()=>({
  display:"grid",gridTemplateColumns:"1fr 1fr",flexDirection:"row",
  flexWrap:"nowrap",justifyContent:"start",alignItems:"center",
  objectFit:"cover",objectPosition:"50% 50%",aspectRatio:"1 / 1",
  alignContent:"center",justifyItems:"stretch",gridAutoFlow:"row dense",
  gridRowStart:"1",gridColumnStart:"2",flexGrow:"1",flexShrink:"1",flexBasis:"0px",order:"2",
  textAlign:"center",fontWeight:"700",whiteSpace:"pre-wrap",
  wordBreak:"break-word",overflowWrap:"anywhere",verticalAlign:"middle",
  textDecorationLine:"underline",borderStyle:"solid",alignSelf:"auto",
  justifySelf:"auto",color:"#123456",backgroundColor:"#abcdef",
  borderColor:"#654321",gap:"8px",rowGap:"8px",columnGap:"8px",
  padding:"8px",marginTop:"8px",marginBottom:"8px",marginLeft:"8px",
  marginRight:"8px",width:"120px",minWidth:"10px",maxWidth:"200px",
  height:"90px",minHeight:"10px",maxHeight:"190px",borderRadius:"4px",
  borderWidth:"1px",letterSpacing:"1px",fontSize:"16px",lineHeight:"20px",
})};
delete styleCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,styleCtx);
const styledNode=new Element("DIV",[{nodeType:3,nodeValue:"styled"}]);
styledNode.style.fontSize="16px";
styledNode.style.lineHeight="20px";
const styleTree=styleCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_stylebudget12345",submitStartedAt:Date.now(),
  lastCandidateNode:styledNode,
});
assert.ok(styleTree);
assert.ok(Object.keys(styleTree.root.style).length<=32);
assert.equal(styleTree.root.style.color,"#123456");
assert.equal(styleTree.root.style.fontSize,"16px");
assert.equal(styleTree.root.style.lineHeight,"20px");
assert.equal(styleTree.root.style.typographySource,"authored");
assert.equal(styleTree.root.style.backgroundColor,"#abcdef");
assert.equal(styleTree.root.style.gridTemplateColumns,"1fr 1fr");
assert.equal(styleTree.root.style.objectPosition,"50% 50%");
assert.equal(styleTree.root.style.aspectRatio,"1 / 1");
assert.equal(styleTree.root.style.gridAutoFlow,"row dense");
assert.equal(styleTree.root.style.gridColumnStart,"2");
assert.equal(styleTree.root.style.flexBasis,"0px");

// Computed typography identical to the parent is inherited Worker viewport
// scale, not authored answer styling, and must not be captured.
const inheritedParent=new Element("DIV");
const inheritedNode=new Element("DIV",[{nodeType:3,nodeValue:"inherited"}]);
inheritedNode.parentElement=inheritedParent;
const inheritedCtx={...ctx,getComputedStyle:()=>({
  display:"block",fontSize:"16px",lineHeight:"20px",letterSpacing:"normal"
})};
delete inheritedCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,inheritedCtx);
const inheritedTree=inheritedCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_inheritedtypography123",submitStartedAt:Date.now(),
  lastCandidateNode:inheritedNode,
});
assert.ok(inheritedTree);
assert.equal(inheritedTree.root.style.fontSize,undefined);
assert.equal(inheritedTree.root.style.lineHeight,undefined);
assert.equal(inheritedTree.root.style.typographySource,undefined);

const subpixelGridCtx={...ctx,getComputedStyle:()=>({
  display:"grid",visibility:"visible",
  gridTemplateColumns:"250.65625px 250.671875px 250.671875px",gap:"8px"
})};
delete subpixelGridCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,subpixelGridCtx);
const subpixelGrid=subpixelGridCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_subpixelgrid123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[{nodeType:3,nodeValue:"grid"}])
});
assert.equal(subpixelGrid.root.style.gridTemplateColumns,"250.65625px 250.671875px 250.671875px");

const subpixelWidthCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",width:"250.671875px"
})};
delete subpixelWidthCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,subpixelWidthCtx);
const subpixelWidthSnapshot=subpixelWidthCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_subpixelwidth123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[{nodeType:3,nodeValue:"fractional image column"}])
});
assert.equal(subpixelWidthSnapshot.root.style.width,"250.671875px",
  "six-decimal computed pixel widths must survive Worker capture");

// Real Windows hot-1.0.4 and Linux v1.3.11 exports contain these computed
// CSS Color 4 values; previously the Worker silently dropped card colors.
const modernStyleValues={
  oklab:"oklab(0.159065 0.00000723451 0.00000317395 / 0.08)",
  srgb:"color(srgb 0.952941 0.952941 0.952941 / 0.82)",
  oklabAccent:"oklab(0.683029 -0.16619 0.102668 / 0.15)"
};
const modernCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",
  color:modernStyleValues.oklabAccent,
  backgroundColor:modernStyleValues.oklab,
  borderColor:modernStyleValues.srgb,borderWidth:"1px",borderStyle:"solid"
})};
delete modernCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,modernCtx);
const modernResult=modernCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_moderncolor12345",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[{nodeType:3,nodeValue:"styled card"}])
});
assert.equal(modernResult.root.style.color,modernStyleValues.oklabAccent);
assert.equal(modernResult.root.style.backgroundColor,modernStyleValues.oklab);
assert.equal(modernResult.root.style.borderColor,modernStyleValues.srgb);

const accentChild=new Element("DIV",[{nodeType:3,nodeValue:"accent"}]);
const sameColorChild=new Element("DIV",[{nodeType:3,nodeValue:"same inherited color"}]);
const accentRoot=new Element("DIV",[accentChild,sameColorChild]);
const accentColorCtx={...ctx,getComputedStyle:element=>({
  display:"block",visibility:"visible",
  color:element===accentChild?"rgb(0, 128, 0)":"rgb(13, 13, 13)",
  backgroundColor:element===accentChild?"rgb(230, 244, 234)":"rgba(0, 0, 0, 0)",
  borderColor:"rgb(183, 223, 194)",
  borderWidth:element===accentChild?"1px":"0px",borderStyle:"solid"
})};
delete accentColorCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,accentColorCtx);
const accentSnapshot=accentColorCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_accentcolor123",submitStartedAt:Date.now(),lastCandidateNode:accentRoot
});
assert.equal(accentSnapshot.root.style.color,"rgb(13, 13, 13)");
assert.equal(accentSnapshot.root.children[0].style.color,"rgb(0, 128, 0)");
assert.equal(accentSnapshot.root.children[0].style.backgroundColor,"rgb(230, 244, 234)");
assert.equal(accentSnapshot.root.children[0].style.borderColor,"rgb(183, 223, 194)");
assert.equal(accentSnapshot.root.children[1].style.color,undefined,
  "inherited color should be applied once at its nearest authored parent");

const explicitColorChild=new Element("SPAN",[{nodeType:3,nodeValue:"explicit same-color accent"}]);
explicitColorChild.style.color="rgb(13, 13, 13)";
const explicitColorRoot=new Element("DIV",[explicitColorChild]);
const explicitColorCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",color:"rgb(13, 13, 13)",
  backgroundColor:"rgba(0, 0, 0, 0)",borderColor:"rgb(183, 223, 194)",
  borderWidth:"0px",borderStyle:"none"
})};
delete explicitColorCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,explicitColorCtx);
const explicitColorSnapshot=explicitColorCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_explicitcolor123",submitStartedAt:Date.now(),lastCandidateNode:explicitColorRoot
});
assert.equal(explicitColorSnapshot.root.children[0].style.color,"rgb(13, 13, 13)",
  "explicit text color must survive even when equal to its parent's computed color");
assert.equal(explicitColorSnapshot.root.children[0].style.colorSource,"authored",
  "the renderer needs provenance to distinguish explicit colors from inherited defaults");

const forbiddenStyleCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",
  backgroundColor:"color(srgb 0 0 0);background:url(https://evil.invalid/pixel)",
  borderColor:"oklab(var(--secret) 0 0)",
  color:"url(https://evil.invalid/pixel)"
})};
delete forbiddenStyleCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,forbiddenStyleCtx);
const forbiddenStyle=forbiddenStyleCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_moderncolorbad1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[{nodeType:3,nodeValue:"style attack"}])
});
assert.ok(!forbiddenStyle.root.style.backgroundColor);
assert.ok(!forbiddenStyle.root.style.color);
assert.ok(!forbiddenStyle.root.style.borderColor);

// Absolute card overlays must keep their original containing block and
// bounded offsets; dropping position makes image captions and file-card text
// flow over one another in the Web Chat reconstruction.
const positionedChild=new Element("DIV",[{nodeType:3,nodeValue:"positioned overlay"}]);
const positionedRoot=new Element("DIV",[positionedChild]);
positionedRoot.getBoundingClientRect=()=>({left:100,top:100,right:600,bottom:500,width:500,height:400});
positionedChild.getBoundingClientRect=()=>({left:110,top:120,right:190,bottom:150,width:80,height:30});
positionedChild.offsetParent=positionedRoot;
const positionedCtx={...ctx,getComputedStyle:element=>({
  display:"block",visibility:"visible",
  position:element===positionedChild?"absolute":"static",
  left:"auto",top:"auto",right:"auto",bottom:"auto",
})};
delete positionedCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,positionedCtx);
const positionedSnapshot=positionedCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_positionedcard123",submitStartedAt:Date.now(),lastCandidateNode:positionedRoot
});
assert.equal(positionedSnapshot.root.style.position,"relative",
  "the serialized containing block must establish the original absolute-position context");
assert.equal(positionedSnapshot.root.children[0].style.position,"absolute");
assert.equal(positionedSnapshot.root.children[0].style.left,"10px");
assert.equal(positionedSnapshot.root.children[0].style.top,"20px");

// Windows v1.0.4: 42 table cells have multi-side padding; 57 have CSS
// fractional widths. Linux v1.3.11: 372 and 648, respectively. Without
// this allowlist, all these visual styles silently disappear in delivery.
const tableStyleCtx={...ctx,getComputedStyle:()=>({
  display:"table-cell",visibility:"visible",padding:"8px 8px 8px 0px",
  width:"159.219px",height:"36.5px",color:"rgb(13, 13, 13)"
})};
delete tableStyleCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,tableStyleCtx);
const tableStyleSnap=tableStyleCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_tablecellstyle12",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("TH",[{nodeType:3,nodeValue:"教学负责"}])
});
assert.equal(tableStyleSnap.root.style.padding,"8px 8px 8px 0px");
assert.equal(tableStyleSnap.root.style.width,"159.219px");
assert.equal(tableStyleSnap.root.style.height,"36.5px");

const captionFixture = new Element("CAPTION",[{nodeType:3,nodeValue:"Quarterly totals"}]);
const captionTable = new Element("TABLE",[
  captionFixture,
  new Element("TBODY",[new Element("TR",[new Element("TD",[{nodeType:3,nodeValue:"42"}])])]),
]);
const captionCtx={...ctx,getComputedStyle:node=>({
  display:"block",visibility:"visible",captionSide:node===captionFixture?"bottom":"top",
})};
delete captionCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,captionCtx);
const captionSnapshot=captionCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_native_caption",submitStartedAt:Date.now(),lastCandidateNode:captionTable,
});
assert.equal(captionSnapshot.root.children[0].tag,"caption");
assert.equal(captionSnapshot.root.children[0].style.captionSide,"bottom");
assert.equal(captionSnapshot.root.style.captionSide,undefined);
assert.equal(captionSnapshot.root.children[1].children[0].children[0].style.captionSide,undefined);

const orphanCaption=new Element("CAPTION",[{nodeType:3,nodeValue:"Not a table title"}]);
const orphanCaptionSnapshot=captionCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_native_orphan_caption",submitStartedAt:Date.now(),lastCandidateNode:orphanCaption,
});
assert.equal(orphanCaptionSnapshot.root.tag,"div");
assert.equal(orphanCaptionSnapshot.root.style.captionSide,undefined);

const tableCssAttackCtx={...ctx,getComputedStyle:()=>({
  display:"table-cell",visibility:"visible",
  padding:"8px 8px 8px 0px;position:absolute",
  width:"159.219px;background:url(https://evil.invalid)"
})};
delete tableCssAttackCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,tableCssAttackCtx);
const tableCssAttack=tableCssAttackCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_badtablecss123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("TD",[{nodeType:3,nodeValue:"普通文本"}])
});
assert.equal(tableCssAttack.root.style.padding,undefined);
assert.equal(tableCssAttack.root.style.width,undefined);

 
// Previously, an empty <td>/<th> returned null and shifted the following
// cells one column to the left. Native rich tables must retain their slots,
// including intentional blanks and merged headers.
const emptyCell=new Element("TD");
const mergedHeader=new Element("TH",[{nodeType:3,nodeValue:"合并表头"}]);
mergedHeader.colSpan=3;mergedHeader.rowSpan=2;
const remainingCell=new Element("TD",[{nodeType:3,nodeValue:"保留原列"}]);
const emptyHeader=new Element("TH");
const tableTree=new Element("TABLE",[
  new Element("THEAD",[new Element("TR",[mergedHeader,emptyHeader])]),
  new Element("TBODY",[new Element("TR",[emptyCell,remainingCell])])
]);
const tableFidelity=capture.snapshot({
  requestId:"req_tablegeometry12345",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[tableTree])
});
const tableRoot=tableFidelity.root.children[0];
assert.equal(tableRoot.tag,"table");
const headerCells=tableRoot.children[0].children[0].children;
assert.equal(headerCells.length,2,"empty header cell must remain in-place");
assert.equal(headerCells[0].col_span,3);
assert.equal(headerCells[0].row_span,2);
assert.equal(headerCells[1].tag,"th");
assert.equal(headerCells[1].children,undefined);
const bodyCells=tableRoot.children[1].children[0].children;
assert.equal(bodyCells.length,2,"empty body cell must remain in-place");
assert.equal(bodyCells[0].tag,"td");
assert.equal(bodyCells[1].children[0].text,"保留原列");
const invalidSpanCell=new Element("TD",[{nodeType:3,nodeValue:"normal"}]);
invalidSpanCell.colSpan=9999;invalidSpanCell.rowSpan=-5;
const ignoredSpans=capture.snapshot({
  requestId:"req_tablebadspan12",submitStartedAt:Date.now(),
  lastCandidateNode:invalidSpanCell
});
assert.equal(ignoredSpans.root.col_span,undefined);
assert.equal(ignoredSpans.root.row_span,undefined);

// Browser-calculated table box model previously disappeared even though the
// 1:1 reference contains collapsed borders and spacing-sensitive cells.
const boxCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",
  boxSizing:"border-box",borderCollapse:"collapse",borderSpacing:"0px 2.5px"
})};
delete boxCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,boxCtx);
const boxSnap=boxCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_tableboxmodel123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("TABLE",[
    new Element("TR",[new Element("TD")])
  ])
});
assert.equal(boxSnap.root.style.borderCollapse,"collapse");
assert.equal(boxSnap.root.style.borderSpacing,"0px 2.5px");
assert.equal(boxSnap.root.style.boxSizing,"border-box");
assert.equal(boxSnap.root.children[0].children[0].style.borderSpacing,undefined);
const injectedBoxCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",
  borderCollapse:"collapse;display:none",
  borderSpacing:"0px 0px;url(https://evil.example)",
  boxSizing:"border-box;position:fixed"
})};
delete injectedBoxCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,injectedBoxCtx);
const injectedBox=injectedBoxCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_tableboxattack123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("TABLE",[new Element("TR",[new Element("TD")])])
});
assert.equal(injectedBox.root.style.borderCollapse,undefined);
assert.equal(injectedBox.root.style.borderSpacing,undefined);
assert.equal(injectedBox.root.style.boxSizing,undefined);





// Enqueue-only ACK must NOT claim that a native snapshot is durable.
const pendingCtx={...ctx,chrome:{runtime:{sendMessage:async()=>({ok:true})}}};
delete pendingCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,pendingCtx);
const pendingActive={requestId:"req_ackmissing123456",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[{nodeType:3,nodeValue:"safe text"}])};
await pendingCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture(pendingActive,true);
assert.equal(pendingActive.nativeCaptureFailure,"native-transport-incomplete");
assert.equal(pendingActive.nativeRevision,undefined);
assert.equal(pendingActive.nativeChunkComplete,false);

await capture.capture(active,false);
assert.equal(sent.length,1);

// v346: the exact production observer already accepts incremental revisions.
// The request-v6 monitoring loop now invokes this path for a positively
// scoped, still-rendering assistant response. It must never claim a final
// capture/terminal while the reply is incomplete, and later finalized text
// must supersede the earlier partial revision without mutating that history.
const incrementalSends=[];
const incrementalCtx={...ctx,chrome:{runtime:{sendMessage:async message=>{
  incrementalSends.push(message);
  return {ok:true,committed:true};
}}}};
delete incrementalCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,incrementalCtx);
const progressText={nodeType:3,nodeValue:"Introduction before the diagram"};
const progressNode=new Element("DIV",[progressText]);
const progressActive={
  requestId:"req_nativeprogressv346demo",
  submitStartedAt:Date.now(),lastCandidateNode:progressNode,
};
const incremental=incrementalCtx.__CHAT2API_NATIVE_CONTENT_V1__;
await incremental.capture(progressActive,false);
assert.equal(progressActive.nativeRevision,1);
assert.notEqual(progressActive.nativeFinalCaptureCommitted,true,
  "incremental native ACK is not a final reply ACK");
assert.equal(incrementalSends.length,1);
assert.equal(incrementalSends[0].event.snapshot.revision,1);
progressText.nodeValue="Introduction before the diagram and the full table";
progressActive.nativeLastAt=0;
await incremental.capture(progressActive,false);
assert.equal(progressActive.nativeRevision,2);
assert.equal(incrementalSends.length,2);
assert.equal(incrementalSends[1].event.snapshot.revision,2);
assert.equal(progressActive.nativeFinalCaptureCommitted, false);
progressActive.nativeLastAt=0;
await incremental.capture(progressActive,true);
assert.equal(progressActive.nativeRevision,3);
assert.equal(progressActive.nativeFinalCaptureCommitted,true);
assert.equal(incrementalSends.length,3);
assert.equal(incrementalSends[2].event.snapshot.revision,3);
assert.ok(incrementalSends.every(x=>x.event.type==="chat.native.snapshot"));
console.log("Native rich observer: bounded capture, no DOM URLs, independent request status");

// Actual KaTeX MathML must never become HTML div descendants of <math>.
// The real regression fixture contains mtext unit labels and overscripts.
const mathNS="http://www.w3.org/1998/Math/MathML";
function mathEl(tag,children=[],textValue=null,attributes={}){
  const el=new Element(tag.toUpperCase(),children,attributes);
  el.namespaceURI=mathNS;
  if(textValue!==null)el.textContent=textValue;
  return el;
}
const mathTree=mathEl("math",[
  mathEl("semantics",[
    mathEl("mrow",[
      mathEl("msub",[mathEl("mi",[{nodeType:3,nodeValue:"N"}],"N"),
                      mathEl("mtext",[{nodeType:3,nodeValue:"每炉"}],"每炉")]),
      mathEl("mo",[{nodeType:3,nodeValue:"="}],"="),
      mathEl("mover",[mathEl("mo",[{nodeType:3,nodeValue:"∑"}],"∑"),
                      mathEl("mi",[{nodeType:3,nodeValue:"n"}],"n")]),
    ]),
    mathEl("annotation",[{nodeType:3,nodeValue:"\\frac{x}{y}"}],"\\frac{x}{y}"),
  ]),
]);
const mathReply=capture.snapshot({
  requestId:"req_mathunitsnative001",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[mathTree])
});
assert.equal(mathReply.root.children[0].tag,"math");
const semantics=mathReply.root.children[0].children[0];
assert.equal(semantics.tag,"semantics");
const units=semantics.children[0].children[0].children[1];
assert.equal(units.tag,"mtext");
assert.equal(units.text,"每炉");
assert.equal(semantics.children[0].children[2].tag,"mover");
assert.equal(semantics.children[1].tag,"annotation");
assert.equal(semantics.children[1].text,"\\frac{x}{y}");

// MathML presentation attributes are part of the captured structure, not
// optional decoration: dropping them changes fractions, operators and tables.
const attributedMath=mathEl("math",[
  mathEl("mfrac",[
    mathEl("mi",[{nodeType:3,nodeValue:"x"}],"x",{mathsize:"-1em"}),
    mathEl("mi",[{nodeType:3,nodeValue:"y"}],"y"),
  ],null,{linethickness:"0.08em",bevelled:"false",onclick:"alert(1)"}),
  mathEl("mo",[{nodeType:3,nodeValue:"∑"}],"∑",{
    stretchy:"true",largeop:"true",lspace:"0.2em",rspace:"0.2em",onclick:"alert(1)",
  }),
  mathEl("mtable",[
    mathEl("mtr",[
      mathEl("mtd",[mathEl("mrow",[mathEl("mi",[{nodeType:3,nodeValue:"a"}],"a")])],
        null,{columnspan:"2",rowspan:"2",columnalign:"center"}),
    ],null,{rowalign:"center"}),
  ],null,{columnalign:"left center",rowspacing:"0.5em 1em",frame:"solid",equalrows:"true"}),
  mathEl("mfenced",[mathEl("mi",[{nodeType:3,nodeValue:"z"}],"z")],null,
    {open:"(",close:")",separators:",;"}),
  mathEl("annotation",[{nodeType:3,nodeValue:"\\frac{x}{y}"}],"\\frac{x}{y}",
    {encoding:"application/x-tex"}),
],null,{display:"block",displaystyle:"true",scriptlevel:"0",mathvariant:"normal",mathsize:"1.25em",onclick:"alert(1)"});
const attributedReply=capture.snapshot({
  requestId:"req_mathattrs_native001",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[attributedMath])
});
const capturedMath=attributedReply.root.children[0];
assert.equal(capturedMath.math_attrs.display,"block");
assert.equal(capturedMath.math_attrs.displaystyle,"true");
assert.equal(capturedMath.math_attrs.scriptlevel,"0");
assert.equal(capturedMath.math_attrs.mathvariant,"normal");
assert.equal(capturedMath.math_attrs.mathsize,"1.25em");
assert.equal(capturedMath.math_attrs.onclick,undefined);
const capturedFraction=capturedMath.children[0];
assert.equal(capturedFraction.math_attrs.linethickness,"0.08em");
assert.equal(capturedFraction.math_attrs.bevelled,"false");
assert.equal(capturedFraction.children[0].math_attrs?.mathsize,undefined,
  "negative MathML mathsize must not cross the Worker capture boundary");
assert.equal(capturedFraction.math_attrs.onclick,undefined);
const capturedOperator=capturedMath.children[1];
assert.equal(capturedOperator.math_attrs.stretchy,"true");
assert.equal(capturedOperator.math_attrs.largeop,"true");
assert.equal(capturedOperator.math_attrs.lspace,"0.2em");
assert.equal(capturedOperator.math_attrs.onclick,undefined);
const capturedTable=capturedMath.children[2];
assert.equal(capturedTable.math_attrs.columnalign,"left center");
assert.equal(capturedTable.math_attrs.rowspacing,"0.5em 1em");
assert.equal(capturedTable.math_attrs.frame,"solid");
assert.equal(capturedTable.children[0].math_attrs.rowalign,"center");
assert.equal(capturedTable.children[0].children[0].math_attrs.columnspan,"2");
assert.equal(capturedTable.children[0].children[0].math_attrs.rowspan,"2");
assert.equal(attributedReply.root.children[0].children[3].math_attrs.open,"(");
assert.equal(attributedReply.root.children[0].children[4].math_attrs.encoding,"application/x-tex");
const legacyUnit=mathEl("div",[{nodeType:3,nodeValue:"单位"}],"单位");
const legacyMath=capture.snapshot({
  requestId:"req_legacyunitnative001",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[legacyUnit])
});
assert.equal(legacyMath.root.children[0].tag,"mtext");
const htmlMathSpoof=capture.snapshot({
  requestId:"req_htmlspoofnative001",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[
    new Element("MROW",[{nodeType:3,nodeValue:"not MathML"}]),
  ])
});
assert.notEqual(htmlMathSpoof.root.children[0].tag,"mrow");



function candidateFor(children) {
  return {requestId:"req_boundedtest1234",submitStartedAt:Date.now(),
    lastCandidateNode:new Element("DIV",children)};
}
// Native snapshots must not silently omit trailing content. The canonical
// Markdown path remains the sole complete answer when DOM caps are reached.
const overNodes=candidateFor(Array.from({length:90},(_,group)=>
  new Element("DIV",Array.from({length:80},(_,i)=>({
    nodeType:3,nodeValue:"paragraph "+group+"-"+i,
  })))));
assert.ok(capture.snapshot(overNodes),"7k-node reply must now be captured without truncation");
await capture.capture(overNodes,true);
assert.equal(sent.length,2,"7k-node reply should be emitted");

// Production 062f needed >1400 safe text/layout nodes and 19 images.
// 24 groups × 80 text nodes is now admitted without cutting off later cards.
const bigOriginal=candidateFor(Array.from({length:24},(_,group)=>
  new Element("DIV",Array.from({length:80},(_,i)=>({
    nodeType:3,nodeValue:"big block "+group+"-"+i,
  })))));
const bigSnapshot=capture.snapshot(bigOriginal);
assert.ok(bigSnapshot && bigSnapshot.root.children.length===24,
  "1920+ nodes must be preserved as one complete native snapshot");

// 17b4 exceeded the former 3,200-node capture budget before the last
// tables and images had rendered. More than 3,200 real safe descendants now
// serialize fully; a 6,400+ result still fails closed without truncation.
const expanded17b4=candidateFor(Array.from({length:46},(_,group)=>
  new Element("DIV",Array.from({length:80},(_,i)=>({
    nodeType:3,nodeValue:"plant section "+group+"-"+i,
  })))));
const snapshot17b4=capture.snapshot(expanded17b4);
assert.ok(snapshot17b4 && snapshot17b4.root.children.length===46,
  "3,680-plus rich nodes must not fall back to the stale early revision");

// A complex reply that previously exceeded 420 nodes is still bounded but
// must now retain every safe text block instead of falling back prematurely.
const largeValid=candidateFor(Array.from({length:10},(_,group)=>
  new Element("DIV",Array.from({length:60},(_,i)=>({
    nodeType:3,nodeValue:"full block "+group+"-"+i,
  })))));
const expanded=capture.snapshot(largeValid);
assert.ok(expanded && expanded.root.children.length === 10,
  "600+ node rich page must be representable");

const overText=candidateFor([{nodeType:3,nodeValue:"A".repeat(300001)}]);
assert.equal(capture.snapshot(overText),null,"over 192K text must fail closed");
await capture.capture(overText,true);
assert.equal(sent.length,2);

// Production f7c8: full source DOM has 16+ nested presentation levels,
 // 4 images, a table and grid wrappers. Previously 14-depth rejected the
 // complete final reply and left an older 90-node/zero-image sidecar.
let nested=new Element("DIV",[new Element("IMG"),new Element("P",[
  {nodeType:3,nodeValue:"deep card text"},
])]);
for(let i=0;i<17;i++)nested=new Element("DIV",[nested]);
const deepReply=capture.snapshot(candidateFor([nested]));
assert.ok(deepReply,"bounded 17-deep visual cards must be serialized");
function findImgs(node) {
  return (node.tag==="img"?1:0)+(node.children||[]).reduce((n,child)=>n+findImgs(child),0);
}
assert.equal(findImgs(deepReply.root),1,"deep image ordinal must remain in final tree");
let finalDeep=new Element("P",[{nodeType:3,nodeValue:"final deep block"}]);
for(let i=0;i<38;i++)finalDeep=new Element("DIV",[finalDeep]);
assert.ok(capture.snapshot(candidateFor([finalDeep])),
  "2a43: complete 38-level rich reply must survive the final capture");
let overDeep=new Element("P",[{nodeType:3,nodeValue:"over-depth"}]);
for(let i=0;i<66;i++)overDeep=new Element("DIV",[overDeep]);
assert.equal(capture.snapshot(candidateFor([overDeep])),null,
  "more than 64 nested levels must still fail closed");

// Production 33da: the 24-month ceramics plan had one 111-child
// assistant reply container. The previous 80-child cap abandoned the
// completed ~2921-node source and left only an earlier 880-node snapshot.
const wide33da=candidateFor([new Element("DIV",Array.from({length:111},(_,i)=>
  i<9?new Element("IMG"):new Element("DIV",Array.from({length:20},(_,j)=>({
    nodeType:3,nodeValue:"section "+i+" line "+j,
  })))
))]);
const wide33daSnapshot=capture.snapshot(wide33da);
assert.ok(wide33daSnapshot,"111-child assistant block must not leave stale partial snapshot");
assert.equal(wide33daSnapshot.root.children[0].children.length,111,
  "last assistant sections must be kept in the same tree");
assert.equal(findImgs(wide33daSnapshot.root),9);
// 3a882b: a final ChatGPT reply can have thousands of direct siblings. Old
// 160-child handling failed the final capture while earlier rev 12 persisted.
const wideFinal=candidateFor(Array.from({length:1800},(_,i)=>
  new Element("P",[{nodeType:3,nodeValue:"section "+i}])));
const fullWide=capture.snapshot(wideFinal);
assert.ok(fullWide && fullWide.root.children.length===1800,
  "every ordered sibling must survive as a single native reply tree");
assert.equal(fullWide.root.children.at(-1).children[0].text,"section 1799");
assert.ok(wideFinal.nativeStructuralMaxChildren>=1800);
const overChildren=candidateFor(Array.from({length:8193},(_,i)=>({
  nodeType:3,nodeValue:"chunk "+i,
})));
assert.equal(capture.snapshot(overChildren),null,"over 8,192 children must fail closed");
assert.equal(overChildren.nativeStructuralFailure,"max-children");

// A generated raster may be wrapped by a ChatGPT preview <button>. Preserve
// only the raster in a safe inert figure, never copy click targets/toolbar text.
const buttonCard=new Element("BUTTON",[
  new Element("IMG"),{nodeType:3,nodeValue:"Download or delete"}
]);
const buttonPreview=capture.snapshot(candidateFor([buttonCard]));
assert.ok(buttonPreview, "button-hosted raster must not disappear");
assert.equal(buttonPreview.root.children[0].tag,"figure");
assert.equal(buttonPreview.root.children[0].children[0].tag,"img");
assert.equal(findImgs(buttonPreview.root),1);
assert.ok(!JSON.stringify(buttonPreview).includes("Download or delete"),
  "button action text must not leak into assistant rich content");
// Explicitly unverified paragraph-only reply scopes may never be promoted
// as if they were the whole assistant turn.
const unverifiedCtx={...ctx,__CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{
  replyRoots:()=>({scope:"candidate_only",roots:[node],boundary:"reply-sibling-cap-reached"})
}};
delete unverifiedCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,unverifiedCtx);
const unverified=candidateFor([new Element("P",[{nodeType:3,nodeValue:"partial"}])]);
assert.equal(unverifiedCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot(unverified),null);
assert.equal(unverified.nativeStructuralFailure,"reply-scope-unverified");

// The production boundary resolver can return NULL when an observed
// paragraph sits outside the request's <main> or has been reparented after
// hydration. It must not fall through to the candidate.closest(turn) branch:
// a partial reply would become a false complete native ACK. Likewise, an
// unknown scope, disconnected root or empty roots array proves nothing.
for(const [label, region, reason] of [
  ["null", null, "reply-boundary-unavailable"],
  ["unknown", {scope:"not-verified",roots:[node]}, "reply-boundary-unavailable"],
  ["empty", {scope:"verified_reply_container",roots:[]}, "reply-scope-roots-invalid"],
  ["disconnected", {scope:"verified_reply_container",
                    roots:[Object.assign(new Element("DIV"),{isConnected:false})]},
                   "reply-scope-roots-invalid"],
]){
  const testCtx={...ctx,__CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{
    replyRoots:()=>region
  }};
  delete testCtx.__CHAT2API_NATIVE_CONTENT_V1__;
  runInNewContext(code,testCtx);
  const active=candidateFor([
    new Element("P",[{nodeType:3,nodeValue:"partial outside verified boundary"}])
  ]);
  assert.equal(testCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot(active),null,label);
  assert.equal(active.nativeStructuralFailure,reason,label);
}

const actionOnly=capture.snapshot(candidateFor([
  new Element("BUTTON",[{nodeType:3,nodeValue:"Copy"}]),
  new Element("P",[{nodeType:3,nodeValue:"safe answer"}]),
]));
assert.ok(actionOnly && findImgs(actionOnly.root)===0);
assert.ok(!JSON.stringify(actionOnly).includes("Copy"));

const overImages=candidateFor(Array.from({length:41},()=>new Element("IMG")));
assert.equal(capture.snapshot(overImages),null,"over 40 images must fail closed");

// Optional intrinsic dimensions are a bounded numerical hint only.
// No upstream URL or image bytes are serialized by the DOM observer.
const dimensionImage=new Element("IMG");
dimensionImage.naturalWidth=900;dimensionImage.naturalHeight=900;
const dimensionSnapshot=capture.snapshot(candidateFor([dimensionImage]));
assert.equal(dimensionSnapshot.root.children[0].intrinsic_width,900);
assert.equal(dimensionSnapshot.root.children[0].intrinsic_height,900);

const responsiveImageCtx={...ctx,getComputedStyle:()=>({
  display:"block",visibility:"visible",width:"250.65625px",height:"201px",
  objectFit:"cover",objectPosition:"50% 50%",aspectRatio:"auto",
  gridRowStart:"1",gridColumnStart:"2"
})};
delete responsiveImageCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,responsiveImageCtx);
const responsiveImage=new Element("IMG");
responsiveImage.getBoundingClientRect=()=>({width:250.65625,height:201});
responsiveImage.naturalWidth=1024;responsiveImage.naturalHeight=1024;
const responsiveImageSnapshot=responsiveImageCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot(candidateFor([responsiveImage]));
const responsiveImageStyle=responsiveImageSnapshot.root.children[0].style;
assert.equal(responsiveImageStyle.aspectRatio,"250.65625 / 201");
assert.equal(responsiveImageStyle.objectFit,"cover");
assert.equal(responsiveImageStyle.objectPosition,"50% 50%");
assert.equal(responsiveImageStyle.gridRowStart,"1");
assert.equal(responsiveImageStyle.gridColumnStart,"2");
assert.equal(responsiveImageStyle.maxWidth,"250.65625px",
  "the source image slot width must survive as a responsive upper bound");
for(const key of ["width","minWidth","height","minHeight","maxHeight"])
  assert.equal(responsiveImageStyle[key],undefined,
    "Worker image pixel dimensions must not freeze the client layout");

const centeredImage=new Element("IMG");
centeredImage.getBoundingClientRect=()=>({left:244,right:524,width:280,height:369});
const centeredImageCandidate=candidateFor([centeredImage]);
centeredImageCandidate.lastCandidateNode.getBoundingClientRect=()=>({left:0,right:768,width:768});
const centeredImageSnapshot=responsiveImageCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot(centeredImageCandidate);
assert.equal(centeredImageSnapshot.root.children[0].style.marginLeft,"auto");
assert.equal(centeredImageSnapshot.root.children[0].style.marginRight,"auto",
  "centered block images must not keep fixed Worker pixel margins");


// A 30-month earnings chart may be a large SVG containing no HTML <img>.
// Capture only inert vector geometry, preserve axis labels and clip IDs, and
// never ship the source's links, event handlers or scripts.
const svgNs="http://www.w3.org/2000/svg";
function vector(tag,children=[],attributes={},size={width:50,height:20}){
  const el=new Element(tag.toUpperCase(),children);
  el.namespaceURI=svgNs;
  el.getAttribute=(name)=>attributes[name]??null;
  el.getBoundingClientRect=()=>size;
  if(tag==="text"||tag==="tspan")
    el.textContent=children.map(c=>c.nodeValue||"").join("");
  return el;
}
const axis=vector("text",[{nodeType:3,nodeValue:"75万元"}],
  {x:"24",y:"38",fill:"#333333","text-anchor":"end"});
const clip=vector("clippath",[
  vector("rect",[],{x:"0",y:"0",width:"600",height:"280"})
],{id:"recharts-clip"});
const defs=vector("defs",[clip]);
const line=vector("path",[],{d:"M0 220 L100 210 L200 185 L500 20",
  fill:"none",stroke:"#2288cc","stroke-width":"2"});
const graphics=vector("g",[line],{"clip-path":"url(#recharts-clip)"});
const chart=vector("svg",[defs,graphics,axis],{
  viewBox:"0 0 650 300",width:"650",height:"300"},
  {width:650,height:300});
const chartActive={requestId:"req_chartnative123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[chart])};
const chartCapture=capture.snapshot(chartActive);
assert.ok(chartCapture,"bounded SVG chart must be accepted");
const chartNode=chartCapture.root.children[0];
assert.equal(chartNode.tag,"svg");
assert.equal(chartNode.attrs.viewBox,"0 0 650 300");
assert.equal(chartNode.children[0].children[0].attrs.id,"recharts-clip");
assert.equal(chartNode.children[1].attrs["clip-path"],"url(#recharts-clip)");
assert.equal(chartNode.children[1].children[0].attrs.d,
  "M0 220 L100 210 L200 185 L500 20");
assert.equal(chartNode.children[2].text,"75万元");
assert.equal(chartNode.children[2].attrs.x,"24");

// A ChatGPT chart can be wrapped in a preview <button>. The old scan
// included all SVG descendants before applying its 40-item limit: 39 paths
// could hide a later raster, and a chart was duplicated as loose path nodes.
// Keep exactly the top-level SVG + actual IMG in their composed order.
const buttonChart=vector("svg",Array.from({length:46},(_,i)=>
  vector("path",[],{d:`M0 ${i} L120 ${i+1}`})
),{viewBox:"0 0 650 300"},{width:650,height:300});
const buttonChartRaster=new Element("IMG");
const chartInButton=new Element("BUTTON",[
  buttonChart,buttonChartRaster,
  {nodeType:3,nodeValue:"Download chart secret action"},
]);
const afterChart=new Element("P",[{nodeType:3,nodeValue:"After preview explanation"}]);
const buttonChartActive=candidateFor([chartInButton,afterChart]);
const buttonChartSnapshot=capture.snapshot(buttonChartActive);
assert.ok(buttonChartSnapshot,"a button chart must not be dropped");
const chartFigure=buttonChartSnapshot.root.children[0];
assert.equal(chartFigure.tag,"figure");
assert.deepEqual([...chartFigure.children.map(node=>node.tag)],["svg","img"],
  "one SVG root, no duplicated paths, then the real image");
assert.equal(chartFigure.children[0].children.length,46);
assert.equal(chartFigure.children[1].media_index,0);
assert.equal(buttonChartActive.nativeSvgChartsCaptured,1);
assert.equal(buttonChartSnapshot.root.children[1].children[0].text,"After preview explanation");
assert.ok(!JSON.stringify(buttonChartSnapshot).includes("Download chart secret action"));
const tooManyButtonMedia=candidateFor([
  new Element("BUTTON",Array.from({length:41},()=>new Element("IMG"))),
  new Element("P",[{nodeType:3,nodeValue:"tail"}]),
]);
assert.equal(capture.snapshot(tooManyButtonMedia),null,
  "buttons with over 40 visible images must fail closed, not clip the tail");
assert.equal(tooManyButtonMedia.nativeStructuralFailure,"button-graphic-cap");
// Canvas-only buttons still cannot be delivered as pixels, but MUST count
// the unsupported graphic and retain subsequent trusted assistant content.
const canvasButtonActive=candidateFor([
  new Element("P",[{nodeType:3,nodeValue:"Before canvas preview"}]),
  new Element("BUTTON",[new Element("CANVAS"),
    {nodeType:3,nodeValue:"Save Canvas picture"}]),
  new Element("P",[{nodeType:3,nodeValue:"After canvas preview"}]),
]);
const canvasButtonSnapshot=capture.snapshot(canvasButtonActive);
assert.ok(canvasButtonSnapshot);
assert.equal(canvasButtonActive.nativeCanvasOmitted,1);
assert.equal(canvasButtonActive.nativeGraphicsUnsupported,1);
assert.equal(canvasButtonSnapshot.root.children.length,2);
assert.equal(canvasButtonSnapshot.root.children[1].children[0].text,
  "After canvas preview");
assert.ok(!JSON.stringify(canvasButtonSnapshot).includes("Save Canvas picture"));

// Modern colors on computed SVG strokes must stay inert but visually faithful.
const modernStroke="color(srgb 0.952941 0.952941 0.952941 / 0.82)";
const modernVector=vector("svg",[
  vector("path",[],{d:"M0 10 L200 100",stroke:modernStroke})
],{width:"650",height:"300"},{width:650,height:300});
const modernSvg=capture.snapshot({requestId:"req_colorvector123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[modernVector])});
assert.equal(modernSvg.root.children[0].children[0].attrs.stroke,modernStroke);

assert.equal(chartActive.nativeSvgChartsCaptured,1);
assert.equal(chartActive.nativeGraphicsUnsupported,0);
const poisonedPath=vector("path",[],{d:"M0 0L30 60",href:"https://evil.example",
  onclick:"alert(1)",fill:"url(https://evil.example/icon.svg)"});
const badChart=vector("svg",[poisonedPath],{width:"650",height:"300"},
  {width:650,height:300});
const safeChart=capture.snapshot({requestId:"req_safechart123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[badChart])});
const serialized=JSON.stringify(safeChart);
assert.ok(serialized.includes("M0 0L30 60"));
assert.ok(!serialized.includes("evil.example")&&!serialized.includes("onclick"));
assert.ok(!serialized.includes("alert(1)"));
const canvasActive={requestId:"req_canvasnative123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[
    new Element("P",[{nodeType:3,nodeValue:"Visible paragraph"}]),
    new Element("CANVAS"),
  ])};
const safeWithoutCanvas=capture.snapshot(canvasActive);
assert.ok(safeWithoutCanvas);
assert.equal(canvasActive.nativeCanvasOmitted,1);
assert.equal(canvasActive.nativeGraphicsUnsupported,1);
assert.ok(!JSON.stringify(safeWithoutCanvas).includes("canvas"));

const iframeElement=new Element("IFRAME",[
  {nodeType:3,nodeValue:"iframe-private-sentinel"},
  new Element("DIV",[{nodeType:3,nodeValue:"nested-frame-private-sentinel"}]),
],{
  title:"\u0001Embedded analytics",
  src:"https://widgets.example.test/analytics",
});
iframeElement.ownerDocument={baseURI:"https://chatgpt.com/"};
const iframeRoot=new Element("DIV",[iframeElement]);
const iframeActive={requestId:"req_iframe_safe_123456",submitStartedAt:Date.now(),lastCandidateNode:iframeRoot};
const iframeSnapshot=capture.snapshot(iframeActive);
assert.ok(iframeSnapshot,"an iframe should produce a safe visible fallback instead of disappearing");
const iframeFallback=iframeSnapshot.root.children[0];
assert.equal(iframeFallback.tag,"div");
assert.equal(iframeFallback.children[0].text,"Embedded analytics");
assert.equal(iframeFallback.children[2].tag,"a");
assert.equal(iframeFallback.children[2].href,"https://widgets.example.test/analytics");
assert.equal(iframeActive.nativeGraphicsUnsupported,1,
  "iframe fallback must remain explicitly marked as content not captured");
assert.ok(!JSON.stringify(iframeSnapshot).includes("iframe-private-sentinel"));
assert.ok(!JSON.stringify(iframeSnapshot).includes("nested-frame-private-sentinel"),
  "iframe document descendants must never be traversed or copied into the parent reply");

const privateIframe=new Element("IFRAME",[],{
  title:"Private report",
  src:"https://widgets.example.test/report?access_token=do-not-persist#private",
});
privateIframe.ownerDocument={baseURI:"https://chatgpt.com/"};
const privateFrameRoot=new Element("DIV",[privateIframe]);
const privateFrameSnapshot=capture.snapshot({
  requestId:"req_iframe_private_123456",submitStartedAt:Date.now(),lastCandidateNode:privateFrameRoot,
});
assert.ok(privateFrameSnapshot);
assert.ok(!JSON.stringify(privateFrameSnapshot).includes("access_token"));
assert.ok(!JSON.stringify(privateFrameSnapshot).includes("do-not-persist"),
  "iframe query strings and fragments must never enter persisted native snapshots");
assert.equal(privateFrameSnapshot.root.children[0].children.length,2,
  "a credential-bearing iframe URL must not be rendered as a clickable link");
const iconOnly=vector("svg",[vector("path",[],{d:"M0 0 L12 12"})],
  {width:"24",height:"24"},{width:24,height:24});
const iconCapture=capture.snapshot({requestId:"req_vectoricon123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[
    new Element("P",[{nodeType:3,nodeValue:"Text outside decorative icon"}]),iconOnly,
  ])});
assert.ok(iconCapture);
assert.equal(iconCapture.root.children.length,1,
  "tiny SVG controls should not be promoted into charts");

 
// Open Shadow DOM is rendered content but is invisible to childNodes and
// querySelectorAll on the host. Capture charts/images in composed order and
// hash only the actual visible original bytes. Slotted content belongs once.
const shadowChart=vector("svg",[
  vector("path",[],{d:"M0 0 L90 80",stroke:"#112233"})
],{viewBox:"0 0 240 160"},{width:240,height:160});
const shadowImg=new Element("IMG");
shadowImg.currentSrc="https://cdn.example.invalid/visible-image?private=never-export";
shadowImg.naturalWidth=640;shadowImg.naturalHeight=480;
const slottedText=new Element("P",[{nodeType:3,nodeValue:"Slotted delivery text"}]);
const shadowSlot=new Element("SLOT");
shadowSlot.assignedNodes=()=>[slottedText];
const shadowHost=new Element("CHART-PREVIEW");
shadowHost.shadowRoot={mode:"open",childNodes:[shadowChart,shadowSlot,shadowImg]};
const shadowOuter=new Element("DIV",[shadowHost]);
const shadowMessages=[];
const shadowCtx={...ctx,crypto:{subtle:{}},chrome:{runtime:{
  sendMessage:async message=>{
    shadowMessages.push(message);
    if(message.type==="chat2api.media.hash-v2")
      return {ok:true,sha256:"a".repeat(64)};
    return {ok:true,committed:true};
  }
}}};
delete shadowCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,shadowCtx);
const shadowActive={requestId:"req_shadowcomposed123",submitStartedAt:Date.now(),
  lastCandidateNode:shadowOuter};
await shadowCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture(shadowActive,true);
const shadowPayload=shadowMessages.find(m=>m.event?.type==="chat.native.snapshot");
assert.ok(shadowPayload,"open-shadow reply snapshot was submitted");
const shadowTree=shadowPayload.event.snapshot.root;
const shadowFind=(node,tag)=>{
  if(node.tag===tag)return node;
  for(const child of node.children||[]){
    const result=shadowFind(child,tag);if(result)return result;
  }
  return null;
};
assert.equal(shadowFind(shadowTree,"svg").attrs.viewBox,"0 0 240 160");
assert.equal(shadowFind(shadowTree,"p").children[0].text,"Slotted delivery text");
assert.equal(shadowFind(shadowTree,"img").source_sha256,"a".repeat(64));
assert.equal(shadowActive.nativeIdentityVerifiedCount,1);
assert.equal(shadowActive.nativeSvgChartsCaptured,1);
assert.ok(!JSON.stringify(shadowPayload).includes("private=never-export"));
const closedHost=new Element("CLOSED-CHART");
closedHost.shadowRoot=null;
const closedCapture=capture.snapshot({requestId:"req_closedshadow123",
  submitStartedAt:Date.now(),lastCandidateNode:new Element("DIV",[
    new Element("P",[{nodeType:3,nodeValue:"Visible text"}]),closedHost
  ])});
assert.ok(closedCapture);
assert.ok(!JSON.stringify(closedCapture).includes("CLOSED-CHART"),
  "opaque/closed roots are not invented as trusted SVG or pixels");

 
// A slow original image must never erase another image's successfully
// verified SHA within the same four-wide batch. The deadline remains 3.5s;
// after it expires, only the unverified image stays a placeholder.
const fastIdentity=new Element("IMG");
fastIdentity.currentSrc="https://media.oaiusercontent.com/fast.png";
fastIdentity.naturalWidth=400;fastIdentity.naturalHeight=300;
const stuckIdentity=new Element("IMG");
stuckIdentity.currentSrc="https://media.oaiusercontent.com/stuck.png";
stuckIdentity.naturalWidth=500;stuckIdentity.naturalHeight=400;
const partialIdentityRequests=[];
const partialIdentityCtx={...ctx,chrome:{runtime:{
  sendMessage:async message=>{
    if(message.type==="chat2api.media.hash-v2"){
      partialIdentityRequests.push(message.url);
      return message.url.endsWith("/stuck.png")
        ? new Promise(()=>{}) : {ok:true,sha256:"b".repeat(64)};
    }
    partialIdentityRequests.push(message.event?.type||"unknown");
    return {ok:true,committed:true};
  }
}}};
delete partialIdentityCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,partialIdentityCtx);
const partialIdentityActive={
  requestId:"req_partialidentity123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[stuckIdentity,fastIdentity])
};
await partialIdentityCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture(partialIdentityActive,true);
const partialTree=partialIdentityActive.nativeImageDigests;
assert.equal(partialIdentityActive.nativeIdentityCandidateCount,2);
assert.equal(partialIdentityActive.nativeIdentityVerifiedCount,1);
assert.equal(partialTree.has(stuckIdentity),false);
assert.equal(partialTree.get(fastIdentity),"b".repeat(64));
assert.ok(partialIdentityRequests.includes("chat.native.snapshot"));
assert.equal(partialIdentityActive.nativeFinalCaptureCommitted,true);

// v342: Forty tiny/hidden HTML image nodes must NOT exhaust composedFind's
// raster probe limit before the three large, real assistant image slots.
// Also, four never-settling CDN hashes must not stop later images from being
// SHA256-matched within the SAME 3.5-second final capture deadline.
const icons=Array.from({length:45},(_,i)=>{
  const e=new Element("IMG");
  e.currentSrc="https://trusted.example/tiny-icon"+i+".png";
  e.getBoundingClientRect=()=>({width:12,height:12});
  return e;
});
const hiddenBig=new Element("IMG");
hiddenBig.currentSrc="https://trusted.example/hidden-big.png";
hiddenBig.hiddenInTest=true;
const originals=Array.from({length:12},(_,i)=>{
  const e=new Element("IMG");
  e.currentSrc="https://trusted.example/original-"+i+".png";
  e.naturalWidth=640;e.naturalHeight=480;
  return e;
});
const extendedRoot=new Element("DIV",[
  new Element("P",[{nodeType:3,nodeValue:"Three illustration grid"}]),
  ...icons,hiddenBig,...originals
]);
const rasterRequests=[];
const rasterCtx={
  ...ctx,
  getComputedStyle:el=>({
    display:el?.hiddenInTest?"none":"block",
    visibility:"visible",color:"black",backgroundColor:"transparent",
  }),
  chrome:{runtime:{sendMessage:async message=>{
    if(message.type==="chat2api.media.hash-v2"){
      rasterRequests.push(message.url);
      const found=message.url.match(/original-(\d+)\.png$/);
      if(!found)throw Error("Tiny/hidden raster must not be hashed");
      const n=Number(found[1]);
      if(n<4)return new Promise(()=>{});
      return {ok:true,sha256:n.toString(16).padStart(64,"0")};
    }
    return {ok:true,committed:true};
  }}},
};
delete rasterCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,rasterCtx);
const rasterActive={
  requestId:"req_manyrasteroriginalsv342",submitStartedAt:Date.now(),
  lastCandidateNode:extendedRoot,
};
await rasterCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture(rasterActive,true);
assert.equal(rasterActive.nativeIdentityCandidateCount,12,
  "the 40-cap must count eligible assistant photos, not toolbar icons");
assert.equal(rasterActive.nativeIdentityVerifiedCount,8,
  "a stuck first batch must not starve the following eight fast originals");
assert.equal(rasterRequests.length,12,
  "all eligible images get a fair chance under the eight-worker pool");
assert.ok(rasterRequests.every(x=>x.includes("original-")));
for(let i=0;i<12;i++){
  const proof=rasterActive.nativeImageDigests.get(originals[i]);
  assert.equal(proof,i<4?undefined:i.toString(16).padStart(64,"0"),
    "one failed CDN digest cannot reassign another image's byte identity");
}
assert.equal(rasterActive.nativeImageDigests.has(hiddenBig),false);
assert.ok(!rasterRequests.some(x=>x.includes("tiny-icon")||x.includes("hidden")));
assert.equal(rasterActive.nativeFinalCaptureCommitted,true);
assert.equal(rasterActive.nativeCanvasOmitted,0);

// Prior Windows v1.0.3 vs Chrome comparison found three standalone
// "\n  " text nodes (9 characters) discarded inside pre/code. The formal
// request observer must retain them, not just the independent diagnostic.
const codeNative=new Element("PRE",[new Element("CODE",[
  new Element("SPAN",[{nodeType:3,nodeValue:"x=1"},{nodeType:3,nodeValue:"\n  "},
    {nodeType:3,nodeValue:"y=2"}])
])]);
const codeOnly=capture.snapshot({requestId:"req_codewhitespace123",
  submitStartedAt:Date.now(),lastCandidateNode:codeNative});
assert.ok(codeOnly);
const codeLeaves=codeOnly.root.children[0].children[0].children;
assert.equal(codeLeaves[0].text,"x=1");
assert.equal(codeLeaves[1].text,"\n  ");
assert.equal(codeLeaves[2].text,"y=2");
const ordinaryWhitespace=capture.snapshot({requestId:"req_outsidecode123",
  submitStartedAt:Date.now(),lastCandidateNode:new Element("P",[
    {nodeType:3,nodeValue:"plain"},{nodeType:3,nodeValue:"\n  "},
  ])});
assert.equal(ordinaryWhitespace.root.children.length,1,
  "Whitespace-only plain paragraph nodes still get filtered");


// Phase 2 source-to-native fidelity: take the SAME synthetic reply DOM
// through the shared Windows/Worker inventory and the *real* production
// native-content serializer. Inventory equivalence is structural only:
// it is not source-image identity, layout fidelity or screenshot parity.
const identityCode=readFileSync("chrome_extension/content_native_message_identity_v291.js","utf8");
runInNewContext(identityCode,ctx);
const idModule=ctx.__CHAT2API_NATIVE_MESSAGE_IDENTITY_V291__;
assert.equal(idModule.version,291);
const txt=v=>({nodeType:3,nodeValue:v});
const block=(tag,value)=>new Element(tag,[txt(value)]);
const fixtureTables=Array.from({length:3},(_,i)=>new Element("TABLE",[
  new Element("TR",[new Element("TD",[txt("source row "+i)])])
]));
const fixturePictures=Array.from({length:8},(_,i)=>{
  const node=new Element("IMG");
  node.naturalWidth=640+i;node.naturalHeight=480+i;
  return node;
});
const sampleDom=new Element("DIV",[
  block("H2","Shared Windows fixture heading"),
  block("P","The first complete explanatory paragraph"),
  ...fixtureTables,
  ...fixturePictures,
  new Element("PRE",[new Element("CODE",[txt("const result = 1;")])]),
  block("BLOCKQUOTE","Closing explanation"),
]);
const sourceManifest=idModule.structuralManifest(sampleDom);
assert.equal(sourceManifest.ok,true);
assert.equal(sourceManifest.images,8);
assert.equal(sourceManifest.tables,3);
const actualSnapshot=capture.snapshot({
  requestId:"req_phase2structuralv291",submitStartedAt:Date.now(),
  lastCandidateNode:sampleDom,
});
assert.ok(actualSnapshot?.root,"real production serializer must capture fixture");
const structuralTags=new Set(["h1","h2","h3","h4","h5","h6","p","table",
  "pre","img","svg","canvas","blockquote","ul","ol","math"]);
function publishedInventory(root){
  const ordered=[],media=[];
  const visit=node=>{
    if(!node || typeof node!=="object")return;
    if(structuralTags.has(node.tag)){
      ordered.push(node.tag);
      if(node.tag==="img")media.push(node.media_index);
    }
    for(const child of node.children||[])visit(child);
  };
  visit(root);
  return {ordered,media};
}
const phase2Serialized=publishedInventory(actualSnapshot.root);
assert.equal(JSON.stringify(phase2Serialized.ordered),JSON.stringify([...sourceManifest.ordered]),
  "all 8 images, 3 tables and ordered text/code blocks must survive real serialization");
assert.equal(JSON.stringify(phase2Serialized.media),JSON.stringify([0,1,2,3,4,5,6,7]),
  "image indices are unique, ordered and contiguous");
function matchesSource(root){
  const result=publishedInventory(root);
  return JSON.stringify(result.ordered)===JSON.stringify([...sourceManifest.ordered])
    && JSON.stringify(result.media)===JSON.stringify([0,1,2,3,4,5,6,7]);
}
const removedImage=JSON.parse(JSON.stringify(actualSnapshot.root));
const imageParent=removedImage;
imageParent.children.splice(
  imageParent.children.findIndex(n=>n.tag==="img"),1);
assert.equal(matchesSource(removedImage),false,
  "a published snapshot missing an image cannot pass source parity");
const reorderedSnap=JSON.parse(JSON.stringify(actualSnapshot.root));
const moveIndex=reorderedSnap.children.findIndex(n=>n.tag==="img");
const [moved]=reorderedSnap.children.splice(moveIndex,1);
reorderedSnap.children.splice(1,0,moved);
assert.equal(matchesSource(reorderedSnap),false,
  "same blocks reordered across text/tables/images must fail");
const duplicatedImage=JSON.parse(JSON.stringify(actualSnapshot.root));
duplicatedImage.children.push(
  JSON.parse(JSON.stringify(duplicatedImage.children.find(n=>n.tag==="img"))));
assert.equal(matchesSource(duplicatedImage),false,"duplicate image fails coverage");
const wrongIdentitySnap=JSON.parse(JSON.stringify(actualSnapshot.root));
wrongIdentitySnap.children.find(n=>n.tag==="img").media_index=7;
assert.equal(matchesSource(wrongIdentitySnap),false,
  "same image count with duplicated/wrong index must fail");

// Non-image regressions matter: a reply with all pictures present can still
// lose a paragraph, table, code block or ordering without image-index drift.
// These mutations exercise the same published-tree inventory, not a mock.
const missingParagraph=JSON.parse(JSON.stringify(actualSnapshot.root));
missingParagraph.children.splice(
  missingParagraph.children.findIndex(n=>n.tag==="p"),1);
assert.equal(matchesSource(missingParagraph),false,
  "missing explanatory paragraph must fail despite eight intact images");
const missingTable=JSON.parse(JSON.stringify(actualSnapshot.root));
missingTable.children.splice(
  missingTable.children.findIndex(n=>n.tag==="table"),1);
assert.equal(matchesSource(missingTable),false,
  "missing table must fail despite intact image counts and indices");
const repeatedTable=JSON.parse(JSON.stringify(actualSnapshot.root));
repeatedTable.children.push(
  JSON.parse(JSON.stringify(repeatedTable.children.find(n=>n.tag==="table"))));
assert.equal(matchesSource(repeatedTable),false,
  "duplicated table must fail despite intact image counts and indices");
const missingCode=JSON.parse(JSON.stringify(actualSnapshot.root));
missingCode.children.splice(
  missingCode.children.findIndex(n=>n.tag==="pre"),1);
assert.equal(matchesSource(missingCode),false,
  "missing code block must fail despite intact images and tables");
const swappedTables=JSON.parse(JSON.stringify(actualSnapshot.root));
const firstTable=swappedTables.children.findIndex(n=>n.tag==="table");
const firstParagraph=swappedTables.children.findIndex(n=>n.tag==="p");
[swappedTables.children[firstTable],swappedTables.children[firstParagraph]]=
  [swappedTables.children[firstParagraph],swappedTables.children[firstTable]];
assert.equal(matchesSource(swappedTables),false,
  "same counts but changed paragraph/table ordering must fail");
const insertedText=JSON.parse(JSON.stringify(actualSnapshot.root));
insertedText.children.splice(1,0,{tag:"p",children:[{text:"extraneous block"}]});
assert.equal(matchesSource(insertedText),false,
  "unrelated injected text block must fail structural parity");

console.log("Phase 2 source DOM vs production native serializer: 8 images, 3 tables, order and image/text/table/code corruption negatives passed");



// Public HTTPS citations are the only URL-bearing HTML node admitted by the
// native capture sidecar. Session/local/private and active URL schemes fail closed.
const citationSends=[];
const citationCtx={...ctx,chrome:{runtime:{sendMessage:async m=>{citationSends.push(m);return {ok:true,committed:true};}}}};
delete citationCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,citationCtx);
const citationAnchor=new Element("A",[{nodeType:3,nodeValue:"Source report"}]);
citationAnchor.href="https://example.org/reports/2026";
const citationRoot=new Element("DIV",[citationAnchor]);
await citationCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture({
  requestId:"req_nativecitation123",submitStartedAt:Date.now(),lastCandidateNode:citationRoot
},true);
assert.equal(citationSends.length,1);
assert.equal(citationSends[0].event.snapshot.root.children[0].href,"https://example.org/reports/2026");

const unsafeCitationSends=[];
const unsafeCitationCtx={...ctx,chrome:{runtime:{sendMessage:async m=>{unsafeCitationSends.push(m);return {ok:true,committed:true};}}}};
delete unsafeCitationCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,unsafeCitationCtx);
const unsafeCitation=new Element("A",[{nodeType:3,nodeValue:"unsafe source"}]);
unsafeCitation.href="https://127.0.0.1/admin";
await unsafeCitationCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture({
  requestId:"req_nativecitationbad1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[unsafeCitation])
},true);
assert.equal(unsafeCitationSends.length,1);
assert.equal(unsafeCitationSends[0].event.snapshot.root.children[0].href,undefined);


// A visible icon-only link can lose its decorative children during capture.
{
  const visibleLink = new Element("A", [], {"aria-label":"Open public report",title:"Do not override the accessible label"});
  visibleLink.href = "https://example.com/report";
  const hiddenLink = new Element("A", [], {"aria-label":"Do not show", "aria-hidden":"true"});
  hiddenLink.href = "https://example.com/hidden";
  const unlabeledLink = new Element("A", []);
  unlabeledLink.href = "https://example.com/unlabeled";
  const unsafeLink = new Element("A", [], {"aria-label":"Do not activate"});
  unsafeLink.href = "https://127.0.0.1/report";
  const decorativeLinkGlyph = vector("svg",[vector("path",[],{d:"M0 0 L12 12"})],
    {width:"24",height:"24"},{width:24,height:24});
  const titleLink = new Element("A", [decorativeLinkGlyph], {title:"  Open the public chart  "});
  titleLink.href = "https://example.com/chart";
  const hiddenTitleLink = new Element("A", [], {title:"Do not show", "aria-hidden":"true"});
  hiddenTitleLink.href = "https://example.com/hidden-title";
  const unsafeTitleLink = new Element("A", [], {title:"Do not activate"});
  unsafeTitleLink.href = "https://127.0.0.1/chart";
  const badTitleLink = new Element("A", [], {title:"Label with a control\u0001 character"});
  badTitleLink.href = "https://example.com/chart";
  const referencedLabelLink = new Element("A", [], {"aria-labelledby":"outside-scope",
    title:"Do not replace a referenced label"});
  referencedLabelLink.href = "https://example.com/chart";
  const longTitleLink = new Element("A", [], {title:"x".repeat(161)});
  longTitleLink.href = "https://example.com/chart";
  await citationCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture({
    requestId:"req_nativeiconlink123",submitStartedAt:Date.now(),
    lastCandidateNode:new Element("DIV",[citationAnchor,visibleLink,hiddenLink,unlabeledLink,unsafeLink,
      titleLink,hiddenTitleLink,unsafeTitleLink,badTitleLink,longTitleLink,referencedLabelLink])
  },false);
  const reply = citationSends.at(-1).event.snapshot.root;
  assert.equal(reply.children.length,3,"keep named icon-only links, but not hidden, anonymous or disallowed links");
  assert.equal(reply.children[2].tag,"a");
  assert.equal(reply.children[2].text,"Open the public chart");
  assert.equal(reply.children[2].href,"https://example.com/chart");
  assert.equal(reply.children[1].text,"Open public report");
  assert.equal(reply.children[1].href,"https://example.com/report");
  assert.equal(reply.children[0].children[0].text,"Source report","ordinary link text is unchanged");
}

// Cross-origin iframe content is never read. Only a visible, token-free HTTPS
// URL may be exposed as an explicit open-in-new-tab fallback.
const iframeCtx={...ctx};
delete iframeCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,iframeCtx);
const safeIframe=new Element("IFRAME",[],{
  title:"External chart",src:"https://charts.example.org/embed/weekly",
});
safeIframe.ownerDocument={baseURI:"https://chatgpt.com/c/12345678-1234-1234-1234-123456789012"};
Object.defineProperty(safeIframe,"contentDocument",{get(){throw new Error("cross-origin document must never be read");}});
Object.defineProperty(safeIframe,"contentWindow",{get(){throw new Error("cross-origin window must never be read");}});
const safeIframeRoot=new Element("DIV",[safeIframe]);
const safeIframeSnapshotV2=iframeCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_native_iframe_safe123",submitStartedAt:Date.now(),lastCandidateNode:safeIframeRoot,
});
assert.ok(safeIframeSnapshotV2,"a visible iframe should degrade to a safe fallback card");
const iframeCard=safeIframeSnapshotV2.root.children[0];
assert.equal(iframeCard.tag,"div");
assert.equal(iframeCard.children[0].text,"External chart");
assert.ok(iframeCard.children.some(node=>node.tag==="a" &&
  node.href==="https://charts.example.org/embed/weekly"),
  "a token-free HTTPS iframe URL may be opened explicitly");
assert.ok(!JSON.stringify(safeIframeSnapshotV2).includes("contentDocument"));
assert.ok(!JSON.stringify(safeIframeSnapshotV2).includes("contentWindow"));

const privateIframeWithQuery=new Element("IFRAME",[],{
  title:"Private chart",src:"https://embed.example.org/chart?token=secret-value#session",
});
privateIframeWithQuery.ownerDocument=safeIframe.ownerDocument;
Object.defineProperty(privateIframeWithQuery,"contentDocument",{get(){throw new Error("private iframe document must never be read");}});
const privateIframeWithQueryRoot=new Element("DIV",[privateIframeWithQuery]);
const privateIframeSnapshotV2=iframeCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_native_iframe_private1",submitStartedAt:Date.now(),lastCandidateNode:privateIframeWithQueryRoot,
});
assert.ok(privateIframeSnapshotV2,"private embeds still receive a visible explanatory fallback");
assert.ok(!JSON.stringify(privateIframeSnapshotV2).includes("secret-value"));
assert.ok(!JSON.stringify(privateIframeSnapshotV2).includes("?token="));
assert.ok(!privateIframeSnapshotV2.root.children[0].children.some(node=>node.tag==="a"),
  "query/fragment-bearing iframe URLs must not be persisted or exposed");

const credentialIframe=new Element("IFRAME",[],{
  title:"Credential URL",src:"https://user:password@example.org/private",
});
credentialIframe.ownerDocument=safeIframe.ownerDocument;
const credentialSnapshot=iframeCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_native_iframe_credentials",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[credentialIframe]),
});
assert.ok(credentialSnapshot);
assert.ok(!credentialSnapshot.root.children[0].children.some(node=>node.tag==="a"),
  "credential-bearing iframe URLs must not be exposed");

const unsafeSchemeIframe=new Element("IFRAME",[],{
  title:"Unsafe scheme",src:"javascript:alert(1)",
});
unsafeSchemeIframe.ownerDocument=safeIframe.ownerDocument;
const unsafeSchemeSnapshot=iframeCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:"req_native_iframe_scheme123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[unsafeSchemeIframe]),
});
assert.ok(unsafeSchemeSnapshot);
assert.ok(!unsafeSchemeSnapshot.root.children[0].children.some(node=>node.tag==="a"),
  "non-HTTPS iframe URLs must remain non-clickable text");

// Safe declarative controls: disclosure state, bounded choices, local sliders,
// and code-copy actions are captured without carrying upstream event handlers.
const interactiveSent=[];
const interactiveCtx={...ctx,chrome:{runtime:{sendMessage:async message=>{
  interactiveSent.push(message);return {ok:true,committed:true};
}}}};
delete interactiveCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,interactiveCtx);
const summary=new Element("SUMMARY",[{nodeType:3,nodeValue:"展开计算步骤"}]);
const detailBody=new Element("P",[{nodeType:3,nodeValue:"第一步：整理数据"}]);
const details=new Element("DETAILS",[summary,detailBody]);details.open=true;
const checkbox=new Element("INPUT");checkbox.type="checkbox";checkbox.checked=true;
checkbox.attributes["aria-label"]="包含税费";
const radio=new Element("INPUT");radio.type="radio";radio.name="period";
radio.checked=true;radio.attributes["aria-label"]="按月统计";
const range=new Element("INPUT");range.type="range";range.min="0";range.max="100";
range.step="5";range.value="45";range.attributes["aria-label"]="透明度";
const select=new Element("SELECT");select.value="bar";
select.attributes["aria-label"]="图表类型";
select.options=[
  {value:"bar",label:"柱状图",selected:true,disabled:false},
  {value:"line",label:"折线图",selected:false,disabled:false},
];
const copyButton=new Element("BUTTON");copyButton.attributes["aria-label"]="Copy code";
const runButton=new Element("BUTTON");runButton.attributes["aria-label"]="Run";
const textInput=new Element("INPUT");textInput.type="text";textInput.attributes["aria-label"]="自由文本";
const formCheckbox=new Element("INPUT");formCheckbox.type="checkbox";formCheckbox.attributes["aria-label"]="表单内选项";
const form=new Element("FORM",[formCheckbox]);
const pre=new Element("PRE",[{nodeType:3,nodeValue:"print('hello')\n"}]);pre.textContent="print('hello')\n";
const interactiveRoot=new Element("DIV",[details,checkbox,radio,range,select,runButton,textInput,form,copyButton,pre]);
const interactiveActive={requestId:"req_interactive12345",submitStartedAt:Date.now(),
  lastCandidateNode:interactiveRoot};
const interactiveCapture=interactiveCtx.__CHAT2API_NATIVE_CONTENT_V1__;
await interactiveCapture.capture(interactiveActive,true);
assert.equal(interactiveSent.length,1);
const interactiveTree=interactiveSent[0].event.snapshot.root;
const interactiveNodes=interactiveTree.children;
assert.deepEqual(Array.from(interactiveNodes,node=>node.tag),
  ["details","input","input","input","select","button","pre"]);
assert.deepEqual(JSON.parse(JSON.stringify(interactiveNodes[0].control)),{kind:"disclosure",open:true});
assert.equal(interactiveNodes[0].children[0].tag,"summary");
assert.deepEqual(JSON.parse(JSON.stringify(interactiveNodes[1].control)),
  {kind:"checkbox",label:"包含税费",disabled:false,checked:true});
assert.deepEqual(JSON.parse(JSON.stringify(interactiveNodes[2].control)),
  {kind:"radio",label:"按月统计",disabled:false,checked:true,group:"period"});
assert.deepEqual(JSON.parse(JSON.stringify(interactiveNodes[3].control)),
  {kind:"range",label:"透明度",disabled:false,min:0,max:100,step:5,value:45});
assert.equal(interactiveNodes[4].control.selected,"bar");
assert.equal(interactiveNodes[4].children.length,2);
assert.equal(interactiveNodes[4].children[0].control.value,"bar");
assert.deepEqual(JSON.parse(JSON.stringify(interactiveNodes[5].control)),
  {kind:"copy",label:"Copy code",text:"print('hello')\n"});
assert.ok(!JSON.stringify(interactiveSent).includes("onclick"));

// Worker/server budget parity: count visible control labels, not a duplicate
// copy payload whose source code is already counted in the <pre>/<code> node.
const budgetSent=[];
const budgetCtx={...ctx,chrome:{runtime:{sendMessage:async message=>{
  budgetSent.push(message);return {ok:true,committed:true};
}}}};
delete budgetCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,budgetCtx);
const budgetLabel="x".repeat(160);
const manyInputs=Array.from({length:1876},()=>{
  const input=new Element("INPUT");
  input.type="checkbox";
  input.attributes["aria-label"]=budgetLabel;
  return input;
});
const budgetActive={requestId:"req_nativecontrolbudget01",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",manyInputs)};
await budgetCtx.__CHAT2API_NATIVE_CONTENT_V1__.capture(budgetActive,true);
assert.equal(budgetActive.nativeStructuralFailure,"interactive-input-label-budget");
assert.ok(!budgetSent.some(message=>message.event?.type==="chat.native.snapshot"),
  "Worker must reject control-label overflow before server-side snapshot validation");

const svgNS="http://www.w3.org/2000/svg";
const chartTitle=new Element("TITLE",[{nodeType:3,nodeValue:"季度收入趋势"}]);
chartTitle.textContent="季度收入趋势";chartTitle.namespaceURI=svgNS;
const chartDesc=new Element("DESC",[{nodeType:3,nodeValue:"按季度展示收入变化"}]);
chartDesc.textContent="按季度展示收入变化";chartDesc.namespaceURI=svgNS;
const chartPath=new Element("PATH");chartPath.namespaceURI=svgNS;
chartPath.attributes.d="M0 0 L640 320";chartPath.attributes.stroke="#123456";
const nativeInteractiveSvg=new Element("SVG",[chartTitle,chartDesc,chartPath]);nativeInteractiveSvg.namespaceURI=svgNS;
nativeInteractiveSvg.getBoundingClientRect=()=>({width:640,height:320});
const chartReply=capture.snapshot({
  requestId:"req_nativecharttitle01",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[nativeInteractiveSvg]),
});
assert.equal(chartReply.root.children[0].tag,"svg");
assert.equal(chartReply.root.children[0].children[0].tag,"title");
assert.equal(chartReply.root.children[0].children[0].text,"季度收入趋势");
assert.equal(chartReply.root.children[0].children[1].tag,"desc");
assert.equal(chartReply.root.children[0].children[1].text,"按季度展示收入变化");
console.log("Native interactive controls: safe disclosure, choice, select, slider and code-copy capture");

// Typed native controls carry request/revision-scoped IDs. Only the exact
// original Worker DOM element may receive a user-initiated, allowlisted action.
let nativeInteractionListener=null;
const interactionCtx={
  ...ctx,
  HTMLInputElement:class HTMLInputElement {},
  HTMLSelectElement:class HTMLSelectElement {},
  Event:class Event {constructor(type,options={}){this.type=type;Object.assign(this,options);}},
  chrome:{runtime:{
    sendMessage:async message=>{sent.push(message);return {ok:true,committed:true};},
    onMessage:{addListener:listener=>{nativeInteractionListener=listener;}},
  }},
};
delete interactionCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,interactionCtx);
const interactionCheckbox=new Element("INPUT",[],{"aria-label":"Enable"});
interactionCheckbox.type="checkbox";interactionCheckbox.checked=false;interactionCheckbox.disabled=false;
const interactionRange=new Element("INPUT",[],{"aria-label":"Opacity"});
interactionRange.type="range";interactionRange.min="0";interactionRange.max="100";interactionRange.step="5";interactionRange.value="25";interactionRange.disabled=false;
const interactionOptionA=new Element("OPTION",[],{});interactionOptionA.value="a";interactionOptionA.label="Option A";interactionOptionA.textContent="Option A";interactionOptionA.disabled=false;interactionOptionA.selected=true;
const interactionOptionB=new Element("OPTION",[],{});interactionOptionB.value="b";interactionOptionB.label="Option B";interactionOptionB.textContent="Option B";interactionOptionB.disabled=false;interactionOptionB.selected=false;
const interactionSelect=new Element("SELECT",[interactionOptionA,interactionOptionB],{"aria-label":"Mode"});
interactionSelect.options=[interactionOptionA,interactionOptionB];interactionSelect.value="a";interactionSelect.multiple=false;interactionSelect.disabled=false;
const interactionDetails=new Element("DETAILS",[new Element("SUMMARY",[{nodeType:3,nodeValue:"Details"}])]);
interactionDetails.open=false;
const interactionRoot=new Element("DIV",[interactionDetails,interactionCheckbox,interactionRange,interactionSelect]);
const interactionApi=interactionCtx.__CHAT2API_NATIVE_CONTENT_V1__;
const interactionSnapshot=interactionApi.snapshot({
  requestId:"req_nativeactions12345",submitStartedAt:Date.now(),
  lastCandidateNode:interactionRoot,
});
assert.ok(interactionSnapshot);
const [detailsNode,checkboxNode,rangeNode,selectNode]=interactionSnapshot.root.children;
assert.match(detailsNode.interaction_id,/^nc_1_1$/);
assert.match(checkboxNode.interaction_id,/^nc_1_2$/);
assert.match(rangeNode.interaction_id,/^nc_1_3$/);
assert.match(selectNode.interaction_id,/^nc_1_4$/);
let actionSequence=0;
function dispatchNativeAction(action,interactionId,value,revision=interactionSnapshot.revision,requestId="req_nativeactions12345",actionId=null){
  let response=null;
  nativeInteractionListener({
    type:"chat2api.native.interaction",
    request_id:requestId,
    action_id:actionId || (++actionSequence).toString(16).padStart(32,"0"),
    revision,
    interaction_id:interactionId,
    action,
    value,
  },{},value=>{response=value;});
  return response === null ? null : JSON.parse(JSON.stringify(response));
}
assert.deepEqual(dispatchNativeAction("set_checked",checkboxNode.interaction_id,true),{ok:true,revision:2});
assert.equal(interactionCheckbox.checked,true);
assert.deepEqual(dispatchNativeAction("set_value",rangeNode.interaction_id,50,2),{ok:true,revision:3});
assert.equal(interactionRange.value,"50");
assert.deepEqual(dispatchNativeAction("set_value",selectNode.interaction_id,"b",3),{ok:true,revision:4});
assert.equal(interactionSelect.value,"b");
assert.deepEqual(dispatchNativeAction("set_open",detailsNode.interaction_id,true,4),{ok:true,revision:5});
assert.equal(interactionDetails.open,true);

// Safe ARIA menu actions are limited to visible menuitem nodes inside the
// verified assistant reply. The menu must remain the same connected group.
const menuItem=new Element("DIV",[],{role:"menuitem","aria-label":"Export CSV"});
menuItem.disabled=false;
const menuGroup=new Element("DIV",[menuItem],{role:"menu","aria-label":"Actions"});
const menuRequestId="req_nativemenuitem123";
const menuSnapshot=interactionApi.snapshot({
  requestId:menuRequestId,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[menuGroup]),
});
assert.ok(menuSnapshot);
const menuNode=menuSnapshot.root.children[0];
const capturedMenuItem=menuNode.children[0];
assert.equal(capturedMenuItem.tag,"button");
assert.deepEqual(JSON.parse(JSON.stringify(capturedMenuItem.control)),
  {kind:"action",label:"Export CSV",disabled:false});
assert.deepEqual(dispatchNativeAction("activate",capturedMenuItem.interaction_id,null,
  menuSnapshot.revision,menuRequestId),{ok:true,revision:2});
assert.ok(menuItem.dispatchedEvents.includes("click"),
  "the exact captured role=menuitem receives one click");

const disabledMenuItem=new Element("DIV",[],{role:"menuitem","aria-label":"Disabled export"});
disabledMenuItem.disabled=false;
const disabledMenuGroup=new Element("DIV",[disabledMenuItem],{role:"menu","aria-disabled":"true"});
const disabledMenuRequestId="req_nativemenudisabled";
const disabledMenuSnapshot=interactionApi.snapshot({
  requestId:disabledMenuRequestId,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[disabledMenuGroup]),
});
const disabledMenuNode=disabledMenuSnapshot.root.children[0].children[0];
assert.equal(dispatchNativeAction("activate",disabledMenuNode.interaction_id,null,
  disabledMenuSnapshot.revision,disabledMenuRequestId).ok,false);
assert.equal(disabledMenuItem.dispatchedEvents.includes("click"),false,
  "a disabled menu group must not dispatch an item click");

const staleMenuItem=new Element("DIV",[],{role:"menuitem","aria-label":"Stale item"});
const staleMenuGroup=new Element("DIV",[staleMenuItem],{role:"menu"});
const staleMenuRequestId="req_nativemenustale";
const staleMenuSnapshot=interactionApi.snapshot({
  requestId:staleMenuRequestId,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[staleMenuGroup]),
});
const staleMenuNode=staleMenuSnapshot.root.children[0].children[0];
staleMenuGroup.setAttribute("role","dialog");
assert.equal(dispatchNativeAction("activate",staleMenuNode.interaction_id,null,
  staleMenuSnapshot.revision,staleMenuRequestId).ok,false);
assert.equal(staleMenuItem.dispatchedEvents.includes("click"),false,
  "a menu repurposed as a dialog must not receive a stale action");

// A visible dialog contained in the verified assistant reply may expose only
// explicit non-submit buttons. Its exact dialog scope is revalidated at click.
const dialogButton=new Element("BUTTON",[],{type:"button","aria-label":"Confirm export"});
dialogButton.type="button";
dialogButton.disabled=false;
const dialogGroup=new Element("DIV",[dialogButton],{role:"dialog","aria-label":"Export options","aria-modal":"true"});
const dialogRequestId="req_nativedialog12345";
const dialogSnapshot=interactionApi.snapshot({
  requestId:dialogRequestId,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[dialogGroup]),
});
assert.ok(dialogSnapshot);
const dialogButtonNode=dialogSnapshot.root.children[0].children[0];
assert.equal(dialogButtonNode.tag,"button");
assert.deepEqual(JSON.parse(JSON.stringify(dialogButtonNode.control)),
  {kind:"action",label:"Confirm export",disabled:false});
assert.deepEqual(dispatchNativeAction("activate",dialogButtonNode.interaction_id,null,
  dialogSnapshot.revision,dialogRequestId),{ok:true,revision:2});
assert.ok(dialogButton.dispatchedEvents.includes("click"));
dialogGroup.setAttribute("aria-hidden","true");
assert.equal(dispatchNativeAction("activate",dialogButtonNode.interaction_id,null,
  2,dialogRequestId).ok,false,
  "a dialog hidden after capture must not receive a stale click");
assert.equal(dialogButton.dispatchedEvents.filter(event=>event==="click").length,1);

const alertButton=new Element("BUTTON",[],{type:"button","aria-label":"Dismiss warning"});
alertButton.type="button";
alertButton.disabled=false;
const alertDialog=new Element("DIV",[alertButton],{role:"alertdialog","aria-modal":"true"});
const alertSnapshot=interactionApi.snapshot({
  requestId:"req_nativealertdialog123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[alertDialog]),
});
assert.ok(alertSnapshot);
const alertButtonNode=alertSnapshot.root.children[0].children[0];
assert.deepEqual(dispatchNativeAction("activate",alertButtonNode.interaction_id,null,
  alertSnapshot.revision,"req_nativealertdialog123"),{ok:true,revision:2});
assert.ok(alertButton.dispatchedEvents.includes("click"));

const customDialogButton=new Element("DIV",[],{role:"button","aria-label":"Open details"});
customDialogButton.disabled=false;
const customDialog=new Element("DIV",[customDialogButton],{role:"dialog","aria-modal":"true"});
const customDialogSnapshot=interactionApi.snapshot({
  requestId:"req_nativecustomdialog123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[customDialog]),
});
assert.ok(customDialogSnapshot);
const customButtonNode=customDialogSnapshot.root.children[0].children[0];
assert.deepEqual(dispatchNativeAction("activate",customButtonNode.interaction_id,null,
  customDialogSnapshot.revision,"req_nativecustomdialog123"),{ok:true,revision:2});
assert.ok(customDialogButton.dispatchedEvents.includes("click"));

const submitDialogButton=new Element("BUTTON",[],{type:"submit","aria-label":"Submit form"});
submitDialogButton.type="submit";
submitDialogButton.form={};
const submitDialog=new Element("DIV",[
  new Element("P",[{nodeType:3,nodeValue:"Submit this form"}]),submitDialogButton,
],{role:"dialog","aria-modal":"true"});
const submitDialogSnapshot=interactionApi.snapshot({
  requestId:"req_nativedialogsubmit123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[submitDialog]),
});
assert.ok(submitDialogSnapshot);
assert.deepEqual(Array.from(submitDialogSnapshot.root.children[0].children,node=>node.tag),["p"],
  "form submit controls inside a dialog remain excluded");

assert.equal(dispatchNativeAction("set_checked",checkboxNode.interaction_id,false,1).ok,false,
  "a consumed native revision must not be replayed");
const duplicateActionId="f".repeat(32);
const firstDelivery=dispatchNativeAction("set_checked",checkboxNode.interaction_id,true,5,
  "req_nativeactions12345",duplicateActionId);
assert.deepEqual(firstDelivery,{ok:true,revision:6});
const duplicateDelivery=dispatchNativeAction("set_checked",checkboxNode.interaction_id,true,5,
  "req_nativeactions12345",duplicateActionId);
assert.deepEqual(duplicateDelivery,{ok:true,revision:6,duplicate:true},
  "a retried action ID returns the prior result without applying twice");
assert.equal(dispatchNativeAction("set_checked",checkboxNode.interaction_id,false,5,
  "req_nativeactions12345",duplicateActionId).error,"native-interaction-action-id-reused",
  "same action ID must not acknowledge a different requested value");
interactionCheckbox.type="submit";
assert.equal(dispatchNativeAction("set_checked",checkboxNode.interaction_id,false,6).error,
  "native-control-kind-changed");
assert.equal(interactionCheckbox.checked,true);
interactionCheckbox.type="checkbox";
interactionCheckbox.form={};
assert.equal(dispatchNativeAction("set_checked",checkboxNode.interaction_id,false,6).error,
  "native-control-no-longer-in-safe-scope");
interactionCheckbox.form=null;
interactionSelect.multiple=true;
assert.equal(dispatchNativeAction("set_value",selectNode.interaction_id,"a",6).error,
  "native-control-kind-changed");
const interactionDisabledCheckbox=new Element("INPUT",[],{"aria-label":"Disabled"});
interactionDisabledCheckbox.type="checkbox";interactionDisabledCheckbox.checked=false;interactionDisabledCheckbox.disabled=true;
const disabledRoot=new Element("DIV",[interactionDisabledCheckbox]);
const disabledSnapshot=interactionApi.snapshot({
  requestId:"req_nativeactionsdisabled",submitStartedAt:Date.now(),
  lastCandidateNode:disabledRoot,
});
assert.equal(dispatchNativeAction("set_checked",disabledSnapshot.root.children[0].interaction_id,true,disabledSnapshot.revision,"req_nativeactionsdisabled").ok,false);

const tabA=new Element("BUTTON",[],{role:"tab","aria-selected":"true","aria-label":"Overview"});
tabA.type="button";tabA.disabled=false;
const tabB=new Element("DIV",[],{role:"tab","aria-selected":"false","aria-label":"Details"});
tabB.disabled=false;
const tabList=new Element("DIV",[tabA,tabB],{role:"tablist","aria-label":"Sections"});
const tabSnapshot=interactionApi.snapshot({
  requestId:"req_nativetabs12345",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[tabList]),
});
assert.equal(tabSnapshot.root.children[0].control.kind,"tablist");
const [capturedTabA,capturedTabB]=tabSnapshot.root.children[0].children;
assert.equal(capturedTabA.control.kind,"tab");
assert.equal(capturedTabA.control.group,capturedTabB.control.group);
assert.equal(capturedTabA.control.selected,true);
assert.equal(capturedTabB.control.selected,false);
assert.match(capturedTabB.interaction_id,/^nc_1_2$/);
assert.deepEqual(dispatchNativeAction("set_selected",capturedTabB.interaction_id,true,1,
  "req_nativetabs12345"),{ok:true,revision:2});
assert.ok(tabB.dispatchedEvents.includes("click"),
  "tab actions must click only the captured role=tab element in its original tablist");

const formAssociatedTab=new Element("BUTTON",[],{role:"tab","aria-selected":"false","aria-label":"Unsafe tab"});
formAssociatedTab.type="button";formAssociatedTab.form={};
const formTabList=new Element("DIV",[formAssociatedTab],{role:"tablist"});
const formTabSnapshot=interactionApi.snapshot({
  requestId:"req_nativeformtabs1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[formTabList]),
});
assert.equal(formTabSnapshot,null,
  "a tablist containing only form-associated tabs must not produce an executable native snapshot");

const lateFormTab=new Element("BUTTON",[],{role:"tab","aria-selected":"false","aria-label":"Late form tab"});
lateFormTab.type="button";
const lateFormTabList=new Element("DIV",[lateFormTab],{role:"tablist"});
const lateFormTabSnapshot=interactionApi.snapshot({
  requestId:"req_nativelateformtab",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[lateFormTabList]),
});
lateFormTab.form={};
const lateFormTabNode=lateFormTabSnapshot.root.children[0].children[0];
assert.equal(dispatchNativeAction("set_selected",lateFormTabNode.interaction_id,true,1,
  "req_nativelateformtab").ok,false,
  "Worker must revalidate form association before clicking a captured tab");
assert.equal(lateFormTab.dispatchedEvents.includes("click"),false);


// Reparenting or changing the captured ARIA state must never click a stale tab.
for(const [suffix,mutate] of [
  ["moved",(tab,group)=>{new Element("DIV",[tab],{role:"tablist"});group.childNodes=[];}],
  ["disabled",(tab,group)=>group.setAttribute("aria-disabled","true")],
  ["invalid-disabled",(tab,group)=>group.setAttribute("aria-disabled","mixed")],
  ["invalid",(tab)=>tab.setAttribute("aria-selected","mixed")],
  ["detached",(tab,group)=>{group.isConnected=false;}],
]){
  const tab=new Element("DIV",[],{role:"tab","aria-selected":"false","aria-label":"Safe tab"});
  const group=new Element("DIV",[tab],{role:"tablist"});
  const requestId="req_tabgroup_"+suffix+"123456789";
  const snapshot=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),
    lastCandidateNode:new Element("DIV",[group])});
  const captured=snapshot.root.children[0].children[0];
  mutate(tab,group);
  assert.equal(dispatchNativeAction("set_selected",captured.interaction_id,true,snapshot.revision,requestId).ok,false);
  assert.equal(tab.dispatchedEvents.includes("click"),false);
}
const invalidDisabledTab=new Element("DIV",[],{
  role:"tab","aria-selected":"false","aria-label":"Invalid disabled tab",
});
const invalidDisabledTabList=new Element("DIV",[invalidDisabledTab],{
  role:"tablist","aria-disabled":"mixed",
});
assert.equal(interactionApi.snapshot({
  requestId:"req_nativeinvalidtabdisabled",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[invalidDisabledTabList]),
}),null,"invalid tablist aria-disabled values must fail closed");

const chartLegendToggle=new Element("BUTTON",[],{"aria-label":"Revenue series","aria-pressed":"false"});
chartLegendToggle.type="button";chartLegendToggle.disabled=false;
// Single-select custom ARIA listboxes retain option identity and reject stale
// group membership, disabled groups, invalid selected state and multi-select.
const optionCard=new Element("DIV",[],{role:"option","aria-label":"Credit card","aria-selected":"true"});
const optionWallet=new Element("LI",[],{role:"option","aria-label":"Digital wallet","aria-selected":"false"});
const listbox=new Element("DIV",[optionCard,optionWallet],{role:"listbox","aria-label":"Payment method","aria-multiselectable":"false"});
const listboxRequest="req_nativelistbox12345";
const listboxSnapshot=interactionApi.snapshot({
  requestId:listboxRequest,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[listbox]),
});
assert.equal(listboxSnapshot.root.children[0].control.kind,"listbox");
const capturedListbox=listboxSnapshot.root.children[0];
assert.equal(capturedListbox.children.length,2);
assert.equal(capturedListbox.children[0].control.kind,"listbox_option");
assert.equal(capturedListbox.children[0].control.selected,true);
assert.equal(capturedListbox.children[1].control.selected,false);
assert.deepEqual(dispatchNativeAction("set_selected",capturedListbox.children[1].interaction_id,true,1,listboxRequest),
  {ok:true,revision:2});
assert.ok(optionWallet.dispatchedEvents.includes("click"));

for(const [suffix,mutate] of [
  ["moved",(option,group)=>{
    const replacement=new Element("DIV",[option],{role:"listbox"});
    group.childNodes=group.childNodes.filter(node=>node!==option);
  }],
  ["disabled",(option,group)=>group.setAttribute("aria-disabled","true")],
  ["invalid",(option)=>option.setAttribute("aria-selected","mixed")],
  ["multiselect",(option,group)=>group.setAttribute("aria-multiselectable","true")],
]){
  const option=new Element("DIV",[],{role:"option","aria-label":"Safe option","aria-selected":"false"});
  const group=new Element("DIV",[option],{role:"listbox","aria-label":"Safe choices"});
  const requestId="req_listbox_"+suffix+"_123456";
  const snapshot=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),
    lastCandidateNode:new Element("DIV",[group])});
  const captured=snapshot.root.children[0].children[0];
  mutate(option,group);
  assert.equal(dispatchNativeAction("set_selected",captured.interaction_id,true,snapshot.revision,requestId).ok,false);
  assert.equal(option.dispatchedEvents.includes("click"),false);
}
const multipleListbox=new Element("DIV",[
  new Element("DIV",[],{role:"option","aria-label":"A","aria-selected":"true"}),
  new Element("DIV",[],{role:"option","aria-label":"B","aria-selected":"true"}),
],{role:"listbox","aria-label":"Invalid multi selected"});
assert.equal(interactionApi.snapshot({requestId:"req_listbox_multi_12345",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[multipleListbox])}),null);
const multiSelectA=new Element("DIV",[],{role:"option","aria-label":"A","aria-selected":"true"});
const multiSelectB=new Element("LI",[],{role:"option","aria-label":"B","aria-selected":"true"});
const multiSelectListbox=new Element("UL",[multiSelectA,multiSelectB],{
  role:"listbox","aria-label":"Multi","aria-multiselectable":"true",
});
const multiSelectRequest="req_listbox_multiselect_123";
const multiSelectSnapshot=interactionApi.snapshot({requestId:multiSelectRequest,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[multiSelectListbox])});
assert.ok(multiSelectSnapshot,"a bounded multi-select listbox with multiple selected options must be captured");
const capturedMulti=multiSelectSnapshot.root.children[0];
assert.equal(capturedMulti.control.multiselectable,true);
assert.deepEqual(Array.from(capturedMulti.children,item=>item.control.selected),[true,true]);
assert.equal(capturedMulti.children.every(item=>item.control.multiselectable),true);
assert.deepEqual(dispatchNativeAction("set_selected",capturedMulti.children[0].interaction_id,false,
  multiSelectSnapshot.revision,multiSelectRequest),{ok:true,revision:multiSelectSnapshot.revision+1});
assert.ok(multiSelectA.dispatchedEvents.includes("click"),
  "multi-select options must support deselection without forging aria-selected");
assert.deepEqual(dispatchNativeAction("set_selected",capturedMulti.children[1].interaction_id,false,
  multiSelectSnapshot.revision+1,multiSelectRequest),{ok:true,revision:multiSelectSnapshot.revision+2});
assert.ok(multiSelectB.dispatchedEvents.includes("click"));
const invalidMultiSelectFlag=new Element("DIV",[
  new Element("DIV",[],{role:"option","aria-label":"A","aria-selected":"false"}),
],{role:"listbox","aria-label":"Invalid","aria-multiselectable":"mixed"});
assert.equal(interactionApi.snapshot({requestId:"req_listbox_invalidmulti_123",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[invalidMultiSelectFlag])}),null);
console.log("native-aria-listbox-selection-and-stale-target-regressions-passed");

const toggleSnapshot=interactionApi.snapshot({
  requestId:"req_nativetoggle12345",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[chartLegendToggle]),
});
const toggleNode=toggleSnapshot.root.children[0];
assert.equal(toggleNode.control.kind,"toggle");
assert.equal(toggleNode.control.pressed,false);
assert.match(toggleNode.interaction_id,/^nc_1_1$/);
assert.deepEqual(dispatchNativeAction("set_pressed",toggleNode.interaction_id,true,1,
  "req_nativetoggle12345"),{ok:true,revision:2});
assert.ok(chartLegendToggle.dispatchedEvents.includes("click"),
  "pressed toggles must click only the captured semantic button in the original Worker tab");

const customPressedButton=new Element("DIV",[],{
  role:"button","aria-label":"Compact layout","aria-pressed":"false","aria-disabled":"false",
});
const customPressedSnapshot=interactionApi.snapshot({
  requestId:"req_nativecustompressed1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[customPressedButton]),
});
const customPressedNode=customPressedSnapshot.root.children[0];
assert.equal(customPressedNode.control.kind,"toggle");
assert.equal(customPressedNode.control.pressed,false);
assert.deepEqual(dispatchNativeAction("set_pressed",customPressedNode.interaction_id,true,1,
  "req_nativecustompressed1"),{ok:true,revision:2});
assert.ok(customPressedButton.dispatchedEvents.includes("click"));

const invalidCustomPressedButton=new Element("DIV",[],{
  role:"button","aria-label":"Mixed state","aria-pressed":"mixed",
});
assert.equal(interactionApi.snapshot({
  requestId:"req_nativecustommixed1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[invalidCustomPressedButton]),
}),null,"unsupported mixed pressed state must not degrade into a generic executable action");

const staleCustomPressedButton=new Element("SPAN",[],{
  role:"button","aria-label":"Stale layout","aria-pressed":"false",
});
const staleCustomPressedSnapshot=interactionApi.snapshot({
  requestId:"req_nativestalepressed1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[staleCustomPressedButton]),
});
staleCustomPressedButton.setAttribute("aria-pressed","mixed");
const staleCustomPressedNode=staleCustomPressedSnapshot.root.children[0];
assert.equal(dispatchNativeAction("set_pressed",staleCustomPressedNode.interaction_id,true,1,
  "req_nativestalepressed1").ok,false);
assert.equal(staleCustomPressedButton.dispatchedEvents.includes("click"),false);

const invalidNativePressedButton=new Element("BUTTON",[],{
  "aria-label":"Mixed native state","aria-pressed":"mixed",
});
invalidNativePressedButton.type="button";invalidNativePressedButton.disabled=false;
assert.equal(interactionApi.snapshot({
  requestId:"req_nativemixedbutton1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[invalidNativePressedButton]),
}),null,"mixed native pressed states must not degrade into executable action buttons");

const formAssociatedToggle=new Element("BUTTON",[],{"aria-label":"Unsafe submit toggle","aria-pressed":"false"});
formAssociatedToggle.type="button";formAssociatedToggle.disabled=false;formAssociatedToggle.form={};
const formToggleSnapshot=interactionApi.snapshot({
  requestId:"req_nativeformtoggle1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[formAssociatedToggle]),
});
assert.equal(formToggleSnapshot,null,
  "a region containing only form-associated toggles must not produce an executable native snapshot");

const lateFormToggle=new Element("BUTTON",[],{"aria-label":"Late form toggle","aria-pressed":"false"});
lateFormToggle.type="button";lateFormToggle.disabled=false;
const lateFormToggleSnapshot=interactionApi.snapshot({
  requestId:"req_nativelateform1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[lateFormToggle]),
});
lateFormToggle.form={};
const lateFormToggleNode=lateFormToggleSnapshot.root.children[0];
assert.equal(dispatchNativeAction("set_pressed",lateFormToggleNode.interaction_id,true,1,
  "req_nativelateform1").ok,false,
  "Worker must revalidate form association at action time");
assert.equal(lateFormToggle.dispatchedEvents.includes("click"),false);


console.log("native-content-request-scoped-interaction-actions-passed");

// Production-shaped verified assistant scope: a click changes another
// visible node and the ACK must carry a new immutable tree, not just value.
let recaptureListener=null;
const dynamicCheckbox=new Element("INPUT",[],{"aria-label":"Show result"});
dynamicCheckbox.type="checkbox";dynamicCheckbox.checked=false;dynamicCheckbox.disabled=false;
const dynamicText={nodeType:3,nodeValue:"Before action"};
const dynamicRoot=new Element("DIV",[dynamicCheckbox,dynamicText]);
dynamicRoot.contains=element=>element===dynamicCheckbox;
dynamicCheckbox.click=()=>{dynamicCheckbox.checked=true;dynamicText.nodeValue="After action";};
let currentRoot=dynamicRoot;
const recaptureCtx={...interactionCtx,
  __CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{replyRoots:()=>({
    scope:"verified_reply_container",roots:[currentRoot],
  })},
  chrome:{runtime:{onMessage:{addListener:fn=>{recaptureListener=fn;}},
    sendMessage:async()=>({ok:true,committed:true})}},
};
delete recaptureCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,recaptureCtx);
const dynamicRequestId="req_native_recapture123";
const original=recaptureCtx.__CHAT2API_NATIVE_CONTENT_V1__.snapshot({
  requestId:dynamicRequestId,submitStartedAt:Date.now(),lastCandidateNode:dynamicRoot,
});
const originalId=original.root.children[0].children[0].interaction_id;
const envelope={type:"chat2api.native.interaction",request_id:dynamicRequestId,
  revision:1,interaction_id:originalId,action_id:"a".repeat(32),action:"set_checked",value:true};
const reply=await new Promise(resolve=>{
  assert.equal(recaptureListener(envelope,{},resolve),true);
});
assert.equal(reply.ok,true);
assert.equal(reply.recapture_status,"verified");
assert.equal(reply.snapshot.revision,2);
assert.equal(reply.snapshot.root.children[0].children[0].interaction_id,"nc_2_1");
assert.equal(reply.snapshot.root.children[0].children[1].text,"After action");
const duplicate=await new Promise(resolve=>recaptureListener(envelope,{},resolve));
assert.equal(duplicate.duplicate,true);
assert.equal(duplicate.snapshot.revision,2);
dynamicCheckbox.checked=false;
dynamicText.nodeValue="Worker changed";
const controlRefresh={...envelope,revision:2,interaction_id:"native_refresh",
  action_id:"f".repeat(32),action:"refresh_controls",value:null};
const readback=await new Promise(resolve=>recaptureListener(controlRefresh,{},resolve));
assert.equal(readback.recapture_status,"verified");
assert.equal(readback.snapshot.revision,3);
assert.equal(readback.snapshot.root.children[0].children[0].control.checked,false);
assert.equal(readback.snapshot.root.children[0].children[1].text,"Worker changed");
assert.equal(dynamicCheckbox.checked,false);
const readbackDuplicate=await new Promise(resolve=>recaptureListener(controlRefresh,{},resolve));
assert.equal(readbackDuplicate.duplicate,true);
currentRoot=new Element("DIV");
const movedReply=await new Promise(resolve=>recaptureListener({...envelope,
  revision:3,interaction_id:"nc_3_1",action_id:"b".repeat(32),value:false}, {},resolve));
assert.equal(movedReply.error,"native-interaction-reply-scope-changed");

// Verified reply-only pixel capture. The original canvas context must not
// be requested; copy the pixels into an isolated temporary 2D canvas.
{
  const png = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGElEQVR4nAXBAQEAAAjDIG7/zhMWKafAA0LzBf5cKv1OAAAAAElFTkSuQmCC";
  const originalCanvas = new Element("CANVAS");
  originalCanvas.width=2; originalCanvas.height=2;
  originalCanvas.getContext=()=>{throw new Error("original context must not be accessed");};
  const canvasRoot=new Element("DIV",[originalCanvas]);
  let tainted=false, blank=false, pngFrame=png, canvasRefreshListener;
  const ctxCanvas={...ctx,
    chrome:{runtime:{onMessage:{addListener:listener=>{canvasRefreshListener=listener;}}}},
    __CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{replyRoots:()=>({
      scope:"verified_reply_container",roots:[canvasRoot],
    })},
    document:{createElement:tag=>{
      assert.equal(tag,"canvas");
      return {getContext:()=>({
        drawImage(source){assert.equal(source,originalCanvas);},
        getImageData(){
          if(tainted)throw new Error("SecurityError");
          return {data:blank?new Uint8Array(16):new Uint8Array([255,0,0,255,255,255,255,255,255,255,255,255,255,255,255,255])};
        },
      }),toDataURL:()=>"data:image/png;base64,"+pngFrame};
    }},
  };
  delete ctxCanvas.__CHAT2API_NATIVE_CONTENT_V1__;
  runInNewContext(code,ctxCanvas);
  const canvasApi=ctxCanvas.__CHAT2API_NATIVE_CONTENT_V1__;
  const activeCanvas={requestId:"req_canvas_verified123",submitStartedAt:Date.now(),lastCandidateNode:canvasRoot};
  const resultCanvas=canvasApi.snapshot(activeCanvas);
  assert.equal(resultCanvas.root.children[0].children[0].tag,"canvas_raster");
  assert.equal(resultCanvas.root.children[0].children[0].png,png);
  assert.equal(activeCanvas.nativeCanvasOmitted,0);
  const refresh={type:"chat2api.native.interaction",request_id:activeCanvas.requestId,
    action:"refresh_canvas",interaction_id:"native_refresh",revision:1,value:null,action_id:"c".repeat(32)};
  const unchanged=await new Promise(resolve=>canvasRefreshListener(refresh,{},resolve));
  assert.equal(unchanged.recapture_status,"unchanged");
  assert.equal(unchanged.revision,1);
  pngFrame=png.slice(0,-4)+"AAAA";
  const changed=await new Promise(resolve=>canvasRefreshListener({...refresh,action_id:"d".repeat(32)}, {},resolve));
  assert.equal(changed.recapture_status,"verified");
  assert.equal(changed.snapshot.revision,2);
  assert.equal(changed.snapshot.root.children[0].children[0].png,pngFrame);
  const repeated=await new Promise(resolve=>canvasRefreshListener({...refresh,action_id:"d".repeat(32)}, {},resolve));
  assert.equal(repeated.duplicate,true);
  blank=true;
  const blankRefresh=await new Promise(resolve=>canvasRefreshListener({...refresh,revision:2,action_id:"e".repeat(32)}, {},resolve));
  assert.equal(blankRefresh.ok,false);
  blank=false;
  tainted=true;
  canvasApi.snapshot(activeCanvas);
  assert.equal(activeCanvas.nativeCanvasOmitted,1);
  tainted=false;blank=true;
  const blankActive={...activeCanvas,requestId:"req_canvas_live_123456",nativeRevision:0,nativeSentRevision:0};
  const liveOnly=canvasApi.snapshot(blankActive);
  const liveOnlyNode=liveOnly.root.children[0].children[0];
  assert.equal(liveOnlyNode.tag,"canvas_surface");
  assert.equal(liveOnlyNode.surface_id,0);
  assert.equal(liveOnlyNode.width,2);
  assert.equal(liveOnlyNode.height,2);
  assert.equal(blankActive.nativeCanvasOmitted,0);
  assert.equal(blankActive.nativeGraphicsUnsupported,0);
  blank=false;
  pngFrame=png;
  originalCanvas.width=4096;
  originalCanvas.height=2048;
  const hd=canvasApi.snapshot({...activeCanvas,requestId:"req_canvas_hd_123456",nativeRevision:0,nativeSentRevision:0});
  assert.equal(hd.root.children[0].children[0].width,4096);
  assert.equal(hd.root.children[0].children[0].height,2048);
}

// Duplicate ACK cache includes canvas snapshot bytes, not only image originals.
{
  const from=code.indexOf("  function trimInteractionMediaCache(");
  const to=code.indexOf("  const nativeControlCaptureContexts",from);
  const cache=new Map();
  const trim=runInNewContext(code.slice(from,to)+"\ntrimInteractionMediaCache",{nativeControlAppliedActions:cache,TextEncoder});
  for(let i=0;i<40;i++){
    const id=String(i);
    cache.set(id,{response:{snapshot:{root:{tag:"canvas_raster",png:"a".repeat(600000)}}}});
    trim(id);
  }
  assert.ok(cache.size<40,"canvas-only cache must evict old payloads");
  assert.ok(cache.has("39"));
  assert.ok([...cache.values()].reduce((n,x)=>n+new TextEncoder().encode(JSON.stringify(x.response.snapshot)).length,0)<=16*1024*1024);
}

const customActionElement=new Element("DIV",[],{role:"button","aria-label":"Next month"});
customActionElement.disabled=false;
const customCheckboxElement=new Element("DIV",[],{role:"checkbox","aria-label":"Show details","aria-checked":"false"});
customCheckboxElement.disabled=false;
customCheckboxElement.click=()=>{
  customCheckboxElement.attributes["aria-checked"] =
    customCheckboxElement.getAttribute("aria-checked")==="true" ? "false" : "true";
  customCheckboxElement.dispatchEvent({type:"click"});
};
const customAriaRequest="req_nativeariaactions123";
const customAriaSnapshot=interactionApi.snapshot({
  requestId:customAriaRequest,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[customActionElement,customCheckboxElement]),
});
assert.ok(customAriaSnapshot);
const [customActionNode,customCheckboxNode]=customAriaSnapshot.root.children;
assert.equal(customActionNode.tag,"button");
assert.equal(customActionNode.control.kind,"action");
assert.equal(customCheckboxNode.tag,"button");
assert.equal(customCheckboxNode.control.kind,"toggle");
assert.equal(customCheckboxNode.control.role,"checkbox");
assert.equal(customCheckboxNode.control.pressed,false);
assert.deepEqual(dispatchNativeAction("activate",customActionNode.interaction_id,null,1,customAriaRequest),
  {ok:true,revision:2});
assert.ok(customActionElement.dispatchedEvents.includes("click"),
  "custom role=button must dispatch only to the captured original element");
assert.deepEqual(dispatchNativeAction("set_pressed",customCheckboxNode.interaction_id,true,2,customAriaRequest),
  {ok:true,revision:3});
assert.ok(customCheckboxElement.dispatchedEvents.includes("click"));
assert.equal(customCheckboxElement.getAttribute("aria-checked"),"true");
const customClickCount=customActionElement.dispatchedEvents.length;
customActionElement.form={};
assert.equal(dispatchNativeAction("activate",customActionNode.interaction_id,null,3,customAriaRequest).error,
  "native-control-no-longer-in-safe-scope");
assert.equal(customActionElement.dispatchedEvents.length,customClickCount,
  "late form association must prevent a captured custom action");

// Explicit native type=button controls are safe request-scoped actions. Submit
// buttons and popup/menu triggers remain inert, and a late type mutation is
// rejected at dispatch time rather than clicking a repurposed DOM node.
const nativeActionButton=new Element("BUTTON",[{nodeType:3,nodeValue:"Open details"}],{type:"button"});
nativeActionButton.type="button";
nativeActionButton.disabled=false;
const nativeButtonRequest="req_nativenativebutton123";
const nativeButtonSnapshot=interactionApi.snapshot({
  requestId:nativeButtonRequest,submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[nativeActionButton]),
});
assert.ok(nativeButtonSnapshot);
const nativeButtonNode=nativeButtonSnapshot.root.children[0];
assert.equal(nativeButtonNode.control.kind,"action");
assert.deepEqual(dispatchNativeAction("activate",nativeButtonNode.interaction_id,null,1,nativeButtonRequest),
  {ok:true,revision:2});
assert.ok(nativeActionButton.dispatchedEvents.includes("click"));
const nativeButtonClickCount=nativeActionButton.dispatchedEvents.filter(type=>type==="click").length;
nativeActionButton.type="submit";
assert.equal(dispatchNativeAction("activate",nativeButtonNode.interaction_id,null,2,nativeButtonRequest).error,
  "native-control-kind-changed");
assert.equal(nativeActionButton.dispatchedEvents.filter(type=>type==="click").length,nativeButtonClickCount);

const submitButton=new Element("BUTTON",[{nodeType:3,nodeValue:"Submit"}],{type:"submit"});
submitButton.type="submit";
const submitButtonSnapshot=interactionApi.snapshot({
  requestId:"req_native_submitbutton1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[submitButton]),
});
assert.equal(Boolean(submitButtonSnapshot?.root?.children?.some(node=>node.control?.kind==="action")),false);

const popupButton=new Element("BUTTON",[],{type:"button","aria-label":"More actions","aria-haspopup":"menu"});
popupButton.type="button";
const popupButtonSnapshot=interactionApi.snapshot({
  requestId:"req_native_popupbutton1",submitStartedAt:Date.now(),
  lastCandidateNode:new Element("DIV",[popupButton]),
});
assert.equal(Boolean(popupButtonSnapshot?.root?.children?.some(node=>node.control?.kind==="action")),false,
  "a popup trigger without an exact controlled menu must remain inert");

{
  const trigger=new Element("BUTTON",[],{
    type:"button","aria-label":"More actions","aria-haspopup":"menu",
    "aria-controls":"assistant-actions","aria-expanded":"false",
  });
  trigger.type="button";trigger.disabled=false;
  const menuItem=new Element("DIV",[],{role:"menuitem","aria-label":"Copy link"});
  menuItem.disabled=false;
  const menu=new Element("DIV",[menuItem],{
    id:"assistant-actions",role:"menu","aria-label":"Assistant actions",
  });
  const root=new Element("DIV",[trigger,menu]);
  trigger.getRootNode=()=>({getElementById:id=>id==="assistant-actions"?menu:null});
  trigger.click=()=>{
    trigger.attributes["aria-expanded"]=trigger.getAttribute("aria-expanded")==="true"?"false":"true";
    trigger.dispatchEvent({type:"click"});
  };
  const requestId="req_native_popup_menu_123";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot,"a same-reply menu with an explicit trigger association must be captured");
  const [triggerNode,menuNode]=snapshot.root.children;
  assert.deepEqual(JSON.parse(JSON.stringify(triggerNode.control)),{
    kind:"toggle",label:"More actions",disabled:false,pressed:false,role:"disclosure",
  });
  assert.equal(menuNode.children[0].control.label,"Copy link");
  assert.deepEqual(dispatchNativeAction("set_pressed",triggerNode.interaction_id,true,
    snapshot.revision,requestId),{ok:true,revision:snapshot.revision+1});
  assert.equal(trigger.getAttribute("aria-expanded"),"true",
    "opening a captured menu must click only its original explicit trigger");
  const clickCount=trigger.dispatchedEvents.filter(type=>type==="click").length;
  menu.setAttribute("role","dialog");
  assert.equal(dispatchNativeAction("set_pressed",triggerNode.interaction_id,false,
    snapshot.revision+1,requestId).ok,false,
    "a menu trigger must not control a popup whose semantic role changed after capture");
  assert.equal(trigger.dispatchedEvents.filter(type=>type==="click").length,clickCount);
}

{
  const submenuTrigger=new Element("BUTTON",[],{
    type:"button",role:"menuitem","aria-label":"More options","aria-haspopup":"menu",
    "aria-controls":"assistant-submenu","aria-expanded":"false",
  });
  submenuTrigger.type="button";submenuTrigger.disabled=false;
  const parentMenu=new Element("DIV",[submenuTrigger],{
    id:"assistant-parent-menu",role:"menu","aria-label":"Assistant actions",
  });
  const submenuItem=new Element("DIV",[],{role:"menuitem","aria-label":"Export as CSV"});
  const submenu=new Element("DIV",[submenuItem],{
    id:"assistant-submenu",role:"menu","aria-label":"More options",
  });
  const root=new Element("DIV",[parentMenu,submenu]);
  submenuTrigger.getRootNode=()=>({getElementById:id=>id==="assistant-submenu"?submenu:null});
  submenuTrigger.click=()=>{
    submenuTrigger.attributes["aria-expanded"]=submenuTrigger.getAttribute("aria-expanded")==="true"?"false":"true";
    submenuTrigger.dispatchEvent({type:"click"});
  };
  const requestId="req_native_nested_submenu_123";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot,"a nested ARIA menuitem may expose its exact same-reply submenu");
  const submenuNode=snapshot.root.children[0].children[0];
  assert.deepEqual(JSON.parse(JSON.stringify(submenuNode.control)),{
    kind:"toggle",label:"More options",disabled:false,pressed:false,role:"disclosure",
  });
  assert.deepEqual(dispatchNativeAction("set_pressed",submenuNode.interaction_id,true,
    snapshot.revision,requestId),{ok:true,revision:snapshot.revision+1});
  assert.equal(submenuTrigger.getAttribute("aria-expanded"),"true",
    "opening a submenu must activate only its captured menuitem trigger");
  const clickCount=submenuTrigger.dispatchedEvents.filter(type=>type==="click").length;
  parentMenu.setAttribute("aria-disabled","true");
  assert.equal(dispatchNativeAction("set_pressed",submenuNode.interaction_id,false,
    snapshot.revision+1,requestId).ok,false,
    "a submenu trigger must not remain active after its parent menu is disabled");
  assert.equal(submenuTrigger.dispatchedEvents.filter(type=>type==="click").length,clickCount);
}

{
  const trigger=new Element("BUTTON",[],{
    type:"button","aria-label":"Disabled actions","aria-haspopup":"menu",
    "aria-controls":"disabled-actions","aria-expanded":"false",
  });
  trigger.type="button";trigger.disabled=false;
  const menu=new Element("DIV",[],{
    id:"disabled-actions",role:"menu","aria-label":"Disabled actions","aria-disabled":"true",
  });
  const root=new Element("DIV",[trigger,menu]);
  trigger.getRootNode=()=>({getElementById:id=>id==="disabled-actions"?menu:null});
  trigger.click=()=>trigger.dispatchEvent({type:"click"});
  const requestId="req_native_popup_menu_disabled";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot);
  const triggerNode=snapshot.root.children[0];
  assert.equal(triggerNode.control.disabled,true);
  assert.equal(dispatchNativeAction("set_pressed",triggerNode.interaction_id,true,
    snapshot.revision,requestId).ok,false,
    "a disabled popup group must not be opened by a forged native interaction");
  assert.equal(trigger.dispatchedEvents.includes("click"),false);
}

{
  const trigger=new Element("BUTTON",[],{
    type:"button","aria-label":"Open preview","aria-haspopup":"dialog",
    "aria-controls":"assistant-preview","aria-expanded":"false",
  });
  trigger.type="button";trigger.disabled=false;
  const dialog=new Element("DIALOG",[],{id:"assistant-preview","aria-modal":"true"});
  dialog.open=false;
  const root=new Element("DIV",[trigger,dialog]);
  trigger.getRootNode=()=>({getElementById:id=>id==="assistant-preview"?dialog:null});
  trigger.click=()=>{
    dialog.open=!dialog.open;
    trigger.attributes["aria-expanded"]=dialog.open?"true":"false";
    trigger.dispatchEvent({type:"click"});
  };
  const requestId="req_native_popup_dialog_123";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot,"a closed same-reply native dialog may expose its safe trigger");
  const triggerNode=snapshot.root.children[0];
  assert.equal(triggerNode.control.pressed,false);
  assert.deepEqual(dispatchNativeAction("set_pressed",triggerNode.interaction_id,true,
    snapshot.revision,requestId),{ok:true,revision:snapshot.revision+1});
  assert.equal(dialog.open,true);
  assert.equal(trigger.getAttribute("aria-expanded"),"true");
  dialog.setAttribute("role","menu");
  assert.equal(dispatchNativeAction("set_pressed",triggerNode.interaction_id,false,
    snapshot.revision+1,requestId).ok,false,
    "a dialog trigger must not activate after its controlled target changes type");
  assert.equal(dialog.open,true);
}

{
  const button=new Element("BUTTON",[],{type:"button","aria-label":"Confirm"});
  button.type="button";button.disabled=false;
  const dialog=new Element("DIALOG",[button],{"aria-modal":"true"});
  dialog.open=true;
  const root=new Element("DIV",[dialog]);
  const requestId="req_native_dialog_closed_after_capture";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot,"an open native dialog should expose its original action buttons");
  const buttonNode=snapshot.root.children[0].children[0];
  assert.equal(buttonNode.control.kind,"action");
  dialog.open=false;
  const result=dispatchNativeAction("activate",buttonNode.interaction_id,null,
    snapshot.revision,requestId);
  assert.equal(result.ok,false,
    "closing a native dialog must revoke every action captured from that dialog");
  assert.equal(button.dispatchedEvents.includes("click"),false);
}

console.log("native-custom-aria-actions-and-switches-passed");


// Video source deduplication must preserve valid flat/solid-colour frames.
{
  const start=code.indexOf("  function nativeVideoFrameSampleHash(");
  const end=code.indexOf("  function nativeVideoBase64(",start);
  assert.ok(start>=0 && end>start);
  const sample=runInNewContext(code.slice(start,end)+"\nnativeVideoFrameSampleHash",{Math});
  const pixels=new Uint8ClampedArray(96*54*4);
  pixels.fill(255);
  const state={output:{},probeContext:{
    drawImage(){},
    getImageData(){return {data:pixels};},
  }};
  const solid=sample(state);
  assert.equal(typeof solid,"number");
  assert.equal(sample(state),solid,"unchanged solid frames are deduplicated");
  pixels[0]=0;
  assert.notEqual(sample(state),solid,"changed solid frames are retained");
  const unreadable={output:{},probeContext:{drawImage(){},getImageData(){throw new Error("tainted");}}};
  assert.equal(sample(unreadable),null,"unreadable source falls back to encoding instead of dropping frames");
}


// A delayed close from a replaced Worker socket only stops streams created
// before the replacement socket existed; newer streams remain active.
{
  const start=code.indexOf("  async function stopNativeVideoStreamsBefore(");
  const end=code.indexOf("  if(typeof window!==",start);
  assert.ok(start>=0 && end>start);
  const streams=new Map([
    ["old",{streamId:"old",workerReceivedAtMs:100}],
    ["new",{streamId:"new",workerReceivedAtMs:200}],
  ]);
  const starting=new Map([
    ["pending-old",{workerReceivedAtMs:120,channelCount:1}],
    ["pending-new",{workerReceivedAtMs:210,channelCount:1}],
  ]);
  const cancelled=new Set(),stopped=[];
  const stop=runInNewContext(code.slice(start,end)+"\nstopNativeVideoStreamsBefore",{
    nativeVideoStreams:streams,nativeVideoStartingStreams:starting,
    nativeVideoCancelledStarts:cancelled,
    stopNativeVideoStream:async id=>{
      stopped.push(id);
      if(streams.has(id))streams.delete(id);
      else if(starting.has(id))cancelled.add(id);
    },
    Number,Promise,Set,
  });
  const stoppedResult=await stop(150);
  assert.equal(stoppedResult.ok,true);
  assert.equal(stoppedResult.stopped,2);
  assert.deepEqual(stopped,["old","pending-old"]);
  assert.ok(streams.has("new"));
  assert.ok(starting.has("pending-new"));
  assert.ok(cancelled.has("pending-old"));
  const invalidResult=await stop(Number.NaN);
  assert.equal(invalidResult.ok,false);
  assert.equal(invalidResult.stopped,0);
}


// Per-tab encoder resources are capped and in-flight starts are cancellable.
{
  assert.match(code,/MAX_NATIVE_VIDEO_STREAMS\s*=\s*2/);
  assert.match(code,/MAX_NATIVE_VIDEO_CHANNELS\s*=\s*4/);
  assert.match(code,/nativeVideoStartingStreams\.set\(streamId/);
  assert.match(code,/nativeVideoCancelledStarts\.delete\(streamId\)/);
  assert.match(code,/native-video-start-cancelled/);
}

// Video transport batches are capped by encoded byte count, not only frame count;
// oversized individual chunks trigger keyframe recovery rather than a terminal stream error.
{
  const start=code.indexOf("  function takeNativeVideoBatch(");
  const end=code.indexOf("  async function flushNativeVideoBatch(",start);
  assert.ok(start>=0 && end>start);
  const take=runInNewContext(code.slice(start,end)+"\ntakeNativeVideoBatch",{});
  const state={pending:[
    {sequence:0,data:"a".repeat(699052)},
    {sequence:1,data:"b".repeat(699052)},
    {sequence:2,data:"c".repeat(50000)},
  ],waitingKeyframe:false,forceKeyframe:false};
  const first=take(state);
  assert.equal(first.length,2);
  assert.ok(first.reduce((n,x)=>n+x.data.length,0)<=1400*1024);
  assert.equal(state.pending.length,1);
  assert.equal(take(state).length,1);
  const oversized={pending:[{sequence:3,data:"x".repeat(699053)}],
    waitingKeyframe:false,forceKeyframe:false};
  assert.equal(take(oversized).length,0);
  assert.equal(oversized.pending.length,0);
  assert.equal(oversized.waitingKeyframe,true);
  assert.equal(oversized.forceKeyframe,true);
}


// The video encoder accepts a bounded 5–30 FPS target and the Worker receives
// the server-selected pixel-budget rate instead of silently forcing 30 FPS.
{
  assert.match(code,/fps<5\s*\|\|\s*fps>30/);
}


// WebGL-safe live capture consumes compositor frames from CanvasCaptureMediaStreamTrack.
// It must not require readPixels or request a context from the source canvas.
assert.match(code,/source\.captureStream\(fps\)/);
assert.match(code,/new MediaStreamTrackProcessor\(\{track\}\)/);
{
  const start=code.indexOf("  function encodeNativeVideoSourceFrame(");
  const end=code.indexOf("  async function startNativeVideoStream(",start);
  assert.ok(start>=0 && end>start,"live track encoder helpers must exist");
  let reads=0,closed=0,drawn=0;
  const encoded=[],sourceFrames=[
    {timestamp:1000,close(){closed++;}},
    {timestamp:34333,close(){closed++;}},
  ];
  class FakeVideoFrame{
    constructor(source,options){this.source=source;this.options=options;}
    close(){}
  }
  const perfTimes=[1033,1069];
  const helpers=runInNewContext(code.slice(start,end)+
    "\n({consumeNativeVideoTrack})",{
      VideoFrame:FakeVideoFrame,
      nativeVideoFrameSampleHash:()=>null,
      nativeVideoRootsValid:()=>true,
      stopNativeVideoStream:()=>Promise.resolve(),
      document:{visibilityState:"visible"},
      performance:{now:()=>perfTimes.shift()??1069},
      Math,Promise,
    });
  const state={
    streamId:"a".repeat(32),requestId:"req_native_video_12345",revision:1,
    stopped:false,failed:false,context:{},source:{},frameReader:{read:async()=>{
      reads++;
      return reads<=sourceFrames.length?{done:false,value:sourceFrames[reads-1]}:{done:true};
    }},
    output:{},outputContext:{
      clearRect(){},
      drawImage(source){assert.ok(sourceFrames.includes(source));drawn++;},
    },
    width:640,height:360,currentFps:30,lastCapture:0,startedAt:1000,lastTimestamp:-1,
    lastSampleHash:null,sequence:0,lastKeyframeAt:-Infinity,forceKeyframe:true,
    waitingKeyframe:true,pendingBitrate:0,encoderConfig:{},bitrate:300000,
    captureTimestampOrigin:null,captureMonotonicOrigin:null,
    encoder:{encodeQueueSize:0,encode(frame,options){encoded.push({frame,options});}},
  };
  const stream={streamId:state.streamId,stopped:false};
  await helpers.consumeNativeVideoTrack(state,stream);
  assert.equal(drawn,2);
  assert.equal(closed,2,"captured VideoFrames must always be released");
  assert.equal(encoded.length,2);
  assert.equal(encoded[0].options.keyFrame,true);
  assert.equal(encoded[0].frame.options.timestamp,33000);
  assert.equal(encoded[1].frame.options.timestamp,66333,
    "capture PTS spacing must survive Worker delivery jitter");
}


// Custom semantic radio groups preserve distinct group IDs and exact DOM
// activation; a moved radio or changed group is rejected before dispatch.
{
  const a=new Element("DIV",[],{role:"radio","aria-label":"Monthly","aria-checked":"true"});
  const b=new Element("BUTTON",[],{role:"radio","aria-label":"Annual","aria-checked":"false"});
  const c=new Element("SPAN",[],{role:"radio","aria-label":"Other","aria-checked":"false"});
  const group1=new Element("DIV",[a,b],{role:"radiogroup"});
  const group2=new Element("DIV",[c],{role:"radiogroup"});
  const nativeRadio=new Element("INPUT",[],{"aria-label":"Native option"});
  nativeRadio.type="radio";nativeRadio.name="aria_1";nativeRadio.checked=false;
  const root=new Element("DIV",[group1,group2,nativeRadio]);
  const requestId="req_nativeariaradio123";
  b.click=()=>{
    a.attributes["aria-checked"]="false";b.attributes["aria-checked"]="true";
    b.dispatchEvent({type:"click"});
  };
  const tree=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),lastCandidateNode:root});
  const [first,second,native]=tree.root.children;
  const [aa,bb]=first.children;
  assert.equal(aa.control.kind,"radio");
  assert.equal(bb.control.group,aa.control.group);
  assert.match(bb.control.group,/^aria:/);
  assert.notEqual(bb.control.group,second.children[0].control.group);
  assert.notEqual(bb.control.group,native.control.group);
  assert.deepEqual(dispatchNativeAction("set_checked",bb.interaction_id,true,1,requestId),
    {ok:true,revision:2});
  assert.equal(b.getAttribute("aria-checked"),"true");
  assert.equal(a.getAttribute("aria-checked"),"false");
  const count=b.dispatchedEvents.length;
  b.parentElement=group2;
  assert.equal(dispatchNativeAction("set_checked",bb.interaction_id,true,2,requestId).error,
    "native-control-kind-changed");
  assert.equal(b.dispatchedEvents.length,count);
  const invalidGroupRadio=new Element("DIV",[],{
    role:"radio","aria-label":"Safe radio","aria-checked":"false",
  });
  const invalidRadioGroup=new Element("DIV",[invalidGroupRadio],{role:"radiogroup"});
  const invalidRadioRequest="req_radio_invalid_disabled_123";
  const invalidRadioSnapshot=interactionApi.snapshot({
    requestId:invalidRadioRequest,submitStartedAt:Date.now(),
    lastCandidateNode:new Element("DIV",[invalidRadioGroup]),
  });
  const invalidRadioNode=invalidRadioSnapshot.root.children[0].children[0];
  invalidRadioGroup.setAttribute("aria-disabled","mixed");
  assert.equal(dispatchNativeAction("set_checked",invalidRadioNode.interaction_id,true,
    invalidRadioSnapshot.revision,invalidRadioRequest).ok,false,
    "a radio in a group with invalid aria-disabled state must not be activated");
}


// Custom disclosure is bound to its exact in-reply panel, never a popup or
// a new aria-controls target that appeared after capture.
{
  const button=new Element("BUTTON",[],{"aria-label":"More details","aria-expanded":"false","aria-controls":"panel1"});
  const panel=new Element("DIV",[{nodeType:3,nodeValue:"details"}],{id:"panel1"});
  const other=new Element("DIV",[],{id:"panel2"});
  const root=new Element("DIV",[button,panel,other]);
  root.contains=node=>[button,panel,other].includes(node);
  button.getRootNode=()=>({getElementById:id=>id==="panel1"?panel:id==="panel2"?other:null});
  button.click=()=>{
    button.attributes["aria-expanded"]="true";
    button.dispatchEvent({type:"click"});
  };
  const requestId="req_nativecustomdisclosure123";
  const tree=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),lastCandidateNode:root});
  const control=tree.root.children[0];
  assert.equal(control.control.role,"disclosure");
  assert.equal(control.control.pressed,false);
  assert.deepEqual(dispatchNativeAction("set_pressed",control.interaction_id,true,1,requestId),{ok:true,revision:2});
  assert.equal(button.getAttribute("aria-expanded"),"true");
  const count=button.dispatchedEvents.length;
  button.attributes["aria-controls"]="panel2";
  assert.equal(dispatchNativeAction("set_pressed",control.interaction_id,false,2,requestId).error,"native-control-kind-changed");
  assert.equal(button.dispatchedEvents.length,count);
  button.attributes["aria-controls"]="panel1";
  button.attributes["aria-haspopup"]="dialog";
  assert.equal(dispatchNativeAction("set_pressed",control.interaction_id,false,2,requestId).error,"native-control-kind-changed");
}


// ARIA combobox buttons may control a separate, single-select listbox popup.
// The popup is accepted only when aria-haspopup, aria-controls and the live
// listbox role still agree; menu/dialog popups remain outside this protocol.
{
  const trigger=new Element("BUTTON",[],{
    role:"combobox","aria-label":"Choose account","aria-expanded":"false",
    "aria-controls":"account-options","aria-haspopup":"listbox",
  });
  const first=new Element("DIV",[],{role:"option","aria-label":"Checking","aria-selected":"true"});
  const second=new Element("DIV",[],{role:"option","aria-label":"Savings","aria-selected":"false"});
  const popup=new Element("DIV",[first,second],{
    id:"account-options",role:"listbox","aria-label":"Accounts","aria-multiselectable":"false",
  });
  const root=new Element("DIV",[trigger,popup]);
  root.contains=node=>node===trigger||node===popup||node===first||node===second;
  trigger.getRootNode=()=>({getElementById:id=>id==="account-options"?popup:null});
  trigger.click=()=>{trigger.attributes["aria-expanded"]=trigger.getAttribute("aria-expanded")==="true"?"false":"true";trigger.dispatchEvent({type:"click"});};
  const requestId="req_aria_combobox_popup_123";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot,"a safe ARIA combobox/listbox popup must be captured");
  const [triggerNode,popupNode]=snapshot.root.children;
  assert.equal(triggerNode.control.kind,"toggle");
  assert.equal(triggerNode.control.role,"disclosure");
  assert.equal(triggerNode.control.pressed,false);
  assert.equal(popupNode.control.kind,"listbox");
  assert.equal(popupNode.children.length,2);
  assert.deepEqual(dispatchNativeAction("set_pressed",triggerNode.interaction_id,true,
    snapshot.revision,requestId),{ok:true,revision:snapshot.revision+1});
  assert.equal(trigger.getAttribute("aria-expanded"),"true");
  delete trigger.attributes["aria-haspopup"];
  assert.deepEqual(dispatchNativeAction("set_pressed",triggerNode.interaction_id,false,
    snapshot.revision+1,requestId),{ok:true,revision:snapshot.revision+2},
    "combobox implicit aria-haspopup must still resolve to its listbox popup");
  assert.equal(trigger.getAttribute("aria-expanded"),"false");
  trigger.attributes["aria-haspopup"]="menu";
  assert.equal(dispatchNativeAction("set_pressed",triggerNode.interaction_id,true,
    snapshot.revision+2,requestId).error,"native-control-kind-changed",
    "a combobox trigger repurposed as a menu must be rejected");
}


// Bounded ARIA trees preserve hierarchy metadata and dispatch only to the
// original treeitem while it remains inside the same live tree.
{
  const parentItem=new Element("LI",[],{role:"treeitem","aria-label":"src","aria-selected":"true",
    "aria-expanded":"true","aria-level":"1","aria-posinset":"1","aria-setsize":"2"});
  const childItem=new Element("LI",[],{role:"treeitem","aria-label":"index.ts","aria-selected":"false",
    "aria-level":"2","aria-posinset":"1","aria-setsize":"1"});
  const childGroup=new Element("UL",[childItem],{role:"group"});
  parentItem.childNodes=[childGroup];childGroup.parentElement=parentItem;childItem.parentElement=childGroup;
  const secondItem=new Element("LI",[],{role:"treeitem","aria-label":"README.md","aria-selected":"false",
    "aria-level":"1","aria-posinset":"2","aria-setsize":"2"});
  const tree=new Element("UL",[parentItem,secondItem],{role:"tree","aria-label":"Files","aria-multiselectable":"false"});
  parentItem.parentElement=tree;secondItem.parentElement=tree;
  parentItem.click=()=>{parentItem.attributes["aria-expanded"]="false";parentItem.dispatchEvent({type:"click"});};
  const requestId="req_aria_tree_native_12345";
  const snapshot=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),lastCandidateNode:tree});
  assert.ok(snapshot,"a bounded ARIA tree must be captured");
  const treeNode=snapshot.root;
  assert.equal(treeNode.control.kind,"tree");
  assert.equal(treeNode.children.length,3);
  assert.deepEqual(JSON.parse(JSON.stringify(treeNode.children.map(item=>[item.control.kind,item.control.level,item.control.posinset,item.control.setsize]))),[
    ["treeitem",1,1,2],["treeitem",2,1,1],["treeitem",1,2,2],
  ]);
  const parentNode=treeNode.children[0];
  assert.deepEqual(dispatchNativeAction("activate",parentNode.interaction_id,null,snapshot.revision,requestId),
    {ok:true,revision:snapshot.revision+1});
  assert.equal(parentItem.getAttribute("aria-expanded"),"false");
  const childNode=treeNode.children[1];
  const childBefore=childItem.dispatchedEvents.length;
  assert.equal(dispatchNativeAction("activate",childNode.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a nested treeitem under a collapsed ancestor must not remain actionable");
  assert.equal(childItem.dispatchedEvents.length,childBefore);
  const before=parentItem.dispatchedEvents.length;
  const movedTree=new Element("UL",[parentItem],{role:"tree","aria-label":"Other tree"});
  parentItem.parentElement=movedTree;
  assert.equal(dispatchNativeAction("activate",parentNode.interaction_id,null,snapshot.revision+1,requestId).error,
    "native-control-kind-changed","a treeitem moved to another tree must not retain its old interaction authority");
  assert.equal(parentItem.dispatchedEvents.length,before);
}

{
  const selectedA=new Element("LI",[],{role:"treeitem","aria-label":"A","aria-selected":"true"});
  const selectedB=new Element("LI",[],{role:"treeitem","aria-label":"B","aria-selected":"true"});
  const invalidTree=new Element("UL",[selectedA,selectedB],{role:"tree","aria-label":"Invalid tree"});
  selectedA.parentElement=invalidTree;selectedB.parentElement=invalidTree;
  assert.equal(interactionApi.snapshot({requestId:"req_aria_tree_multi_12345",submitStartedAt:Date.now(),
    lastCandidateNode:invalidTree}),null,"single-select trees cannot contain multiple selected treeitems");
}

{
  // Some ARIA trees flatten all treeitems into one DOM parent and express
  // hierarchy only through aria-level. Collapsing a parent must still revoke
  // interactions for its later logical descendants.
  const rootItem=new Element("LI",[],{
    role:"treeitem","aria-label":"Project","aria-level":"1","aria-expanded":"true",
  });
  const childItem=new Element("LI",[],{
    role:"treeitem","aria-label":"src","aria-level":"2",
  });
  const tree=new Element("UL",[rootItem,childItem],{role:"tree","aria-label":"Flat project tree"});
  rootItem.parentElement=tree;childItem.parentElement=tree;
  rootItem.click=()=>{
    rootItem.setAttribute("aria-expanded","false");
    rootItem.dispatchEvent({type:"click"});
  };
  const requestId="req_aria_tree_flat_parent_12345";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:tree,
  });
  assert.ok(snapshot,"a flattened ARIA tree must be captured");
  const parentNode=snapshot.root.children[0];
  const childNode=snapshot.root.children[1];
  assert.equal(dispatchNativeAction("activate",parentNode.interaction_id,null,
    snapshot.revision,requestId).ok,true);
  assert.equal(rootItem.getAttribute("aria-expanded"),"false");
  const before=childItem.dispatchedEvents.length;
  assert.equal(dispatchNativeAction("activate",childNode.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "aria-level descendants in a flat tree must not remain actionable under a collapsed parent");
  assert.equal(childItem.dispatchedEvents.length,before);
  rootItem.removeAttribute("aria-expanded");
  assert.equal(dispatchNativeAction("activate",childNode.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a nested treeitem with an ambiguous parent expansion state must fail closed");
  assert.equal(childItem.dispatchedEvents.length,before);
}

console.log("native-aria-tree-capture-and-stale-target-regressions-passed");

// ARIA grids are captured as bounded, indexed cells; dispatch is fenced to
// the same live grid and cell coordinates after the page mutates.
{
  const cellA=new Element("DIV",[],{role:"gridcell","aria-label":"Open","aria-selected":"true"});
  const cellB=new Element("DIV",[],{role:"gridcell","aria-label":"Assigned","aria-selected":"false"});
  const cellC=new Element("DIV",[],{role:"gridcell","aria-label":"Closed","aria-selected":"false"});
  const rowOne=new Element("DIV",[cellA,cellB],{role:"row"});
  const rowTwo=new Element("DIV",[cellC],{role:"row"});
  const grid=new Element("DIV",[rowOne,rowTwo],{role:"grid","aria-label":"Tasks",
    "aria-rowcount":"2","aria-colcount":"2","aria-multiselectable":"false"});
  rowOne.parentElement=grid;rowTwo.parentElement=grid;
  const requestId="req_aria_grid_native_12345";
  const snapshot=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),lastCandidateNode:grid});
  assert.ok(snapshot,"a bounded ARIA grid must be captured");
  const gridNode=snapshot.root;
  assert.equal(gridNode.control.kind,"grid");
  assert.deepEqual(JSON.parse(JSON.stringify(gridNode.children.map(cell=>[cell.control.rowindex,cell.control.colindex]))),[[1,1],[1,2],[2,1]]);
  const firstCell=gridNode.children[0];
  assert.deepEqual(dispatchNativeAction("activate",firstCell.interaction_id,null,snapshot.revision,requestId),
    {ok:true,revision:snapshot.revision+1});
  assert.equal(cellA.dispatchedEvents.includes("click"),true);
  const before=cellA.dispatchedEvents.length;
  const hiddenCell=gridNode.children[1];
  const hiddenBefore=cellB.dispatchedEvents.length;
  cellB.getBoundingClientRect=()=>({width:0,height:0});
  assert.equal(dispatchNativeAction("activate",hiddenCell.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a hidden ARIA grid cell must not receive an interaction");
  assert.equal(cellB.dispatchedEvents.length,hiddenBefore);
  cellB.getBoundingClientRect=()=>({width:100,height:20});
  const otherGrid=new Element("DIV",[cellA],{role:"grid","aria-label":"Other grid",
    "aria-rowcount":"1","aria-colcount":"1"});
  cellA.parentElement=otherGrid;
  assert.equal(dispatchNativeAction("activate",firstCell.interaction_id,null,snapshot.revision+1,requestId).error,
    "native-control-kind-changed","a cell moved to another grid must lose its original interaction authority");
  assert.equal(cellA.dispatchedEvents.length,before);
}

{
  const selectedA=new Element("DIV",[],{role:"gridcell","aria-label":"A","aria-rowindex":"1","aria-colindex":"1","aria-selected":"true"});
  const selectedB=new Element("DIV",[],{role:"gridcell","aria-label":"B","aria-rowindex":"1","aria-colindex":"2","aria-selected":"true"});
  const invalidGrid=new Element("DIV",[selectedA,selectedB],{role:"grid","aria-label":"Invalid grid",
    "aria-rowcount":"1","aria-colcount":"2","aria-multiselectable":"false"});
  selectedA.parentElement=invalidGrid;selectedB.parentElement=invalidGrid;
  assert.equal(interactionApi.snapshot({requestId:"req_aria_grid_multi_12345",submitStartedAt:Date.now(),
    lastCandidateNode:invalidGrid}),null,"single-select grids cannot contain multiple selected cells");
}

console.log("native-aria-grid-capture-and-stale-target-regressions-passed");


// ARIA TreeGrid keeps nested row hierarchy and cell coordinates in the
// capture contract; interactions are rejected when row identity changes.
{
  const cellA=new Element("DIV",[],{role:"rowheader","aria-label":"src","aria-selected":"true"});
  const cellB=new Element("DIV",[],{role:"gridcell","aria-label":"Open","aria-selected":"false"});
  const cellC=new Element("DIV",[],{role:"rowheader","aria-label":"index.ts","aria-selected":"false"});
  const cellD=new Element("DIV",[],{role:"gridcell","aria-label":"Assigned","aria-selected":"false"});
  const rowOne=new Element("DIV",[cellA,cellB],{role:"row","aria-rowindex":"1","aria-level":"1",
    "aria-expanded":"true","aria-selected":"true","aria-disabled":"false"});
  const rowTwo=new Element("DIV",[cellC,cellD],{role:"row","aria-rowindex":"2","aria-level":"2",
    "aria-expanded":"false","aria-selected":"false","aria-disabled":"false"});
  const treegrid=new Element("DIV",[rowOne,rowTwo],{role:"treegrid","aria-label":"Project tasks",
    "aria-rowcount":"2","aria-colcount":"2","aria-multiselectable":"false"});
  rowOne.parentElement=treegrid;rowTwo.parentElement=treegrid;
  for(const cell of [cellA,cellB])cell.parentElement=rowOne;
  for(const cell of [cellC,cellD])cell.parentElement=rowTwo;
  cellA.click=()=>{rowOne.attributes["aria-expanded"]="false";cellA.dispatchEvent({type:"click"});};
  const requestId="req_aria_treegrid_native_12345";
  const snapshot=interactionApi.snapshot({requestId,submitStartedAt:Date.now(),lastCandidateNode:treegrid});
  assert.ok(snapshot,"a bounded ARIA TreeGrid must be captured");
  const root=snapshot.root;
  assert.equal(root.control.kind,"treegrid");
  assert.equal(root.children.length,2);
  assert.deepEqual(JSON.parse(JSON.stringify(root.children.map(row=>[
    row.control.kind,row.control.rowindex,row.control.level,row.control.expanded,row.children.length,
  ]))),[["treegridrow",1,1,true,2],["treegridrow",2,2,false,2]]);
  const firstCell=root.children[0].children[0];
  assert.deepEqual(dispatchNativeAction("activate",firstCell.interaction_id,null,snapshot.revision,requestId),
    {ok:true,revision:snapshot.revision+1});
  assert.equal(rowOne.getAttribute("aria-expanded"),"false");
  const flattenedDescendant=root.children[1].children[0];
  const descendantBefore=cellC.dispatchedEvents.length;
  assert.equal(dispatchNativeAction("activate",flattenedDescendant.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a flattened aria-level descendant under a collapsed row must not remain actionable");
  assert.equal(cellC.dispatchedEvents.length,descendantBefore);
  const before=cellA.dispatchedEvents.length;
  assert.equal(dispatchNativeAction("activate",firstCell.interaction_id,null,snapshot.revision+1,requestId).error,
    "native-control-kind-changed","a row whose expanded state changed must lose its old cell interaction authority");
  assert.equal(cellA.dispatchedEvents.length,before);

  const staleCell=root.children[1].children[0];
  const otherRow=new Element("DIV",[cellC],{role:"row","aria-rowindex":"1","aria-level":"1"});
  const otherTreegrid=new Element("DIV",[otherRow],{role:"treegrid","aria-label":"Other treegrid"});
  otherRow.parentElement=otherTreegrid;cellC.parentElement=otherRow;
  assert.equal(dispatchNativeAction("activate",staleCell.interaction_id,null,snapshot.revision+1,requestId).error,
    "native-control-kind-changed","a cell moved to another treegrid row must lose its prior authority");
}

{
  const cellA=new Element("DIV",[],{role:"gridcell","aria-label":"One"});
  const cellB=new Element("DIV",[],{role:"gridcell","aria-label":"Two"});
  const rowA=new Element("DIV",[cellA],{role:"row","aria-rowindex":"1","aria-level":"1","aria-selected":"true"});
  const rowB=new Element("DIV",[cellB],{role:"row","aria-rowindex":"2","aria-level":"1","aria-selected":"true"});
  cellA.parentElement=rowA;cellB.parentElement=rowB;
  const invalid=new Element("DIV",[rowA,rowB],{role:"treegrid","aria-label":"Invalid treegrid",
    "aria-rowcount":"2","aria-colcount":"1","aria-multiselectable":"false"});
  rowA.parentElement=invalid;rowB.parentElement=invalid;
  assert.equal(interactionApi.snapshot({requestId:"req_aria_treegrid_multi_12345",submitStartedAt:Date.now(),
    lastCandidateNode:invalid}),null,"single-select TreeGrids cannot have multiple selected rows");
}


console.log("native-aria-treegrid-capture-and-stale-target-regressions-passed");

// A TreeGrid whose rows are genuinely nested in the source DOM must retain
// their three-level hierarchy after the native snapshot flattens rows into
// aria-level metadata. The captured cell lease is tied to that hierarchy.
{
  const rootName=new Element("DIV",[],{role:"rowheader","aria-label":"src"});
  const rootState=new Element("DIV",[],{role:"gridcell","aria-label":"Open"});
  const childName=new Element("DIV",[],{role:"rowheader","aria-label":"modules"});
  const childState=new Element("DIV",[],{role:"gridcell","aria-label":"Assigned"});
  const grandName=new Element("DIV",[],{role:"rowheader","aria-label":"index.ts"});
  const grandState=new Element("DIV",[],{role:"gridcell","aria-label":"Ready"});
  const siblingName=new Element("DIV",[],{role:"rowheader","aria-label":"README.md"});
  const siblingState=new Element("DIV",[],{role:"gridcell","aria-label":"Closed"});
  const grandRow=new Element("DIV",[grandName,grandState],{role:"row","aria-rowindex":"3"});
  const grandGroup=new Element("DIV",[grandRow],{role:"group"});
  const childRow=new Element("DIV",[childName,childState,grandGroup],{
    role:"row","aria-rowindex":"2","aria-expanded":"true",
  });
  const childGroup=new Element("DIV",[childRow],{role:"group"});
  const rootRow=new Element("DIV",[rootName,rootState,childGroup],{
    role:"row","aria-rowindex":"1","aria-expanded":"true",
  });
  const siblingRow=new Element("DIV",[siblingName,siblingState],{role:"row","aria-rowindex":"4"});
  const treegrid=new Element("DIV",[rootRow,siblingRow],{
    role:"treegrid","aria-label":"Nested project tasks","aria-rowcount":"4",
    "aria-colcount":"2","aria-multiselectable":"false",
  });
  for(const node of [rootRow,siblingRow])node.parentElement=treegrid;
  childGroup.parentElement=rootRow;childRow.parentElement=childGroup;
  grandGroup.parentElement=childRow;grandRow.parentElement=grandGroup;
  for(const [row,cells] of [
    [rootRow,[rootName,rootState]],
    [childRow,[childName,childState]],
    [grandRow,[grandName,grandState]],
    [siblingRow,[siblingName,siblingState]],
  ])for(const cell of cells)cell.parentElement=row;
  const requestId="req_aria_treegrid_deep_nested_12345";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:treegrid,
  });
  assert.ok(snapshot,"deeply nested TreeGrid rows must be captured");
  assert.deepEqual(JSON.parse(JSON.stringify(snapshot.root.children.map(row=>[
    row.control.rowindex,row.control.level,row.control.colcount,
  ]))),[[1,1,2],[2,2,2],[3,3,2],[4,1,2]]);
  const grandchildCell=snapshot.root.children[2].children[0];
  assert.deepEqual(dispatchNativeAction("activate",grandchildCell.interaction_id,null,
    snapshot.revision,requestId),{ok:true,revision:snapshot.revision+1});
  assert.ok(grandName.dispatchedEvents.includes("click"));
  const before=grandName.dispatchedEvents.length;
  childRow.setAttribute("aria-expanded","false");
  assert.equal(dispatchNativeAction("activate",grandchildCell.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a grandchild cell under a collapsed ancestor row must not be actionable");
  assert.equal(grandName.dispatchedEvents.length,before);
  childRow.setAttribute("aria-expanded","true");
  grandName.getBoundingClientRect=()=>({width:0,height:0});
  assert.equal(dispatchNativeAction("activate",grandchildCell.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a hidden nested TreeGrid cell must not receive an interaction");
  assert.equal(grandName.dispatchedEvents.length,before);
  grandName.getBoundingClientRect=()=>({width:100,height:20});
  childRow.removeAttribute("aria-expanded");
  assert.equal(dispatchNativeAction("activate",grandchildCell.interaction_id,null,
    snapshot.revision+1,requestId).ok,false,
    "a nested TreeGrid descendant with an ambiguous parent expansion state must fail closed");
  assert.equal(grandName.dispatchedEvents.length,before);
  childRow.setAttribute("aria-expanded","true");
  // Moving the nested row group changes the computed aria-level even though
  // the original cell and row nodes remain connected.
  childGroup.parentElement=treegrid;
  assert.equal(dispatchNativeAction("activate",grandchildCell.interaction_id,null,
    snapshot.revision+1,requestId).error,"native-control-kind-changed");
  assert.equal(grandName.dispatchedEvents.length,before,
    "a nested cell must lose its lease when its source row hierarchy changes");
}



// Menu and dialog actions are leases on the exact visible DOM nodes captured
// inside the original assistant reply. Replaced, disabled, hidden, or moved
// targets must never receive a delayed click.
function captureMenuAction(requestId) {
  const item=new Element("DIV",[],{role:"menuitem","aria-label":"Export"});
  item.disabled=false;
  const menu=new Element("DIV",[item],{id:"menu-"+requestId,role:"menu"});
  const root=new Element("DIV",[menu]);
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot);
  const node=snapshot.root.children[0].children[0];
  assert.equal(node.control.kind,"action");
  return {item,menu,root,node,snapshot};
}
function captureDialogAction(requestId) {
  const button=new Element("BUTTON",[],{type:"button","aria-label":"Confirm"});
  button.type="button";button.disabled=false;
  const dialog=new Element("DIV",[button],{role:"dialog","aria-modal":"true"});
  const root=new Element("DIV",[dialog]);
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot);
  const node=snapshot.root.children[0].children[0];
  assert.equal(node.control.kind,"action");
  return {button,dialog,root,node,snapshot};
}

{
  const f=captureMenuAction("req_menu_disabled_after_capture");
  f.item.disabled=true;
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_menu_disabled_after_capture").error,"native-control-disabled");
  assert.equal(f.item.dispatchedEvents.includes("click"),false);
}
{
  const f=captureMenuAction("req_menu_hidden_after_capture");
  f.item.setAttribute("aria-hidden","true");
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_menu_hidden_after_capture").error,"native-control-hidden");
  assert.equal(f.item.dispatchedEvents.includes("click"),false);
}
{
  const f=captureMenuAction("req_menu_group_hidden_after_capture");
  f.menu.setAttribute("aria-hidden","true");
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_menu_group_hidden_after_capture").ok,false);
  assert.equal(f.item.dispatchedEvents.includes("click"),false);
}
{
  const f=captureMenuAction("req_menu_item_moved_outside_reply");
  const outside=new Element("DIV",[f.item]);
  f.menu.childNodes=[];
  f.item.parentElement=outside;
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_menu_item_moved_outside_reply").ok,false);
  assert.equal(f.item.dispatchedEvents.includes("click"),false);
}
{
  const f=captureMenuAction("req_menu_item_replaced");
  const replacement=new Element("DIV",[],{role:"menuitem","aria-label":"Export"});
  replacement.parentElement=f.menu;
  f.menu.childNodes[0]=replacement;
  f.item.parentElement=null;
  f.item.isConnected=false;
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_menu_item_replaced").error,"native-control-no-longer-connected");
  assert.equal(replacement.dispatchedEvents.includes("click"),false);
}
{
  const f=captureDialogAction("req_dialog_button_disabled_after_capture");
  f.button.disabled=true;
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_dialog_button_disabled_after_capture").error,"native-control-disabled");
  assert.equal(f.button.dispatchedEvents.includes("click"),false);
}
{
  const f=captureDialogAction("req_dialog_button_hidden_after_capture");
  f.button.getBoundingClientRect=()=>({width:0,height:0});
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_dialog_button_hidden_after_capture").error,"native-control-hidden");
  assert.equal(f.button.dispatchedEvents.includes("click"),false);
}
{
  const f=captureDialogAction("req_dialog_button_moved_outside_reply");
  const outside=new Element("DIV",[f.button]);
  f.dialog.childNodes=[];
  f.button.parentElement=outside;
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_dialog_button_moved_outside_reply").ok,false);
  assert.equal(f.button.dispatchedEvents.includes("click"),false);
}
{
  const f=captureDialogAction("req_dialog_button_replaced");
  const replacement=new Element("BUTTON",[],{type:"button","aria-label":"Confirm"});
  replacement.type="button";replacement.disabled=false;replacement.parentElement=f.dialog;
  f.dialog.childNodes[0]=replacement;
  f.button.parentElement=null;
  f.button.isConnected=false;
  assert.equal(dispatchNativeAction("activate",f.node.interaction_id,null,
    f.snapshot.revision,"req_dialog_button_replaced").error,"native-control-no-longer-connected");
  assert.equal(replacement.dispatchedEvents.includes("click"),false);
}

{
  const trigger=new Element("BUTTON",[],{
    type:"button","aria-label":"More actions","aria-haspopup":"menu",
    "aria-controls":"replaceable-actions","aria-expanded":"false",
  });
  trigger.type="button";trigger.disabled=false;
  const originalMenu=new Element("DIV",[],{
    id:"replaceable-actions",role:"menu","aria-label":"Actions",
  });
  const root=new Element("DIV",[trigger,originalMenu]);
  trigger.getRootNode=()=>({getElementById:id=>
    root.childNodes.find(node=>node instanceof Element && node.getAttribute("id")===id) || null});
  trigger.click=()=>trigger.dispatchEvent({type:"click"});
  const requestId="req_native_popup_target_replaced";
  const snapshot=interactionApi.snapshot({
    requestId,submitStartedAt:Date.now(),lastCandidateNode:root,
  });
  assert.ok(snapshot);
  const triggerNode=snapshot.root.children[0];
  const replacementMenu=new Element("DIV",[],{
    id:"replaceable-actions",role:"menu","aria-label":"Actions",
  });
  replacementMenu.parentElement=root;
  root.childNodes[1]=replacementMenu;
  originalMenu.parentElement=null;
  originalMenu.isConnected=false;
  assert.equal(dispatchNativeAction("set_pressed",triggerNode.interaction_id,true,
    snapshot.revision,requestId).ok,false,
    "a replacement node with the same aria-controls ID must not inherit the captured popup lease");
  assert.equal(trigger.dispatchedEvents.includes("click"),false);
}



// A dialog rendered by React into document.body is accepted only when one
// verified assistant-reply button explicitly controls its unique portal ID.
let portalInteractionListener=null;
const portalTrigger=new Element("BUTTON",[],{
  type:"button","aria-label":"More actions","aria-haspopup":"dialog",
  "aria-controls":"portal-export-dialog","aria-expanded":"true",
});
portalTrigger.type="button";portalTrigger.disabled=false;
const portalReplyRoot=new Element("DIV",[portalTrigger]);
const portalDialogButton=new Element("BUTTON",[],{type:"button","aria-label":"Confirm export"});
portalDialogButton.type="button";portalDialogButton.disabled=false;
const portalDialog=new Element("DIV",[portalDialogButton],{
  id:"portal-export-dialog",role:"dialog","aria-label":"Export options","aria-modal":"true",
});
const portalBody=new Element("BODY",[portalReplyRoot,portalDialog]);
const portalDocument={
  nodeType:9,body:portalBody,
  getElementById(id){
    const stack=[this.body];
    while(stack.length){const node=stack.pop();if(!(node instanceof Element))continue;
      if(node.getAttribute("id")===id)return node;
      stack.push(...node.childNodes.filter(child=>child instanceof Element));
    }
    return null;
  },
  querySelectorAll(selector){
    if(selector!=="[id]")return [];
    const out=[],stack=[this.body];
    while(stack.length){const node=stack.pop();if(!(node instanceof Element))continue;
      if(node.getAttribute("id")!==null)out.push(node);
      stack.push(...node.childNodes.filter(child=>child instanceof Element));
    }
    return out;
  },
};
const attachPortalDocument=(node,parent=null)=>{
  node.parentElement=parent;node.ownerDocument=portalDocument;
  for(const child of node.childNodes||[])if(child instanceof Element)attachPortalDocument(child,node);
};
attachPortalDocument(portalBody);
const portalCtx={
  ...ctx,document:portalDocument,
  HTMLInputElement:class HTMLInputElement {},
  HTMLSelectElement:class HTMLSelectElement {},
  Event:class Event {constructor(type,options={}){this.type=type;Object.assign(this,options);}},
  __CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{
    replyRoots:()=>({scope:"verified_reply_container",roots:[portalReplyRoot],
      boundary:"same_request_verified_finish_action"}),
  },
  chrome:{runtime:{
    sendMessage:async message=>({ok:true,committed:true}),
    onMessage:{addListener:listener=>{portalInteractionListener=listener;}},
  }},
};
delete portalCtx.__CHAT2API_NATIVE_CONTENT_V1__;
runInNewContext(code,portalCtx);
const portalApi=portalCtx.__CHAT2API_NATIVE_CONTENT_V1__;
const portalRequestId="req_native_external_dialog123";
const portalSnapshot=portalApi.snapshot({
  requestId:portalRequestId,submitStartedAt:Date.now(),lastCandidateNode:portalReplyRoot,
});
assert.ok(portalSnapshot,"a verified external dialog portal should be captured");
const portalTriggerNode=portalSnapshot.root.children[0].children[0];
const portalDialogNode=portalSnapshot.root.children[1];
assert.equal(portalTriggerNode.control.popup_kind,"dialog");
assert.equal(portalDialogNode.control.kind,"dialog");
assert.equal(portalDialogNode.control.open,true);
assert.equal(portalDialogNode.control.source_id,"portal-export-dialog");
assert.equal(portalDialogNode.control.trigger_interaction_id,portalTriggerNode.interaction_id);
assert.equal(portalDialogNode.children[0].control.kind,"action");
const dispatchPortalAction=(action,interactionId,value,actionId="e".repeat(32))=>
  new Promise(resolve=>{
    portalInteractionListener({
      type:"chat2api.native.interaction",request_id:portalRequestId,
      action_id:actionId,revision:portalSnapshot.revision,
      interaction_id:interactionId,action,value,
    },{},result=>resolve(JSON.parse(JSON.stringify(result))));
  });
portalBody.childNodes=portalBody.childNodes.filter(node=>node!==portalDialog);
portalDialog.parentElement=null;
assert.equal((await dispatchPortalAction("activate",portalDialogNode.children[0].interaction_id,null)).ok,false,
  "a portal dialog moved outside document.body must lose its interaction lease");
portalBody.childNodes.push(portalDialog);
portalDialog.parentElement=portalBody;
portalTrigger.setAttribute("aria-controls","replaced-dialog-id");
assert.equal((await dispatchPortalAction("activate",portalDialogNode.children[0].interaction_id,null)).ok,false,
  "a portal trigger whose aria-controls target changes must lose its interaction lease");
portalTrigger.setAttribute("aria-controls","portal-export-dialog");
const replacementPortalTrigger=new Element("BUTTON",[],{...portalTrigger.attributes});
replacementPortalTrigger.type="button";
replacementPortalTrigger.disabled=false;
portalReplyRoot.childNodes=[replacementPortalTrigger];
attachPortalDocument(replacementPortalTrigger,portalReplyRoot);
portalTrigger.parentElement=null;
assert.equal((await dispatchPortalAction("activate",portalDialogNode.children[0].interaction_id,null)).ok,false,
  "replacing the captured trigger must not authorize actions in its old portal");
assert.equal(portalDialogButton.dispatchedEvents.includes("click"),false);
portalReplyRoot.childNodes=[portalTrigger];
attachPortalDocument(portalTrigger,portalReplyRoot);
replacementPortalTrigger.parentElement=null;
assert.equal((await dispatchPortalAction("activate",portalDialogNode.children[0].interaction_id,null)).ok,true);
assert.ok(portalDialogButton.dispatchedEvents.includes("click"));

const duplicatePortalNode=new Element("DIV",[],{id:"portal-export-dialog",role:"dialog"});
portalBody.childNodes.push(duplicatePortalNode);duplicatePortalNode.parentElement=portalBody;
attachPortalDocument(duplicatePortalNode,portalBody);
const duplicatePortalSnapshot=portalApi.snapshot({
  requestId:"req_native_external_dialog_duplicate",submitStartedAt:Date.now(),
  lastCandidateNode:portalReplyRoot,
});
assert.equal(duplicatePortalSnapshot,null,
  "with duplicate portal IDs and no other safe reply content, the native snapshot must be rejected");


// A verified external dialog may contain a simple text-entry form. The form
// itself is rendered inertly; only bounded text inputs are user-editable.
{
  let dialogTextListener=null;
  const dialogTextCtx={
    ...ctx,
    __CHAT2API_NATIVE_DOM_EVIDENCE_V1__:{
      replyRoots:active=>({scope:"verified_reply_container",roots:[active.lastCandidateNode]}),
    },
    HTMLInputElement:class HTMLInputElement {},
    HTMLSelectElement:class HTMLSelectElement {},
    Event:class Event {constructor(type,options={}){this.type=type;Object.assign(this,options);}},
    chrome:{runtime:{
      sendMessage:async()=>({ok:true,committed:true}),
      onMessage:{addListener:listener=>{dialogTextListener=listener;}},
    }},
  };
  const dialogTrigger=new Element("BUTTON",[],{
    type:"button","aria-label":"Open search","aria-haspopup":"dialog",
    "aria-controls":"assistant-search-dialog","aria-expanded":"true",
  });
  dialogTrigger.type="button";dialogTrigger.disabled=false;
  const dialogInput=new Element("INPUT",[],{"aria-label":"Search terms"});
  dialogInput.type="text";dialogInput.value="seed";dialogInput.maxLength=64;
  dialogInput.disabled=false;dialogInput.readOnly=false;
  const dialogForm=new Element("FORM",[dialogInput]);
  dialogInput.form=dialogForm;
  const dialogPanel=new Element("DIV",[dialogForm],{
    id:"assistant-search-dialog",role:"dialog","aria-modal":"true","aria-label":"Search",
  });
  const dialogReplyRoot=new Element("DIV",[dialogTrigger]);
  const dialogBody=new Element("BODY",[dialogReplyRoot,dialogPanel]);
  const dialogDocument={
    nodeType:9,body:dialogBody,
    getElementById:id=>id==="assistant-search-dialog"?dialogPanel:null,
    querySelectorAll:selector=>selector==="[id]"?[dialogPanel]:[],
  };
  for(const element of [dialogBody,dialogReplyRoot,dialogTrigger,dialogPanel,dialogForm,dialogInput]){
    element.ownerDocument=dialogDocument;
    element.getRootNode=()=>dialogDocument;
  }
  delete dialogTextCtx.__CHAT2API_NATIVE_CONTENT_V1__;
  runInNewContext(code,dialogTextCtx);
  const dialogApi=dialogTextCtx.__CHAT2API_NATIVE_CONTENT_V1__;
  const dialogRequestId="req_dialog_text_entry_123";
  const dialogActive={
    requestId:dialogRequestId,submitStartedAt:Date.now(),lastCandidateNode:dialogReplyRoot,
  };
  const dialogSnapshot=dialogApi.snapshot(dialogActive);
  assert.ok(dialogSnapshot,
    `verified portal dialog should remain serializable: ${dialogActive.nativeStructuralFailure}`);
  const dialogNode=dialogSnapshot.root.children[1];
  assert.equal(dialogNode.control.kind,"dialog");
  const capturedTextInput=dialogNode.children[0].children[0];
  assert.equal(capturedTextInput.control.kind,"text");
  assert.equal(capturedTextInput.control.value,"seed");
  assert.equal(capturedTextInput.control.dialog_source_id,"assistant-search-dialog");
  assert.ok(capturedTextInput.interaction_id);

  const dialogActionResponse=await new Promise(resolve=>{
    dialogTextListener({
      type:"chat2api.native.interaction",request_id:dialogRequestId,
      action_id:"b".repeat(32),revision:dialogSnapshot.revision,
      interaction_id:capturedTextInput.interaction_id,action:"set_value",value:"updated query",
    },{},resolve);
  });
  assert.equal(dialogActionResponse?.ok,true,JSON.stringify(dialogActionResponse));
  assert.equal(dialogInput.value,"updated query");
  assert.ok(dialogInput.dispatchedEvents.includes("input"));
  assert.ok(dialogInput.dispatchedEvents.includes("change"));

  const ordinaryTextInput=new Element("INPUT",[],{"aria-label":"Not in a dialog"});
  ordinaryTextInput.type="text";ordinaryTextInput.value="private";
  const ordinarySnapshot=dialogApi.snapshot({
    requestId:"req_dialog_text_outside_123",submitStartedAt:Date.now(),
    lastCandidateNode:new Element("DIV",[ordinaryTextInput]),
  });
  assert.equal(ordinarySnapshot,null,"text inputs outside a verified dialog must not be captured");
}

{
  const requestId="req_heading_levels_five_six";
  const root=new Element("DIV",[
    new Element("H5",[{nodeType:3,nodeValue:"Level five"}]),
    new Element("H6",[new Element("STRONG",[{nodeType:3,nodeValue:"Level six"}])])
  ]);
  const snapshot=capture.snapshot({requestId,submitStartedAt:Date.now(),lastCandidateNode:root});
  assert.ok(snapshot);
  const [five,six]=snapshot.root.children;
  assert.equal(five.tag,"h5");
  assert.equal(six.tag,"h6");
  function visibleText(value){return (value.text||"")+(value.children||[]).map(visibleText).join("");}
  assert.equal(visibleText(five),"Level five");
  assert.equal(visibleText(six),"Level six");
  assert.equal(six.children[0].tag,"strong");
}

{
  const root=new Element("DIV",[new Element("P",[
    {nodeType:3,nodeValue:"Before "},
    new Element("DEL",[{nodeType:3,nodeValue:"old"}],{"cite":"https://example.invalid/ignored","datetime":"2020-01-01"}),
    {nodeType:3,nodeValue:" and "},
    new Element("S",[new Element("STRONG",[{nodeType:3,nodeValue:"obsolete"}])]),
    {nodeType:3,nodeValue:" after."}
  ])]);
  const snapshot=capture.snapshot({requestId:"req_inline_deleted_text",submitStartedAt:Date.now(),lastCandidateNode:root});
  assert.ok(snapshot);
  function all(value,tag){return (value.tag===tag?[value]:[]).concat((value.children||[]).flatMap(x=>all(x,tag)));}
  function visible(value){return (value.text||"")+(value.children||[]).map(visible).join("");}
  const p=all(snapshot.root,"p")[0],del=all(p,"del")[0],strike=all(p,"s")[0];
  assert.ok(del && strike,"inline inert deletion tags must not become block divs");
  assert.equal(visible(p),"Before old and obsolete after.");
  assert.equal(visible(del),"old");assert.equal(visible(strike),"obsolete");
  assert.equal(all(strike,"strong").length,1);
  assert.equal(del.cite,undefined);assert.equal(del.datetime,undefined);assert.equal(del.attrs,undefined);
}
