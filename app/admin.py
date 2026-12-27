from __future__ import annotations

from fastapi.responses import HTMLResponse


ADMIN_HTML = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>chat2api Console</title>
<style>
:root{color-scheme:dark;--bg:#09101d;--panel:#111a2b;--panel2:#0c1526;--line:#26344d;--text:#eef4ff;--muted:#8c9ab2;--accent:#72a7ff;--ok:#39d6a1;--warn:#ffd166;--bad:#ff727d}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}.shell{display:grid;grid-template-columns:220px 1fr;min-height:100vh}.side{border-right:1px solid var(--line);padding:20px 14px;background:#0b1322}.brand{font-size:22px;font-weight:850;padding:0 10px 18px}.brand small{display:block;color:var(--muted);font-size:11px}.nav button{display:block;width:100%;border:0;background:transparent;color:var(--muted);text-align:left;padding:10px 12px;border-radius:9px;cursor:pointer;margin:2px 0}.nav button[hidden]{display:none!important}.nav button.active,.nav button:hover{background:#17233a;color:var(--text)}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:15px 22px;border-bottom:1px solid var(--line);position:sticky;top:0;background:rgba(9,16,29,.94);z-index:5}.auth{display:flex;gap:8px;align-items:center;min-width:0}input,select,button,textarea{font:inherit}.field,select,input,textarea,button.action{border:1px solid var(--line);background:var(--panel2);color:var(--text);border-radius:9px;padding:9px 11px}.auth input{flex:1}.action{cursor:pointer;background:#18345e!important}.action.good{background:#154634!important}.action.warn{background:#4b3d15!important}.action.danger{background:#4d2028!important}.main{min-width:0}.content{padding:22px;max-width:1600px;margin:auto}.view{display:none}.view.active{display:block}.muted{color:var(--muted)}.ok{color:var(--ok)}.warnText{color:var(--warn)}.bad{color:var(--bad)}.grid{display:grid;grid-template-columns:repeat(5,minmax(130px,1fr));gap:12px;margin-bottom:14px}.card,.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:15px}.card .n{font-size:25px;font-weight:850}.panels{display:grid;grid-template-columns:1fr 1fr;gap:14px}.wide{grid-column:1/-1}.scroll{overflow:auto;max-height:590px}table{width:100%;border-collapse:collapse;white-space:nowrap}th,td{text-align:left;border-bottom:1px solid var(--line);padding:8px 9px;vertical-align:top}th{color:var(--muted);font-weight:650;position:sticky;top:0;background:var(--panel)}code,pre{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}code{color:#c8d9ff}.pill{display:inline-block;padding:2px 7px;border-radius:999px;background:#1a2943}.pill.ok{background:#123b30}.pill.bad{background:#48242c}.pill.warn{background:#493b17}.toolbar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:12px}.toolbar>*{min-width:120px}.secret{border:1px solid var(--ok);background:#07101e;padding:12px;border-radius:10px;word-break:break-all}.rowactions{display:flex;gap:6px}.rowactions button{padding:5px 7px}.split{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(330px,.75fr);gap:14px}.detail pre{white-space:pre-wrap;word-break:break-word;font-size:12px}.codebox{background:#07101e;border:1px solid var(--line);border-radius:10px;padding:12px;white-space:pre-wrap;overflow:auto}.doc h2{margin-top:26px}.doc p,.doc li{color:#cbd5e7}.labConfig{display:grid;grid-template-columns:180px 200px minmax(330px,1.2fr) minmax(260px,1fr) auto;gap:9px;align-items:end}.labConfig label{display:block;color:var(--muted);font-size:12px;margin-bottom:5px}.testKeyBox{display:grid;grid-template-columns:1fr 1.25fr;gap:7px}.testKeyHint{grid-column:1/-1;font-size:11px;color:var(--muted);margin-top:-2px}.testStatus{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:14px 0}.timeline{min-height:70px}.timelineRow{display:grid;grid-template-columns:130px 130px 1fr 100px 100px 100px;gap:8px;padding:8px;border-bottom:1px solid var(--line);align-items:center}.clickable{cursor:pointer}.clickable:hover{background:#172137}.hidden{display:none!important}.footer{margin-top:18px;color:var(--muted)}dialog{width:min(980px,92vw);max-height:86vh;border:1px solid var(--line);border-radius:14px;background:var(--panel);color:var(--text);padding:0;box-shadow:0 28px 90px rgba(0,0,0,.55)}dialog::backdrop{background:rgba(0,0,0,.66)}.dialogHead,.dialogFoot{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:14px 16px;border-bottom:1px solid var(--line)}.dialogFoot{border-top:1px solid var(--line);border-bottom:0;justify-content:flex-end}.dialogBody{padding:16px;overflow:auto;max-height:65vh}.dialogBody pre{white-space:pre-wrap;word-break:break-word;margin:0;font-size:12px}.keyBadge{max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.sessionAuth{display:flex;gap:8px;align-items:center;justify-content:flex-end;flex-wrap:wrap;min-width:0}.sessionAuth .sessionIdentity{white-space:nowrap}.sessionAuth button{white-space:nowrap}.authDialog{width:min(440px,92vw)}.authDialog .dialogBody{display:grid;gap:12px}.authDialog label{display:grid;gap:6px;color:var(--muted)}.authDialog input{width:100%}.nav-group{margin:4px 0}.nav-group>summary{display:flex;align-items:center;justify-content:space-between;gap:12px;list-style:none;cursor:pointer;user-select:none;color:var(--muted);padding:10px 12px;border-radius:9px}.nav-group>summary::-webkit-details-marker{display:none}.nav-group>summary::after{content:"▸";font-size:12px;opacity:.75}.nav-group[open]>summary::after{content:"▾"}.nav-group>summary:hover,.nav-group[open]>summary{background:#17233a;color:var(--text)}.nav-submenu{display:grid;gap:2px;margin:3px 0 6px 10px;padding-left:9px;border-left:1px solid var(--line)}.nav-submenu button{font-size:13px;padding:8px 10px}.nav-group[hidden]{display:none!important}.c-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}.c-form{display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin:12px 0}.c-form label{display:flex;flex-direction:column;gap:4px;color:var(--muted);font-size:12px}.c-form input,.c-form select,.c-form textarea{min-width:150px}.c-form textarea{min-width:260px;min-height:76px}.c-note{border:1px solid var(--line);border-radius:10px;padding:10px;color:var(--muted);margin:10px 0}.c-table{width:100%;border-collapse:collapse}.c-table td,.c-table th{padding:8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}.c-table th{color:var(--muted)}@media(max-width:1050px){.sessionAuth{min-width:0;width:100%;justify-content:flex-end}.c-grid{grid-template-columns:1fr}.c-form input,.c-form select{width:100%}}
@media(max-width:1250px){.labConfig{grid-template-columns:1fr 1fr}.labConfig>button{align-self:end}.testKeyBox{grid-template-columns:1fr}}
@media(max-width:1050px){.shell{grid-template-columns:1fr}.side{border-right:0;border-bottom:1px solid var(--line)}.nav{display:flex;overflow:visible;flex-wrap:wrap}.nav button{width:auto;white-space:nowrap}.nav-group{position:relative;flex:0 0 auto}.nav-group>summary{white-space:nowrap}.nav-submenu{position:absolute;top:100%;left:0;min-width:210px;z-index:20;margin:4px 0 0;padding:8px;background:#0b1322;border:1px solid var(--line);border-radius:10px;box-shadow:0 16px 40px rgba(0,0,0,.4)}.top{position:static;flex-wrap:wrap}.grid{grid-template-columns:repeat(2,1fr)}.panels,.split{grid-template-columns:1fr}.wide{grid-column:auto}.labConfig{grid-template-columns:1fr}.timelineRow{grid-template-columns:1fr 1fr}.auth{min-width:0;margin-left:auto}.sessionAuth{width:100%;justify-content:flex-end}.testKeyBox{grid-template-columns:1fr}}

/* Plugin OAuth workspace: scoped layout and responsive controls. */
.plugin-workspace{display:grid;gap:18px;max-width:1320px;margin:0 auto}
.plugin-hero{display:flex;align-items:center;justify-content:space-between;gap:18px;padding:5px 2px 2px}
.plugin-eyebrow{display:block;color:var(--accent);font-size:10px;font-weight:800;letter-spacing:.13em}
.plugin-hero h2{margin:5px 0 3px;font-size:23px;line-height:1.25;letter-spacing:-.3px}
.plugin-hero p,.plugin-guide-heading p{margin:0;color:var(--muted);font-size:12px;line-height:1.65}
.plugin-refresh{flex:0 0 auto;min-height:38px}
.plugin-callout{display:flex;align-items:flex-start;gap:12px;padding:14px 16px;border:1px solid color-mix(in srgb,var(--accent) 35%,var(--line));border-radius:12px;background:color-mix(in srgb,var(--accent) 8%,var(--panel))}
.plugin-callout-icon{width:23px;height:23px;flex:0 0 23px;display:grid;place-items:center;border:1px solid color-mix(in srgb,var(--accent) 45%,var(--line));border-radius:50%;color:var(--accent);font-weight:800}
.plugin-callout strong{display:block;margin-bottom:3px;color:var(--text);font-size:12px}
.plugin-callout p{margin:0;color:var(--muted);font-size:11px;line-height:1.65}
.plugin-callout a,.plugin-guide-step a{display:inline-block;margin-top:7px;color:var(--accent);font-size:11px;font-weight:650;text-decoration:none}
.plugin-callout a:hover,.plugin-guide-step a:hover{text-decoration:underline}
.plugin-provider-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;align-items:stretch}
.plugin-provider-card{min-width:0;overflow:hidden;border:1px solid var(--line);border-radius:15px;background:var(--panel);box-shadow:0 8px 24px rgba(0,0,0,.12)}
.plugin-provider-head{display:flex;align-items:center;gap:13px;padding:18px 19px;border-bottom:1px solid var(--line);background:linear-gradient(120deg,rgba(114,167,255,.075),transparent 72%)}
.plugin-provider-mark{width:42px;height:42px;flex:0 0 42px;display:grid;place-items:center;border:1px solid var(--line);border-radius:12px;background:var(--panel2);font-size:15px;font-weight:850}
.plugin-github-mark{color:#f0f4fa}.plugin-google-mark{color:#7bb4ff;font-size:21px}
.plugin-provider-title{min-width:0;flex:1}
.plugin-provider-title-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.plugin-provider-title h3{margin:0;color:var(--text);font-size:16px;font-weight:750}
.plugin-provider-title p{margin:4px 0 0;color:var(--muted);font-size:11px;line-height:1.5}
.plugin-provider-head .plugin-provider-status{display:inline-flex;align-items:center;min-height:22px;padding:2px 8px;border:1px solid var(--line);border-radius:20px;background:var(--panel2);font-size:10px;line-height:1.4}
.plugin-provider-head .plugin-provider-status.muted{color:var(--muted)}
.plugin-provider-head .plugin-provider-status.bad{border-color:rgba(255,114,125,.4);background:rgba(255,114,125,.1);color:var(--bad)}
.plugin-provider-content{display:grid;gap:15px;padding:18px 19px}
.plugin-field-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.plugin-field{min-width:0;display:grid;gap:7px;color:var(--text);font-size:11px;font-weight:700}
.plugin-field>span{color:var(--text)}
.plugin-field input{width:100%;min-width:0;min-height:40px;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:var(--panel2);color:var(--text);font-size:12px}
.plugin-field input:focus{outline:0;border-color:var(--accent);box-shadow:0 0 0 3px rgba(114,167,255,.14)}
.plugin-field input::placeholder{color:var(--muted);opacity:.8}
.plugin-field small{color:var(--muted);font-size:10px;font-weight:400;line-height:1.5}
.plugin-option-list{display:grid;gap:9px}
.plugin-option{display:flex;align-items:flex-start;gap:10px;padding:11px 12px;border:1px solid var(--line);border-radius:10px;background:var(--panel2);cursor:pointer}
.plugin-option input{width:16px;height:16px;flex:0 0 16px;margin:2px 0 0;accent-color:var(--accent)}
.plugin-option>span{display:grid;gap:3px;min-width:0}
.plugin-option strong{color:var(--text);font-size:11px;font-weight:700}
.plugin-option small{color:var(--muted);font-size:10px;line-height:1.5}
.plugin-option-warning{border-color:rgba(255,209,102,.28)}
.plugin-option-warning strong{color:#f4d58b}
.plugin-scope-note{display:grid;gap:3px;padding:10px 12px;border:1px solid var(--line);border-radius:9px;background:var(--panel2)}
.plugin-scope-note strong{color:var(--text);font-size:11px}.plugin-scope-note span{color:var(--muted);font-size:10px;line-height:1.5}
.plugin-callback-box{display:grid;gap:8px;padding:12px;border:1px solid var(--line);border-radius:10px;background:#08111f}
.plugin-callback-label{color:var(--muted);font-size:10px;font-weight:750;letter-spacing:.04em}
.plugin-callback-url{display:block;min-width:0;padding:9px 10px;border:1px solid rgba(114,167,255,.17);border-radius:7px;background:rgba(114,167,255,.055);color:#c7dcff;font-size:11px;line-height:1.55;overflow-wrap:anywhere;user-select:all}
.plugin-callback-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.plugin-copy-button{min-height:30px;padding:5px 10px;font-size:10px}
.plugin-copy-status{color:var(--ok);font-size:10px}
.plugin-provider-footer{display:flex;align-items:center;justify-content:space-between;gap:12px;padding-top:2px}
.plugin-save-button{min-height:36px;padding:7px 14px}
.plugin-provider-footer>span{color:var(--muted);font-size:10px;line-height:1.5;text-align:right}
.plugin-bottom-status{display:flex;align-items:center;gap:10px;min-height:38px;padding:0 2px;border-bottom:1px solid var(--line);font-size:11px}
.plugin-bottom-status-label{color:var(--text);font-weight:700}
.plugin-bottom-status #cPluginStatus{color:var(--muted)}
.plugin-guide{display:grid;gap:15px;padding:19px;border:1px solid var(--line);border-radius:15px;background:var(--panel)}
.plugin-guide-heading{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
.plugin-guide-heading h3{margin:4px 0;color:var(--text);font-size:16px}
.plugin-guide-count{padding:4px 9px;border:1px solid var(--line);border-radius:20px;color:var(--muted);font-size:10px;white-space:nowrap}
.plugin-guide-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.plugin-guide-step{position:relative;min-width:0;padding:15px;border:1px solid var(--line);border-radius:11px;background:var(--panel2)}
.plugin-step-number{display:inline-grid;width:26px;height:26px;place-items:center;border-radius:8px;background:rgba(114,167,255,.13);color:var(--accent);font-size:11px;font-weight:800}
.plugin-guide-step h4{margin:9px 0 7px;color:var(--text);font-size:12px}
.plugin-guide-step p,.plugin-guide-step li{color:var(--muted);font-size:10px;line-height:1.65}
.plugin-guide-step p{margin:0}
.plugin-guide-step ol{display:grid;gap:4px;margin:0;padding-left:17px}
.plugin-guide-step code,.plugin-scope-note code,.plugin-guide-footnote code{color:#c7dcff;font-size:10px;overflow-wrap:anywhere}
.plugin-guide-tip{margin-top:9px!important;padding:8px 9px;border-left:2px solid var(--warn);background:rgba(255,209,102,.06)}
.plugin-guide-footnote{display:flex;align-items:flex-start;gap:10px;padding:12px;border:1px solid rgba(255,209,102,.25);border-radius:10px;background:rgba(255,209,102,.055)}
.plugin-guide-footnote strong{flex:0 0 auto;color:#f4d58b;font-size:10px}
.plugin-guide-footnote span{color:var(--muted);font-size:10px;line-height:1.6}
@media(max-width:1100px){.plugin-provider-grid{grid-template-columns:1fr}.plugin-provider-card{max-width:none}}
@media(max-width:760px){.plugin-workspace{gap:13px}.plugin-hero{align-items:flex-start}.plugin-hero h2{font-size:20px}.plugin-hero p{font-size:11px}.plugin-provider-content{padding:14px}.plugin-provider-head{padding:14px}.plugin-field-grid,.plugin-guide-grid{grid-template-columns:1fr}.plugin-guide{padding:14px}.plugin-provider-footer{align-items:flex-start;flex-direction:column}.plugin-provider-footer>span{text-align:left}.plugin-guide-footnote{flex-direction:column;gap:4px}}
@media(max-width:430px){.plugin-hero{flex-direction:column}.plugin-refresh{align-self:flex-start}.plugin-provider-title-row{align-items:flex-start;flex-direction:column;gap:5px}.plugin-bottom-status{align-items:flex-start;flex-direction:column;gap:3px;padding:7px 2px}}

</style></head><body><div class="shell">
<aside class="side"><div class="brand">chat2api<small>Server Console · v0.5</small></div><div class="nav"><button data-view="overview">概览</button><button data-view="keys">API Key</button><button data-view="requests">请求记录</button><button data-view="media-storage">转存管理</button><button data-view="docs">开发文档</button><button data-view="playground">测试场</button><button data-view="control-admins" data-cview>管理员 RBAC</button><button data-view="client-policy" data-cview>客户端配置</button><button data-view="client-logs" data-cview>客户端日志</button><button data-view="registration-invitations" data-cview>邀请注册</button><button data-view="subscriptions" data-cview>订阅套餐</button><button data-view="model-entitlements" data-cview>模型权限</button><button data-view="plugins" data-cview>插件管理</button><button data-view="quota-ledger" data-cview>额度预留</button></div></aside>
<main class="main"><header class="top"><div><b id="pageTitle">概览</b><div id="status" class="muted">请登录管理员账号</div></div><div class="sessionAuth" id="sessionAuthControls"><span id="adminSessionState" class="sessionIdentity muted" aria-live="polite">正在检查登录状态</span><button class="action good" id="adminSessionOpenLogin" type="button">登录</button><button class="action danger" id="adminSessionLogout" type="button" hidden>退出登录</button><button class="action" id="adminSessionRotatePassword" type="button" hidden>修改密码</button></div></header><div class="content">
<section class="view" id="view-overview"><div class="grid"><div class="card"><div class="muted">在线扩展</div><div class="n" id="sExt">-</div></div><div class="card"><div class="muted">请求记录</div><div class="n" id="sReq">-</div></div><div class="card"><div class="muted">成功率</div><div class="n" id="sSuccess">-</div></div><div class="card"><div class="muted">平均首 Token</div><div class="n" id="sFirst">-</div></div><div class="card"><div class="muted">估算 Token</div><div class="n" id="sToken">-</div></div></div><div class="panels"><div class="panel"><h3>Chrome 扩展</h3><table><thead><tr><th>ID</th><th>名称</th><th>状态</th><th>版本</th><th>能力</th></tr></thead><tbody id="extBody"></tbody></table></div><div class="panel"><h3>模型目录</h3><table><thead><tr><th>ID</th><th>能力</th></tr></thead><tbody id="modelBody"></tbody></table></div><div class="panel wide"><h3>最近请求</h3><div class="scroll"><table><thead><tr><th>时间</th><th>类型</th><th>状态</th><th>Key</th><th>模型</th><th>首包</th><th>总耗时</th><th>Token</th></tr></thead><tbody id="recentBody"></tbody></table></div></div></div></section>
<section class="view" id="view-keys"><div class="panel"><h3>创建业务 API Key</h3><div class="toolbar"><input id="keyName" placeholder="名称"><input id="keyDays" type="number" min="1" max="3650" placeholder="有效天数"><input id="keyQuota" type="number" min="0" placeholder="Token 额度（留空不限）"><button class="action good" id="createKey">创建</button></div><div class="secret hidden" id="newSecret"><span id="newToken"></span> <button class="action" id="copyNew">复制</button></div></div><div class="panel" style="margin-top:14px"><h3>令牌列表</h3><div class="scroll"><table><thead><tr><th>名称</th><th>前缀</th><th>状态</th><th>权限</th><th>最后使用</th><th>请求/Token</th><th>Token 额度</th><th>操作</th></tr></thead><tbody id="keysBody"></tbody></table></div></div><div class="footer">新版本业务 Key 的可复制副本使用管理员主密钥派生密钥加密保存；鉴权仍只比较哈希。旧版 0.4 Key 没有密文副本，因此无法恢复。</div></section>
<section class="view" id="view-requests"><div class="split"><div class="panel"><h3>请求记录</h3><div class="toolbar"><input id="rqSearch" placeholder="request / error / client"><select id="rqStatus"><option value="">全部状态</option><option value="queued">queued</option><option value="running">running</option><option value="paused">paused</option><option value="recovering">recovering</option><option value="completed">completed</option><option value="error">error</option><option value="cancelled">cancelled</option><option value="stalled">stalled</option><option value="timeout">timeout</option></select><input id="rqModel" placeholder="模型"><button class="action" id="rqGo">筛选</button></div><div class="scroll"><table><thead><tr><th>时间</th><th>类型</th><th>状态</th><th>Key</th><th>模型</th><th>附件</th><th>首包</th><th>总耗时</th><th>Token</th></tr></thead><tbody id="rqBody"></tbody></table></div></div><div class="panel detail"><h3>请求详情</h3><div id="rqDetail" class="muted">点击记录查看诊断。</div></div></div></section>
<section class="view" id="view-media-storage">
  <div class="panel">
    <h2>转存管理</h2>
    <p class="muted">生成的图片和可下载文件共用默认本地/S3 存储配置；图片额外生成缩略图，文件作为安全下载附件交付。仅支持已验证并实际传输成功的生成文件。</p>
    <div class="toolbar">
      <label><input id="mediaAutoArchive" type="checkbox" checked> 自动转存生成的图片与文件（关闭后不交付未归档的附件）</label>
      <label>默认存储位置 <select id="mediaBackend"><option value="local">服务器本地磁盘</option><option value="s3">S3 兼容对象存储</option></select></label>
    </div>
    <div class="toolbar"><label style="flex:1">公开访问域名（HTTPS，留空使用 API 当前域名）<input id="mediaPublicBase" class="field" style="width:100%" placeholder="https://chat2api.mv3.cn"></label></div>
    <fieldset style="border:1px solid var(--line);border-radius:10px;padding:12px"><legend>S3 / Cloudflare R2 / MinIO 兼容配置</legend>
      <div class="toolbar">
        <input id="mediaS3Bucket" placeholder="Bucket 名称" autocomplete="off">
        <input id="mediaS3Region" placeholder="区域，如 us-east-1" autocomplete="off">
        <input id="mediaS3Endpoint" placeholder="HTTPS Endpoint，可留空使用 AWS S3" style="min-width:300px" autocomplete="off">
      </div>
      <div class="toolbar">
        <input id="mediaS3Key" placeholder="Access Key ID（留空保留）" autocomplete="off">
        <input id="mediaS3Secret" type="password" placeholder="Secret Key（留空保留）" autocomplete="new-password">
      </div>
      <p class="muted">凭据在服务端加密保存，不会回传至浏览器。S3 目标必须具备写入、读取权限。云数据库保存媒体元数据或其它非 S3 平台尚未提供可用驱动，暂不显示为已支持。</p>
    </fieldset>
    <div class="toolbar" style="margin-top:14px"><button class="action good" id="mediaSaveSettings">保存转存策略</button><button class="action" id="mediaReloadSettings">重新读取</button><button class="action" id="mediaTestSettings">测试存储连接</button><button class="action" id="mediaBackfillThumbnails" title="每轮最多扫描 250 项；不修改原图或分享链接">补全历史缩略图</button><span class="muted" id="mediaStorageStatus">尚未连接</span></div>
  </div>
  <div class="panel" style="margin-top:14px"><h3>已转存媒体</h3><p id="mediaSummary" class="muted"></p>
    <div class="scroll"><table><thead><tr><th>时间</th><th>请求 ID</th><th>媒体类型</th><th>尺寸</th><th>大小</th><th>位置</th><th>操作</th></tr></thead><tbody id="mediaStoredRows"></tbody></table></div></div>
  <div class="panel" style="margin-top:14px"><h3>已转存生成文件</h3><p id="generatedFileSummary" class="muted">从 Worker 识别并归档的 PDF、Office、ZIP、代码和其它允许的文件。</p>
    <div class="scroll"><table><thead><tr><th>时间</th><th>请求 ID</th><th>文件名</th><th>MIME</th><th>大小</th><th>位置</th><th>操作</th></tr></thead><tbody id="generatedFileRows"></tbody></table></div></div>
</section>
<section class="view" id="view-control-admins">
  <div class="panel"><h2>管理员 RBAC</h2><p class="c-note">管理员密码仅在创建时提交；服务端仅保存 PBKDF2 哈希。禁用账户会撤销其现有 Session。权限最终由服务端 RBAC 决定，隐藏按钮不是安全边界。</p>
    <div class="c-form"><label>用户名<input id="cAdminName" autocomplete="off" placeholder="support_agent"></label><label>初始密码<input id="cAdminPassword" type="password" autocomplete="new-password" placeholder="至少 12 位"></label><label>角色<select id="cAdminRole"></select></label><button class="action good" id="cAdminCreate">创建管理员</button><button class="action" id="cAdminReload">刷新</button></div>
    <div id="cAdminStatus" class="muted"></div><div class="scroll"><table class="c-table"><thead><tr><th>用户名</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody id="cAdminRows"></tbody></table></div>
  </div>
  <div class="panel" id="webChatRetentionPanel">
    <h2>Web Chat 会话保留策略</h2>
    <p class="muted">按会话最后一次服务端保存时间计算。设置为 0 表示不自动过期；设置为 1–3650 天后，超期会话会被转换为删除墓碑并释放附件引用。墓碑会持续保留，以阻止长期离线设备重新同步时复活已过期会话。</p>
    <p class="muted">附件二进制文件使用独立的 90 天孤儿文件保留策略；只有不再被任何会话引用的附件才会被清理。策略变更在下次启动或每日维护周期执行，不会立即删除会话内容。</p>
    <div class="c-form">
      <label>会话消息保留天数
        <input id="webChatRetentionDays" type="number" min="0" max="3650" step="1" value="0">
      </label>
      <button class="action good" id="webChatRetentionSave" type="button">保存策略</button>
      <button class="action" id="webChatRetentionReload" type="button">重新读取</button>
    </div>
    <div id="webChatRetentionStatus" class="muted" aria-live="polite">正在读取保留策略…</div>
  </div>
</section>
<section class="view" id="view-client-policy">
  <div class="panel"><h2>客户端动态配置</h2><p class="c-note">注册开关和 Web Chat 开关由服务端强制执行；公告作为纯文本返回，客户端必须使用 textContent 渲染。客户端域名用于用户端开发文档展示的 API Base URL；留空时自动使用当前访问域名，不会自动修改 DNS、Nginx 或 HTTPS 证书。</p>
    <div class="c-form"><label>客户端域名<input id="cClientDomain" type="text" maxlength="255" inputmode="url" autocomplete="url" placeholder="https://chat.example.com"></label></div>
    <div class="c-form"><label>注册策略<select id="cRegistrationMode"><option value="open">开放注册</option><option value="invite_only">邀请注册</option><option value="closed">关闭注册</option></select></label><label><span>Web Chat</span><select id="cWebChatEnabled"><option value="true">启用</option><option value="false">停用</option></select></label><label><span>游客使用</span><select id="cGuestEnabled"><option value="false">禁止游客使用</option><option value="true">允许游客直接使用</option></select></label></div>
    <div class="c-form"><label>Web Chat 统一 API Key（服务端配置）<input id="cClientApiKey" type="password" maxlength="512" autocomplete="new-password" placeholder="输入未绑定用户账户的服务端托管 API Key；留空保持现有配置"></label><span id="cClientApiKeyStatus" class="muted">正在读取密钥状态…</span><small class="muted">保存后此 Key 专用于 Web Chat Mode 1，不再接受普通 /v1 Mode 2 请求。用户在账户设置中创建的 API Key 仍默认使用 Mode 2。</small></div>
    <p class="c-note">所有 Web Chat 用户登录后统一使用此 Key。仅接受已创建、启用且具有 chat / models 权限的托管 API Key；必须为不限 Token 额度。建议同时启用 files 权限以支持图片和文档附件。客户端配置仅保存密钥 ID 引用；API Key 由服务端密钥库管理，不会写入客户端配置或下发给浏览器。留空表示保持现有配置。</p>
    <label class="c-note"><input id="cClientClearApiKey" type="checkbox"> 清除当前统一 API Key（清除后 Web Chat 暂停请求，直到重新配置）</label>
    <label>公告（最多 500 字）<textarea id="cAnnouncement" maxlength="500" style="width:100%;min-height:110px"></textarea></label>
    <div class="c-form"><button class="action good" id="cClientSave">保存配置</button><button class="action" id="cClientReload">重新读取</button><span id="cClientStatus" class="muted"></span></div>
  </div>
</section>
<section class="view" id="view-client-logs">
  <div class="panel">
    <h2>Web Chat 客户端日志</h2>
    <p class="c-note">记录浏览器端会话初始化、模型目录同步、请求生命周期、附件上传、Voice 和异常事件。日志不采集用户提示词、模型回复、Cookie、Authorization、API Key 或文件内容。</p>
    <div class="c-form">
      <label>用户 ID（可选）<input id="webChatClientLogUser" type="text" maxlength="100" placeholder="筛选某个用户"></label>
      <label>按条数查询 / 导出<select id="webChatClientLogLimit"><option value="100">最近 100 条</option><option value="200" selected>最近 200 条</option><option value="500">最近 500 条</option><option value="1000">最近 1,000 条</option><option value="5000">最近 5,000 条</option><option value="20000">最近 20,000 条</option></select></label>
    </div>
    <div class="c-form">
      <label>开始时间<input id="webChatClientLogSince" type="datetime-local"></label>
      <label>结束时间<input id="webChatClientLogUntil" type="datetime-local"></label>
    </div>
    <div class="c-form">
      <button class="action good" id="webChatClientLogLoad" type="button">查询日志</button>
      <button class="action" id="webChatClientLogExportCount" type="button">按条数导出诊断包</button>
      <button class="action" id="webChatClientLogExportRange" type="button">按时间范围导出诊断包</button>
    </div>
    <div id="webChatClientLogStatus" class="muted" aria-live="polite">选择条数或时间范围后查询。</div>
    <div class="scroll" style="margin-top:12px">
      <table class="c-table">
        <thead><tr><th>记录时间</th><th>用户 ID</th><th>事件</th><th>级别</th><th>模型</th><th>阶段</th><th>HTTP</th><th>耗时</th><th>错误 / 详情</th></tr></thead>
        <tbody id="webChatClientLogRows"><tr><td colspan="9">尚未查询</td></tr></tbody>
      </table>
    </div>
  </div>
</section>
<section class="view" id="view-registration-invitations">
  <div class="panel"><h2>邀请注册</h2><p class="c-note">仅在注册策略为 invite_only 时可签发邀请。邀请绑定邮箱、单次使用并有过期时间；原始代码只在创建响应中显示一次，列表和审计不会返回代码。</p>
    <div class="c-form"><label>受邀邮箱<input id="cInviteEmail" type="email" autocomplete="off" placeholder="user@example.com"></label><label>有效期<select id="cInviteTtl"><option value="86400">24 小时</option><option value="604800" selected>7 天</option><option value="2592000">30 天</option></select></label><button class="action good" id="cInviteCreate">生成邀请代码</button><button class="action" id="cInviteReload">刷新列表</button></div>
    <div id="cInviteStatus" class="muted"></div>
    <div id="cInviteCodePanel" class="c-note hidden"><strong>新邀请代码（仅显示本次）：</strong><code id="cInviteCode"></code><button class="action" id="cInviteCopy">复制代码</button></div>
    <div class="scroll"><table class="c-table"><thead><tr><th>邮箱</th><th>状态</th><th>创建者</th><th>创建时间</th><th>过期时间</th><th>操作</th></tr></thead><tbody id="cInviteRows"></tbody></table></div>
  </div>
</section>
<section class="view" id="view-subscriptions">
  <div class="panel"><h2>订阅套餐目录</h2><p class="c-note">订阅状态由独立 UserSubscriptionStore 管理，不从钱包余额、充值订单或模型价格推断。套餐权限通过 subscription_plan 模型策略配置。当前只提供管理员立即分配/取消，不代表已实现自动续费、退款或支付回调激活。</p>
    <div class="c-form"><label>套餐 ID<input id="cPlanId" placeholder="pro"></label><label>显示名称<input id="cPlanName" placeholder="Pro"></label><label>状态<select id="cPlanEnabled"><option value="true">启用</option><option value="false">停用</option></select></label><button class="action good" id="cPlanSave">保存套餐</button><button class="action" id="cPlanReload">刷新套餐</button><span id="cPlanStatus" class="muted"></span></div>
    <div class="scroll"><table class="c-table"><thead><tr><th>套餐 ID</th><th>名称</th><th>状态</th><th>更新时间</th></tr></thead><tbody id="cPlanRows"></tbody></table></div>
  </div>
  <div class="panel" style="margin-top:14px"><h2>用户订阅</h2>
    <div class="c-form"><label>User ID<input id="cSubUserId" placeholder="usr_..."></label><label>套餐<select id="cSubPlan"></select></label><label>到期时间（可选）<input id="cSubExpiresAt" type="datetime-local"></label><button class="action good" id="cSubAssign">立即分配</button><button class="action" id="cSubLoad">读取订阅</button><button class="action danger" id="cSubCancel">取消当前订阅</button></div>
    <div id="cSubStatus" class="muted"></div><div id="cSubCurrent" class="c-note">尚未读取用户订阅。</div>
    <div class="scroll"><table class="c-table"><thead><tr><th>Subscription ID</th><th>Plan</th><th>状态</th><th>开始时间</th><th>到期时间</th><th>操作人</th></tr></thead><tbody id="cSubHistory"></tbody></table></div>
  </div>
</section>
<section class="view" id="view-model-entitlements">
  <div class="panel"><h2>模型权限策略</h2><p class="c-note">Allowlist 在 global / tenant / tenant role / user role / subscription plan / user / API Key 之间取交集；任意 Deny 优先。默认别名 default、chatgpt-web、auto 在存在策略时会拒绝放行。这里只管理权限，不决定 Worker 实际可用模型，也不伪造 served-model 证据。</p>
    <div class="c-form"><label>主体类型<select id="cEntSubjectType"><option value="global">全局</option><option value="tenant">租户</option><option value="tenant_role">租户角色</option><option value="user_role">用户系统角色</option><option value="subscription_plan">订阅套餐</option><option value="user">用户</option><option value="key">API Key</option></select></label><label>主体 ID<input id="cEntSubjectId" placeholder="global 使用 default"></label><label>策略效果<select id="cEntEffect"><option value="allow">Allowlist</option><option value="deny">Denylist</option></select></label><label>模型 ID（逗号 / 换行分隔）<textarea id="cEntModels" placeholder="gpt-5.5&#10;gpt-5.6-sol"></textarea></label><button class="action good" id="cEntSave">保存策略</button><button class="action" id="cEntReload">刷新</button></div>
    <div id="cEntStatus" class="muted"></div><div class="scroll"><table class="c-table"><thead><tr><th>主体</th><th>效果</th><th>模型</th><th>状态</th><th>更新时间</th><th>操作</th></tr></thead><tbody id="cEntRows"></tbody></table></div>
  </div>
</section>
<section class="view" id="view-plugins">
  <div class="plugin-workspace">
    <header class="plugin-hero">
      <div>
        <span class="plugin-eyebrow">WEB CHAT INTEGRATIONS · OAUTH</span>
        <h2>插件管理</h2>
        <p>为 Web Chat 配置第三方 OAuth 应用。用户使用自己的账户授权，凭据按用户隔离保存。</p>
      </div>
      <button class="action plugin-refresh" id="cPluginReload" type="button">↻ 刷新配置</button>
    </header>

    <div class="plugin-callout" role="note">
      <span class="plugin-callout-icon" aria-hidden="true">i</span>
      <div>
        <strong>配置前先确认 Web Chat 客户端域名</strong>
        <p>OAuth 回调地址由「Web 用户端 → 客户端配置」中的客户端域名自动生成，必须与第三方平台登记的地址完全一致。请使用用户实际访问的 HTTPS 域名，不要填写管理后台的 API 域名。</p>
        <a href="#client-policy">前往客户端配置 →</a>
      </div>
    </div>

    <div class="plugin-provider-grid">
      <article class="plugin-provider-card" aria-labelledby="pluginGithubTitle">
        <header class="plugin-provider-head">
          <div class="plugin-provider-mark plugin-github-mark" aria-hidden="true">GH</div>
          <div class="plugin-provider-title">
            <div class="plugin-provider-title-row">
              <h3 id="pluginGithubTitle">GitHub</h3>
              <span id="cPluginGithubStatus" class="plugin-provider-status muted" role="status" aria-live="polite">正在读取配置…</span>
            </div>
            <p>连接 GitHub 账户，供 Web Chat / Dot 读取仓库、修改代码、创建分支与 PR，并检查 Actions。</p>
          </div>
        </header>
        <div class="plugin-provider-content">
          <div class="plugin-field-grid">
            <label class="plugin-field">
              <span>OAuth Client ID</span>
              <input id="cPluginGithubClientId" maxlength="256" autocomplete="off" placeholder="粘贴 GitHub OAuth App Client ID">
              <small>在 GitHub Developer settings 创建 OAuth App 后获得。</small>
            </label>
            <label class="plugin-field">
              <span>OAuth Client Secret</span>
              <input id="cPluginGithubClientSecret" type="password" maxlength="2048" autocomplete="new-password" placeholder="粘贴 Client Secret">
              <small>保存后加密存储且不回显；不更换 Client ID 时可留空保留原 Secret。</small>
            </label>
          </div>
          <div class="plugin-option-list">
            <label class="plugin-option">
              <input id="cPluginGithubEnabled" type="checkbox">
              <span><strong>启用 GitHub 插件</strong><small>启用后，符合权限的 Web Chat 用户可以发起 GitHub OAuth 授权。</small></span>
            </label>
            <label class="plugin-option plugin-option-warning">
              <input id="cPluginGithubPrivateRepos" type="checkbox">
              <span><strong>允许访问私有仓库</strong><small>会申请 GitHub <code>repo</code> scope，可读写用户本身具有 push 权限的私有仓库。权限范围较宽；默认关闭。公开仓库写入由用户在 Web Chat 中单独授权 <code>public_repo</code>；该授权可发现其可访问的公开协作/组织仓库，但不会扩大到私有仓库。</small></span>
            </label>
          </div>
          <div class="plugin-callback-box">
            <div class="plugin-callback-label">GitHub OAuth Callback URL</div>
            <code id="cPluginGithubRedirect" class="plugin-callback-url">正在读取回调地址…</code>
            <div class="plugin-callback-actions">
              <button class="action plugin-copy-button" data-plugin-copy="github" type="button">复制回调地址</button>
              <span id="cPluginGithubCopyStatus" class="plugin-copy-status" aria-live="polite"></span>
            </div>
          </div>
          <footer class="plugin-provider-footer">
            <button class="action good plugin-save-button" id="cPluginGithubSave" type="button">保存 GitHub 配置</button>
            <span>修改 Client ID 时，必须同时填写新 Secret。</span>
          </footer>
        </div>
      </article>

      <article class="plugin-provider-card" aria-labelledby="pluginGmailTitle">
        <header class="plugin-provider-head">
          <div class="plugin-provider-mark plugin-google-mark" aria-hidden="true">G</div>
          <div class="plugin-provider-title">
            <div class="plugin-provider-title-row">
              <h3 id="pluginGmailTitle">Gmail</h3>
              <span id="cPluginGmailStatus" class="plugin-provider-status muted" role="status" aria-live="polite">正在读取配置…</span>
            </div>
            <p>连接 Google 账户，供 Web Chat / Dot 搜索邮件并读取邮件摘要。</p>
          </div>
        </header>
        <div class="plugin-provider-content">
          <div class="plugin-field-grid">
            <label class="plugin-field">
              <span>Google OAuth Client ID</span>
              <input id="cPluginGmailClientId" maxlength="256" autocomplete="off" placeholder="粘贴 Google OAuth Client ID">
              <small>在 Google Cloud → Google Auth Platform → Clients 创建 Web application。</small>
            </label>
            <label class="plugin-field">
              <span>Google OAuth Client Secret</span>
              <input id="cPluginGmailClientSecret" type="password" maxlength="2048" autocomplete="new-password" placeholder="粘贴 Client Secret">
              <small>仅服务端用于交换授权码；保存后加密存储且不回显。</small>
            </label>
          </div>
          <div class="plugin-option-list">
            <label class="plugin-option">
              <input id="cPluginGmailEnabled" type="checkbox">
              <span><strong>启用 Gmail 插件</strong><small>启用后，符合权限的 Web Chat 用户可以连接自己的 Google 账户。</small></span>
            </label>
          </div>
          <div class="plugin-scope-note">
            <strong>固定授权范围：Gmail 只读</strong>
            <span><code>gmail.readonly</code> · 可搜索和查看邮件，不提供发送、删除或修改邮件的能力。</span>
          </div>
          <div class="plugin-callback-box">
            <div class="plugin-callback-label">Google OAuth Callback URL</div>
            <code id="cPluginGmailRedirect" class="plugin-callback-url">正在读取回调地址…</code>
            <div class="plugin-callback-actions">
              <button class="action plugin-copy-button" data-plugin-copy="gmail" type="button">复制回调地址</button>
              <span id="cPluginGmailCopyStatus" class="plugin-copy-status" aria-live="polite"></span>
            </div>
          </div>
          <footer class="plugin-provider-footer">
            <button class="action good plugin-save-button" id="cPluginGmailSave" type="button">保存 Gmail 配置</button>
            <span>Google OAuth 同意屏幕需完成配置。</span>
          </footer>
        </div>
      </article>
    </div>

    <div class="plugin-bottom-status">
      <span class="plugin-bottom-status-label">配置状态</span>
      <span id="cPluginStatus" class="muted" role="status" aria-live="polite">等待读取插件配置…</span>
    </div>

    <section class="plugin-guide" aria-labelledby="pluginGuideTitle">
      <div class="plugin-guide-heading">
        <div><span class="plugin-eyebrow">QUICK START</span><h3 id="pluginGuideTitle">配置指南</h3><p>按顺序完成一次配置，之后用户就可以在 Web Chat 中自行授权。</p></div>
        <span class="plugin-guide-count">4 个步骤</span>
      </div>
      <div class="plugin-guide-grid">
        <article class="plugin-guide-step">
          <span class="plugin-step-number">01</span>
          <h4>确认客户端域名</h4>
          <p>进入「Web 用户端 → 客户端配置」，将客户端域名设置为用户实际打开 Web Chat 的 HTTPS 地址。你截图中的回调域名是 <code>https://chat.numbot.cn</code>；管理 API 的 <code>api.numbot.cn</code> 不应替代它。</p>
          <a href="#client-policy">打开客户端配置 →</a>
        </article>
        <article class="plugin-guide-step">
          <span class="plugin-step-number">02</span>
          <h4>创建 GitHub OAuth App</h4>
          <ol>
            <li>GitHub → Settings → Developer settings → OAuth Apps → New OAuth App。</li>
            <li>Homepage URL 填写 Web Chat 的 HTTPS 首页地址。</li>
            <li>Authorization callback URL 填写上方 GitHub 卡片显示的完整地址。</li>
            <li>创建后复制 Client ID，并生成 Client Secret。</li>
          </ol>
          <a href="https://docs.github.com/zh/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app" target="_blank" rel="noopener noreferrer">GitHub 官方创建指南 ↗</a>
        </article>
        <article class="plugin-guide-step">
          <span class="plugin-step-number">03</span>
          <h4>创建 Google OAuth 客户端</h4>
          <ol>
            <li>在 Google Cloud 项目中启用 Gmail API。</li>
            <li>完成 Google Auth Platform 的 Branding / Audience / Data Access 同意屏幕设置。</li>
            <li>进入 Clients → Create Client，类型选择 Web application。</li>
            <li>Authorized redirect URIs 填写上方 Gmail 卡片显示的完整地址。</li>
            <li>创建后复制 Client ID 和 Client Secret。</li>
          </ol>
          <a href="https://developers.google.com/workspace/gmail/api/auth/web-server" target="_blank" rel="noopener noreferrer">Google Gmail OAuth 官方指南 ↗</a>
        </article>
        <article class="plugin-guide-step">
          <span class="plugin-step-number">04</span>
          <h4>保存并完成用户授权</h4>
          <ol>
            <li>把对应 Client ID / Client Secret 填入上方卡片。</li>
            <li>勾选「启用插件」，点击对应的保存按钮。</li>
            <li>刷新配置，确认状态显示「已配置并启用」。</li>
            <li>用户进入 Web Chat 的插件连接入口，选择 GitHub 或 Gmail 并登录授权。</li>
          </ol>
          <p class="plugin-guide-tip">Client Secret 不会显示在页面或返回浏览器。请妥善保管，不要发给用户或提交到 Git 仓库。</p>
        </article>
      </div>
      <div class="plugin-guide-footnote">
        <strong>重要提醒</strong>
        <span>Google OAuth 测试阶段可先将用户类型设为 External / Testing，并把需要测试的 Google 账号加入 Test users。正式向所有用户开放时，Gmail 只读权限可能需要按 Google 的要求完成 OAuth 应用验证。GitHub 私有仓库选项会申请较宽的 <code>repo</code> scope，建议默认关闭。</span>
      </div>
    </section>
  </div>
</section>
<section class="view" id="view-api-keys">
  <div class="panel"><h2>API Key 管理</h2><p class="c-note">API Key Admin 可创建、调整额度、停用或撤销 Key。完整 Token 只在创建时显示一次；本页不提供历史密钥读取接口。</p>
    <div class="c-form"><label>名称<input id="cKeyName" placeholder="integration-prod"></label><label>有效天数<input id="cKeyExpiry" type="number" min="1" max="3650" placeholder="留空不过期"></label><label>Token 额度<input id="cKeyQuota" type="number" min="0" placeholder="留空不限"></label><button class="action good" id="cKeyCreate">创建 Key</button><button class="action" id="cKeyReload">刷新</button></div>
    <div id="cKeySecret" class="secret hidden" style="margin:10px 0;white-space:pre-wrap;word-break:break-all"></div><div id="cKeyStatus" class="muted"></div>
    <div class="scroll"><table class="c-table"><thead><tr><th>Key ID</th><th>名称</th><th>状态</th><th>Token 使用</th><th>额度</th><th>操作</th></tr></thead><tbody id="cKeyRows"></tbody></table></div>
  </div>
</section>
<section class="view" id="view-quota-ledger">
  <div class="panel"><h2>API Key 配额预留流水</h2><p class="c-note">这里只显示尚未完成的 token 预留和与 ApiKeyStore 完成用量账本的恢复状态。它不是钱包余额、已完成 usage 或退款账本；当前运行时接入状态会由服务端明确显示。</p>
    <div class="c-form"><label>状态筛选<select id="cQuotaState"><option value="">全部</option><option value="reserved">reserved</option><option value="committing">committing</option><option value="settled">settled</option><option value="released">released</option><option value="expired">expired</option></select></label><label>API Key ID<input id="cQuotaKeyId" placeholder="可选"></label><button class="action" id="cQuotaReload">刷新</button><button class="action good" id="cQuotaReconcile">恢复未完成结算</button></div>
    <div id="cQuotaStatus" class="muted"></div><div class="scroll"><table class="c-table"><thead><tr><th>Request ID</th><th>API Key ID</th><th>预留 Token</th><th>实际 Token</th><th>状态</th><th>创建时间</th><th>过期时间</th></tr></thead><tbody id="cQuotaRows"></tbody></table></div>
  </div>
</section>
<section class="view doc" id="view-docs"><div class="panel"><h1>开发文档</h1><p>Base URL：<code id="baseUrl"></code>。业务 Key 支持文本、视觉/文件理解和图片生成；Chrome 必须打开且扩展在线，当前版本不再依赖 Windows 桌面客户端。</p><h2>文本 / 视觉 / 文件理解</h2><div class="codebox" id="docChat"></div><p>先通过 <code>POST /v1/files</code> 上传 base64 文件，再把返回的 <code>file_id</code> 放入 <code>attachments</code>。图片也支持 OpenAI 风格 <code>image_url</code> 的 base64 data URL。</p><h2>上传文件</h2><div class="codebox" id="docFile"></div><h2>图片生成</h2><div class="codebox" id="docImage"></div><p><code>gpt-image</code> 会路由到 <code>https://chatgpt.com/images/</code>。参考图使用同一个 <code>attachments</code> 字段。当前 <code>n</code> 固定为 1，推荐 <code>response_format=b64_json</code>。</p><h2>状态码</h2><ul><li>401：Key 无效/过期/停用。</li><li>409：扩展忙或多个扩展未指定 client_id。</li><li>503：Chrome 扩展离线。当前不会再尝试唤醒桌面客户端。</li><li>504：等待 ChatGPT/Images 超时。</li></ul><p><a href="/docs" target="_blank" style="color:var(--accent)">打开 FastAPI OpenAPI</a></p></div></section>
<section class="view" id="view-playground"><div class="panel"><h2>自动测试场</h2><div class="muted">执行标准化用例并生成质量报告。测试 Key 支持选择现有业务 Key 或手动粘贴；手动粘贴优先，未指定时默认使用管理员 CHAT2API_API_KEY。</div><div class="labConfig" style="margin-top:14px"><div><label>测试类型</label><select id="testType"><option value="text">文本</option><option value="vision">视觉理解</option><option value="file">文件理解</option><option value="image_generation">图片生成</option><option value="voice_generation">语音生成</option><option value="voice_call">语音通话</option><option value="all">全部测试</option></select></div><div><label>文本/理解模型</label><select id="testModel"><option value="default">默认（页面当前模型）</option></select></div><div><label>测试 API Key</label><div class="testKeyBox"><select id="testKeySelect"><option value="master">管理员 CHAT2API_API_KEY（默认）</option></select><input id="testKeyInput" type="password" autocomplete="off" placeholder="粘贴 API Key（可选，优先使用）"><div class="testKeyHint">留空时使用左侧选择项；默认选择管理员主 Key。完整 Key 不写入测试报告。</div></div></div><div><label>测试附件（可多选：图片 / PDF / 文档等）</label><input id="testFiles" type="file" multiple></div><button class="action good" id="startTest">开始测试</button></div><div class="testStatus"><div class="card"><div class="muted">当前状态</div><div class="n" id="testState">待命</div></div><div class="card"><div class="muted">通过</div><div class="n" id="testPass">0</div></div><div class="card"><div class="muted">警告</div><div class="n" id="testWarn">0</div></div><div class="card"><div class="muted">失败</div><div class="n" id="testFail">0</div></div></div><div class="panel"><h3>实时监测</h3><div class="timeline" id="timeline"><div class="muted">尚未开始测试。</div></div></div></div><div class="panel" style="margin-top:14px"><h3>测试记录</h3><div class="scroll"><table><thead><tr><th>时间</th><th>类型</th><th>状态</th><th>模型</th><th>测试 Key</th><th>耗时</th><th>摘要</th></tr></thead><tbody id="testHistory"></tbody></table></div></div></section>
<div class="footer">Token 为 chat2api 本地估算，不是 ChatGPT 官方 usage。语音能力在本版测试场中会标记为未实现/跳过，不伪装为通过。</div></div></main></div>

<dialog id="adminSessionLoginDialog" class="authDialog" aria-labelledby="adminSessionLoginTitle">
  <div class="dialogHead"><b id="adminSessionLoginTitle">管理员登录</b><button class="action" id="adminSessionLoginClose" type="button">关闭</button></div>
  <div class="dialogBody">
    <label>管理员用户名<input id="adminSessionUser" autocomplete="username" value="admin"></label>
    <label>管理员密码<input id="adminSessionPassword" type="password" autocomplete="current-password"></label>
    <div id="adminSessionLoginError" class="bad" role="status" aria-live="polite"></div>
  </div>
  <div class="dialogFoot"><button class="action" id="adminSessionLoginCancel" type="button">取消</button><button class="action good" id="adminSessionLogin" type="button">登录</button></div>
</dialog>

<script src="/assets/chat2api-control-plane-admin-v1.js" defer></script>
<script src="/assets/chat2api-admin-web-chat-client-logs-v1.js" defer></script>
<script>
// Bind the login dialog before the deferred console and optional modules load.
// Only the latest read may supply the initial session to the RBAC controller.
(() => {
  const byId = id => document.getElementById(id);
  const dialog = byId("adminSessionLoginDialog");
  const submit = byId("adminSessionLogin");
  const errorBox = byId("adminSessionLoginError");
  const state = byId("adminSessionState");
  let pending, publish, latest, generation = 0;

  async function request(path, credentials) {
    const controller=new AbortController();
    pending = controller;
    const timeout=window.setTimeout(()=>controller.abort(),10000);
    const stage = credentials ? "登录" : "会话检查";
    const started = performance.now();
    try {
      const response = await fetch(path, {
        credentials:"same-origin", cache:"no-store", signal:controller.signal,
        ...(credentials ? {method:"POST", headers:{"Content-Type":"application/json"},
                            body:JSON.stringify(credentials)} : {})
      });
      const body = await response.text();
      let data;
      try { data = JSON.parse(body); } catch (_) {}
      if (!response.ok) {
        const detail = typeof data?.detail === "string" ? data.detail : response.statusText;
        const error = new Error(stage + "失败（HTTP " + response.status + "）" + detail);
        error.httpStatus = response.status;
        throw error;
      }
      if (!data || (credentials ? data.ok !== true : typeof data.authenticated !== "boolean")) {
        throw new Error(stage + "响应无效，请检查服务端或反向代理");
      }
      return data;
    } catch (error) {
      if (error.name === "AbortError") {
        throw new Error(credentials ? "登录超时，请重试" : "会话检查超时，请重试登录");
      }
      throw error;
    } finally {
      window.clearTimeout(timeout);
      if (pending === controller) pending = null;
      performance.measure(credentials ? "admin-login" : "admin-session", {start: started});
    }
  }

  async function readSession(expectedGeneration) {
    try {
      return await request("/api/admin/auth/session");
    } catch (error) {
      // Only retry the read-only session confirmation once during a brief
      // reverse-proxy/service transition. Never replay credential submission,
      // retry 401/403, or let an obsolete startup read replace a newer login.
      if (generation !== expectedGeneration || ![502, 503, 504].includes(error.httpStatus)) throw error;
      await new Promise(resolve => window.setTimeout(resolve, 300));
      if (generation !== expectedGeneration) throw error;
      return request("/api/admin/auth/session");
    }
  }

  function deliver(session, error) {
    latest = {session, error};
    if (publish) publish(latest);
    else state.textContent = error?.message || (session.authenticated ? "会话已确认，正在加载控制台" : "未登录");
  }
  window.chat2apiAdminStartup = {
    subscribe(handler) {
      publish = handler;
      if (latest) handler(latest);
    }
  };
  document.querySelectorAll(".nav button").forEach(button => button.disabled = true);
  try { sessionStorage.removeItem('chat2api_admin_key'); } catch (_) {}
  byId("adminSessionOpenLogin").onclick = () => {
    if (!submit.disabled) errorBox.textContent = "";
    if (!dialog.open) dialog.showModal();
    byId("adminSessionUser").focus();
  };
  byId("adminSessionLoginClose").onclick = byId("adminSessionLoginCancel").onclick = () => dialog.close();
  byId("adminSessionPassword").onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); submit.click(); }
  };
  submit.onclick = async () => {
    if (submit.disabled) return;
    const username = byId("adminSessionUser").value.trim();
    const password = byId("adminSessionPassword").value;
    if (!username || !password) { errorBox.textContent = "请输入管理员用户名和密码"; return; }
    submit.disabled = true;
    submit.textContent = "登录中…";
    errorBox.textContent = "";
    generation++;
    latest = null;
    pending?.abort();
    try {
      const login = await request("/api/admin/auth/login", {username, password});
      byId("adminSessionPassword").value = "";
      submit.textContent = "确认会话…";
      const session = await readSession(generation);
      if (!session.authenticated || !session.role || !login.username || session.username !== login.username) {
        throw new Error("登录后未确认当前账号的会话，请检查浏览器 Cookie 和反向代理配置");
      }
      deliver(session);
      dialog.close();
    } catch (error) {
      errorBox.textContent = error.message;
      deliver(null, error);
    } finally {
      submit.disabled = false;
      submit.textContent = "登录";
    }
  };
  readSession(generation).then(
    session => { if (!generation) deliver(session); },
    error => { if (!generation) deliver(null, error); }
  );
  window.addEventListener("load", () => {
    if (!publish) byId("status").textContent = "控制台组件加载失败，请刷新页面重试";
  }, {once:true});
})();
const INITIAL_VIEW='__INITIAL_VIEW__';
const $=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtMs=v=>v==null?'-':(Number(v)<1000?Math.round(v)+' ms':(Number(v)/1000).toFixed(1)+' s');
const fmtTime=v=>v?String(v).replace('T',' ').slice(0,19):'-';
let overview=null;
let overviewLoad=0;
let overviewSession=JSON.stringify([false,"",""]);
window.addEventListener('chat2api-admin-session-changed',event=>{
  const session=event.detail||{};
  const next=JSON.stringify([Boolean(session.authenticated),session.username||"",session.role||""]);
  if(next===overviewSession)return;
  overviewSession=next;
  overviewLoad++;
  overview=null;
  for(const id of ['sExt','sReq','sSuccess','sFirst','sToken','extBody','modelBody','recentBody']){
    const node=$(id);if(node)node.textContent='';
  }
});
let testKeyCatalog=[];
let activeTestReport=null;
function key(){return sessionStorage.getItem('chat2api_admin_key')||''}
function headers(k=key()){return{Authorization:'Bearer '+k}}
async function api(path,opt={}){const h={...headers(opt.key||key()),...(opt.headers||{})};if(opt.body!==undefined)h['Content-Type']='application/json';const r=await fetch(path,{method:opt.method||'GET',headers:h,body:opt.body===undefined?undefined:JSON.stringify(opt.body),cache:'no-store',keepalive:opt.keepalive===true,signal:opt.signal});const t=await r.text();let d={};try{d=t?JSON.parse(t):{}}catch(_){d={detail:t}}if(!r.ok)throw new Error(d.detail||`${r.status} ${t}`);return d}
function pill(v){const c=v==='completed'||v==='passed'||v==='online'?'ok':v==='warning'||v==='skipped'||v==='busy'?'warn':'bad';return`<span class="pill ${c}">${esc(v)}</span>`}
function status(t,c='muted'){$('status').className=c;$('status').textContent=t}
const titles={overview:'概览',keys:'API Key',requests:'请求记录','media-storage':'转存管理',docs:'开发文档',playground:'测试场','control-admins':'管理员 RBAC','client-policy':'客户端配置','client-logs':'客户端日志','registration-invitations':'邀请注册',subscriptions:'订阅套餐','model-entitlements':'模型权限',plugins:'插件管理','quota-ledger':'额度预留','api-keys':'API Key 管理'};
function show(v){document.querySelectorAll('.view').forEach(x=>x.classList.remove('active'));document.querySelectorAll('.nav button').forEach(x=>x.classList.toggle('active',x.dataset.view===v));$('view-'+v)?.classList.add('active');$('pageTitle').textContent=titles[v]||v;location.hash=v;if(v==='overview')loadOverview();if(v==='keys')loadKeys();if(v==='requests')loadRequests();if(v==='media-storage')loadMediaStorage();if(v==='control-admins')loadWebChatRetention();if(v==='client-logs')window.Chat2APIWebChatClientLogsV1?.load();if(v==='docs')renderDocs();if(v==='playground'){loadOverview().then(loadTests)}}
document.querySelectorAll('.nav button').forEach(b=>b.onclick=()=>show(b.dataset.view));
async function loadOverview(){const seq=++overviewLoad;const authKey=key();if(!authKey){status('请输入管理员主密钥');return}status('正在加载概览…');try{const next=await api('/api/admin/overview?view=dashboard');if(seq!==overviewLoad||authKey!==key())return;overview=next;status(`已连接 · v${overview.version}`,'ok');const s=overview.telemetry||{};$('sExt').textContent=overview.health?.online_extensions??0;$('sReq').textContent=s.retained_requests??0;$('sSuccess').textContent=(s.success_rate??100)+'%';$('sFirst').textContent=fmtMs(s.avg_first_token_ms);$('sToken').textContent=s.estimated_total_tokens??0;$('extBody').innerHTML=(overview.clients||[]).map(c=>`<tr><td><code>${esc(c.client_id)}</code></td><td>${esc(c.name)}</td><td>${pill(c.online?(c.busy?'busy':'online'):'offline')}</td><td>${esc(c.version)}</td><td>${esc((c.metadata?.capabilities||[]).join(', '))}</td></tr>`).join('')||'<tr><td colspan="5">暂无扩展</td></tr>';$('modelBody').innerHTML=(overview.models||[]).map(m=>`<tr><td><code>${esc(m.id)}</code></td><td>${esc((m.capabilities||[]).join(', '))}</td></tr>`).join('');$('recentBody').innerHTML=(overview.recent_requests||[]).map(r=>`<tr><td>${fmtTime(r.recorded_at)}</td><td>${esc(r.request_type||'text')}</td><td>${pill(r.status)}</td><td>${esc(r.api_key_name||'-')}</td><td><code>${esc(r.requested_model||'-')}</code></td><td>${fmtMs(r.timings?.first_token_ms)}</td><td>${fmtMs(r.timings?.total_ms)}</td><td>${esc(r.usage?.total_tokens??0)}</td></tr>`).join('');fillModels();return overview}catch(e){if(seq===overviewLoad&&authKey===key())status((overview?'概览刷新失败，显示上次数据：':'连接失败：')+e.message,'bad')}}
// Test only concrete models discovered AND validated on an online Worker.
// Preserve the operator selection across live catalog refreshes.
function fillModels(rows=overview?.models||[]){
  if(globalThis.__CHAT2API_TEXT_MODEL_MANAGEMENT_V146__)return;
  const picker=$('testModel');if(!picker)return;
  const previous=picker.value;
  const choices=(Array.isArray(rows)?rows:[]).filter(row=>
    row&&row.validated===true&&Array.isArray(row.clients)&&row.clients.length>0&&
    (row.capabilities||[]).includes('text')&&
    /^gpt-[a-z0-9.]+(?:-[a-z0-9.]+)*$|^o[0-9]+(?:-[a-z0-9]+)*$/i.test(String(row.id||''))
  );
  const byId=new Map(choices.map(row=>[String(row.id),row]));
  picker.disabled=false;
  picker.innerHTML='<option value="default">默认（页面当前模型）</option>' +
    [...byId.values()].map(row=>
      `<option value="${esc(row.id)}">${esc(row.id)} · ${esc((row.clients||[]).length)} Worker</option>`
    ).join('');
  picker.value=previous === "default" || byId.has(previous) ? previous : "default";
}
let testModelRefreshBusy=false;
async function refreshTestModels(){
  if(globalThis.__CHAT2API_TEXT_MODEL_MANAGEMENT_V146__)return;
  if(!key()||testModelRefreshBusy)return;
  testModelRefreshBusy=true;
  try{const catalog=await api('/v1/models');fillModels(catalog.data||[])}
  catch(error){console.warn('Worker model catalog refresh failed',error)}
  finally{testModelRefreshBusy=false}
}
$('testModel')?.addEventListener('focus',()=>refreshTestModels());
setInterval(()=>{if(!document.hidden&&key()&&document.getElementById('view-playground')?.classList.contains('active'))refreshTestModels()},15000);
async function loadKeys(){if(!key())return;try{const d=await api('/api/admin/keys');$('keysBody').innerHTML=(d.data||[]).map(k=>{let actions=k.managed&&!k.revoked_at?`<div class="rowactions">${k.secret_recoverable?`<button class="action" data-key-action="copy" data-key-id="${esc(k.key_id)}">复制 Key</button>`:''}<button class="action" data-key-action="toggle" data-key-id="${esc(k.key_id)}" data-enabled="${!k.enabled}">${k.enabled?'停用':'启用'}</button><button class="action danger" data-key-action="revoke" data-key-id="${esc(k.key_id)}">撤销</button></div>`:'<span class="muted">.env 管理</span>';return`<tr><td>${esc(k.name)}</td><td><code>${esc(k.prefix)}</code></td><td>${pill(k.revoked_at?'revoked':k.expired?'expired':k.enabled?'online':'disabled')}</td><td>${esc((k.scopes||[]).join(', '))}</td><td>${fmtTime(k.last_used_at)}</td><td>${k.request_count??0} / ${k.estimated_tokens??0}</td><td>${k.token_quota==null?'不限':`${k.tokens_used??0} / ${k.token_quota}`}</td><td>${actions}</td></tr>`}).join('')}catch(e){status(e.message,'bad')}}
$('createKey').onclick=async()=>{try{const name=$('keyName').value.trim();if(!name)throw new Error('请输入名称');const days=Number($('keyDays').value||0);const d=await api('/api/admin/keys',{method:'POST',body:{name,expires_in_days:days||null,token_quota:$('keyQuota').value.trim()===''?null:Number($('keyQuota').value)}});$('newToken').textContent=d.token;$('newSecret').classList.remove('hidden');await loadKeys()}catch(e){status(e.message,'bad')}};
$('copyNew').onclick=()=>navigator.clipboard.writeText($('newToken').textContent||'');
async function copyKey(id){try{const d=await api(`/api/admin/keys/${encodeURIComponent(id)}/secret`);await navigator.clipboard.writeText(d.token);status('API Key 已复制','ok')}catch(e){status(e.message,'bad')}}
async function toggleKey(id,enabled){try{await api(`/api/admin/keys/${encodeURIComponent(id)}`,{method:'PATCH',body:{enabled}});loadKeys()}catch(e){status(e.message,'bad')}}
async function revokeKey(id){if(!confirm('确定永久撤销？'))return;try{await api(`/api/admin/keys/${encodeURIComponent(id)}`,{method:'DELETE'});loadKeys()}catch(e){status(e.message,'bad')}}
window.copyKey=copyKey;window.toggleKey=toggleKey;window.revokeKey=revokeKey;
$('keysBody')?.addEventListener('click',event=>{
 const button=event.target?.closest?.('[data-key-action]');
 if(!button||!event.currentTarget.contains(button))return;
 const id=button.dataset.keyId||'';
 if(button.dataset.keyAction==='copy')void copyKey(id);
 else if(button.dataset.keyAction==='toggle')void toggleKey(id,button.dataset.enabled==='true');
 else if(button.dataset.keyAction==='revoke')void revokeKey(id);
});
async function loadRequests(){if(!key())return;try{const p=new URLSearchParams({limit:'100'});if($('rqSearch').value.trim())p.set('q',$('rqSearch').value.trim());if($('rqStatus').value)p.set('status',$('rqStatus').value);if($('rqModel').value.trim())p.set('model',$('rqModel').value.trim());const d=await api('/api/admin/requests?'+p);$('rqBody').innerHTML=(d.data||[]).map(r=>`<tr class="clickable" data-request-id="${esc(r.request_id)}"><td>${fmtTime(r.recorded_at)}</td><td>${esc(r.request_type||'text')}</td><td>${pill(r.status)}</td><td>${esc(r.api_key_name||'-')}</td><td><code>${esc(r.requested_model)}</code></td><td>${r.attachments_count??0}</td><td>${fmtMs(r.timings?.first_token_ms)}</td><td>${fmtMs(r.timings?.total_ms)}</td><td>${r.usage?.total_tokens??0}</td></tr>`).join('')}catch(e){status(e.message,'bad')}}
$('rqGo').onclick=loadRequests;
async function requestDetail(id){try{const d=await api('/api/admin/requests/'+encodeURIComponent(id));$('rqDetail').innerHTML=`<b>${esc(d.request_id)}</b><pre>${esc(JSON.stringify(d,null,2))}</pre>`}catch(e){status(e.message,'bad')}}
window.requestDetail=requestDetail;
$('rqBody')?.addEventListener('click',event=>{
 const row=event.target?.closest?.('tr[data-request-id]');
 if(!row||!event.currentTarget.contains(row))return;
 void requestDetail(row.dataset.requestId||'');
});
function renderDocs(){const b=location.origin;$('baseUrl').textContent=b+'/v1';$('docChat').textContent=`POST ${b}/v1/chat/completions\nAuthorization: Bearer YOUR_API_KEY\n\n{\n  "model":"default",\n  "messages":[{"role":"user","content":"请分析附件"}],\n  "attachments":[{"file_id":"file_xxx"}],\n  "stream":true\n}`;$('docFile').textContent=`POST ${b}/v1/files\n{\n  "filename":"photo.png",\n  "mime_type":"image/png",\n  "data_base64":"iVBOR...",\n  "purpose":"vision"\n}`;$('docImage').textContent=`POST ${b}/v1/images/generations\n{\n  "model":"gpt-image",\n  "prompt":"画一只在月光下的狐狸",\n  "response_format":"b64_json",\n  "attachments":[{"file_id":"file_optional_reference"}]\n}`}
function fileToBase64(file){return new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(String(r.result).split(',')[1]||'');r.onerror=reject;r.readAsDataURL(file)})}
async function loadTestKeys(){const current=$('testKeySelect').value||'master';const d=await api('/api/admin/keys');testKeyCatalog=d.data||[];const options=['<option value="master">管理员 CHAT2API_API_KEY（默认）</option>'];for(const item of testKeyCatalog){if(!item.managed)continue;const usable=item.enabled&&!item.expired&&!item.revoked_at&&item.secret_recoverable;const state=item.revoked_at?'已撤销':item.expired?'已过期':!item.enabled?'已停用':!item.secret_recoverable?'旧 Key 无法恢复':'可用';options.push(`<option value="${esc(item.key_id)}" ${usable?'':'disabled'}>${esc(item.name)} · ${esc(item.prefix)} · ${esc(state)}</option>`)}$('testKeySelect').innerHTML=options.join('');if([...$('testKeySelect').options].some(o=>o.value===current&&!o.disabled))$('testKeySelect').value=current}
function maskKey(value){const v=String(value||'').trim();if(v.length<=12)return v?`${v.slice(0,4)}…`:'-';return`${v.slice(0,8)}…${v.slice(-4)}`}
async function resolveTestCredential(){const pasted=$('testKeyInput').value.trim();if(pasted)return{token:pasted,label:`手动粘贴 ${maskKey(pasted)}`,source:'pasted',key_id:null};const selected=$('testKeySelect').value||'master';if(selected==='master')return{token:key(),label:'管理员 CHAT2API_API_KEY',source:'admin',key_id:'master'};const item=testKeyCatalog.find(x=>x.key_id===selected);if(!item)throw new Error('所选测试 Key 不存在，请刷新后重试');if(!item.secret_recoverable)throw new Error('所选旧版 Key 没有可恢复密文，请手动粘贴完整 Key');const d=await api(`/api/admin/keys/${encodeURIComponent(selected)}/secret`);return{token:d.token,label:`${item.name} · ${item.prefix}`,source:'managed',key_id:selected}}
async function upload(file,purpose,testToken){const b64=await fileToBase64(file);return api('/v1/files',{method:'POST',key:testToken,body:{filename:file.name,mime_type:file.type||'application/octet-stream',data_base64:b64,purpose}})}
async function streamChat(model,prompt,attachments=[],testToken=key(),requestId=''){const started=performance.now();let first=null,totalText=0,meta=null,rawError='';const r=await fetch('/v1/chat/completions',{method:'POST',headers:{...headers(testToken),'Content-Type':'application/json',...(requestId?{'X-Chat2API-Request-ID':requestId}:{})},body:JSON.stringify({model,messages:[{role:'user',content:prompt}],attachments,stream:true,timeout:300})});if(!r.ok)throw new Error(`${r.status} ${await r.text()}`);const reader=r.body.getReader(),dec=new TextDecoder();let buf='';while(true){const {done,value}=await reader.read();if(done)break;buf+=dec.decode(value,{stream:true});let i;while((i=buf.indexOf('\n\n'))>=0){const block=buf.slice(0,i);buf=buf.slice(i+2);for(const line of block.split('\n')){if(!line.startsWith('data: '))continue;const payload=line.slice(6);if(payload==='[DONE]')continue;let d;try{d=JSON.parse(payload)}catch(_){continue}if(d.error){rawError=d.error.message||'stream error';continue}const c=d.choices?.[0]?.delta?.content||'';if(c){if(first===null)first=performance.now()-started;totalText+=c.length}if(d.usage||d.chat2api)meta={usage:d.usage,chat2api:d.chat2api}}}}if(rawError)throw new Error(rawError);return{request_id:requestId||null,first_token_ms:first,total_ms:performance.now()-started,response_chars:totalText,meta}}
function quality(result){if(result.status==='failed')return{grade:'failed',issues:['调用失败：'+(result.error||'unknown')]};if(result.status==='skipped')return{grade:'skipped',issues:[result.reason||'未实现']};const issues=[];if(result.first_token_ms!=null&&result.first_token_ms>30000)issues.push('首包延迟超过 30 秒');if(result.total_ms!=null&&result.total_ms>90000)issues.push('总耗时超过 90 秒');if(result.kind!=='image_generation'&&result.response_chars===0)issues.push('没有捕获到文本输出');if(!result.meta?.chat2api&&result.kind!=='image_generation')issues.push('缺少 chat2api diagnostics');return{grade:issues.length?'warning':'passed',issues}}
function row(r){return`<div class="timelineRow"><b>${esc(r.label)}</b><span>${pill(r.status)}</span><span>${esc(r.message||'')}</span><span>${fmtMs(r.first_token_ms)}</span><span>${fmtMs(r.total_ms)}</span><span>${esc(r.quality?.grade||'-')}</span></div>`}
function redraw(rows){$('timeline').innerHTML='<div class="timelineRow muted"><b>项目</b><span>状态</span><span>诊断</span><span>首包</span><span>总耗时</span><span>质量</span></div>'+rows.map(row).join('');$('testPass').textContent=rows.filter(x=>x.status==='passed').length;$('testWarn').textContent=rows.filter(x=>x.status==='warning'||x.status==='skipped').length;$('testFail').textContent=rows.filter(x=>x.status==='failed').length}
async function oneTest(kind,model,files,testToken){const labels={text:'文本',vision:'视觉理解',file:'文件理解',image_generation:'图片生成',voice_generation:'语音生成',voice_conversation:'语音对话'};const r={kind,label:labels[kind]||kind,status:'running',message:'执行中'};const started=performance.now();if(!kind.startsWith('voice_'))r.request_id=(kind==='image_generation'?'imgreq_':'req_')+crypto.randomUUID().replace(/-/g,'');try{if(kind.startsWith('voice_')){r.status='skipped';r.reason='当前版本尚未实现语音桥接';r.message=r.reason;return r}if(kind==='text'){Object.assign(r,await streamChat(model,'请只回复：chat2api 文本测试成功',[],testToken,r.request_id));}else if(kind==='vision'){const f=files.find(x=>x.type.startsWith('image/'));if(!f){r.status='skipped';r.reason='未选择图片附件';r.message=r.reason;return r}const u=await upload(f,'vision',testToken);Object.assign(r,await streamChat(model,'请识别附件图片，并用一句话描述主要内容。',[{file_id:u.id}],testToken,r.request_id));}else if(kind==='file'){const f=files.find(x=>!x.type.startsWith('image/'));if(!f){r.status='skipped';r.reason='未选择文档/文件附件';r.message=r.reason;return r}const u=await upload(f,'file-understanding',testToken);Object.assign(r,await streamChat(model,'请阅读附件，并用一句话概括核心内容。',[{file_id:u.id}],testToken,r.request_id));}else if(kind==='image_generation'){const image=files.find(x=>x.type.startsWith('image/'));const at=[];if(image){const u=await upload(image,'image-reference',testToken);at.push({file_id:u.id})}const t=performance.now();const d=await api('/v1/images/generations',{method:'POST',key:testToken,headers:{'X-Chat2API-Request-ID':r.request_id},body:{model:'gpt-image',prompt:image?'参考附件图片，生成一张风格明显不同但主体相关的新图片。':'生成一张简洁的蓝天白云测试图片。',response_format:'b64_json',attachments:at,timeout:600}});r.total_ms=performance.now()-t;r.image_count=d.data?.length||0;r.meta={usage:d.usage,chat2api:d.chat2api};if(!r.image_count)throw new Error('图片接口没有返回图片数据');}r.status='passed';r.message='调用完成'}catch(e){r.status='failed';r.error=String(e.message||e);r.message=r.error}finally{r.total_ms=r.total_ms??(performance.now()-started);r.quality=quality(r);if(r.status==='passed'&&r.quality.grade==='warning')r.status='warning'}return r}
$('startTest').onclick=async()=>{if(!key())return status('请先连接管理员主密钥','bad');let credential;try{credential=await resolveTestCredential()}catch(e){return status('测试 Key 读取失败：'+e.message,'bad')}const type=$('testType').value,model=$('testModel').value,files=[...$('testFiles').files],kinds=type==='all'?['text','vision','file','image_generation','voice_generation','voice_conversation']:[type];const rows=[];$('testState').textContent='运行中';redraw(rows);status(`正在使用：${credential.label}`,'ok');const startedAt=new Date().toISOString(),start=performance.now();for(const kind of kinds){const pending={kind,label:{text:'文本',vision:'视觉理解',file:'文件理解',image_generation:'图片生成',voice_generation:'语音生成',voice_conversation:'语音对话'}[kind],status:'running',message:'执行中'};rows.push(pending);redraw(rows);const done=await oneTest(kind,model,files,credential.token);rows[rows.length-1]=done;redraw(rows)}const failed=rows.some(x=>x.status==='failed'),warn=rows.some(x=>x.status==='warning'),passed=rows.some(x=>x.status==='passed');const reportStatus=failed?'failed':warn?'warning':passed?'passed':'skipped';const runId='testrun_'+Date.now().toString(36)+Math.random().toString(36).slice(2,7);const report={run_id:runId,test_type:type,status:reportStatus,model,started_at:startedAt,finished_at:new Date().toISOString(),duration_ms:performance.now()-start,summary:`${rows.filter(x=>x.status==='passed').length} passed, ${rows.filter(x=>x.status==='warning').length} warning, ${rows.filter(x=>x.status==='failed').length} failed, ${rows.filter(x=>x.status==='skipped').length} skipped`,results:rows,quality:{api_key_label:credential.label,api_key_source:credential.source,api_key_id:credential.key_id,bugs:rows.filter(x=>x.status==='failed').map(x=>x.message),latency_warnings:rows.flatMap(x=>x.quality?.issues||[]).filter(x=>/延迟|耗时/.test(x))}};try{await api('/api/admin/tests',{method:'POST',body:report});$('testState').textContent=reportStatus;await loadTests()}catch(e){status('保存测试报告失败：'+e.message,'bad')}};
async function loadTests(){if(!key())return;try{await loadTestKeys();const d=await api('/api/admin/tests?limit=50');$('testHistory').innerHTML=(d.data||[]).map(r=>`<tr><td>${fmtTime(r.recorded_at||r.finished_at)}</td><td>${esc(r.test_type)}</td><td>${pill(r.status)}</td><td>${esc(r.model||'-')}</td><td class="keyBadge" title="${esc(r.quality?.api_key_label||'-')}">${esc(r.quality?.api_key_label||'-')}</td><td>${fmtMs(r.duration_ms)}</td><td>${esc(r.summary||'')}</td></tr>`).join('')||'<tr><td colspan="7" class="muted">暂无测试记录</td></tr>'}catch(e){status(e.message,'bad')}}
async function loadMediaStorage(){
  try{
    const d=await api('/api/admin/media-storage');
    $('mediaBackend').value=d.backend||'local';
    $('mediaAutoArchive').checked=d.auto_archive!==false;
    $('mediaPublicBase').value=d.public_base_url||'';
    $('mediaS3Bucket').value=d.s3?.bucket||'';
    $('mediaS3Region').value=d.s3?.region||'us-east-1';
    $('mediaS3Endpoint').value=d.s3?.endpoint||'';
    $('mediaS3Key').value='';$('mediaS3Secret').value='';
    $('mediaStorageStatus').textContent=d.backend==='s3'?'S3 已配置（上传权限需实机验证）':'本地转存已就绪';
    $('mediaSummary').textContent='归档 '+(d.count||0)+' 项，原图 '+(Number(d.original_bytes||0)/1048576).toFixed(2)+' MiB';
    const files=await api('/api/admin/media-storage/files');
    $('mediaStoredRows').innerHTML=(files.data||[]).map(f=>
      '<tr><td>'+esc(fmtTime(f.created_at))+'</td><td>'+esc(f.request_id)+'</td><td>'+esc(f.mime)+
      '</td><td>'+esc(f.width)+'×'+esc(f.height)+'</td><td>'+Math.round(f.size/1024)+' KiB</td><td>'+esc(f.backend)+'</td><td><button class="action danger" data-media-delete="'+esc(f.id)+'">删除</button></td></tr>').join('')
      ||'<tr><td colspan="7" class="muted">暂无归档记录</td></tr>';
    document.querySelectorAll('[data-media-delete]').forEach(btn=>{
      btn.onclick=async()=>{
        const id=btn.dataset.mediaDelete;
        if(!/^med_[a-zA-Z0-9_]{12,90}$/.test(id||'')||!confirm('删除转存文件与缩略图？删除后访问链接立即失效。'))return;
        try{await api('/api/admin/media-storage/files/'+encodeURIComponent(id),{method:'DELETE'});await loadMediaStorage()}
        catch(e){$('mediaStorageStatus').textContent='删除失败：'+e.message;}
      };
    });
    const generated=await api('/api/admin/media-storage/generated-files');
    const items=generated.data||[];
    $('generatedFileSummary').textContent='已转存 '+items.length+' 项（仅展示最近记录），文件先归档再交付；图片管理仍在上表。';
    $('generatedFileRows').innerHTML=items.map(f=>
      '<tr><td>'+esc(fmtTime(f.created_at))+'</td><td>'+esc(f.request_id)+'</td><td>'+esc(f.filename)+
      '</td><td>'+esc(f.mime)+'</td><td>'+Math.round(f.size/1024)+' KiB</td><td>'+esc(f.backend)+
      '</td><td><button class="action danger" data-generated-delete="'+esc(f.id)+'">删除</button></td></tr>').join('')
      ||'<tr><td colspan="7" class="muted">暂无归档的生成文件</td></tr>';
    document.querySelectorAll('[data-generated-delete]').forEach(btn=>{
      btn.onclick=async()=>{
        const id=btn.dataset.generatedDelete;
        if(!/^gen_[a-zA-Z0-9_-]{12,90}$/.test(id||'')||!confirm('删除生成文件？已有下载链接将立即失效。'))return;
        try{await api('/api/admin/media-storage/generated-files/'+encodeURIComponent(id),{method:'DELETE'});await loadMediaStorage()}
        catch(e){$('mediaStorageStatus').textContent='文件删除失败：'+e.message;}
      };
    });
  }catch(e){$('mediaStorageStatus').textContent='加载失败：'+e.message;}
}
$('mediaReloadSettings').onclick=loadMediaStorage;
async function loadWebChatRetention(){
  $('webChatRetentionStatus').textContent='正在读取保留策略…';
  try{
    const policy=await api('/api/admin/web-chat-retention');
    $('webChatRetentionDays').value=String(policy.retention_days??0);
    $('webChatRetentionStatus').textContent=policy.retention_days
      ? '当前策略：保留最近 '+policy.retention_days+' 天的会话消息；超期内容将在维护周期转为墓碑。'
      : '当前策略：永久保留会话消息（自动过期已关闭）。';
  }catch(error){
    $('webChatRetentionStatus').textContent='读取失败：'+error.message;
  }
}
$('webChatRetentionReload').onclick=loadWebChatRetention;
$('webChatRetentionSave').onclick=async()=>{
  const raw=$('webChatRetentionDays').value;
  const days=Number(raw);
  if(!Number.isInteger(days)||days<0||days>3650){
    $('webChatRetentionStatus').textContent='请输入 0–3650 之间的整数天数。';
    return;
  }
  if(days>0&&!confirm('启用 '+days+' 天会话保留策略？超期会话将在维护周期被转换为删除墓碑；旧设备无法恢复这些内容。'))return;
  const button=$('webChatRetentionSave');button.disabled=true;
  try{
    const policy=await api('/api/admin/web-chat-retention',{method:'PUT',body:{retention_days:days}});
    $('webChatRetentionDays').value=String(policy.retention_days??0);
    $('webChatRetentionStatus').textContent='策略已保存。'+(days>0?'超期会话将在下次启动或每日维护周期清理。':'自动过期已关闭。');
  }catch(error){
    $('webChatRetentionStatus').textContent='保存失败：'+error.message;
  }finally{button.disabled=false;}
};
$('mediaTestSettings').onclick=async()=>{
  $('mediaStorageStatus').textContent='正在执行存储写入/读取验证…';
  try{
    const d=await api('/api/admin/media-storage/test',{method:'POST'});
    $('mediaStorageStatus').textContent=d.ok?'真实存储读写测试通过 · '+d.backend:'存储读写测试未通过';
  }catch(e){$('mediaStorageStatus').textContent='真实存储读写测试失败：'+e.message;}
};
let mediaBackfillOffset=0;
$('mediaBackfillThumbnails').onclick=async()=>{
  const button=$('mediaBackfillThumbnails');button.disabled=true;
  let scanned=0,repaired=0,failed=0,finished=false;
  try{
    for(let round=0;round<5;round++){
      $('mediaStorageStatus').textContent='正在检查历史缩略图… 已扫描 '+scanned+' 项';
      const d=await api('/api/admin/media-storage/backfill-thumbnails?limit=50&offset='+mediaBackfillOffset,{method:'POST'});
      scanned+=Number(d.scanned||0);repaired+=Number(d.repaired||0);failed+=Number(d.failed||0);
      if(d.next_offset==null){finished=true;mediaBackfillOffset=0;break;}
      mediaBackfillOffset=d.next_offset;
    }
    $('mediaStorageStatus').textContent='历史缩略图检查：扫描 '+scanned+' 项，补全 '+repaired+' 项，失败 '+failed+' 项'+(finished?'，本轮已全部扫描':'；可再次点击继续下一批');
  }catch(e){$('mediaStorageStatus').textContent='历史缩略图补全失败：'+e.message;}
  finally{button.disabled=false;}
};
$('mediaSaveSettings').onclick=async()=>{
  try{
    const body={backend:$('mediaBackend').value,auto_archive:$('mediaAutoArchive').checked,
      public_base_url:$('mediaPublicBase').value.trim(),s3:{
        bucket:$('mediaS3Bucket').value.trim(),region:$('mediaS3Region').value.trim(),
        endpoint:$('mediaS3Endpoint').value.trim(),access_key_id:$('mediaS3Key').value.trim(),
        secret_access_key:$('mediaS3Secret').value.trim()}};
    await api('/api/admin/media-storage',{method:'PUT',body});
    $('mediaStorageStatus').textContent='已保存配置';await loadMediaStorage();
  }catch(e){$('mediaStorageStatus').textContent='保存失败：'+e.message;}
};
</script>
<dialog id="adminPasswordDialog">
  <div class="dialogHead"><b>修改管理员密码</b><button class="action" id="adminPasswordClose" type="button">关闭</button></div>
  <div class="dialogBody">
    <p class="muted">新密码至少 12 位。保存后当前管理员的所有会话会立即撤销，需要使用新密码重新登录。</p>
    <label class="field">当前密码<input id="adminPasswordCurrent" type="password" autocomplete="current-password" maxlength="256"></label>
    <label class="field">新密码<input id="adminPasswordNew" type="password" autocomplete="new-password" minlength="12" maxlength="256"></label>
    <label class="field">确认新密码<input id="adminPasswordConfirm" type="password" autocomplete="new-password" minlength="12" maxlength="256"></label>
    <div id="adminPasswordStatus" class="muted"></div>
  </div>
  <div class="dialogFoot"><button class="action good" id="adminPasswordSave" type="button">保存并退出会话</button></div>
</dialog>

<dialog id="userPasswordDialog" class="authDialog" aria-labelledby="userPasswordDialogTitle">
  <div class="dialogHead"><b id="userPasswordDialogTitle">修改用户密码</b><button class="action" id="userPasswordDialogClose" type="button">关闭</button></div>
  <div class="dialogBody">
    <p class="muted">新密码至少 8 位。保存后会撤销该用户所有现有登录会话，用户需要使用新密码重新登录。</p>
    <div id="userPasswordTarget" class="muted"></div>
    <label class="field">新密码<input id="userPasswordNew" type="password" autocomplete="new-password" minlength="8" maxlength="256"></label>
    <label class="field">确认新密码<input id="userPasswordConfirm" type="password" autocomplete="new-password" minlength="8" maxlength="256"></label>
    <div id="userPasswordStatus" class="muted" role="status" aria-live="polite"></div>
  </div>
  <div class="dialogFoot"><button class="action" id="userPasswordDialogCancel" type="button">取消</button><button class="action good" id="userPasswordDialogSave" type="button">保存密码</button></div>
</dialog>

</body></html>'''


def admin_response(initial_view: str = "overview") -> HTMLResponse:
    view = initial_view if initial_view in {"overview", "keys", "requests", "media-storage", "docs", "playground", "control-admins", "client-policy", "client-logs", "registration-invitations", "subscriptions", "model-entitlements", "plugins", "quota-ledger", "api-keys"} else "overview"
    return HTMLResponse(ADMIN_HTML.replace("__INITIAL_VIEW__", view), headers={"Cache-Control": "no-store"})
