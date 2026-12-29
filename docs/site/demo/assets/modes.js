/* The workbench layout: one product tree, one 3D view, one selection, and five modes that change what sits beside them. */
(function () {
  'use strict';
  const PLAN = [['goals', 'Goals'], ['blockouts', 'Blockouts']];
  const MODES = [['design', '3D model'], ['wiring', 'Wiring'], ['checks', 'Checks'], ['build', 'Assembly'], ['make', 'BOM'], ['changes', 'Changes']];
  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  const btn = (text, fn, cls) => { const b = el('button', cls || 'bt', text); b.onclick = fn; return b; };
  const plural = (n, w, many = `${w}s`) => `${n} ${n === 1 ? w : many}`;
  const mm = (v) => `${Math.round(v).toLocaleString()} mm`;
  const file = (p) => String(p || '').split('/').pop();
  const PICKED = 0x1d4f91;
  const LIGHT = { fail: 0x9c1d1d, warn: 0x7a5200, show: 0x0f5fa8 };
  const COLORS = { fail: 0x7a1f1f, warn: 0x6b4a10, show: 0x14506b };
  const CSS = `
#mdSel{position:absolute;left:50%;top:14px;transform:translateX(-50%);z-index:21;display:flex;align-items:center;gap:8px;max-width:min(320px,calc(100% - 24px));border:1px solid var(--line);background:var(--glass);color:var(--ink);font:inherit;font-size:13px;border-radius:9px;padding:6px 8px 6px 11px;cursor:pointer}#mdSel[hidden]{display:none}#mdSel:hover{background:var(--raise)}#mdSel i{width:8px;height:8px;border-radius:50%;background:var(--accent);flex:none}#mdSel b{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}#mdSel kbd{font:inherit;font-size:12px;color:var(--ink3);border:1px solid var(--line);border-radius:5px;padding:0 5px;flex:none}@media(max-width:860px){#mdSel{top:62px}#mdSel kbd{font-size:0;border:0;padding:0}#mdSel kbd:after{content:"×";font-size:17px;line-height:1}}
.modes #mdTree,.modes #mdSide{position:absolute;top:0;bottom:0;background:var(--panel);z-index:30;display:flex;flex-direction:column;min-height:0}
.modes #mdTree{left:0;width:240px;border-right:1px solid var(--line)}.modes #mdSide{right:0;width:360px;border-left:1px solid var(--line)}
.modes #pane3d{left:240px;right:360px;width:auto}
.modes.page #mdTree,.modes.page #mdSide{display:none}
.modes.noTree #mdTree{display:none}.modes.noTree #pane3d{left:0}
.modes #ptB,.modes #partsDrawer{display:none}
.modes #peekWrap{width:calc(100% - 20px)}
.modes #cmPanel{position:static;width:auto;border:0;border-radius:0;background:none;flex:1;min-height:0}.modes #cmHead{display:none}.modes #cmNew{max-height:none;overflow:visible}.modes #cmPanel,.modes #cmList{overflow:visible}
#mdFind{margin:8px;width:auto}
#mdParts,#mdBody{overflow-y:auto;flex:1;min-height:0}#mdParts{padding-bottom:8px}#mdBody{padding-bottom:12px}
#mdBody{overflow-wrap:anywhere;overflow-x:hidden}.modes #cmNew>.b:first-child,.modes.inDesign #cmBtn{display:none}
.mdRow{display:flex;align-items:center;gap:4px;padding:0 6px 0 4px;min-height:26px}
.mdRow:hover{background:var(--raise)}.mdRow.on{background:var(--pick)}.mdRow.off .mdName{color:var(--ink3);text-decoration:line-through}
.mdRow.kid{padding-left:22px}
.mdFold{width:18px;padding:0;border:0;background:none;color:var(--ink3);flex-shrink:0}
.mdName{flex:1;min-width:0;border:0;background:none;text-align:left;padding:4px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13px;color:var(--ink2)}
.mdDot{width:8px;height:8px;border-radius:50%;flex-shrink:0}.mdDot.fail{background:var(--bad)}.mdDot.warn{background:var(--warn)}
.mdEye{border:0;background:none;padding:2px 4px;font-size:12.5px;color:var(--ink3);visibility:hidden}.mdRow:hover .mdEye,.mdRow.off .mdEye,.mdEye:focus{visibility:visible}
.mdBox{padding:12px;border-bottom:1px solid var(--line)}
.mdBox h2{font-size:15px;margin:0 0 6px}.mdBox h3{font-size:13px;margin:12px 0 4px;color:var(--ink2)}
.mdNote{color:var(--ink3);font-size:13px}
.mdBtns{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.mdFacts{display:grid;grid-template-columns:minmax(0,38%) minmax(0,1fr);gap:3px 12px;font-size:13px;margin:6px 0 0}.mdFacts dt{color:var(--ink3);min-width:0;overflow-wrap:anywhere}.mdFacts dd{margin:0;min-width:0;overflow-wrap:anywhere}.mdFacts dd.mdFactCp{display:flex;align-items:center;gap:6px;min-width:0;overflow-wrap:normal}.mdFactVal{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.mdCp{border:0;background:none;color:var(--link);font:inherit;font-size:12px;padding:0 4px;margin-left:0;border-radius:4px;cursor:pointer;flex-shrink:0;white-space:nowrap}.mdCp:hover{background:var(--raise)}
.mdItem{display:block;width:100%;text-align:left;background:none;border:0;border-bottom:1px solid var(--line);padding:9px 12px}
.mdItem:hover{background:var(--raise)}.mdItem.on{background:var(--pick)}
.mdHead{display:flex;gap:10px;align-items:baseline}.mdHead b{flex:1;min-width:0;overflow-wrap:anywhere}.mdChev{color:var(--ink3);font-size:12px;flex-shrink:0;width:10px;text-align:center}
.mdSt{font-size:13px;color:var(--ink3);overflow-wrap:anywhere;line-height:1.4}.mdHead>.mdSt,.mdLinks .mdSt,.mdBand .mdSt{white-space:nowrap;flex-shrink:0}div.mdSt{margin-top:6px;white-space:normal}.mdSt.bad{color:var(--bad)}.mdSt.warn{color:var(--warn)}.mdSt.ok{color:var(--ok)}
.mdMore{padding:2px 12px 12px;border-bottom:1px solid var(--line);background:var(--panel)}
.mdFind{display:block;width:100%;text-align:left;border:1px solid var(--line);border-radius:4px;background:var(--panel);padding:7px 8px;margin-top:6px;font-size:13px}
button.mdFind:hover{border-color:var(--ink3)}.mdFind.on{border-color:var(--accent)}
.mdNav{display:flex;gap:6px;align-items:center}.mdNav select{flex:1;min-width:0}
.mdBar{height:4px;background:var(--line);border-radius:2px;margin:8px 0 4px;overflow:hidden}.mdBar i{display:block;height:100%;background:var(--ok)}
.mdGuide{padding:4px 14px 90px;font-size:15px;line-height:1.55}
.mdGuide h3,.mdGuide h4{font-size:15px;margin:14px 0 6px}.mdGuide p{margin:8px 0}
.mdGuide img{max-width:100%;height:auto;display:block;margin:10px 0;border-radius:4px;background:#fff;cursor:zoom-in}
.mdGuide ol,.mdGuide ul{margin:6px 0;padding-left:20px}.mdGuide ol.mdSteps{list-style:none;padding:0}
.mdGuide li{margin:4px 0}.mdStep{border:1px solid var(--line);border-radius:6px;padding:10px;margin:10px 0!important}.mdStep.done{opacity:.6}.mdStep.on{border-color:var(--accent)}
.mdStepTop{display:flex;align-items:center;gap:8px;margin-bottom:6px;font-size:13px}.mdStepTop label{display:flex;gap:8px;align-items:center;flex:1;font-weight:600;min-height:28px;cursor:pointer}.mdStepTop input{width:20px;height:20px;accent-color:var(--accent)}
.mdGuide code{background:var(--raise);padding:1px 4px;border-radius:3px;font-size:13px}.mdGuide pre{overflow-x:auto;background:var(--sunk);padding:8px}
.mdGuide table{font-size:13px}.mdGuide .tw0{overflow-x:auto}.mdGuide th,.mdGuide td{padding:5px 8px;overflow-wrap:normal}.mdGuide blockquote{margin:10px 0;padding:6px 12px;background:var(--raise);border-radius:4px}.mdGuide a{color:var(--link)}
.mdLock{font-size:11.5px;padding:1px 5px;border-radius:3px;background:var(--warnbg);color:var(--warn);max-width:70px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex-shrink:0}.mdLock.me{background:var(--okbg);color:var(--ok)}
.mdBox input.in{width:100%;margin-top:6px}.mdCount{color:var(--link);font-size:12.5px;font-weight:700;margin-left:4px}
.modes #mdTb .mb{white-space:nowrap}
#mdTreeB{display:none}
.modes #topbar{height:46px;padding:0 12px}.modes .mt,.modes .mb{height:46px}.modes .mb{padding:0 15px;font-weight:500;color:var(--ink2)}.modes .mb.on{color:var(--ink);font-weight:600}
.modes #mdTree{width:256px;background:var(--panel)}.modes #mdSide{width:384px;background:var(--panel)}.modes #pane3d{left:256px;right:384px;background:var(--view)}
.modes .bt{height:32px;padding:0 12px;border-radius:7px;background:var(--panel);color:var(--ink);font-size:13px}.modes .bt:hover{background:var(--raise)}.modes .bt.pri{background:var(--accent);color:#fff}.modes .bt.gh{background:none;border-color:transparent}.modes .in{height:34px;border-radius:7px}
.modes #pane3d .ftr{top:12px;right:12px;gap:2px;background:var(--glass);border:1px solid var(--line);border-radius:9px;padding:3px}.modes #pane3d .ftr .fl{border-color:transparent;background:none;border-radius:6px;height:30px;color:var(--ink)}.modes #pane3d .ftr .fl:hover{background:var(--raise)}.modes #pane3d .ftr .fl.on{background:var(--pick)}
#mdExp{display:flex;align-items:center;gap:8px;padding:0 9px;font-size:12.5px;color:var(--ink)}#mdExp input{width:96px;accent-color:var(--accent)}
.mdGroup{display:flex;align-items:center;gap:4px;padding:10px 10px 3px 6px;font-size:13px;font-weight:600}.mdGroup button.mdName{font-size:13px;font-weight:600;color:var(--ink)}.mdGroup .mdCnt{color:var(--ink3);font-weight:400;font-size:12.5px}
.mdRow{min-height:30px;padding:0 10px 0 6px;margin:0 6px;border-radius:6px}.mdRow.on .mdName{color:var(--ink);font-weight:600}.mdName{color:var(--ink2)}.mdRow .mdBad{font-size:12.5px;font-variant-numeric:tabular-nums;color:var(--warn)}.mdRow .mdBad.fail{color:var(--bad);font-weight:600}
.mdBox{padding:16px 18px}.mdBox h2{font-size:15px;margin:0 0 8px}.mdBox h1{font-size:20px;line-height:1.2;margin:0 0 3px;letter-spacing:-.01em}.mdBig{font-size:20px;line-height:1.25;font-weight:600;letter-spacing:-.01em;margin:0 0 4px}.mdBig.bad{color:var(--bad)}.mdBig.warn{color:var(--warn)}.mdBig.ok{color:var(--ok)}
.mdItem{padding:12px 18px}.mdMore{padding:4px 18px 16px;background:none}.mdSec{padding:16px 18px 6px;font-size:13px;color:var(--ink3);border:0}.mdItem.on{border-bottom-color:transparent}
.mdFind{border:0;border-radius:8px;background:var(--raise);padding:10px 12px}button.mdFind:hover{background:var(--pick)}.mdFind.on{box-shadow:inset 0 0 0 2px var(--accent)}
.mdLinks{display:flex;flex-direction:column;margin:0 -8px}.mdLinks button{border:0;background:none;text-align:left;padding:7px 8px;border-radius:6px;color:var(--ink);display:flex;justify-content:space-between;align-items:baseline;gap:10px}.mdLinks button>span:first-child{flex:1;min-width:0;overflow-wrap:anywhere}.mdLinks button:hover{background:var(--raise)}
.mdClamp{display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:3;overflow:hidden}
details.mdFold2>summary{padding:14px 18px;cursor:pointer;color:var(--ink2);border-bottom:1px solid var(--line)}details.mdFold2>summary:hover{color:var(--ink)}
.mdLen{height:4px;border-radius:2px;background:var(--line);margin-top:8px;overflow:hidden}.mdLen i{display:block;height:100%;background:var(--ink3)}.mdItem.on .mdLen i{background:var(--accent)}
.mdEnd{background:var(--raise);border-radius:8px;padding:9px 12px;font-size:13px}.mdEnd b{display:block;margin-bottom:2px}
.mdWires{display:grid;grid-template-columns:5px 1fr 1fr;gap:0 10px;font-size:13px;margin-top:12px}.mdWires b{font-weight:600;font-size:12.5px;color:var(--ink3);padding-bottom:6px}.mdWires b:first-child{padding:0}.mdWires span{padding:5px 0;border-top:1px solid var(--line)}.mdWires i{border-radius:2px;margin:4px 0;box-shadow:0 0 0 1px light-dark(rgba(0,0,0,.28),rgba(255,255,255,.62))}
.mdPins{display:grid;grid-template-columns:auto 58px 1fr;gap:0 10px;align-items:center;padding:4px 12px;font-size:13px;margin:0}.mdPins span{padding:4px 0}.mdPins .pn2{font-variant-numeric:tabular-nums;color:var(--ink2)}.mdPins i{display:block;height:4px;border-radius:2px;background:var(--line);box-shadow:0 0 0 1px light-dark(rgba(0,0,0,.28),rgba(255,255,255,.62))}
.modes.inDesign:not(.writing) #cmNew{display:none}.modes.inDesign #pane3d .ftr #cmBtn.fl{display:none}.modes #cmPanel{color:inherit}.modes #cmNew{padding:16px 18px}
.mdStep{cursor:pointer;border-radius:9px;padding:12px 14px}.mdStep:not(.cur){max-height:5.4em;overflow:hidden;color:var(--ink3)}.mdStep:not(.cur) img,.mdStep:not(.cur) .mdFind,.mdStep:not(.cur) h4{display:none}.mdStep.cur{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);opacity:1!important;cursor:auto}
.mdRes label{display:block;margin-top:12px;font-size:13px;color:var(--ink2)}.mdRes label output{float:right;color:var(--ink);font-variant-numeric:tabular-nums}.mdRes input[type=range]{width:100%;accent-color:var(--accent);margin:6px 0 0}
#mdLoad{position:absolute;inset:0;z-index:12;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;background:var(--view);color:var(--ink2)}#mdLoad>i{width:180px;height:3px;border-radius:2px;background:linear-gradient(90deg,transparent,var(--accent),transparent) 0/45% 100% no-repeat var(--line);animation:mdL 1.3s linear infinite}@keyframes mdL{from{background-position:-90% 0}to{background-position:190% 0}}#mdLoad[hidden]{display:none}
.modes .bt.sq,.modes #bgB,.modes #mdTheme{width:32px;padding:0;justify-content:center;flex-shrink:0}.modes #cmPanel>#cmList>.cmNote:only-child{display:none}.modes .cmItem{padding:12px 18px}.modes #cb3{display:none!important}.mdRamp{height:10px;border-radius:3px;margin:12px 0 4px}.mdEnds{display:flex;justify-content:space-between;font-size:13px;color:var(--ink2);font-variant-numeric:tabular-nums}
.modes #mdSide .bt{height:auto;min-height:32px;padding:6px 12px;white-space:normal;text-align:left;line-height:1.35}
.mdStep:not(.cur){-webkit-mask-image:linear-gradient(#000 62%,transparent);mask-image:linear-gradient(#000 62%,transparent)}
.mdTag{font-size:12px;font-weight:600;color:var(--link);margin-left:7px}.mdLinks .mdTag{margin-left:0;flex-shrink:0}.modes #mTb{overflow-x:auto;scrollbar-width:none}.modes .mb{flex-shrink:0;white-space:nowrap}.modes #mTb select{height:32px;max-width:150px;margin:auto 6px;border:1px solid transparent;border-radius:7px;background:none;color:var(--ink2);font-weight:500}.modes #mTb select.on{color:var(--ink);background:var(--pick)}
.mdCount:empty{display:none}@media(min-width:861px){#shell.modes #topbar>.tbs{min-width:max-content}#shell.modes #topbar>.tbs:first-child{flex:0 0 auto;margin-right:14px}#shell.modes #mTb{flex:0 1 auto;min-width:0}}#mdArea{height:32px;max-width:170px;border:1px solid var(--line);border-radius:7px;background:var(--panel);padding:0 8px;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}#mdArea.on{border-color:var(--accent);background:var(--pick)}#mdArea[hidden]{display:none}
.mdArea{margin:12px 0 2px;font-size:13px;color:var(--ink3)}
.mdGrip{position:absolute;z-index:3;touch-action:none}.mdGrip.right{right:0;top:12px;bottom:14px;width:9px;cursor:ew-resize}.mdGrip.left{left:0;top:12px;bottom:14px;width:9px;cursor:ew-resize}.mdGrip.low{left:0;right:0;bottom:0;height:14px;cursor:ns-resize;background:var(--panel);border-top:1px solid color-mix(in srgb,var(--line) 65%,transparent)}.mdGrip::after{content:'';position:absolute;border-radius:2px;background:var(--ink3);opacity:.45;transition:background .12s}.mdGrip.right::after,.mdGrip.left::after{top:calc(50% - 18px);height:36px;width:3px;left:3px}.mdGrip.low::after{left:calc(50% - 18px);width:36px;height:3px;top:5px}.mdGrip:hover::after,.mdGrip:focus-visible::after,.mdGrip.on::after{background:var(--accent);opacity:1}.mdGrip.up{display:none;left:0;right:0;top:0;height:22px;cursor:ns-resize}.mdGrip.up::after{left:calc(50% - 24px);width:48px;height:4px;top:6px;opacity:.7}.mdGrip:focus-visible{outline:none}@media(max-width:860px){.mdGrip:not(.up){display:none}.modes:not(.tall) .mdGrip.up{display:block}.modes #mdTree,.modes #mdSide{max-width:none}}
.modes #mdTree{container-type:inline-size}@container (max-width:262px){.mdMat{display:none}}.mdGroup.on{background:var(--pick)}
/* The model fills the window. Everything else floats over it, and stays away until it is needed. */
.modes #pane3d{left:0;right:0}.modes #mdTree,.modes #mdSide{top:12px;bottom:auto;border:1px solid var(--line);border-radius:12px;background:var(--glass);box-shadow:0 8px 28px rgba(0,0,0,.18);overflow:hidden;display:none;padding-bottom:14px}
.modes #mdTree{left:12px;width:318px;max-height:calc(100% - 24px)}.modes #mdSide{right:12px;top:62px;width:344px;max-height:calc(100% - 74px)}
.modes.treeOpen #mdTree,.modes.info #mdSide{display:flex}.modes.page #mdTree,.modes.page #mdSide{display:none}.modes #mdBody{overflow:auto}
.modes #topbar{background:var(--panel)}.modes #mdPill{position:absolute;left:12px;top:12px;z-index:20;display:flex;gap:6px}.modes.treeOpen #mdPill,.modes.info #mdPill,.modes.page #mdPill,.modes.viewPage #mdPill{display:none}.modes.hasView #mdPill{left:132px;top:12px}#mdPill button{height:34px;padding:0 13px;border:1px solid var(--line);border-radius:17px;background:var(--glass);font-size:13px;font-weight:600}#mdPill button:hover{background:var(--raise)}#mdPill .bad{color:var(--bad)}#mdPill .warn{color:var(--warn)}
@media(min-width:861px){.modes.viewPage.info #mdView{right:calc(var(--sideW,344px) + 24px)}.modes.hasNext:not(.page):not(.hasView):not(.tooling):not(.drawing):not(.comparing):not(.cmFloat):not(.flagOpen):not(.stepPlay) #mdTree{max-height:calc(100% - var(--nextH,72px) - 34px)}}
.modes.page #mdNext,.modes.hasView:not(.swap) #mdNext,.modes.tooling #mdNext,.modes.drawing #mdNext,.modes.comparing #mdNext,.modes.cmFloat #mdNext,.modes.hasBar #mdNext,.modes.flagOpen #mdNext,.modes.stepPlay #mdNext{display:none}
.drawing .inBar,.drawing #inMs,.drawing #mdNext,.drawing #peekWrap,.drawing #mdCmDock{display:none!important}
.modes.cmFloat #mdCmDock{position:absolute;top:62px;right:12px;width:min(360px,calc(100% - 24px));max-height:calc(100% - 74px);z-index:38;background:var(--glass);border:1px solid var(--line);border-radius:12px;box-shadow:0 8px 28px rgba(0,0,0,.22);display:flex;flex-direction:column;overflow:hidden}
.modes.cmFloat #cmHead{display:flex}.modes.cmFloat #cmPanel{overflow-y:auto;flex:1;min-height:0}
.modes #pane3d .ftr{border-radius:11px;padding:4px}.modes #pane3d .ftr .fl{height:32px;display:inline-flex;align-items:center;justify-content:center}.modes #pane3d .ftr .fl[hidden],.modes #pane3d .ftr .fl.hi{display:none}
.mdIc::before,#ctB:not(.on)::before,#msB::before{content:'';width:18px;height:18px;background:currentColor;-webkit-mask:var(--i) center/contain no-repeat;mask:var(--i) center/contain no-repeat}.modes .mdIc,.modes #ctB:not(.on),.modes #msB{font-size:0!important;width:34px;padding:0!important}
#ctB{--i:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.7' stroke-linejoin='round'%3E%3Cpath d='M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 20L20 4'/%3E%3C/svg%3E")}#msB{--i:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.7' stroke-linejoin='round'%3E%3Cpath d='M3 16L16 3l5 5L8 21zM7 12l2 2M10 9l3 3M13 6l2 2'/%3E%3C/svg%3E")}
#mdFit{--i:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.7' stroke-linejoin='round'%3E%3Cpath d='M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9'/%3E%3C/svg%3E")}#mdExB{--i:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.7' stroke-linejoin='round'%3E%3Cpath d='M12 2l7 4-7 4-7-4zM5 12l7 4 7-4M5 18l7 4 7-4'/%3E%3C/svg%3E")}
#mdInfoV{display:none}.modes.hasView:not(.swap):not(.page) #mdInfoV{display:inline-flex;align-items:center;position:absolute;top:14px;right:12px;z-index:21}#mdInfoV.on{background:var(--pick)}#mdExp{display:none}.modes.exp #mdExp{display:flex}#mdExp span{display:none}.mdSplit{width:1px;height:20px;background:var(--line);margin:0 4px;align-self:center}.modes #cmPanel{border:0}
.modes .mdRow{min-height:34px;margin:0 6px;padding:0 8px 0 4px;gap:8px}.mdSw{width:14px;height:14px;border-radius:4px;flex-shrink:0;box-shadow:inset 0 0 0 1px rgba(128,128,128,.4)}.mdMat{color:var(--ink3);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:92px;flex-shrink:0}
.modes .mdEye{font-size:0;width:26px;height:26px;padding:0;opacity:.55;flex-shrink:0;display:inline-flex;align-items:center;justify-content:center;visibility:visible}.modes .mdEye:hover{opacity:1}.modes .mdEye::before{content:'';width:17px;height:17px;background:currentColor;-webkit-mask:var(--e) center/contain no-repeat;mask:var(--e) center/contain no-repeat}
.mdEye{--e:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.8'%3E%3Cpath d='M2 12c5-9 15-9 20 0-5 9-15 9-20 0z'/%3E%3Ccircle cx='12' cy='12' r='3'/%3E%3C/svg%3E")}.mdRow.off .mdEye{--e:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%23000' stroke-width='1.8' stroke-linecap='round'%3E%3Cpath d='M3 10c5 6 13 6 18 0M6 14l-2 3M12 15v3M18 14l2 3'/%3E%3C/svg%3E")}
.modes .mdBox{border-bottom:0;padding:14px 16px}.modes .mdItem{border-bottom:0;padding:9px 16px}.modes .mdMore{padding:4px 16px 14px;border-bottom:0}.modes .mdSec{padding:12px 16px 4px}details.mdFold2>summary{border-bottom:0;border-top:1px solid var(--line);padding:12px 16px}.modes .mdItem .mdNote{font-size:13px}.modes .mdLen{height:3px;margin-top:6px}
.mdBand{padding:14px 16px;background:var(--raise)}.mdBand.ok{background:var(--okbg)}.mdBand.bad{background:var(--badbg)}.mdBand>div{display:flex;justify-content:space-between;gap:12px;align-items:baseline}.mdBand>div:nth-child(odd):not(:first-child){margin-top:10px}.mdBand b{font-size:19px;letter-spacing:-.01em}.mdBand .mdNote{color:var(--ink2)}
#mdSide iframe{width:100%;border:0;display:block;height:200px}#mdPlus{width:34px;height:32px;margin:auto 8px;padding:0;display:grid;place-items:center;border:1px solid color-mix(in srgb,var(--accent) 45%,transparent);border-radius:8px;background:color-mix(in srgb,var(--accent) 14%,transparent);color:var(--link);flex-shrink:0;cursor:pointer}#mdPlus svg{display:block}#mdPlus:hover,#mdPlus.on{background:var(--accent);border-color:var(--accent);color:#fff}
.modes.making #mdSide{width:min(680px,58vw)}.modes.making #mdBody,.modes.making #mdSide{overflow-x:hidden}
.mkTop{padding:16px 18px 10px;display:grid;gap:14px}.mkSum{display:flex;flex-wrap:wrap;gap:6px 26px}.mkSum b{display:block;font-size:22px;line-height:1.15;font-weight:600;font-variant-numeric:tabular-nums}.mkGo{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.mkGo input{width:64px}.mkGo select{flex:1 1 130px;min-width:0}.mkGo a{text-decoration:none}
.mkBar{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.mkBar input{flex:1 1 130px;min-width:0}.mkChips{display:flex;flex-wrap:wrap;gap:4px}.mkChip{border:1px solid transparent;background:none;color:var(--ink2);border-radius:7px;padding:5px 9px;cursor:pointer}.mkChip:hover{background:var(--raise)}.mkChip[aria-pressed=true]{background:var(--pick);color:var(--ink);font-weight:600}
.mkTable{padding-bottom:20px}.mkRow{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr) minmax(48px,auto) minmax(84px,auto) minmax(84px,.8fr);gap:12px;align-items:baseline;padding:7px 18px;cursor:pointer;border-top:1px solid var(--line)}.mkRow>span{min-width:0;overflow-wrap:anywhere}.mkRow:hover{background:var(--raise)}.mkRow.on{background:var(--pick)}.mkCols{cursor:default;border:0;color:var(--ink3);font-size:12.5px;padding-bottom:4px}.mkCols:hover{background:none}.mkName b{font-weight:500}.mkSpec{color:var(--ink2)}.mkUsd.soft{color:var(--ink3)}.mkSort{border:0;background:none;color:inherit;font:inherit;padding:0;cursor:pointer}.mkSort:hover,.mkSort[aria-pressed=true]{color:var(--ink)}.mkSum .mkCost{flex:1 0 100%}.mkCost b{font-size:28px!important}.mkMany{display:flex;align-items:center;gap:8px;margin-left:auto}.mkMany input{width:64px}.mkFold{border:1px solid var(--line);border-radius:9px;padding:9px 12px}.mkFold summary{cursor:pointer;font-weight:600}.mkFold .mkGo{margin-top:10px}.mkPrice{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px}.mkPrice .mkSet{margin:0}.mkPrice form{display:flex;flex-wrap:wrap;gap:6px;width:100%}.mkPrice input{flex:1 1 90px;min-width:0}.mkQty,.mkUsd,.mkCols span:nth-child(3),.mkCols span:nth-child(4){text-align:right;font-variant-numeric:tabular-nums}.mkWarn{display:inline-grid;place-items:center;width:15px;height:15px;margin-left:6px;border-radius:50%;background:var(--warn);color:var(--panel);font:700 11px/1 inherit;font-style:normal;font-size:11px}
.mkSec{display:flex;align-items:baseline;gap:8px;padding:18px 18px 6px}.mkSet{margin-left:auto;border:0;background:none;color:var(--accent);cursor:pointer;padding:0}.mkShops{display:grid;gap:8px;justify-items:start;margin:4px 18px 12px;padding:14px;border-radius:10px;background:var(--raise)}
.mkMore{padding:4px 18px 16px;background:var(--pick);display:grid;gap:10px}.mkFiles{display:flex;flex-wrap:wrap;gap:6px;align-items:center}.mkF{border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:7px;padding:5px 10px;cursor:pointer;text-decoration:none}.mkF:hover{border-color:var(--accent)}.mkF:not(.got):is(button){color:var(--ink2)}.mkF.busy{opacity:.55}.mkBuy{color:var(--accent);font-weight:500;text-decoration:none}.mkBuy:hover,.mkSearch:hover{text-decoration:underline}.mkSearch{color:var(--ink2);text-decoration:none}
.mkLink{display:flex;justify-content:space-between;gap:14px}.mkLink>:last-child{text-align:right;flex:none}.mkPin{display:grid;grid-template-columns:44px minmax(0,1fr) minmax(0,1fr);gap:10px;overflow-wrap:anywhere}.mkPic{display:block;background:#fff;border-radius:8px;overflow:hidden}.mkPic img{display:block;width:100%}.mkAsk{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;padding:14px 18px}
@media(max-width:860px){.modes.making #mdSide{width:auto}.mkRow{grid-template-columns:minmax(0,1fr) minmax(40px,auto) minmax(72px,auto) minmax(76px,auto);gap:8px}.mkSpec,.mkCols span:nth-child(2){display:none}}
:root{--f-violet:light-dark(#7a4fd0,#a98bf0);--f-amber:light-dark(#b3700c,#dba04a);--f-blue:light-dark(#1f66d6,#5c9bf5);--f-teal:light-dark(#0c7f86,#46b8bd);--f-green:light-dark(#3a7d2c,#79bb64);--f-rose:light-dark(#b83a72,#e083ab);--f-gray:light-dark(#666c76,#9aa0a9)}
.modes #mTb{gap:3px;align-items:center}.fd{display:flex;align-items:center;flex-shrink:0;border-radius:9px;height:36px}.fd.open{background:color-mix(in srgb,var(--fc) 11%,transparent);padding-right:3px}.fd.over{outline:2px solid var(--fc);outline-offset:-2px}.modes #mTb.drag .fd{outline:1px dashed var(--line);outline-offset:-1px}
.fdB{display:inline-flex;align-items:center;gap:7px;height:36px;padding:0 11px;border:0;background:none;color:var(--ink2);font:inherit;font-weight:500;border-radius:9px;cursor:pointer;white-space:nowrap}.fdB:hover{background:color-mix(in srgb,var(--fc) 12%,transparent);color:var(--ink)}.fd.open .fdB{color:var(--ink);font-weight:600}.fdI{width:17px;height:17px;flex-shrink:0;fill:none;stroke:var(--fc);stroke-width:1.5;stroke-linejoin:round;stroke-linecap:round}.fdI .f{fill:color-mix(in srgb,var(--fc) 22%,var(--panel))}.fdSyms{display:grid;grid-template-columns:repeat(6,1fr);gap:4px;margin:0 0 12px}.fdSyms button{height:34px;display:grid;place-items:center;border:1px solid transparent;border-radius:8px;background:none;cursor:pointer;padding:0}.fdSyms button:hover{background:var(--sunk)}.fdSyms button[aria-pressed=true]{border-color:var(--fc);background:color-mix(in srgb,var(--fc) 12%,transparent)}.fd.open .fdI .f{fill:color-mix(in srgb,var(--fc) 45%,var(--panel))}
#mdSub{display:flex;align-items:center;gap:2px;height:38px;flex-shrink:0;padding:0 12px;overflow-x:auto;scrollbar-width:none;border-bottom:1px solid var(--line);background:color-mix(in srgb,var(--fc) 9%,var(--panel))}#mdSub[hidden]{display:none}.modes #mdSub .mb{height:30px;padding:0 12px;border-radius:7px;border-bottom:0;font-size:13.5px}.modes #mdSub .mb[hidden],.modes #mdSub .mb::after{display:none}.modes #mdSub .mb.on{background:var(--panel);box-shadow:0 0 0 1px color-mix(in srgb,var(--fc) 45%,transparent)}#mdMore{position:fixed;z-index:80;width:236px;background:var(--panel);border:1px solid var(--line);border-radius:11px;box-shadow:0 10px 34px rgba(0,0,0,.2);padding:6px;display:grid;gap:2px}#mdMore[hidden]{display:none}#mdMore>button.bt{display:flex;align-items:center;justify-content:flex-start;gap:10px;width:100%;height:36px;padding:0 10px;border:0;border-radius:7px;font-size:14px;font-weight:400;color:var(--ink)}#mdMore>button.bt[hidden],#mdMore>button.bt.hi{display:none}#mdMore>button.bt:hover{background:var(--sunk)}#mdMore #mdArea{width:100%;max-width:none;height:36px;margin-bottom:4px;font-size:14px}#mdMoreB.on{color:var(--link);border-color:var(--accent)}#mdMoreB svg{flex-shrink:0}.fdOk{line-height:0;color:var(--fc)}.fdOk svg{width:13px;height:13px}.fdV{width:6px;height:6px;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:translateY(-2px) rotate(45deg);opacity:.6}.modes .fd .mb{height:30px;padding:0 11px;border-radius:7px;border-bottom:0;font-size:13.5px}.modes .fd .mb.on{background:var(--panel);box-shadow:0 0 0 1px color-mix(in srgb,var(--fc) 45%,transparent)}.modes .fd .mb[hidden]{display:none}.modes .fd .mb.on::after{display:none}
#mdBar{position:absolute;left:50%;bottom:14px;transform:translateX(-50%);z-index:26;background:var(--panel);border:1px solid var(--line);border-radius:13px;box-shadow:0 6px 24px rgba(0,0,0,.18);padding:8px;width:min(420px,calc(100% - 20px));font-size:14px}#mdBar[hidden]{display:none}#mdBar.back{width:auto;padding:4px;white-space:nowrap}.mdBarH{display:flex;align-items:center;gap:8px;padding:0 2px 6px 8px}.mdBarH b{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}.mdBarX{border:0;background:none;color:var(--ink3);font-size:20px;width:40px;height:32px;cursor:pointer}.mdBarA{display:grid;grid-template-columns:repeat(4,auto);gap:6px}#mdBar button:not(.mdBarX){min-height:40px;border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:9px;font:inherit;font-size:13px;padding:0 8px;cursor:pointer;white-space:nowrap;text-align:center;justify-content:center}#mdBar.back button:not(.mdBarX){border-color:transparent;padding:0 14px}.mdRow.thru .mdName{opacity:.6}@media(max-width:860px){.modes.hasBar #mdNext,.modes.info #mdNext,.modes.treeOpen #mdNext{display:none}}#mdNext{position:fixed;left:14px;bottom:14px;z-index:30;display:flex;align-items:center;gap:12px;max-width:min(460px,calc(100vw - 28px));background:var(--panel);border:1px solid var(--line);border-radius:11px;box-shadow:0 6px 24px rgba(0,0,0,.16);padding:8px 6px 8px 14px;font-size:14px}#mdNext[hidden]{display:none}#mdNext b{display:block;font-size:12px;font-weight:600;color:var(--ink3)}#mdNext.you b{color:var(--link)}#mdNext.done b{color:var(--ok)}#mdNext .bt{flex-shrink:0;min-height:32px}.mdNextX{border:0;background:none;color:var(--ink3);width:26px;height:30px;font-size:17px;cursor:pointer;margin-left:-8px;border-radius:6px}.mdNextX:hover{color:var(--ink)}.mbPop.fdPop{width:320px;padding:14px 16px;border-top:3px solid var(--fc);font-size:14px;color:var(--ink)}.fdFor{color:var(--ink2);margin-top:2px}.fdSteps{list-style:none;margin:12px 0;padding:0}.fdSteps li{display:flex;gap:9px;padding:4px 0}.fdSteps i{flex:none;width:16px;height:16px;margin-top:2px;border:1.5px solid var(--ink3);border-radius:50%;line-height:0}.fdSteps .ok i{border-color:var(--fc);color:var(--fc)}.fdSteps .ok i svg{width:13px;height:13px}.fdSteps .ok{color:var(--ink2)}.fdPop .mbItem{margin:0 -10px}.fdPop input,.fdPop textarea,.fdPop select{font:inherit;color:var(--ink);background:var(--sunk);border:1px solid var(--line);border-radius:7px;padding:6px 9px;width:100%;margin-bottom:8px;resize:vertical}
.fdCols{display:flex;gap:8px;margin:4px 0 12px}.fdCols button{width:26px;height:26px;border-radius:50%;border:2px solid var(--panel);cursor:pointer;padding:0}.fdCols button[aria-pressed=true]{box-shadow:0 0 0 2px var(--ink)}.fdMove{display:grid;grid-template-columns:minmax(0,1fr) auto 124px;gap:8px;align-items:center;padding:3px 0}.fdMove select{margin:0}.fdRow{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}.modes.planning #scB,.modes.planning #pane3d .ftr,.modes.planning #mdPill,.modes.planning #mdInfoV,.modes.planning #mdTree,.modes.planning #hoverChip{display:none!important}
.mbG{display:inline-flex;align-items:center;gap:6px}.mbG::after{content:'';width:6px;height:6px;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:translateY(-2px) rotate(45deg);opacity:.7}.mbPop{position:fixed;z-index:80;min-width:220px;max-width:calc(100vw - 16px);max-height:calc(100dvh - 64px);overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:0 12px 40px rgba(0,0,0,.28);padding:6px}.mbPop[hidden]{display:none}.mbItem{display:flex;align-items:center;border-radius:8px}.mbItem:hover{background:var(--raise)}.mbItem.on{background:var(--pick)}.mbItem>button{border:0;background:none;color:var(--ink);cursor:pointer;padding:9px 12px;text-align:left;border-radius:8px}.mbItem>button:first-child{flex:1;min-width:0}.mbPin{color:var(--ink3)!important;padding:8px!important;line-height:0}.mbPin[aria-pressed=true]{color:var(--accent)!important}.mbPin svg{width:15px;height:15px}
#mdMenu{position:fixed;z-index:80;width:310px;max-width:calc(100vw - 16px);max-height:calc(100dvh - 64px);overflow:auto;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:0 12px 40px rgba(0,0,0,.28);padding:6px}#mdMenu button.opt{display:block;width:100%;text-align:left;border:0;background:none;border-radius:8px;padding:8px 12px}#mdMenu button.opt:hover{background:var(--raise)}#mdMenu b{display:block;font-weight:600}#mdMenu form{padding:10px}#mdMenu textarea{width:100%;min-height:92px;margin:8px 0;padding:8px 10px;border:1px solid var(--line);border-radius:8px;background:var(--sunk);resize:vertical}
.mdX{margin-left:7px;color:var(--ink3);font-size:15px;line-height:1;border-radius:4px;padding:1px 4px}.mdX:hover{background:var(--raise);color:var(--ink)}.modes .mb:not(.on) .mdX{display:none}
#mdBack{display:none}.modes.page #mdBack{display:inline-flex}
@media(prefers-reduced-motion:reduce){#mdLoad>i{animation:none}}
@media(max-width:860px){
#shell.modes #topbar{height:auto;flex-wrap:wrap;padding-bottom:0}#shell.modes #mTb{order:3;width:100%;overflow-x:auto;scrollbar-width:none}#shell.modes #mTb .mb{flex:0 0 auto;justify-content:center;height:40px}
.modes #mdSide{left:8px;right:8px;width:auto;top:auto;bottom:8px;max-height:38%;padding-top:14px;padding-bottom:0}.modes.building #b3{bottom:calc(var(--sheet,0px) + 10px)!important}.modes.building #b3say{bottom:calc(var(--sheet,0px) + 68px)!important}.modes #mdPill,.modes.hasView #mdPill{left:8px;top:58px}
.modes.tall #mdSide{top:8px;max-height:none!important}
html body #shell.modes #mdTree{left:8px;top:52px;width:min(300px,calc(100% - 16px));max-height:min(54dvh,calc(100% - 128px));z-index:45;padding-bottom:0}
html body #shell.modes #mdSide #mdBody{padding-bottom:calc(32px + env(safe-area-inset-bottom,0px))}
html body #shell.modes #mdTree #mdParts{padding-bottom:16px}
.modes.cmFloat #mdCmDock{left:8px;right:8px;top:auto;bottom:8px;width:auto;max-height:62%}
.modes #mdTreeB{display:inline-flex}.modes #peekWrap{display:none}.modes #hoverChip{display:none}
.mdName{padding:9px 0;font-size:14px}.mdEye{visibility:visible;padding:8px}.modes .bt{min-height:40px}#mdExp span{display:none!important}.modes #pane3d .ftr{top:8px;right:8px}#mdExp input{width:74px}.modes #topbar{padding:0 8px}
.modes.hasView:not(.swap):not(.page) #mdInfoV{top:10px;right:8px;min-height:30px;height:30px;padding:0 9px;font-size:12.5px}
}
@media(max-width:480px){.modes #pane3d .ftr{gap:0;padding-left:4px;padding-right:4px}.modes #pane3d .ftr .fl{padding:0 6px;min-width:0}.modes #pane3d .ftr .mdIc{width:30px;padding:0}.modes #pane3d .ftr .mdSplit{display:none}}
.mdFaces{display:flex;flex-wrap:wrap;gap:12px 16px;margin-bottom:8px}.mdFaces figure{margin:0}.mdFaces figcaption{font-size:12px;color:var(--ink3);margin-top:3px}.mdFaces svg{max-width:100%}
.mdWhich{position:absolute;z-index:7;top:14px;right:92px;max-width:45%;min-height:34px;padding:0 10px;border:1px solid var(--line);border-radius:7px;background:var(--panel);color:var(--ink);font:inherit}@media(max-width:700px){.mdWhich{top:auto;bottom:14px;right:14px;max-width:70%}}.modes.tooling #hoverChip{display:none!important}.modes.tooling.building #b3{bottom:66px}.modes.tooling.building #b3say{bottom:126px}.modes.building #mdFind{display:none}.modes.building #b3say{bottom:78px}.mdStage{font-size:12px;color:var(--ink3);font-weight:600;padding:10px 8px 3px}.mdStepRow{display:grid;grid-template-columns:24px 1fr auto;gap:6px;width:100%;text-align:left;align-items:start;border:0;background:none;color:var(--ink);font:inherit;font-size:13px;padding:6px 8px;border-radius:8px;cursor:pointer;line-height:1.35}.mdStepRow:hover{background:var(--raise)}.mdStepRow.on{background:var(--pick)}.mdStepRow i{font-style:normal;color:var(--ink3);font-variant-numeric:tabular-nums}.mdStepRow.done i{color:var(--ok)}.mdStepRow em{font-style:normal;width:8px;height:8px;border-radius:50%;margin-top:5px}.mdStepRow em.fail{background:var(--bad)}.mdStepRow em.warn{background:var(--warn)}.mdVer{position:relative;margin:10px -8px 0 0}.mdVer svg{position:absolute;left:0;top:0;pointer-events:none}.mdV{display:block;width:calc(100% - var(--g,38px));margin-left:var(--g,38px);text-align:left;border:0;background:none;color:var(--ink);font:inherit;font-size:13px;line-height:1.35;padding:7px 8px 9px;border-radius:8px;cursor:pointer}.mdV b{font-weight:500}.mdV.cad b{font-weight:600}.mdV:not(.cad) b{color:var(--ink2)}.mdV:hover{background:var(--raise)}.mdV.on{background:var(--pick)}.mdTags{display:flex;gap:4px;flex-wrap:wrap;margin-top:4px}.mdTags span{font-size:11.5px;border:1px solid var(--line);border-radius:5px;padding:0 6px;color:var(--ink2)}.mdTags .here{border-color:var(--accent);color:var(--accent)}.mdVer .mdMore{margin-left:var(--g,38px);padding:6px 0 14px 8px}.mdSeg{display:flex;gap:4px;margin:2px 0 8px}.mdSeg button{flex:1;text-align:center;justify-content:center;border:1px solid var(--line);background:none;color:var(--ink);font:inherit;font-size:13px;border-radius:7px;padding:6px 4px;cursor:pointer}.mdSeg .on{background:var(--pick);border-color:var(--accent)}.mdRow1{display:grid;grid-template-columns:10px minmax(0,1fr) auto;gap:8px;align-items:baseline;width:100%;text-align:left;border:0;background:none;color:var(--ink);font:inherit;font-size:13px;padding:6px 6px;border-radius:7px;cursor:pointer}.mdRow1:hover{background:var(--raise)}.mdRow1.on{background:var(--pick)}.mdRow1 span{overflow-wrap:anywhere}.mdRow1 i{width:9px;height:9px;border-radius:50%;background:linear-gradient(90deg,#e0463a 50%,#27a567 50%)}.mdRow1 i.new{background:#27a567}.mdRow1 i.gone{background:#e0463a}
@media(min-width:1100px){.modes.info #mdCmp{left:calc(50% - 176px)}}#mdAway{padding:0 8px 12px;flex:0 1 auto;max-height:46%;overflow-y:auto}#mdAway:empty{display:none}#mdAway h3{margin:14px 0 4px}#mdCmp{position:absolute;left:50%;bottom:14px;transform:translateX(-50%);z-index:6;display:flex;align-items:center;gap:18px;background:var(--glass);border:1px solid var(--line);border-radius:11px;padding:8px 12px;max-width:calc(100% - 24px);font-size:13px;color:var(--ink)}#mdCmp[hidden]{display:none}.cmK{display:grid;gap:2px}.cmK span{display:flex;gap:6px;align-items:center;color:var(--ink2)}.cmK i{width:10px;height:10px;border-radius:3px}.cmS{display:flex;align-items:center;gap:6px}.cmS input{width:130px;accent-color:var(--accent)}.cmL,.cmX{border:0;background:none;color:var(--ink2);font:inherit;padding:6px 4px;border-radius:6px;cursor:pointer;white-space:nowrap}.cmL:hover,.cmX:hover{color:var(--ink);background:var(--raise)}@media(max-width:860px){#mdCmp{flex-wrap:wrap;gap:4px 12px;justify-content:center;bottom:calc(var(--sheet,0px) + 10px);width:calc(100% - 16px)}.cmS input{width:96px}}
.mdStepRow{scroll-margin-top:42px}.mdStepRow.mdOver{position:sticky;top:0;z-index:2;min-height:36px;align-items:center;border-radius:0;border-bottom:1px solid var(--line)}.mdStepRow.mdOver:not(.on):not(:hover){background:var(--panel)}.mdStepAt{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px}.mdStepAt .bt{flex-shrink:0}
.mdWho{display:grid;grid-template-columns:1fr 1fr;gap:4px;margin:12px 0 6px}.mdWho button{border:1px solid var(--line);background:none;color:var(--ink);font:inherit;font-size:13px;border-radius:8px;padding:7px 8px;cursor:pointer}.mdWho button.on{background:var(--pick);border-color:transparent;font-weight:600}
.mdTool{display:grid;grid-template-columns:1fr auto;gap:2px 10px;width:100%;text-align:left;border:0;background:none;color:var(--ink);font:inherit;font-size:13px;padding:6px 8px;border-radius:8px;cursor:pointer}.mdTool:hover{background:var(--raise)}.mdTool.on{background:var(--pick);font-weight:600}.mdTool span:last-child{color:var(--ink3);font-weight:400;font-variant-numeric:tabular-nums}.mdTool.no{color:var(--ink3)}
.mdKit{display:grid;grid-template-columns:70px 1fr auto auto;gap:2px 8px;align-items:center;width:100%;text-align:left;border:0;background:none;color:var(--ink);font:inherit;font-size:13px;padding:7px 6px;border-radius:9px;margin-top:2px}button.mdKit{cursor:pointer}button.mdKit:hover{background:var(--raise)}button.mdKit.on{background:var(--pick)}.mdKit b{font-weight:600;line-height:1.3;display:block}.mdKit .mdNote{margin:1px 0 0}.mdKit.no{opacity:.62;cursor:default}.mdPic{display:flex;align-items:center;min-height:30px}.mdPic.big{margin:12px 0;justify-content:center}.mdStar{border:0;background:none;color:var(--ink3);font:inherit;font-size:18px;width:28px;height:32px;padding:0;border-radius:8px;cursor:pointer;line-height:1}.mdStar:hover{background:var(--raise)}.mdStar.on{color:var(--accent)}span.mdStar{cursor:inherit;width:auto;background:none!important;height:auto}
.mdSetup label{display:grid;grid-template-columns:1fr 130px;gap:10px;align-items:center;margin-top:8px;font-size:13px}.mdSetup label span{display:flex;gap:6px;align-items:center}.mdSetup input{width:100%;min-width:0}.mdSetup em{font-style:normal;color:var(--ink3)}
.mdFast{border-radius:10px;background:var(--raise);margin-top:8px;overflow:hidden}.mdFastTop{display:flex;justify-content:space-between;gap:12px;align-items:center;width:100%;text-align:left;border:0;background:none;color:var(--ink);font:inherit;font-size:13px;padding:10px 12px;cursor:pointer}.mdFastTop:hover{background:var(--pick)}.mdFastTop svg{flex-shrink:0}.mdThru{display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;padding:0 12px 10px;font-size:13px}.mdThru em{font-style:normal;color:var(--ink3)}.mdThru button{display:inline-flex;gap:6px;align-items:center;border:1px solid var(--line);background:var(--panel);color:var(--ink);font:inherit;font-size:13px;padding:3px 8px;border-radius:7px;cursor:pointer}.mdThru button:hover{background:var(--pick)}
.mdTell{margin:2px 0 8px;font-size:13px}.mdTellB{border:0;background:none;color:var(--link);font:inherit;font-size:13px;padding:5px 12px;border-radius:7px;cursor:pointer}.mdTellB:hover{background:var(--raise)}@media(hover:hover){.mdF1 .mdTell:not(.has) .mdTellB{opacity:0}.mdF1:hover .mdTellB,.mdF1:focus-within .mdTellB,.mdF1 .mdFind.on+.mdTell .mdTellB{opacity:1}}.mdTell textarea{width:100%;box-sizing:border-box;resize:vertical;margin-top:8px;font:inherit;font-size:13px;padding:8px 10px}.mdQuick{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}.mdQuick button{border:1px solid var(--line);background:var(--panel);color:var(--ink);font:inherit;font-size:13px;padding:6px 10px;border-radius:15px;cursor:pointer}.mdQuick button:hover{background:var(--pick)}.mdTalk{border-left:2px solid var(--accent);padding:2px 0 2px 10px;margin:8px 0 6px 4px}.mdTalk .me{font-weight:600;white-space:pre-wrap;overflow-wrap:anywhere}.mdTalk .ai{white-space:pre-wrap;overflow-wrap:anywhere;margin:4px 0}
.mdThen{display:grid;gap:6px;margin-top:14px}.mdThen div{display:grid;grid-template-columns:1fr auto 14px auto;gap:8px;align-items:baseline;font-size:13px}.mdThen b{font-size:16px;font-variant-numeric:tabular-nums}.mdThen i{font-style:normal;color:var(--ink3)}.mdThen .ok{color:var(--ok)}.mdThen .bad{color:var(--bad)}.mdSaid{margin:10px 0 0;padding-left:18px;font-size:13px}.mdWas{margin-top:3px}.mdWas s{color:var(--ink3)}
.mdNums{display:grid;grid-template-columns:1fr 1fr;gap:10px 14px;margin:14px 0}.mdNums b{display:block;font-size:20px;font-weight:650;font-variant-numeric:tabular-nums}.mdNums span{font-size:12.5px;color:var(--ink3)}.mdNums .bad b{color:var(--bad)}
@keyframes mdWait{50%{opacity:.45}}.mdWait{animation:mdWait 1.6s infinite}
`;

  /** What each check answers, in plain words. The formal title is still shown with the details. */
  const PLAIN = {
    'sys.requirements_integrity': 'Requirements locked', 'sys.independent_adversarial_critic': 'Independent review', 'sys.artifact_provenance_and_consistency': 'Reports match the design',
    'sys.adversarial_stress_suite': 'Worst-case combinations', 'mech.retention_graph': 'Parts held in place', 'mech.thin_wall_sharp_edges': 'Thin walls and sharp edges',
    'mech.sketch_hygiene': 'Sketches fully defined', 'mech.fillets': 'Fillets and corners', 'mech.dfm_lint': 'Printable as drawn', 'mech.mate_continuity': 'Fasteners line up', 'mech.assembly_sequence': 'Can be put together',
    'mech.tolerance_stackup': 'Fits with real tolerances', 'mech.fea_static_contact': 'Strength under load', 'mech.fea_heavy_modal': 'Vibration', 'mech.parametric_adapt': 'Survives size changes',
    'mech.seam_protrusion_and_macro_audit': 'Seams and protrusions', 'elec.kicad_erc_drc': 'Schematic and board rules', 'elec.conducted_emi_spice': 'Power noise and surges',
    'elec.harness_power_flow': 'Harness current and fuses', 'elec.pcb_3d_em_si': 'Board signal quality', 'elec.pcb_power_thermal': 'Board heat and voltage drop', 'elec.pcb_mechanical_envelope': 'Boards fit the CAD',
    'elec.thermal_enclosure': 'Heat inside the enclosure', 'elec.bench_hitl': 'Bench test', 'sw.firmware_sitl': 'Firmware in simulation', 'sw.stack_compatibility_and_observability': 'Software versions work together',
  };
  const plainCheck = (k) => PLAIN[k.check_id] || k.title;

  /** A name people can read, from a CAD name such as Q1_Ref_MGN9C_LowerY. The CAD name stays in the tooltip and the details. */
  function nice(raw, prefix) {
    let t = String(raw || '');
    if (prefix && t.startsWith(prefix)) t = t.slice(prefix.length);
    t = t.replace(/^(Ref|SCS|Wire)_(?=.)/, '');
    const words = t.replace(/_+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/\b([A-Z])([A-Z][a-z])/g, '$1 $2').split(' ').filter(Boolean);
    const out = words.map((w) => ({ Brkt: 'bracket', Elec: 'electronics' }[w] || (/^[A-Z][a-z]+$/.test(w) ? w.toLowerCase() : w))).join(' ');
    return out ? out[0].toUpperCase() + out.slice(1) : String(raw || '');
  }

  const GROUPS = ['Made parts', 'Sheet metal', 'Bought parts', 'Fasteners', 'Wiring'];
  function groupOf(p) {
    const t = `${p.name} ${file(p.part_file)}`;
    if (/(^|[_ ])(wir(e|es|ing)|harness)/i.test(t)) return 'Wiring';
    if (/(^|[_ ])ref_/i.test(t)) return 'Bought parts';
    if (/(hardware|bolts?|screws?|fasteners?|washers?)([_ .]|$)/i.test(t)) return 'Fasteners';
    if (/(^|[_ ])(scs|sheet_?metal)_/i.test(t)) return 'Sheet metal';
    return 'Made parts';
  }

  const INK = { RED: '#d62f2f', ORG: '#ee7d18', ORN: '#ee7d18', YLW: '#e8c400', YEL: '#e8c400', GRN: '#2f9e4f', BLU: '#2c6fd6', VIO: '#8447c9', PUR: '#8447c9', BRN: '#855230', BLK: '#1b1b1b', WHT: '#fafafa', GRY: '#8f9499', PNK: '#ee8fb4' };
  /** Pin rows from an order sheet's pinout text, or null when it isn't written pin by pin. */
  function pinRows(text) {
    const rows = String(text || '').split(/[;,]\s*(?=P\d)/).map((t) => t.trim().match(/^(P\d+(?:\s*\+\s*P?\d+)*)\s*(?:=|->|:)\s*(.+)$/));
    if (rows.length < 2 || rows.some((r) => !r)) return null;
    return rows.map((r) => { const c = r[2].match(/(?:^|[^A-Za-z]|\dx)(RED|ORG|ORN|YLW|YEL|GRN|BLU|VIO|PUR|BRN|BLK|WHT|GRY|PNK)(?![A-Za-z])/); return { pin: r[1], text: r[2], color: c ? INK[c[1]] : '' }; });
  }

  function hash(s) {
    let h = 5381;
    for (let i = 0; i < s.length; i++) h = ((h * 33) ^ s.charCodeAt(i)) >>> 0;
    return h.toString(36);
  }

  /** Split a Markdown guide at its headings, down to the third level, so each page is one piece of work. */
  function pages(md) {
    const out = [];
    let cur = null;
    let fence = false;
    let above = '';
    for (const line of String(md || '').replace(/\r/g, '').split('\n')) {
      if (/^\s*```/.test(line)) fence = !fence;
      const m = !fence && line.match(/^(#{1,3})\s+(.*)/);
      if (m) {
        const title = m[2].replace(/[`*]/g, '').trim();
        if (m[1].length < 3) above = title;
        cur = { title, above: m[1].length === 3 ? above : '', lines: [] };
        out.push(cur);
      } else {
        if (!cur) { cur = { title: 'Introduction', above: '', lines: [] }; out.push(cur); }
        cur.lines.push(line);
      }
    }
    return out.map((p) => ({ title: p.title, above: p.above, text: p.lines.join('\n').replace(/\n\s*---+\s*$/, '').trim() })).filter((p) => p.text);
  }

  /**
   * bridge: see the bottom of workbench.html. Used here: pid, vp, api, toast, scene, project(), tab(), page(tab, sub), show3d(),
   * canvases(), openCanvas(i), build(), replay(), step(i), markdown(), select(pick), reload(), swap(bodies), main, shell, nav, mount3d
   */
  function init(bridge) {
    document.head.appendChild(el('style', '', CSS)); if (window.__VERIMENT_ART__) document.head.appendChild(el('style', '', window.__VERIMENT_ART__.CSS));
    const shell = bridge.shell;
    const tree = el('aside'); tree.id = 'mdTree'; tree.setAttribute('aria-label', 'Product tree');
    const find = el('input', 'in'); find.id = 'mdFind'; find.type = 'search'; find.placeholder = 'Find a part'; find.setAttribute('aria-label', 'Find a part');
    const partsBox = el('div'); partsBox.id = 'mdParts';
    tree.append(find, partsBox);
    const side = el('aside'); side.id = 'mdSide'; side.setAttribute('aria-label', 'Details');
    const body = el('div'); body.id = 'mdBody';
    side.append(body);
    bridge.main.append(tree, side);
    const dock = el('div'); dock.id = 'mdCmDock'; // the comments panel lives here
    let nav = null;

    const S = {
      mode: '', parts: [], sizes: {}, picked: '', open: new Set(), filter: '',
      checks: null, wiring: null, changes: null, progress: {}, openItem: '', guide: 0, page: 0, from: 'design',
      sync: null, notes: {}, sure: '', working: '', failed: null, field: '', fieldState: {}, groups: [], group: null, sheet: {}, lit: '', asm: null, asmStyle: '', step: -1, screw: '', guideOn: false, views: null, folders: null, view: '', area: '', unfolded: new Set(),
      checkFind: '', checkFilter: '',
    };
    let marks = new Map(); // body name -> color
    let only = null; // when set, every other body is faded
    let spot = false; // pointing at a place that may be inside the part
    let home = null; // the view before we moved the camera
    const isLight = () => { const m = getComputedStyle(bridge.host).backgroundColor.match(/\d+/g); return !!m && +m[0] > 128; };
    let DF = null; // two versions of the CAD over each other
    let PY = null; // plays a recorded run
    let B3 = null; let INS = null; // the build player, and the cut and measure tools
    let turn = 0; // stops a slow answer from overwriting a newer view

    // --- 3D view ---------------------------------------------------------------

    /** Our colors go on after the viewer has set a body's own look, so hiding, hovering and x-ray keep working. */
    function hook() {
      const vp = bridge.vp();
      if (!vp || vp._mdHooked || !vp._applyBodyVisualState) return vp;
      if (vp._loop && vp.renderer) { // no drawing while the 3D view is out of sight
        const turn = vp._loop;
        vp._loop = function () {
          if (!this._disposed && (this._mdBusy || !this.renderer.domElement.clientWidth)) { this._lastFrameMs = performance.now(); this._rafId = requestAnimationFrame(() => this._loop()); return; }
          turn.call(this);
        };
      }
      const read = vp.loadScene; // drawing between every two parts makes a big model many times slower to load
      vp.loadScene = async function (...a) { this._mdBusy = (this._mdBusy || 0) + 1; try { return await read.apply(this, a); } finally { this._mdBusy -= 1; } };
      vp.onPickNone = () => clearAll();
      const plain = vp._applyBodyVisualState;
      vp._applyBodyVisualState = function (rec) {
        plain.call(this, rec);
        if (!rec || rec.isPrevGhost) return;
        const faded = !!only && !only.has(rec.name);
        const thru = faded || !!rec.userXRay;
        if (thru !== !!rec._mdFaded) {
          rec._mdFaded = thru;
          for (const m of [rec.cadMesh, rec.resultMesh]) if (m) { if (thru) m.raycast = () => {}; else delete m.raycast; } // clicks go through faded and see-through parts
        }
        if (B3 && B3.gone.has(rec.name)) { rec.wrapper.visible = false; return; }
        const cmp = DF && DF.own(rec.name); // comparing two versions: changed parts are drawn by diff3d.js instead
        if (cmp != null) { if (cmp < 0.02) { rec.wrapper.visible = false; return; } Object.assign(rec.cadMat, { opacity: cmp, transparent: cmp < 0.99, depthWrite: cmp > 0.6 }); if (rec.edgeLines) rec.edgeLines.visible = cmp > 0.35; return; }
        if (rec.userHidden) return;
        const later = !!B3 && B3.ghosts.has(rec.name); // not built yet, shown faintly because a wire goes around it
        if (rec.edgeMat) { if (rec._mdInk == null) rec._mdInk = rec.edgeMat.opacity; rec.edgeMat.opacity = later ? rec._mdInk * 0.5 : rec._mdInk; }
        if (later) { if (marks.has(rec.name) && rec.cadMat.emissive) rec.cadMat.emissive.setHex(marks.get(rec.name)); Object.assign(rec.cadMat, { opacity: marks.has(rec.name) ? 0.45 : 0.16, transparent: true, depthWrite: false }); return; }
        const c = marks.has(rec.name) ? marks.get(rec.name) : rec.name === S.picked ? PICKED : null;
        if (c != null && !rec.isHovered && rec.cadMat.emissive) rec.cadMat.emissive.setHex(c);
        if (faded) {
          Object.assign(rec.cadMat, { opacity: 0.06, transparent: true, depthWrite: false });
          if (rec.edgeLines) rec.edgeLines.visible = false;
          if (rec.resultMesh) rec.resultMesh.visible = false;
        } else if (spot && only) Object.assign(rec.cadMat, { opacity: 0.4, transparent: true, depthWrite: false });
      };
      vp._mdHooked = true;
      return vp;
    }

    // --- Clearing a selection --------------------------------------------------

    const chip = btn('', () => clearAll(), ''); chip.id = 'mdSel'; chip.hidden = true; chip.title = 'Clear the selection (Esc)'; bridge.host.append(chip);
    const chosen = () => (S.group ? S.group.name : S.mode === 'build' ? (S.screw || S.picked ? called(S.screw || S.picked) : '') : S.picked ? called(S.picked) : (S.mode === 'wiring' || S.mode === 'checks' || S.mode.startsWith('view:')) && S.openItem ? (S.mode === 'checks' ? (only ? 'This check' : '') : S.openItem) : '');
    const small = matchMedia('(max-width:860px)');
    const glass = () => { const vp = bridge.vp(); return [...((vp && vp._userXRaySet) || [])]; };
    /** Make parts see-through, or solid again. Taps go through a see-through part, so the selection is cleared and the next tap reaches what is behind it. */
    function seeThru(bodies, on) { const vp = bridge.vp(); if (!vp) return; for (const b of bodies) vp.setBodyXRay(b, on); if (on) { only = null; clearAll(); } repaint(); drawTree(); if (S.picked || S.group) card(); }
    const thruBtn = (bodies) => { const g = new Set(glass()); const on = bodies.length > 0 && bodies.every((b) => g.has(b)); return btn(on ? 'Make it solid' : 'See through', () => seeThru(bodies, !on)); };
    /** On a phone, a tapped part gets a small bar instead of a card over half the model. */
    const bar = el('div'); bar.id = 'mdBar'; bar.hidden = true; bar.setAttribute('role', 'toolbar'); bar.setAttribute('aria-label', 'The selected part'); bridge.host.append(bar);
    function barNow() {
      const all = S.group ? groupBodies(S.group) : S.picked ? [S.picked] : []; const g = glass(); const back = !all.length && g.length > 0 && S.mode === 'design';
      const show1 = back || (all.length > 0 && small.matches && S.mode === 'design' && !shell.classList.contains('info')); shell.classList.toggle('hasBar', show1); bar.hidden = !show1; bar.classList.toggle('back', back);
      if (!show1) return;
      if (back) { bar.replaceChildren(btn(`Make ${plural(g.length, 'part')} solid again`, () => seeThru(g, false))); return; }
      const h = el('div', 'mdBarH'); const x = btn('×', () => clearAll(), 'mdBarX'); x.setAttribute('aria-label', 'Clear the selection'); h.append(el('b', '', chosen()), x);
      const acts = el('div', 'mdBarA'); const lone = all.length === (only ? only.size : -1);
      acts.append(thruBtn(all), btn(lone ? 'Show all' : 'Show only', () => { if (lone) clearAll(); else show(all, 'show', false); }), btn('Hide', () => { const vp = bridge.vp(); for (const b of all) vp.setBodyVisible(b, false); clearAll(); bridge.toast(`Hidden. Bring it back from Parts.`); }), btn('Details', () => { info(true); barNow(); }));
      bar.replaceChildren(h, acts);
    }
    small.addEventListener('change', () => barNow());
    function chipNow() { barNow(); const t = chosen(); chip.hidden = !t || (small.matches && S.mode === 'design'); if (t && chip.dataset.t !== t) { chip.dataset.t = t; chip.replaceChildren(el('i', ''), el('b', '', t), el('kbd', '', 'Esc')); } }
    /** Nothing selected, nothing colored, whatever tab this is. */
    function clearAll() {
      const had = !!chosen(); const vp = bridge.vp(); if (vp && vp._selectedMarker) vp._selectedMarker.visible = false;
      Object.assign(S, { group: null, picked: '', screw: '', at: null }); shell.classList.remove('picked', 'writing'); bridge.select(null);
      if (S.mode === 'build') { if (B3 && S.asm && S.asm.steps && S.step >= 0) lightStep(); else { marks = new Map(); repaint(); } drawTree(); drawBuild(); return had; }
      if (S.mode === 'design') { show(null); pick(null); return had; }
      if (S.mode === 'changes') { show(null); drawTree(); return had; }
      if (D) D.pick(null);
      if (S.mode === 'checks') { S.openItem = ''; show(null); drawChecks(); } else if (S.openItem) pickIn(null, S.openItem); else show(null);
      S.openItem = ''; drawTree(); chipNow(); return had;
    }
    addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || e.defaultPrevented || /INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '') && document.activeElement.type !== 'range') return;
      if (shell.classList.contains('cmFloat')) { e.preventDefault(); closeCmFloat(); return; }
      if (document.getElementById('mdMenu') || pop || !more.hidden || (INS && (INS.measuring() || INS.cutting()))) return;
      clearAll();
    });
    addEventListener('keydown', (e) => {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      if (/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '')) return;
      if (S.mode === 'build' && S.asm && S.asm.steps && S.asm.steps.length && !S.guideOn) {
        if (e.key === 'ArrowRight') { e.preventDefault(); toStep(S.step < 0 ? 0 : Math.min(S.asm.steps.length - 1, S.step + 1)); }
        else if (e.key === 'ArrowLeft' && S.step >= 0) { e.preventDefault(); if (S.step === 0) toOverview(); else toStep(S.step - 1); }
      }
    });

    function repaint() {
      chipNow();
      const vp = hook();
      if (vp) for (const r of vp._bodyRecords || []) if (!r.isPrevGhost) vp._applyBodyVisualState(r);
    }

    function syncPanelBtns() {
      const tOn = shell.classList.contains('treeOpen');
      treeB.classList.toggle('on', tOn);
      treeB.setAttribute('aria-pressed', String(tOn));
      const iOn = shell.classList.contains('info');
      infoB.classList.toggle('on', iOn);
      infoB.setAttribute('aria-pressed', String(iOn));
      infoV.classList.toggle('on', iOn);
      infoV.setAttribute('aria-pressed', String(iOn));
    }
    /** Show or hide the details card. Each tab decides whether it needs it, and the person can always change that. */
    function info(on) {
      if (on && innerWidth <= 860 && shell.classList.contains('treeOpen')) {
        shell.classList.remove('treeOpen');
      }
      requestAnimationFrame(() => barNow()); shell.classList.toggle('info', !!on); syncPanelBtns(); aside();
    }
    /** Keep the model in the middle of whatever space the floating panels leave, and small enough to fit there. */
    const cam = { dx: 0, dy: 0, zoom: 1, key: '', run: 0, fx: 1, fy: 1, fit: 1 };
    function aside() {
      if (side.offsetWidth) shell.style.setProperty('--sideW', `${side.offsetWidth}px`);
      const vp = bridge.vp(); const c = vp && vp.camera; if (!c || !c.setViewOffset) return;
      const w = bridge.host.clientWidth; const h = bridge.host.clientHeight; if (!w || !h) return;
      const inset = shell.classList.contains('hasView') && !shell.classList.contains('swap');
      const wide = !inset && w > 860;
      const left = wide && tree.offsetWidth ? tree.offsetWidth + 12 : 0; const right = wide && side.offsetWidth ? side.offsetWidth + 12 : 0;
      const free = Math.max(160, w - left - right); const low = !inset && !wide && side.offsetHeight && !shell.classList.contains('tall') ? side.offsetHeight + 8 : 0; shell.style.setProperty('--sheet', `${low}px`);
      const room1 = Math.max(120, h - low - (low ? 56 + (shell.classList.contains('building') ? 60 : 0) : 0));
      const to = { dx: (right - left) / 2, dy: low ? (h - room1) / 2 - 56 : 0, zoom: Math.max(0.3, Math.min(1, free / Math.min(w, h * 0.95), low ? (room1 / h) * 1.1 : 1)) };
      Object.assign(cam, { fx: free / w, fy: low ? room1 / h : 1, fit: to.zoom });
      const key = `${w}x${h}/${to.dx}/${to.dy}/${to.zoom.toFixed(3)}/${c.uuid}`; if (cam.key === key) return;
      const fresh1 = !cam.key.endsWith(c.uuid) || matchMedia('(prefers-reduced-motion:reduce)').matches; cam.key = key;
      const from = { dx: cam.dx, dy: cam.dy, zoom: cam.zoom }; const t0 = performance.now(); const id = ++cam.run;
      const step = () => {
        if (id !== cam.run) return;
        const p = fresh1 || dragging ? 1 : Math.min(1, (performance.now() - t0) / 220); const e = 1 - (1 - p) ** 3;
        cam.dx = from.dx + (to.dx - from.dx) * e; cam.dy = from.dy + (to.dy - from.dy) * e; cam.zoom = from.zoom + (to.zoom - from.zoom) * e;
        c.zoom = cam.zoom; if (Math.abs(cam.dx) > 0.5 || Math.abs(cam.dy) > 0.5) c.setViewOffset(w, h, cam.dx, cam.dy, w, h); else { c.clearViewOffset(); c.updateProjectionMatrix(); }
        if (p < 1) requestAnimationFrame(step);
      };
      step();
    }
    let dragging = false;
    { const roAside = new ResizeObserver(() => aside()); roAside.observe(side); roAside.observe(tree); roAside.observe(bridge.host); }
    /** Drag a panel's edge to resize it. The size is remembered, and a double-click puts it back. */
    function grip(panel, name, edge) {
      const g = el('div', `mdGrip ${edge}`); g.tabIndex = 0; g.setAttribute('role', 'separator'); g.setAttribute('aria-label', `Resize ${name}`); g.title = 'Drag to resize. Double-click to reset';
      const key = `veriment_size_${panel.id}_${edge}`; const up = edge === 'up'; const tall = up || edge === 'low'; const prop = tall ? 'maxHeight' : 'width'; // `up` is the top edge of the sheet in a narrow window
      const room = () => {
        if (up) return bridge.host.clientHeight - 90;
        if (tall) {
          const nextPad = panel === tree && shell.classList.contains('hasNext') && nextB && !nextB.hidden && nextB.offsetHeight ? nextB.offsetHeight + 22 : 0;
          return bridge.host.clientHeight - panel.offsetTop - 12 - nextPad;
        }
        return Math.min(720, bridge.host.clientWidth * 0.6);
      };
      const set = (v) => { const n = Math.round(Math.min(room(), Math.max(up ? 90 : tall ? 120 : 190, v))); panel.style[prop] = `${n}px`; aside(); return n; };
      const mine = () => small.matches === up; const load = () => { if (!mine()) { if (prop !== 'maxHeight' || up || panel !== side) panel.style[prop] = ''; return; } const v = store(key); panel.style[prop] = v ? `${up ? Math.min(v, room()) : v}px` : ''; }; if (mine()) load(); small.addEventListener('change', () => { if (mine()) requestAnimationFrame(load); else load(); });
      g.onpointerdown = (e) => {
        e.preventDefault(); g.setPointerCapture(e.pointerId); dragging = true; g.classList.add('on');
        const x = e.clientX; const y = e.clientY; const w0 = panel.offsetWidth; const h0 = panel.offsetHeight; let n = 0; let gone = false;
        g.onpointermove = (q) => { if (up) { const v = h0 + y - q.clientY; gone = v < 60; n = set(v); return; } n = set(tall ? h0 + q.clientY - y : edge === 'right' ? w0 + q.clientX - x : w0 + x - q.clientX); };
        g.onpointerup = g.onpointercancel = () => { g.onpointermove = null; dragging = false; g.classList.remove('on'); if (gone) { panel.style[prop] = ''; load(); info(false); return; } if (n) store(key, n); if (D && !viewBox.hidden) D.reveal(); };
      };
      g.ondblclick = () => { panel.style[prop] = ''; store(key, 0); aside(); };
      g.onkeydown = (e) => { const k = { ArrowLeft: -16, ArrowRight: 16, ArrowUp: -16, ArrowDown: 16 }[e.key]; if (!k) return; e.preventDefault(); store(key, set((tall ? panel.offsetHeight : panel.offsetWidth) + (edge === 'left' || up ? -k : k))); };
      panel.append(g);
    }

    /** The line between the 3D view and a page beside or under it. Sizes are kept as a share of the window. */
    function divide(g, pane) {
      g.tabIndex = 0; g.setAttribute('role', 'separator'); g.setAttribute('aria-label', 'Resize the 3D view'); g.title = 'Drag to resize. Double-click to reset';
      const v = () => (small.matches ? '--planH' : '--planW'); const key = () => `veriment_size_plan_${small.matches ? 'low' : 'side'}`;
      const all = () => (small.matches ? g.parentElement.clientHeight : g.parentElement.clientWidth) || 1; const now = () => (100 * (small.matches ? pane.offsetHeight : pane.offsetWidth)) / all();
      const set = (p) => { const least = Math.min(40, (12000 / all())); const n = +Math.min(100 - least, Math.max(least, p)).toFixed(2); shell.style.setProperty(v(), `${n}%`); return n; };
      for (const [k, n] of [['--planH', 'low'], ['--planW', 'side']]) { const s = store(`veriment_size_plan_${n}`); if (s > 0 && s < 100) shell.style.setProperty(k, `${s}%`); }
      g.onpointerdown = (e) => {
        e.preventDefault(); g.setPointerCapture(e.pointerId); g.classList.add('on'); const at = small.matches ? e.clientY : e.clientX; const p0 = now(); let n = 0;
        g.onpointermove = (q) => { n = set(p0 + (100 * (at - (small.matches ? q.clientY : q.clientX))) / all()); };
        g.onpointerup = g.onpointercancel = () => { g.onpointermove = null; g.classList.remove('on'); if (n) store(key(), n); };
      };
      g.ondblclick = () => { shell.style.removeProperty(v()); store(key(), 0); };
      g.onkeydown = (e) => { const k = { ArrowLeft: 3, ArrowUp: 3, ArrowRight: -3, ArrowDown: -3 }[e.key]; if (!k) return; e.preventDefault(); store(key(), set(now() + k)); };
    }

    /** Color some bodies and fade the rest. `show(null)` puts the whole model back. */
    function show(bodies, color, look) {
      const known = new Set(((bridge.vp() || {})._bodyRecords || []).map((r) => r.name));
      const list = (bodies || []).filter((b) => known.has(b));
      const tone = isLight() ? LIGHT : COLORS;
      marks = new Map(list.map((b) => [b, tone[color] || tone.show]));
      const was = only;
      only = list.length ? new Set(list) : null;
      spot = false;
      const vp = bridge.vp();
      if (only && !was) home = null;
      if (!only && home && vp) { vp._camAnim = { fromPos: vp.camera.position.clone(), toPos: home[0], fromTgt: vp.controls.target.clone(), toTgt: home[1], startMs: performance.now(), durMs: 420 }; home = null; }
      if (vp && vp._selectedMarker) { vp._selectedMarker.visible = false; Object.assign(vp._selectedMarker.material, { depthTest: true, transparent: false }); }
      repaint();
      if (list.length && look !== false) frame(list);
      return list.length;
    }

    function fly(target, dist) {
      const vp = bridge.vp();
      if (!vp || !vp.camera) return;
      if (only && !home) home = [vp.camera.position.clone(), vp.controls.target.clone()];
      const at = vp.controls.target.clone().fromArray(target);
      const dir = vp.camera.position.clone().sub(vp.controls.target);
      if (dir.lengthSq() < 1e-6) dir.set(1, -1, 0.7);
      vp._camAnim = {
        fromPos: vp.camera.position.clone(), toPos: at.clone().addScaledVector(dir.normalize(), dist),
        fromTgt: vp.controls.target.clone(), toTgt: at, startMs: performance.now(), durMs: 420,
      };
    }

    /** Zoom to some bodies. */
    function frame(bodies) {
      const vp = bridge.vp();
      const lo = [Infinity, Infinity, Infinity];
      const hi = [-Infinity, -Infinity, -Infinity];
      for (const b of bodies) {
        const m = S.sizes[b];
        const r = ((vp || {})._bodyRecords || []).find((x) => x.name === b);
        if (!m || !r) continue;
        const o = r.wrapper.position.toArray();
        for (let i = 0; i < 3; i++) { lo[i] = Math.min(lo[i], m.center_mm[i] - m.size_mm[i] / 2 + o[i]); hi[i] = Math.max(hi[i], m.center_mm[i] + m.size_mm[i] / 2 + o[i]); }
      }
      if (!Number.isFinite(lo[0])) return;
      fly(lo.map((v, i) => (v + hi[i]) / 2), Math.max(60, Math.hypot(...hi.map((v, i) => v - lo[i])) * 1.6));
    }

    function point(xyz) {
      const vp = bridge.vp();
      if (!vp || !xyz) return;
      const m = vp._selectedMarker;
      if (m) { m.scale.setScalar(3); m.position.fromArray(xyz); m.visible = true; Object.assign(m.material, { depthTest: false, transparent: true }); m.renderOrder = 999; }
      spot = true;
      repaint();
      fly(xyz, 170);
    }

    // --- Tree ------------------------------------------------------------------

    let bodyToPart = new Map();
    function rebuildPartIndex() {
      bodyToPart = new Map();
      for (const p of S.parts) for (const b of p.bodies || []) bodyToPart.set(b, p);
    }
    const partOf = (b) => bodyToPart.get(b) || S.parts.find((p) => p.bodies.includes(b));
    let prefix = '';
    /** Most projects start every CAD name the same way (Q1_). That start says nothing, so it isn't shown. */
    function learnPrefix() {
      rebuildPartIndex();
      const n = {};
      for (const p of S.parts) { const m = p.name.match(/^[A-Za-z0-9]{1,6}_/); if (m) n[m[0]] = (n[m[0]] || 0) + 1; }
      const [k, c] = Object.entries(n).sort((a, b) => b[1] - a[1])[0] || ['', 0];
      prefix = S.parts.length > 3 && c >= S.parts.length * 0.8 ? k : '';
    }
    const called = (b) => { const p = partOf(b); return nice(p && p.bodies.length === 1 ? p.name : b, prefix); };

    /** Worst finding on each body, for the dots in the tree. */
    let worstCache = { ref: null, val: null };
    function worst() {
      if (worstCache.ref === S.checks && worstCache.val) return worstCache.val;
      const w = new Map();
      const n = new Map();
      for (const c of (S.checks || {}).checks || []) for (const f of c.findings) for (const b of f.bodies) {
        const bad = /FAIL|CRIT|ERROR/i.test(f.severity);
        if (bad || !w.has(b)) w.set(b, bad ? 'fail' : 'warn');
        n.set(b, (n.get(b) || 0) + 1);
      }
      w.count = n;
      worstCache = { ref: S.checks, val: w };
      return w;
    }

    function drawTree() {
      if (S.mode === 'build' && S.asm && S.asm.steps && S.asm.steps.length && !S.guideOn) return void drawSteps();
      const vp = bridge.vp();
      const hidden = new Set((vp && vp._userHiddenSet) || []);
      const clear1 = new Set(glass());
      const drawn = new Set(((vp && vp._bodyRecords) || []).filter((r) => !r.isPrevGhost).map((r) => r.name));
      let parts = S.parts.filter((p) => p.bodies.some((b) => drawn.has(b)));
      if (!parts.length) parts = [...drawn].map((b) => ({ name: b, bodies: [b], part_file: '' })); // a scene that isn't the CAD assembly
      const q = S.filter.toLowerCase();
      const w = worst();
      const rows = [];
      const paintOf = new Map(((bridge.data() || {}).bodies || []).filter((b) => b.color_rgb).map((b) => [b.name, `rgb(${b.color_rgb.map((c) => Math.round(c * 255)).join(' ')})`]));
      const eyeFor = (label, bodies) => {
        const off = bodies.every((b) => hidden.has(b));
        const eye = el('button', 'mdEye', off ? 'Show' : 'Hide');
        eye.setAttribute('aria-label', `${off ? 'Show' : 'Hide'} ${label}`); eye.title = off ? 'Show' : 'Hide';
        eye.onclick = () => { for (const b of bodies) bridge.vp().setBodyVisible(b, off); };
        return [eye, off];
      };
      const folder = (label, key, opened) => {
        const f = el('button', 'mdFold', opened == null ? '' : opened ? '▾' : '▸');
        if (opened == null) f.tabIndex = -1; else { f.setAttribute('aria-label', `${opened ? 'Close' : 'Open'} ${label}`); f.onclick = () => { S.open[opened ? 'delete' : 'add'](key); drawTree(); }; }
        return f;
      };
      const row = (raw, bodies, kid, opened) => {
        const label = nice(raw, prefix);
        const [eye, off] = eyeFor(label, bodies);
        const r = el('div', `mdRow${kid ? ' kid' : ''}${off ? ' off' : ''}${S.picked && (kid || bodies.length === 1 ? bodies[0] === S.picked : bodies.includes(S.picked)) ? ' on' : ''}`);
        if (!kid) r.append(folder(label, raw, opened));
        const n = el('button', 'mdName', label);
        n.title = raw;
        n.onclick = () => { const p = partOf(bodies[0]); if (!kid && bodies.length > 1 && p) pickGroup(S.group && S.group.raw === raw ? null : { name: label, raw, parts: [p] }); else pick({ body: bodies[0] }, true); };
        if (S.group && S.group.raw === raw && !kid) r.classList.add('on');
        n.ondblclick = () => frame(bodies);
        const tint1 = paintOf.get(bodies[0]);
        if (tint1) { const sw = el('span', 'mdSw'); sw.style.background = tint1; r.append(sw); }
        r.append(n);
        const about1 = !kid && partOf(bodies[0]);
        const held = !kid && lockOn((partOf(bodies[0]) || {}).part_file);
        if (held) { const k = el('span', `mdLock${held.mine ? ' me' : ''}`, held.mine ? 'You' : held.who); k.title = `Checked out by ${held.mine ? 'you' : `${held.who} on ${held.computer}`}`; r.append(k); }
        const found = bodies.reduce((t, b) => t + (w.count.get(b) || 0), 0);
        if (found) { const bad = bodies.some((b) => w.get(b) === 'fail'); const d = el('span', `mdBad${bad ? ' fail' : ''}`, found); d.title = `${plural(found, 'finding')} from the checks`; r.append(d); }
        if (about1 && about1.material) { const mt = el('span', 'mdMat', about1.material); mt.title = [about1.material, about1.process].filter(Boolean).join(', '); r.append(mt); }
        if (bodies.every((b) => clear1.has(b))) { const s = el('button', 'mdEye', 'Solid'); s.title = 'Make it solid again'; s.setAttribute('aria-label', `Make ${label} solid again`); s.onclick = () => seeThru(bodies, false); r.append(s); r.classList.add('thru'); }
        r.append(eye);
        rows.push(r);
      };
      const draw = (p) => {
        const kids = p.bodies.filter((b) => drawn.has(b));
        const own = !q || p.name.toLowerCase().includes(q) || nice(p.name, prefix).toLowerCase().includes(q);
        const hit = own ? kids : kids.filter((b) => b.toLowerCase().includes(q) || nice(b, prefix).toLowerCase().includes(q));
        if (!hit.length) return;
        const opened = S.open.has(p.name) || (!own && !!q);
        row(p.name, kids, false, kids.length > 1 ? opened : null);
        if (kids.length > 1 && opened) for (const b of hit) row(b, [b], true);
      };
      const kindOf = (p) => p.group || groupOf(p);
      const sets = [...(S.groups || []), ...GROUPS].map((g) => [g, parts.filter((p) => kindOf(p) === g)]).filter(([, l]) => l.length);
      if (parts.length < 13 || sets.length < 2) parts.forEach(draw);
      else for (const [g, l] of sets) {
        const key = `group:${g}`;
        const opened = !!q || S.open.has(key) || l.some((p) => S.picked && p.bodies.includes(S.picked));
        const at = rows.length;
        if (opened) l.forEach(draw);
        if (q && rows.length === at) continue;
        const bodies = l.flatMap((p) => p.bodies).filter((b) => drawn.has(b));
        const h = el('div', 'mdGroup mdRow');
        const [eye, off] = eyeFor(g, bodies);
        h.classList.toggle('off', off);
        const n = el('button', 'mdName', g);
        if (S.group && S.group.name === g) h.classList.add('on');
        n.onclick = () => pickGroup(S.group && S.group.name === g ? null : { name: g, parts: l });
        h.append(folder(g, key, opened), n, el('span', 'mdCnt', l.length), eye);
        rows.splice(at, 0, h);
      }
      if (hidden.size) { const r = el('div', 'mdRow'); r.append(btn(`Show ${hidden.size} hidden`, () => bridge.vp().showAllBodies())); partsBox.replaceChildren(r, ...rows); } else partsBox.replaceChildren(...rows);
      if (!rows.length) partsBox.append(el('div', 'mdNote mdBox', S.parts.length || drawn.size ? 'No part has that name.' : 'No parts to show.'));
      const on = [...partsBox.querySelectorAll('.on')].pop();
      if (on && S.scroll) on.scrollIntoView({ block: 'nearest' });
      S.scroll = false;
    }

    /** One selection for the tree, the 3D view and the panel. */
    /** Select a subassembly, or a part made of several bodies. It lights up, and the details card adds it up. */
    function pickGroup(g) {
      if (S.mode !== 'design') go('design');
      if (S.picked) { bridge.select(null); pick(null); }
      S.group = g; only = null; marks = new Map(g ? groupBodies(g).map((b) => [b, isLight() ? LIGHT.show : PICKED]) : []);
      shell.classList.remove('writing'); drawings.hidden = !!g; info(!!g && !small.matches); repaint(); drawTree(); card();
    }
    const groupBodies = (g) => g.parts.flatMap((p) => p.bodies);
    function groupCard(g) {
      const all = groupBodies(g); const m = all.map((b) => S.sizes[b]).filter(Boolean);
      const lo = [0, 1, 2].map((i) => Math.min(...m.map((q) => q.center_mm[i] - q.size_mm[i] / 2))); const hi = [0, 1, 2].map((i) => Math.max(...m.map((q) => q.center_mm[i] + q.size_mm[i] / 2)));
      const made = new Map(); for (const p of g.parts) if (p.material) made.set(p.material, (made.get(p.material) || 0) + 1);
      cardBox.replaceChildren(el('h1', '', g.name), facts([
        ['Contains', g.raw ? plural(all.length, 'body', 'bodies') : plural(g.parts.length, 'part')], ['Made of', [...made].sort((a, b) => b[1] - a[1]).map(([k, n]) => (n > 1 ? `${k} ×${n}` : k)).join(', ')],
        ['Overall', m.length ? `${hi.map((v, i) => +(v - lo[i]).toFixed(1)).join(' × ')} mm` : ''], ['Volume', m.length ? `${(m.reduce((t, q) => t + q.volume_mm3, 0) / 1000).toLocaleString(undefined, { maximumFractionDigits: 1 })} cm³` : ''],
      ]));
      const vp = bridge.vp(); const gone = new Set((vp && vp._userHiddenSet) || []); const off = all.every((b) => gone.has(b));
      const acts = el('div', 'mdBtns');
      acts.append(btn('Zoom to it', () => frame(all)), btn(only ? 'Show everything' : 'Show only this', () => { if (only) pickGroup(g); else { show(all, 'show', false); groupCard(g); } }), thruBtn(all), btn(off ? 'Show it' : 'Hide it', () => { for (const b of all) vp.setBodyVisible(b, off); groupCard(g); }), btn('Comment', () => { write(); const t = side.querySelector('#cmNew textarea'); if (t && !t.value) t.value = `${g.name}: `; }), btn('Clear', () => pickGroup(null)));
      cardBox.append(acts);
      const found = ((S.checks || {}).checks || []).map((c) => [c, c.findings.filter((f) => f.bodies.some((b) => all.includes(b))).length]).filter(([, n]) => n);
      if (found.length) cardBox.append(el('h3', '', 'Checks'), ...found.map(([c, n]) => btn(`${plainCheck(c)}: ${plural(n, 'finding')}`, () => { S.openItem = c.check_id; go('checks'); }, 'mdFind')));
      if (!g.raw) { const l = el('div', 'mdLinks'); for (const p of g.parts) { const b = btn('', () => { if (p.bodies.length > 1) pickGroup({ name: nice(p.name, prefix), raw: p.name, parts: [p] }); else pick({ body: p.bodies[0] }, true); }, ''); b.append(el('span', '', nice(p.name, prefix)), el('span', 'mdMat', p.material || '')); l.append(b); } const d = el('div', 'mdBox'); d.append(l); cardBox.append(folded(plural(g.parts.length, 'part'), d)); }
    }

    function pick(p, fromTree) {
      if (S.group && p) { S.group = null; marks = new Map(); only = null; }
      S.picked = (p && p.body) || '';
      S.at = p && p.xyz_mm;
      shell.classList.toggle('picked', !!S.picked);
      shell.classList.remove('writing');
      const owner = partOf(S.picked);
      if (owner && owner.bodies.length > 1 && !fromTree) S.open.add(owner.name);
      if (S.mode === 'design') info(!!S.picked && !small.matches);
      drawings.hidden = !!(S.picked || S.group);
      if (fromTree) { if (innerWidth <= 860) { shell.classList.remove('treeOpen'); syncPanelBtns(); } const vp = bridge.vp(); if (vp && vp._selectedMarker) vp._selectedMarker.visible = false; bridge.select(p); }
      S.scroll = !fromTree;
      if (S.mode === 'wiring' && S.picked && !fromTree) { const id = harnessOf(S.picked); if (id) { S.picked = ''; if (S.openItem !== id) { toSheet(id); if (D) D.pick('link', id); pickIn('link', id); } else info(true); return; } }
      if (S.mode === 'build' && S.asm && S.asm.steps && !fromTree) { const k = S.asm.steps.findIndex((q) => q.screws.some((x) => x.body === S.picked)); S.screw = k >= 0 ? S.picked : ''; if (k >= 0 && k !== S.step) toStep(k); else { if (S.step >= 0) lightStep(); else repaint(); drawTree(); drawBuild(); } return; }
      repaint(); drawTree();
      if (S.mode === 'design') card();
      if (frameEl && frameEl.contentWindow && S.mode.startsWith('view:')) frameEl.contentWindow.postMessage({ veriment: 'select', part: S.picked }, '*');
    }

    // --- Design ----------------------------------------------------------------

    const cardBox = el('div', 'mdBox');
    const drawings = el('div');
    const motion = window.__VERIMENT_MOTION__ ? window.__VERIMENT_MOTION__.init(bridge, {
      show: (b, c) => { show(b, c, false); }, point, wait: (j) => waitJob(j), model: () => (bridge.scene() || {}).scene_id || '',
    }) : null;

    const copyText = async (val, label) => {
      try { await navigator.clipboard.writeText(val); } catch (_) {
        const x = el('textarea'); x.value = val; x.style.cssText = 'position:fixed;opacity:0'; document.body.append(x); x.select();
        try { document.execCommand('copy'); } catch (_e) { /* unavailable */ } x.remove();
      }
      bridge.toast(`Copied ${label || val}`);
    };
    function facts(pairs) {
      const d = el('dl', 'mdFacts');
      for (const [k, v, cp] of pairs) if (v) {
        const dd = el('dd', cp ? 'mdFactCp' : '');
        if (cp) {
          const val = el('span', 'mdFactVal', v); val.title = v;
          const c = btn('Copy', () => copyText(typeof cp === 'string' ? cp : v, k.toLowerCase()), 'mdCp'); c.title = `Copy ${k.toLowerCase()}`;
          dd.append(val, c);
        } else dd.textContent = v;
        d.append(el('dt', '', k), dd);
      }
      return d;
    }

    function card() {
      about();
      const f = (partOf(S.picked) || {}).part_file;
      if (!f || !S.sync) return;
      if (S.sync.shared) cardBox.append(checkOut(f));
      if (S.sync.cad) cardBox.append(revision(f), whereUsed(f));
    }

    /** The part's revision letter, and the next thing to do with it. */
    function revision(path) {
      const r = (S.sync.cad.revisions || {})[path] || { state: 'work', label: 'In work', next: 'A', released: [] }; const key = `rev:${path}`; const box = el('div'); const row = el('div', 'mdBtns'); const last = r.released[0];
      box.append(el('h3', '', r.label));
      if (last) box.append(el('div', 'mdNote', `Rev ${last.rev} released ${new Date(`${last.date}T12:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })} by ${last.by}${last.note ? `: ${last.note}` : ''}`));
      if (r.state === 'released') { box.append(el('div', 'mdNote', 'Locked, so nobody changes it by mistake.')); row.append(btn(`Start Rev ${r.next}`, () => share('revise', [path], key, 'Unlocking the part…'))); }
      else if (r.state === 'changed') { box.append(el('div', 'dmWarn', `The file isn’t Rev ${r.rev} any more.`)); row.append(btn(`Make it Rev ${r.next}, in work`, () => share('revise', [path], key, 'Starting the revision…'))); }
      else if (S.sure === key) { const n = el('input', 'in'); n.placeholder = 'What this revision is for (optional)'; n.setAttribute('aria-label', 'Note'); n.value = S.notes[key] || ''; n.oninput = () => { S.notes[key] = n.value; }; box.append(n); row.append(btn(`Release Rev ${r.next}`, () => share('release_rev', [path], key, 'Locking the part…'), 'bt pri'), btn('Cancel', () => { S.sure = ''; redraw(); })); }
      else row.append(btn(`Release as Rev ${r.next}…`, () => { S.sure = key; redraw(); }));
      if (r.released.length > 1) { const old = el('div'); old.append(...r.released.slice(1).map((x) => el('div', 'mdNote', `Rev ${x.rev}, ${x.date}, ${x.by}${x.note ? `: ${x.note}` : ''}`))); row.append(folded('Earlier revisions', old)); }
      box.append(row); return say(box, key);
    }

    /** Assemblies this part is in, here and in the other projects on this computer. */
    const usedIn = new Map();
    function whereUsed(path) {
      const box = el('div'); const got = usedIn.get(path); const pid = bridge.pid(); const k = `${pid}|${path}`;
      if (!got || got.k !== k) {
        usedIn.set(path, { k, rows: null });
        bridge.api(`/used?q=${encodeURIComponent(path)}`).then((d) => {
          if (bridge.pid() !== pid) return;
          usedIn.set(path, { k, rows: d.rows, here: d.here });
          if (S.mode === 'design' && (partOf(S.picked) || {}).part_file === path) card();
        }).catch(() => {
          const cur = usedIn.get(path);
          if (cur && cur.k === k && cur.rows === null) usedIn.delete(path);
        });
        return box;
      }
      if (!got.rows || !got.rows.length) return box;
      const list = el('div'); for (const r of got.rows.slice(0, 20)) { const n = el('div', 'mdFind'); n.append(el('b', '', file(r.path)), el('div', 'mdNote', r.copy ? `The same part, in ${r.project}` : `${plural(r.times, 'time')}${r.direct ? '' : ', inside another assembly'}`)); list.append(n); }
      const here = got.rows.filter((r) => !r.copy).length; const away = new Set(got.rows.filter((r) => r.copy).map((r) => r.project)).size;
      box.append(folded(`Used in ${[here ? plural(here, 'assembly', 'assemblies') : '', away ? plural(away, 'other project') : ''].filter(Boolean).join(' and ')}`, list)); return box;
    }

    /** Files to put right before others get them: links that lead nowhere, and what Git doesn't need to keep. */
    function cadCare() {
      const c = S.sync && S.sync.cad; if (!c) return []; const out = [];
      if (c.error) out.push(el('div', 'mdBox dmBad', c.error));
      if (c.broken && c.broken.length) {
        const b = el('div', 'mdBox'); const can = c.broken.filter((x) => x.to).length; b.append(el('h2', '', plural(c.broken.length, 'broken link'))); const by = new Map(); for (const x of c.broken) { const k = `${x.path}|${x.to}`; by.set(k, [...(by.get(k) || []), x]); }
        for (const l of [...by.values()].slice(0, 8)) { const x = l[0]; const n = el('div', 'mdFind'); n.append(el('b', '', file(x.path)), el('div', 'mdNote', `Used by ${l.length === 1 ? file(x.assembly) : plural(l.length, 'assembly', 'assemblies')}. ${x.to ? `Found at ${x.to}. ${x.why}.` : x.why ? `${x.why}.` : 'Not found anywhere in this project.'}`)); b.append(n); }
        if (can) { const g = el('div', 'mdBtns'); g.append(btn(can === 1 ? 'Fix the link' : `Fix ${can} links`, () => share('fix_links', [], 'links', 'Pointing assemblies at the right files…'), 'bt pri')); b.append(g); } out.push(say(b, 'links'));
      }
      const s = c.space || {}; if (s.on && s.here === false) {
        const b = el('div', 'mdBox'); b.append(el('h2', '', 'Set up Git on this computer'), el('div', 'mdNote', 'This project keeps drawn shapes out of Git. Until this computer knows that, Git shows CAD files as changed when they aren’t.'));
        const g = el('div', 'mdBtns'); g.append(btn('Set it up', () => share('slim', [], 'slim', 'Setting up Git…'), 'bt pri')); b.append(g); out.push(say(b, 'slim'));
      }
      if (s.on === false && s.drawn > 2e7) {
        const b = el('div', 'mdBox'); const mb = (n) => `${Math.round(n / 1e6)} MB`; b.append(el('h2', '', 'Git keeps more than it needs'), el('div', 'mdNote', `${mb(s.drawn)} of the ${mb(s.total)} of CAD is only the drawn shape, which SolidCraft can make again. Every saved version adds more.`));
        const g = el('div', 'mdBtns'); g.append(btn('Keep it out of Git', () => share('slim', [], 'slim', 'Storing the designs without their drawn shapes…'))); b.append(g); out.push(say(b, 'slim'));
      }
      return out;
    }

    function write() { shell.classList.toggle('writing'); const t = side.querySelector('#cmNew textarea'); if (t && shell.classList.contains('writing')) t.focus(); }

    /** Nothing selected: where the project stands and what to look at first. */
    function overview() {
      const [head, ...rest] = bridge.project().split(/\s+[—–-]\s+/);
      cardBox.replaceChildren(el('h1', '', head));
      if (rest.length) cardBox.append(el('div', 'mdNote', rest.join(', ')));
      const nb = newsBox(); if (nb) { nb.className = ''; nb.style.marginTop = '18px'; cardBox.append(nb); }
      const c = S.checks && { checks: inArea(S.checks.checks, checkArea), never: inArea(S.checks.never, checkArea) };
      if (c && (c.checks.length || c.never.length)) {
        const bad = c.checks.filter((k) => TONE[k.status] === 'bad');
        const warn = c.checks.filter((k) => TONE[k.status] === 'warn');
        const v = el('div', `mdBig ${bad.length ? 'bad' : warn.length || c.never.length ? 'warn' : 'ok'}`, bad.length ? `${plural(bad.length, 'check')} failed` : c.never.length ? `${plural(c.never.length, 'check')} never run` : warn.length ? plural(warn.length, 'warning') : 'Every check passed');
        v.style.marginTop = '16px';
        const more = [warn.length && bad.length ? plural(warn.length, 'warning') : '', c.never.length && bad.length ? `${c.never.length} never run` : ''].filter(Boolean).join(', ');
        const links = el('div', 'mdLinks');
        for (const k of [...bad, ...warn].slice(0, 5)) {
          const b = btn('', () => { S.openItem = k.check_id; go('checks'); }, '');
          b.append(el('span', '', plainCheck(k)), el('span', `mdSt ${TONE[k.status]}`, k.findings.length ? plural(k.findings.length, 'finding') : WORD[k.status]));
          links.append(b);
        }
        cardBox.append(v, ...(more ? [el('div', 'mdNote', more)] : []), links);
      }
      if (reqs().total) { const h = reqHead(); h[0].style.marginTop = '16px'; const l = el('div', 'mdLinks'); l.append(btn('See requirements', () => go('checks'), '')); cardBox.append(...h, l); }
      const acts = el('div', 'mdBtns');
      acts.append(btn('Comment on this view', () => write()));
      cardBox.append(acts);
    }

    function about() {
      const b = S.picked;
      if (S.group) return void groupCard(S.group);
      if (!b) {
        overview();
        return;
      }
      const p = partOf(b);
      const m = S.sizes[b];
      const own = [];
      for (const c of (S.checks || {}).checks || []) { const n = c.findings.filter((f) => f.bodies.includes(b)).length; if (n) own.push([c, n]); }
      cardBox.replaceChildren(el('h1', '', called(b)), facts([
        ['Made of', p ? [p.material, p.process].filter(Boolean).join(', ') : ''], ['Part of', p ? p.group : ''], ['CAD name', p && p.name !== b ? `${p.name}, ${b}` : b, b], ['File', p ? file(p.part_file) : '', p ? p.part_file : ''],
        ['Size', m ? `${m.size_mm.map((v) => +v.toFixed(1)).join(' × ')} mm` : ''], ['Volume', m ? `${(m.volume_mm3 / 1000).toLocaleString(undefined, { maximumFractionDigits: 2 })} cm³` : ''],
        ['Point', S.at ? S.at.join(', ') : '', S.at ? S.at.join(', ') : ''],
      ]));
      const acts = el('div', 'mdBtns');
      acts.append(btn('Zoom to it', () => frame([b])), btn('Clear', () => { show(null); bridge.select(null); pick(null); }), btn(only ? 'Show everything' : 'Show only this', () => { if (only) show(null); else show([b], 'show'); card(); }), thruBtn([b]), btn('Comment', () => write()));
      cardBox.append(acts);
      if (own.length) cardBox.append(el('h3', '', 'Checks'), ...own.map(([c, n]) => {
        const f = btn(`${plainCheck(c)}: ${plural(n, 'finding')}`, () => { S.openItem = c.check_id; go('checks'); }, 'mdFind');
        return f;
      }));
      const on = (S.views || []).flatMap((v) => [...v.links.map((x) => ['link', x]), ...v.nodes.map((x) => ['node', x])].filter(([, x]) => x.parts.includes(b)).map(([k, x]) => [v, k, x]));
      if (on.length) cardBox.append(el('h3', '', 'Shown in'), ...on.slice(0, 6).map(([v, k, x]) => btn(`${v.title}: ${x.label || x.id}`, () => { S.area = ''; S.view = v.id; go(v.tab === 'wiring' ? 'wiring' : `view:${v.tab}`); if (D) D.pick(k, x.id); pickIn(k, x.id); }, 'mdFind')));
    }

    function drawDrawings() {
      drawings.hidden = !!(S.picked || S.group);
      const list = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind !== 'wiring' && c.kind !== 'build');
      drawings.replaceChildren();
      if (!list.length) return;
      const box = el('div', 'mdBox');
      const links = el('div', 'mdLinks'); links.append(...list.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i), '')));
      box.append(el('h2', '', 'Drawings and reports'), links);
      drawings.append(box);
    }

    // --- Wiring ----------------------------------------------------------------

    function lengthText(h) {
      const r = h.routes.filter((x) => x.routed_mm);
      if (!h.cut_mm) return ['No cut length', 'warn'];
      if (!r.length) return [mm(h.cut_mm), ''];
      const spare = h.cut_mm - Math.max(...r.map((x) => x.routed_mm));
      if (h.state === 'short') return [`Short by ${mm(-spare)}`, 'bad'];
      if (h.state === 'close') return ['Too close to call', 'warn'];
      return [`${mm(spare)} spare`, h.state === 'ok' ? 'ok' : ''];
    }

    const inkOf = (c) => (c === 'PE' ? '#2f9e4f' : INK[c] || INK.GRY);
    /** What the drawing knows about a harness, with every wire from pin to pin. */
    function wired(l) {
      const box = el('div'); const kind = V() && V().JACKET[l.type];
      box.append(facts([['Bundle', kind && l.type !== 'plain' ? kind[0] : ''], ['Wire', [l.gauge, l.wire].filter(Boolean).join(', ')], ['Protection', l.protection]]));
      for (const c of l.checks || []) box.append(el('div', c.level === 'fail' ? 'dmBad' : 'dmWarn', c.text), tell('wiring', l.id, l.label || l.id, c.text, l.parts));
      if ((l.plugs || []).length) {
        box.append(Art() ? Art().harness(l, inkOf) : V().wiremap(l));
        { const two = l.plugs.some((q) => q.rows === 2 && !q.latch && !q.bare); box.append(el('div', 'mdNote', `Both ends from the side the wires go in. The blue arrow marks pin 1.${two ? ' Two-row plug: which side the latch is on isn’t confirmed, so check the 1 molded on the housing.' : ''}`)); }
        const src = [...new Set(l.plugs.map((q) => q.source).filter(Boolean))]; const typ = [...new Set(l.plugs.filter((q) => !q.source && q.size).map((q) => q.label))];
        box.append(el('div', 'mdNote', [src.length ? `Limits from ${src.join(', ')}.` : '', typ.length ? `Typical values for ${typ.join(', ')}.` : ''].filter(Boolean).join(' ')));
      } else if (l.pins && l.pins.length) {
        const t = el('div', 'mdWires'); const e = l.ends || [];
        t.append(el('b'), el('b', '', e[0] || 'From'), el('b', '', e[1] || 'To'));
        for (const p of l.pins) { const i = el('i'); if (INK[p.color] || p.color === 'PE') i.style.background = p.color === 'PE' ? 'repeating-linear-gradient(0deg,#2f9e4f 0 4px,#e8c400 4px 8px)' : INK[p.color]; t.append(i, el('span', '', p.from), el('span', '', p.to)); }
        box.append(t);
      }
      if (l.note) { const n = el('div', 'mdNote mdClamp', l.note); n.style.marginTop = '10px'; n.onclick = () => n.classList.toggle('mdClamp'); box.append(n); }
      return box;
    }

    /** Both ends of a harness with every wire between them, in the wires' own colors. */
    function cable(h) {
      const get = (re) => (h.details.find((d) => re.test(d.label)) || {});
      const a = get(/^(end )?a\b|^from\b|end a/i);
      const b = get(/^(end )?b\b|^to\b|end b/i);
      const pins = get(/pin ?out/i);
      const rows = pinRows(pins.value);
      const box = el('div');
      box.style.margin = '12px 0';
      const end = (name, d) => { const n = el('div', 'mdEnd'); n.append(el('b', '', name), el('span', '', d.value)); return n; };
      if (a.value) box.append(end('End A', a));
      if (rows) {
        const g = el('div', 'mdPins');
        for (const r of rows) { const line = el('i'); if (r.color) line.style.background = r.color; g.append(el('span', 'pn2', r.pin.replace(/\s/g, '')), line, el('span', '', r.text)); }
        box.append(g);
      }
      if (b.value) box.append(end('End B', b));
      const used = [a, b, ...(rows ? [pins] : [])];
      box.append(facts([...h.details.filter((d) => !used.includes(d)).map((d) => [d.label, d.value]), ['From', h.source]]));
      return box;
    }

    function drawWiring() {
      const w = S.wiring;
      const v = current();
      body.replaceChildren(...(v ? viewHead(v) : []));
      if (!w) return void body.append(el('div', 'mdBox mdNote', 'Reading the harness list…'));
      if (!v && w.harnesses.length) {
        const b = el('div', 'mdBox'); const a = el('div', 'mdBtns');
        const askDraw = btn('Ask the AI to draw it', async () => {
          askDraw.disabled = true;
          try {
            await bridge.api('/comments', { text: 'Add views/wiring.yaml with tab: wiring, so the Wiring tab shows a diagram. Use the harness IDs as link ids, and read the endpoints from the harness list and existing drawings. The format is at the top of env_core/views.py. Then run env-view check.', anchor: {}, picture: '' });
            bridge.toast('Sent as a comment');
          } catch (e) { askDraw.disabled = false; bridge.toast((e && e.message) || 'Could not send request.'); }
        }, 'bt pri');
        a.append(askDraw); b.append(el('div', 'mdNote', 'There is no wiring diagram for this project yet.'), a); body.append(b);
      }
      const top = el('div', 'mdBox');
      top.append(el('h2', '', 'Harnesses'));
      if (w.harnesses.length) {
        const checked = w.harnesses.filter((h) => h.routes.some((r) => r.routed_mm)).length;
        const short = w.harnesses.filter((h) => h.state === 'short').length;
        top.append(el('div', 'mdNote', `${checked} of ${w.harnesses.length} have their length checked against the CAD route.${short ? ` ${short} too short.` : ''}`));
        if (checked < w.harnesses.length) {
          const ask = btn('Ask the AI to link the rest', async () => {
            ask.disabled = true;
            try {
              const ids = w.harnesses.filter((h) => !h.routes.some((r) => r.given)).map((h) => h.id).join(', ');
              await bridge.api('/comments', { text: `Link these harnesses to their wires in CAD: ${ids}. Add harness.routes to system.yaml (the format is at the top of env_core/harnesses.py). Wire bodies in the CAD: ${w.wires.map((x) => x.body).join(', ')}. Leave out any harness that isn't routed in this assembly, and tell me which.`, anchor: {}, picture: '' });
              bridge.toast('Sent as a comment');
            } catch (e) { ask.disabled = false; bridge.toast((e && e.message) || 'Could not send request.'); }
          });
          const b = el('div', 'mdBtns'); b.append(ask); top.append(b);
        }
      } else {
        top.append(el('div', 'mdNote', w.missing_table ? `The harness list ${w.missing_table} is missing.` : 'This project has no harness list. Add a CSV with a harness ID column and a length column in mm.'));
      }
      if (!(v && S.openItem)) body.append(top); // what was picked comes first
      const node1 = v && S.openItem && v.nodes.find((n) => n.id === S.openItem);
      if (node1) { const b = el('div', 'mdBox'); b.append(el('div', 'mdBig', node1.label), el('div', 'mdNote', node1.note)); if (node1.parts.length) b.append(el('div', 'mdNote', 'Lit in the 3D view.')); body.append(b); }
      const longest = Math.max(1, ...w.harnesses.map((h) => h.cut_mm || 0));
      const rest1 = el('div');
      for (const h of w.harnesses) {
        const [t, tone] = lengthText(h);
        const it = el('button', `mdItem${S.openItem === h.id ? ' on' : ''}`);
        const hd = el('div', 'mdHead');
        const dl = v && v.kind === 'harness' && v.links.find((q) => q.id === h.id); const worst = dl && (dl.checks || []).some((c) => c.level === 'fail') ? 'fail' : ''; const hue = hueOf(h.id);
        const nm = el('b', '', h.id); if (hue) { const sw = el('span', 'mdSw'); sw.style.cssText = `background:${hue};display:inline-block;margin-right:7px;vertical-align:-1px`; nm.prepend(sw); }
        hd.append(nm, worst ? el('span', 'mdSt bad', 'Wiring problem') : el('span', `mdSt ${tone}`, t));
        it.append(hd);
        if (h.cut_mm) { const l = el('div', 'mdLen'); const f = el('i'); f.style.width = `${(100 * h.cut_mm) / longest}%`; l.append(f); it.append(l); }
        it.onclick = () => { S.openItem = S.openItem === h.id ? '' : h.id; if (S.openItem) toSheet(h.id); if (D) D.pick(S.openItem ? 'link' : null, h.id); if (D && S.openItem) requestAnimationFrame(() => D && D.reveal()); const at = body.scrollTop; drawWiring(); body.scrollTop = at; const l = S.openItem ? wiresOf(h.id) : []; if (!l.length || !show(l, h.state === 'short' ? 'fail' : 'show')) rest(); else if (v && v.kind === 'harness') quiet(false); };
        (v && S.openItem !== h.id ? rest1 : body).append(it);
        if (S.openItem === h.id) {
          const more = el('div', 'mdMore');
          more.append(facts([['Cut length', h.cut_mm ? mm(h.cut_mm) : ''], ['Quantity', h.qty]]));
          for (const c of h.conflicts) more.append(el('div', 'dmBad', `${c.source} says ${c.cut_mm ? mm(c.cut_mm) : 'no length'}. Pick one and correct the other.`));
          for (const r of h.routes) {
            const f = btn('', () => { show(r.bodies, r.state === 'short' ? 'fail' : 'show'); }, 'mdFind');
            f.append(el('b', '', `${r.name ? `${r.name}: ` : ''}${r.routed_mm ? `about ${mm(r.routed_mm)} in CAD` : 'Length not checked'}`), el('div', 'mdNote', r.bodies.join(' + ')));
            if (r.missing.length) f.append(el('div', 'dmBad', `Not in the CAD: ${r.missing.join(', ')}`));
            if (!r.given) f.append(el('div', 'mdNote', 'Matched by name only.'));
            more.append(f);
          }
          const drawn1 = v && v.links.find((l) => l.id === h.id);
          if (!h.routes.length) more.append(el('div', 'mdNote', wiresOf(h.id).length ? 'Lit in 3D from the diagram. Its length is not checked yet.' : 'Not linked to any wire in this assembly.'));
          if (drawn1 && drawn1.type) more.append(wired(drawn1)); else if (drawn1 && drawn1.note) more.append(el('div', '', drawn1.note));
          if (drawn1 && drawn1.warn) more.append(el('div', 'mdSt warn', drawn1.warn));
          if (drawn1 && drawn1.pins && drawn1.pins.length) { const d = el('div', 'mdBox'); d.append(facts([...h.details.map((q) => [q.label, q.value]), ['From', h.source]])); more.append(folded('Order sheet', d)); } else more.append(cable(h));
          body.append(more);
        }
      }
      if (v && rest1.childNodes.length) body.append(folded(`${S.openItem && harness(S.openItem) ? 'Other harnesses' : plural(w.harnesses.length, 'harness').replace('harnesss', 'harnesses')}`, rest1));
      // Harnesses that are drawn but missing from the order sheet
      const extra = v ? v.links.filter((l) => !w.harnesses.some((h) => h.id === l.id)) : [];
      if (extra.length) {
        const rest2 = el('div');
        for (const l of extra) {
          const it = el('button', `mdItem${S.openItem === l.id ? ' on' : ''}`); it.append(el('b', '', l.label || l.id)); if (S.openItem === l.id && !l.type) it.append(...[l.note && el('div', 'mdNote', l.note), l.warn && el('div', 'mdSt warn', l.warn)].filter(Boolean));
          it.onclick = () => { const off = S.openItem === l.id; if (!off) toSheet(l.id); if (D) D.pick(off ? null : 'link', l.id); pickIn(off ? null : 'link', l.id); }; (S.openItem === l.id ? body : rest2).append(it); if (S.openItem === l.id && l.type) { const m = el('div', 'mdMore'); if (l.length) m.append(facts([['Cut length', l.length], ['Quantity', l.count]])); m.append(wired(l)); body.append(m); }
        }
        if (rest2.childNodes.length) body.append(folded(w.harnesses.length ? `${extra.length} drawn, not on the harness list` : 'Lines', rest2));
      }
      const linked = new Set(v ? partsIn(v) : []);
      const loose = w.wires.filter((x) => !x.used && !linked.has(x.body));
      if (loose.length) {
        const box = el('div', 'mdBox');
        box.append(...loose.map((x) => {
          const f = btn('', () => show([x.body], 'show'), 'mdFind');
          f.title = x.body; f.append(el('span', '', nice(x.body, prefix)), el('span', 'mdNote', x.length_mm ? `  about ${mm(x.length_mm)}` : ''));
          return f;
        }));
        body.append(folded(`${plural(loose.length, 'wire')} in CAD with no harness`, box));
      }
      const sheets = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind === 'wiring');
      if (sheets.length) {
        const box = el('div', 'mdBox');
        const links = el('div', 'mdLinks'); links.append(...sheets.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i), '')));
        box.append(el('h2', '', 'Wiring drawings'), links);
        body.append(box);
      }
    }

    // --- Checks ----------------------------------------------------------------

    const TONE = { FAIL: 'bad', ERROR: 'bad', WARN: 'warn', MARGINAL: 'warn', PASS: 'ok' };
    const WORD = { FAIL: 'Failed', ERROR: 'Did not run', WARN: 'Warning', MARGINAL: 'Marginal', PASS: 'Passed' };

    /** Which computer the heavy simulations run on, what fits there, and how to use a bigger one. */
    function computeBox() {
      const box = el('div'); const c = S.compute;
      if (!c) {
        if (c === undefined) {
          const pid = bridge.pid();
          S.compute = null;
          bridge.api('/compute').then((d) => { if (pid !== bridge.pid()) return; S.compute = d; if (S.mode === 'checks') drawChecks(); }).catch(() => { if (pid === bridge.pid()) S.compute = undefined; });
        }
        return box;
      }
      const big = (n) => (n >= 1e6 ? `${+(n / 1e6).toFixed(1)} million` : n.toLocaleString('en-US')); const rows = [{ ...c.here, id: 'here', ready: true }, ...c.machines.map((m) => ({ ...m, id: m.name }))]; const now = rows.find((r) => r.id === c.use) || rows[0]; const name = (r) => (r.id !== 'here' ? r.name : c.here.cloud ? 'this cloud session' : 'this computer');
      const list = el('div');
      for (const r of rows) {
        const n = el('div', 'mdFind'); n.append(el('b', '', name(r).replace(/^t/, 'T')), el('div', 'mdNote', r.ready ? `${r.cores} cores, ${Math.round(r.memory_gb)} GB${r.gpu ? `, ${r.gpu}` : ''}. Fits about ${big(r.fits.fea)} nodes of stress or ${big(r.fits.cfd)} cells of airflow.` : r.why));
        if (r.id === c.use) n.append(el('div', 'mdSt ok', 'Used now')); else if (r.ready) { const g = el('div', 'mdBtns'); g.append(btn('Run simulations here', async () => { try { S.compute = await bridge.api('/compute', { use: r.id }); drawChecks(); } catch (e) { bridge.toast(e.message); } })); n.append(g); } list.append(n);
      }
      if (c.error) list.append(el('div', 'dmBad', c.error));
      list.append(el('h3', '', rows.length > 1 ? 'Add another computer' : 'Need something bigger?'), el('div', 'mdNote', c.here.cloud ? 'A cloud session can’t reach your other computers. Open this project in the Claude desktop app on a bigger computer, or push your work and run the simulation there.' : 'Use your workstation or a rented Ubuntu 24.04 computer that you can reach over SSH. Setting it up takes about 3 minutes.'));
      const g = el('div', 'mdBtns'); const text = c.here.cloud ? 'Prepare this simulation so I can run it on a bigger computer, and tell me the steps from docs/COMPUTE.md.' : 'Set up a bigger computer for my simulations. Ask me for its SSH address, then follow docs/COMPUTE.md.'; g.append(btn('Copy a request for Claude', async () => { try { await navigator.clipboard.writeText(text); bridge.toast('Copied. Paste it in the chat'); } catch (_) { bridge.toast(text); } })); list.append(g);
      const f = folded(`Simulations run on ${name(now)}`, list); f.open = !!S.computeOpen; f.ontoggle = () => { S.computeOpen = f.open; }; box.append(f); return box;
    }

    /** What the design was asked to do, and what shows that it does. An estimate is never drawn as a pass. */
    const RTONE = { failed: 'bad', failed_paper: 'bad', open: 'warn', met: 'ok' };
    const RHOW = { calculation: 'Calculated', cad: 'Measured in CAD', simulation: 'Simulated', test: 'Tested', measurement: 'Measured', inspection: 'Looked at', quote: 'Quoted', user: 'Your decision', veriment: 'Veriment check' };
    const rTone = (r) => (r.outdated.length && r.state === 'met' ? 'warn' : r.status === 'flexible' && RTONE[r.state] === 'bad' ? 'warn' : RTONE[r.state] || '');
    const reqs = () => (S.checks && S.checks.requirements) || { items: [], count: {}, total: 0, problems: [] };
    function reqHead() {
      const q = reqs(); const n = q.count; const bad = q.items.filter((r) => rTone(r) === 'bad').length; const miss = n.failed + n.failed_paper;
      const v = el('div', `mdBig ${bad ? 'bad' : miss ? 'warn' : n.met === q.total ? 'ok' : ''}`, miss ? `${plural(miss, 'requirement')} not met` : `${n.met} of ${q.total} requirements met`);
      const old = q.items.filter((r) => r.outdated.length).length;
      const line = [miss && n.met ? `${n.met} met` : '', n.paper ? `${n.paper} fine on paper` : '', n.not_checked ? `${n.not_checked} not checked` : '', n.open ? `${n.open} not decided` : '', old ? `${old} from older files` : ''].filter(Boolean).join(', ');
      return [v, ...(line ? [el('div', 'mdNote', `${line[0].toUpperCase()}${line.slice(1)}.`)] : [])];
    }
    function reqList(filterQ) {
      const q = reqs(); const box = el('div', 'rqAll');
      if (!q.total) { const b = el('div', 'mdBox'); b.append(el('div', 'mdBig warn', 'No requirements yet'), el('div', 'mdNote', 'Nothing here can say whether the design is what you asked for.')); box.append(b); return box; }
      const top = el('div', 'mdBox'); top.append(...reqHead());
      if (q.problems.length) { const p = el('div'); p.append(...q.problems.map((t) => el('div', 'mdNote', t))); top.append(folded(`${plural(q.problems.length, 'gap')} in the list`, p)); }
      box.append(top);
      const qStr = (filterQ || '').trim().toLowerCase();
      const visible = qStr ? q.items.filter((r) => `${r.id} ${r.name} ${r.target} ${r.group} ${r.says || ''} ${r.check || ''}`.toLowerCase().includes(qStr)) : q.items;
      const row = (r) => {
        const key = `req:${r.id}`; const on = S.openItem === key;
        const it = el('button', `mdItem${on ? ' on' : ''}`); it.setAttribute('aria-expanded', String(on)); const hd = el('div', 'mdHead');
        hd.append(el('span', 'mdChev', on ? '▾' : '▸'), el('b', '', r.name), el('span', `mdSt ${rTone(r)}`, r.word)); it.append(hd, el('div', 'mdNote', r.target));
        it.onclick = () => { S.openItem = on ? '' : key; const at = body.scrollTop; drawChecks(); body.scrollTop = at; if (S.openItem === key) requestAnimationFrame(() => { const onEl = body.querySelector('.mdItem.on'); const det = onEl && onEl.nextElementSibling; const tgt = det && det.classList.contains('mdMore') ? det : onEl; if (tgt) tgt.scrollIntoView({ block: 'nearest' }); }); };
        if (!on) return [it];
        const more = el('div', 'mdMore');
        if (r.says) more.append(el('div', '', r.says));
        if (r.outdated.length) more.append(el('div', 'mdSt warn', `${r.outdated.join(', ')} changed since. Check it again.`));
        if (r.why) more.append(el('div', 'mdSt warn', r.why));
        more.append(facts([['Result', r.result], ['How', [RHOW[r.how] || r.how, r.date].filter(Boolean).join(', ')], ['From', r.files.join(', ')], [r.state === 'met' ? 'Settled by' : 'Settles it', r.check], ['Limit', { fixed: 'Fixed', flexible: 'Can move', open: 'Not decided' }[r.status]], ['Number', r.id]]));
        if (r.notes) more.append(el('div', 'mdNote', r.notes));
        return [it, more];
      };
      const miss = visible.filter((r) => r.state.startsWith('failed'));
      if (miss.length) box.append(el('div', 'mdSec', 'Not met'), ...miss.flatMap(row));
      for (const g of [...new Set(visible.map((r) => r.group))]) {
        const l = visible.filter((r) => r.group === g && !miss.includes(r)); if (l.length) box.append(el('div', 'mdSec', g ? g[0].toUpperCase() + g.slice(1) : 'General'), ...l.flatMap(row));
      }
      if (qStr && !visible.length) box.append(el('div', 'mdBox mdNote', 'No requirement matches that.'));
      return box;
    }

    function drawChecks() {
      const wasFocus = document.activeElement && document.activeElement.id === 'mdCkFind';
      const selPos = wasFocus ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
      body.replaceChildren();
      if (!S.checks) return void body.append(el('div', 'mdBox mdNote', 'Reading results…'));
      const c = { checks: inArea(S.checks.checks, checkArea), never: inArea(S.checks.never, checkArea) };
      const away = S.checks.checks.filter((k) => TONE[k.status] === 'bad' && !c.checks.includes(k)).length;
      const of = (...t) => c.checks.filter((x) => t.includes(TONE[x.status]));
      const bad = of('bad');
      const warnList = of('warn');
      const good = of('ok');
      const old = c.checks.filter((x) => x.outdated).length;
      const found = bad.reduce((t, k) => t + k.findings.length, 0);
      const top = el('div', 'mdBox');
      top.append(el('div', `mdBig ${bad.length ? 'bad' : c.never.length || warnList.length ? 'warn' : c.checks.length ? 'ok' : ''}`,
        bad.length ? `${plural(bad.length, 'check')} failed` : !c.checks.length ? 'Not checked yet' : c.never.length ? `Nothing failed, but ${c.never.length} never ran` : warnList.length ? 'Passed, with warnings' : 'Every check passed'));
      const line = [found ? `${plural(found, 'finding')} to look at` : '', old ? `${plural(old, 'result')} may be from older CAD` : ''].filter(Boolean).join('. ');
      if (line) top.append(el('div', 'mdNote', `${line}.`));
      if (away) top.append(el('div', 'mdSt bad', `${plural(away, 'check')} failed in other lines of work.`)); // a filter must never hide a failure
      const acts = el('div', 'mdBtns');
      acts.append(btn('Full report', () => bridge.page('specs', 'overview')), btn('Requirements', () => bridge.page('specs', 'reqs')), btn('Review', () => bridge.page('specs', 'critic')));
      top.append(acts, computeBox());
      const res = results(); const showing = res.length && !isModel(bridge.scene() || {});
      const host = showing ? el('div') : body; // a result on screen comes first, and the checks fold away
      if (showing) body.append(...res);
      const ran = c.checks.length || c.never.length;
      if (ran || reqs().total) {
        const bar = el('div', 'mkBar'); bar.style.marginTop = '12px';
        const ckFind = el('input', 'in'); ckFind.id = 'mdCkFind'; ckFind.type = 'search'; ckFind.placeholder = 'Filter checks and requirements'; ckFind.setAttribute('aria-label', 'Filter checks and requirements'); ckFind.value = S.checkFind || '';
        ckFind.oninput = () => { S.checkFind = ckFind.value; drawChecks(); };
        ckFind.onkeydown = (e) => { if (e.key === 'Escape' && ckFind.value) { e.stopPropagation(); S.checkFind = ''; drawChecks(); } };
        const chips = el('div', 'mkChips'); chips.setAttribute('role', 'group'); chips.setAttribute('aria-label', 'Filter by status');
        const filterOpts = [['', 'All'], ...(bad.length ? [['bad', `Failed (${bad.length})`]] : []), ...(warnList.length ? [['warn', `Warnings (${warnList.length})`]] : []), ...(good.length ? [['ok', `Passed (${good.length})`]] : []), ...(reqs().total ? [['reqs', `Reqs (${reqs().total})`]] : [])];
        if (S.checkFilter && !filterOpts.some(([k]) => k === S.checkFilter)) S.checkFilter = '';
        if (filterOpts.length > 2) {
          for (const [k, t] of filterOpts) {
            const b = btn(t, () => { S.checkFilter = k; drawChecks(); }, 'mkChip');
            b.setAttribute('aria-pressed', String((S.checkFilter || '') === k));
            chips.append(b);
          }
          bar.append(chips);
        }
        bar.append(ckFind);
        top.append(bar);
      }
      const cq = (S.checkFind || '').trim().toLowerCase();
      const matchCheck = (k) => !cq || `${plainCheck(k)} ${k.title || ''} ${k.check_id || ''} ${k.summary || ''} ${(k.findings || []).map((f) => `${f.entity} ${f.message}`).join(' ')}`.toLowerCase().includes(cq);
      const cf = S.checkFilter || '';
      if (!ran) { if (reqs().total) top.replaceChildren(acts, computeBox()); host.append(reqList(cq)); }
      host.append(top, ...(showing ? [] : res));
      const item = (k) => {
        const open = S.openItem === k.check_id;
        const it = el('button', `mdItem${open ? ' on' : ''}`);
        it.setAttribute('aria-expanded', String(open));
        const hd = el('div', 'mdHead');
        hd.append(el('span', 'mdChev', open ? '▾' : '▸'), el('b', '', plainCheck(k)), el('span', `mdSt ${TONE[k.status] || ''}`, k.findings.length ? plural(k.findings.length, 'finding') : WORD[k.status] || k.status));
        it.title = k.title;
        it.append(hd);
        if (k.outdated) it.append(el('div', 'mdNote', k.outdated.sure ? 'The CAD has changed since. Run it again.' : 'May be from older CAD'));
        it.onclick = () => {
          S.openItem = open ? '' : k.check_id;
          const at = body.scrollTop;
          drawChecks();
          body.scrollTop = at;
          showCheck();
          if (S.openItem === k.check_id) requestAnimationFrame(() => {
            const onEl = body.querySelector('.mdItem.on');
            const det = onEl && onEl.nextElementSibling;
            if (det && det.classList.contains('mdMore')) det.scrollIntoView({ block: 'nearest' });
            else if (onEl) onEl.scrollIntoView({ block: 'nearest' });
          });
        };
        return open ? [it, checkDetail(k)] : [it];
      };
      const section = (title, list) => { if (list.length) host.append(el('div', 'mdSec', title), ...list.flatMap(item)); };
      if (cf !== 'reqs') {
        if (!cf || cf === 'bad') section('Failed', bad.filter(matchCheck));
        if (!cf || cf === 'warn') section('Warnings', warnList.filter(matchCheck));
        if (!cf) section('Other', c.checks.filter((x) => !TONE[x.status]).filter(matchCheck));
        const neverShown = c.never.filter((k) => !cq || `${plainCheck(k)} ${k.title || ''} ${k.why || ''}`.toLowerCase().includes(cq));
        if (!cf && neverShown.length) {
          const box = el('div', 'mdBox');
          box.append(el('div', 'mdNote', 'Nobody has checked these, so they count neither for nor against the design.'), ...neverShown.map((k) => {
            const f = el('div', 'mdFind'); f.title = k.title || ''; f.append(el('b', '', plainCheck(k)), el('div', 'mdNote', k.why)); return f;
          }));
          host.append(folded(`${neverShown.length} never run`, box, !!cq));
        }
        const goodShown = good.filter(matchCheck);
        if ((!cf || cf === 'ok') && goodShown.length) { const box = el('div'); box.append(...goodShown.flatMap(item)); host.append(folded(`${goodShown.length} passed`, box, cf === 'ok' || !!cq || goodShown.some((k) => k.check_id === S.openItem))); }
      }
      if (ran && (!cf || cf === 'reqs')) host.append(reqList(cq));
      if (showing && (ran || reqs().total)) body.append(folded('Checks', host));
      if (wasFocus) { const inp = document.getElementById('mdCkFind'); if (inp) { inp.focus(); if (selPos) try { inp.setSelectionRange(selPos[0], selPos[1]); } catch (_) { /* ignore */ } } }
    }

    let makeFindT = 0;
    const svgCache = new Map();
    /** Everything the project is made of, as one parts list: what each part is, how many, and the files or the shop it comes from. */
    async function drawMake() {
      const snap = !!window.__VERIMENT_SNAPSHOT__; const pid0 = bridge.pid(); const P = `/api/project/${encodeURIComponent(pid0)}`;
      if (!S.make || S.makeOf !== pid0) {
        body.replaceChildren(el('div', 'mdBox mdNote', 'Counting parts…'));
        try { S.make = await bridge.api('/make'); S.makeOf = pid0; S.makeOpen = ''; } catch (_) { body.replaceChildren(el('div', 'mdBox mdNote', 'The parts list can’t be read.')); return; }
        if (S.mode !== 'make' || pid0 !== bridge.pid()) return;
      }
      const d = S.make; const buy = d.buying || { rows: [], shops: [], prefer: [] }; const cad = d.parts || [];
      const likes = snap ? store('veriment_shops') || [] : buy.prefer;
      const shopName = (id) => (buy.shops.find((s) => s.id === id) || { name: id }).name;
      const nice = (s) => s.replace(/_/g, ' ');
      const rows = [];
      for (const r of cad) if (r.kind !== 'buy' || !buy.rows.length) rows.push({ id: `${r.file}|${r.body}`, kind: r.kind, name: nice(r.body || r.name), qty: r.qty, spec: [r.material !== 'Bought' && r.material, r.thickness_mm && `${r.thickness_mm} mm`].filter(Boolean).join(', '), r });
      for (const b of d.boards) rows.push({ id: b.file, kind: 'boards', name: b.name[0].toUpperCase() + b.name.slice(1), qty: b.qty, spec: 'Circuit board', r: b });
      for (const w of d.wires) rows.push({ id: `wire|${w.id}`, kind: 'wires', name: w.id, qty: w.qty, spec: [w.gauge, w.length].filter(Boolean).join(', '), r: w });
      [...buy.rows].map((b, i) => [b, i]).sort((x, y) => y[0].links.some((q) => q.checked) - x[0].links.some((q) => q.checked) || x[1] - y[1]).forEach(([b, i]) => rows.push({ id: `buy|${i}`, kind: 'buy', name: b.part, qty: b.qty, spec: b.sku, b }));
      for (const o of d.only_bom || []) rows.push({ id: `bom|${o.key}`, kind: o.kind, name: o.part, qty: o.qty, spec: 'Only in the BOM', r: { ...o, problems: [] }, only: true });
      /** What a line costs for this many machines. Shops sell whole packs, so those round up. */
      const sets = () => Math.max(1, S.makeSets || 1); const costOf = (x) => (x.b || x.r).cost || null;
      const money = (v) => `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
      const total = (x) => { const c = costOf(x); if (!c) return null; const pack = Math.max(1, Number(c.pack) || 1); return c.price != null ? Math.ceil((x.qty * sets()) / pack) * c.price : c.total != null ? c.total * sets() : null; };
      const day = (t) => new Date(`${t}T12:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
      const whence = (c) => (!c ? 'No price yet' : c.by === 'spool' ? 'Counted in the filament on this list' : c.by === 'shop' ? `${money(c.price)}${c.pack > 1 ? ` for ${c.pack}` : ' each'} at ${c.from}, checked ${day(c.on)}` : c.by === 'set' ? `${money(c.price)} each${c.from ? `, ${c.from}` : ''}${c.on ? `, ${day(c.on)}` : ''}` : `From the BOM${c.from ? `, ${c.from}` : ''}. Nobody has checked it`);
      body.replaceChildren();
      if (!rows.length) { const e = el('div', 'mdBox'); e.append(el('div', 'mdBig', 'Nothing to make yet'), el('div', 'mdNote', 'Parts, boards and wires show up here as the project grows.')); body.append(e); return; }

      const has = (r, ext) => (r.files || []).find((f) => f.toLowerCase().endsWith(ext));
      const href = (f) => (snap ? `${d.shipped_in || 'make/'}${f}` : `${P}/make_file/${f}`); const shipped = new Set(d.shipped || []); const ready = (f) => f && (!snap || shipped.has(f));
      const save = (f) => { const a = el('a'); a.href = href(f); a.download = f.split('/').pop(); document.body.append(a); a.click(); a.remove(); };
      const safeExternal = (u) => (typeof u === 'string' && /^https?:\/\//i.test(u.trim()) ? u.trim() : '');
      const link = (text, url, cls, allowLocal) => {
        const clean = allowLocal ? (typeof url === 'string' && url.trim() && !/^\s*(?:javascript|vbscript|data):/i.test(url) ? url.trim() : '') : safeExternal(url);
        if (!clean) return el('span', cls ? `${cls} mdNote` : 'mdNote', text);
        const a = el('a', cls || '', text); a.href = clean; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.onclick = (e) => e.stopPropagation(); return a;
      };
      /** One button for a file. What isn't written yet gets written when it's asked for. */
      const fileBtn = (text, f, make) => {
        const b = btn(text, async (e) => {
          e.stopPropagation(); if (ready(f)) { save(f); return; }
          if (snap || !make) { bridge.toast(snap ? 'This copy only has some of the files. Your own project has them all' : 'Write the files first'); return; }
          b.disabled = true; b.classList.add('busy');
          try { const got = await bridge.api('/make', { one: make }); f = got.file; save(f); b.classList.add('got'); } catch (err) { bridge.toast(err.message || 'That file could not be written.'); }
          b.disabled = false; b.classList.remove('busy');
        }, `mkF${ready(f) ? ' got' : ''}`); return b;
      };
      const best = (b) => { const ok = b.links.filter((q) => q.checked); return ok.find((q) => likes.some((s) => shopName(s) === q.shop)) || ok[0]; };

      // What the whole list needs
      const top = el('div', 'mkTop'); const made = rows.filter((r) => !['buy', 'undecided'].includes(r.kind));
      const sum = el('div', 'mkSum'); const stat = (n, w) => { const x = el('div'); x.append(el('b', '', String(n)), el('span', 'mdNote', w)); sum.append(x); };
      stat(made.reduce((t, r) => t + (['boards', 'wires'].includes(r.kind) ? 0 : r.qty), 0), 'parts to make'); if (d.boards.length) stat(d.boards.length, 'boards'); if (d.wires.length) stat(d.wires.length, 'harnesses'); const nb = rows.filter((r) => r.kind === 'buy').length; if (nb) stat(nb, 'things to buy'); const all = el('div', 'mkCost'); const tot = el('b'); const from = el('span', 'mdNote'); all.append(tot, from); sum.prepend(all);
      const add = () => {
        const c = rows.map((x) => [x, costOf(x), total(x)]); const v = c.reduce((t, q) => t + (q[2] || 0), 0); const n = (by) => c.filter((q) => q[1] && q[1].by === by).length; const none = c.filter((q) => !q[1]); const w = none.filter((q) => q[0].kind === 'wires').length; all.hidden = !v; if (!v) return;
        tot.textContent = `About $${Math.round(v).toLocaleString()}`; from.textContent = `${sets() === 1 ? 'for one machine' : `for ${sets()} machines`}. ${[n('shop') + n('set') && `${n('shop') + n('set')} checked prices`, n('bom') && `${n('bom')} from the BOM`, none.length - w && `${none.length - w} missing`, w && `${plural(w, 'harness', 'harnesses')} not priced`].filter(Boolean).join(', ')}`;
      };
      top.append(sum); const many = el('input', 'in'); Object.assign(many, { type: 'number', min: 1, max: 999, value: sets() }); many.setAttribute('aria-label', 'How many machines'); many.oninput = () => { S.makeSets = Math.max(1, Math.min(999, Math.round(+many.value) || 1)); add(); list(); }; add();
      const how = el('label', 'mkMany'); how.append(el('span', 'mdNote', 'Machines'), many); sum.append(how);
      if (!snap) {
        const row = el('div', 'mkGo');
        const fm = el('select', 'in'); fm.setAttribute('aria-label', 'CAD formats'); for (const [v, t] of [['step', 'STEP'], ['step,stl,3mf', 'STEP, STL and 3MF'], [d.formats.join(','), 'Every format']]) { const o = el('option', '', t); o.value = v; fm.append(o); }
        const go1 = btn(d.written ? 'Write everything again' : 'Write everything', async () => {
          const pid = bridge.pid();
          go1.disabled = true; go1.textContent = 'Writing'; const w = waiting('make', 'Writing every file'); row.after(w);
          try {
            const res = await bridge.api('/make', { sets: sets(), formats: fm.value.split(',') });
            if (pid !== bridge.pid()) return;
            S.make = res; S.makeOf = pid; bridge.toast('Ready to download');
          } catch (e) { if (pid === bridge.pid()) bridge.toast(e.message || 'The files could not be written.'); }
          if (pid === bridge.pid() && S.mode === 'make') drawMake();
        }, 'bt pri');
        row.append(fm, go1); if (d.written) { const a = el('a', 'bt', 'Download all'); a.href = `${P}/make_zip`; a.download = ''; row.append(a); } const box = el('details', 'mkFold'); box.open = !!S.makeFold; box.ontoggle = () => { S.makeFold = box.open; }; box.append(el('summary', '', 'Shop files'), el('div', 'mdNote', 'CAD, drawings, Gerbers and cut lists for everything you make, in one download.'), row); top.append(box);
        if (d.old.length) top.append(el('div', 'mdSt warn', 'The design changed after these files were written.'));
      }
      const bar = el('div', 'mkBar'); const find = el('input', 'in'); find.type = 'search'; find.placeholder = 'Find a part'; find.setAttribute('aria-label', 'Find a part'); find.value = S.makeFind || '';
      const kinds = Object.entries(d.kinds).filter(([k]) => rows.some((r) => r.kind === k)); const chips = el('div', 'mkChips'); chips.setAttribute('role', 'group'); chips.setAttribute('aria-label', 'Show only');
      for (const [k, t] of [['', 'All'], ...kinds]) { const b = btn(t, () => { S.makeKind = k; for (const x of chips.children) x.setAttribute('aria-pressed', x === b); list(); }, 'mkChip'); b.setAttribute('aria-pressed', (S.makeKind || '') === k); chips.append(b); }
      const filteredRows = () => {
        const q = find.value.trim().toLowerCase();
        return rows.filter((r) => (!S.makeKind || r.kind === S.makeKind) && (!q || `${r.name} ${r.spec}`.toLowerCase().includes(q)));
      };
      const csv = btn('Download BOM', () => {
        const q = (t) => `"${String(t == null ? '' : t).replace(/"/g, '""').replace(/^([=+@-])/, "'$1")}"`;
        const srcRows = filteredRows();
        const out = [['Part', 'Spec', 'Kind', 'Qty', 'Cost USD', 'Price from'], ...srcRows.map((x) => [x.name, x.spec, d.kinds[x.kind], x.qty * sets(), total(x) == null ? '' : total(x).toFixed(2), whence(costOf(x))])].map((l) => l.map(q).join(',')).join('\r\n');
        const u = URL.createObjectURL(new Blob(['\ufeff', out], { type: 'text/csv' }));
        const a = el('a'); a.href = u; a.download = 'bom.csv'; document.body.append(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(u), 2000);
      }, 'bt');
      bar.append(chips, find); if (!snap) how.after(csv); top.append(bar); body.append(top);
      const table = el('div', 'mkTable'); table.setAttribute('role', 'table'); body.append(table);

      /** Which shops you like is yours, so it's asked once and kept in your own profile. */
      const shops = () => {
        const box = el('div', 'mkShops'); const pick = [...likes]; const line = el('div', 'mkChips');
        const draw = () => line.replaceChildren(...buy.shops.map((s) => { const at = pick.indexOf(s.id); const b = btn(at < 0 ? s.name : `${at + 1}  ${s.name}`, () => { if (at < 0) pick.push(s.id); else pick.splice(at, 1); draw(); }, 'mkChip'); b.setAttribute('aria-pressed', at >= 0); return b; }));
        draw(); box.append(el('b', '', 'Where do you like to buy?'), el('div', 'mdNote', 'Pick them in order. Links go to these first.'), line);
        const ok = btn('Use these', async () => { if (snap) store('veriment_shops', pick); else { try { S.make = await bridge.api('/make', { prefer: pick }); } catch (e) { bridge.toast(e.message || 'That could not be saved.'); return; } } S.makeShops = false; S.makeAsked = true; drawMake(); }, 'bt pri'); box.append(ok); return box;
      };
      /** Where the cost comes from, and a place to put a better one. */
      const priced = (x) => {
        const c = costOf(x); const box = el('div', 'mkPrice'); box.append(el('div', 'mdNote', whence(c))); if (snap) return box; const key = (x.b || x.r).key;
        const put = async (each, from) => { try { S.make = await bridge.api('/make', { price: { key, each, from } }); drawMake(); } catch (e) { bridge.toast(e.message || 'That could not be saved.'); } };
        const open = btn(c && c.by === 'set' ? 'Change price' : 'Set price', () => {
          const f = el('form');
          const v = el('input', 'in'); Object.assign(v, { type: 'number', min: 0, step: 'any', placeholder: 'USD each', value: c && c.by === 'set' ? c.price : '' }); v.setAttribute('aria-label', 'Price for one, in USD');
          const w = el('input', 'in'); w.placeholder = 'From, such as a quote'; w.value = (c && c.by === 'set' && c.from) || ''; w.setAttribute('aria-label', 'Where the price is from');
          const ok = btn('Save', null, 'bt pri'); ok.type = 'submit';
          const cancel = btn('Cancel', () => { f.replaceWith(open); open.focus(); }, 'bt gh'); cancel.type = 'button';
          f.append(v, w, ok); if (c && c.by === 'set') { const rm = btn('Remove', () => put(null, ''), 'bt'); rm.type = 'button'; f.append(rm); }
          f.append(cancel);
          f.onkeydown = (e) => { if (e.key === 'Escape') { e.stopPropagation(); f.replaceWith(open); open.focus(); } };
          f.onsubmit = (e) => { e.preventDefault(); if (v.value !== '') put(+v.value, w.value); };
          open.replaceWith(f); v.focus();
        }, 'mkSet');
        box.append(open); return box;
      };
      const detail = (x) => {
        const box = el('div', 'mkMore'); const r = x.r; box.append(priced(x)); if (x.only) { if (r.note) box.append(el('div', 'mdNote', r.note)); return box; }
        if (x.b) {
          const b = x.b; const good = b.links.filter((q) => q.checked);
          if (b.wrong) box.append(el('div', 'mdSt warn', b.wrong));
          for (const q of good) { const l = el('div', 'mkLink'); const t = el('div'); t.append(link(`${q.shop} ↗`, q.url, 'mkBuy'), el('div', 'mdNote', q.title)); l.append(t, el('div', 'mdNote', [q.price != null && `$${q.price.toFixed(2)}${q.pack > 1 ? ` for ${q.pack}` : ''}`, `Checked ${new Date(`${q.checked}T12:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}`].filter(Boolean).join(', '))); box.append(l); }
          const look = (likes.length ? likes : buy.shops.map((s) => s.id).filter((s) => shopName(s) === b.shop || ['amazon'].includes(s))).filter((s) => !good.some((q) => q.shop === shopName(s)));
          if (look.length) { const l = el('div', 'mkFiles'); l.append(el('span', 'mdNote', 'Search')); for (const s of look) l.append(link(shopName(s), b.search && b.search[s], 'mkF')); box.append(l); }
          if (b.note) box.append(el('div', 'mdNote', b.note)); return box;
        }
        for (const q of r.problems || []) box.append(el('div', 'mdSt warn', q));
        if (x.kind === 'wires') {
          for (const p of (r.pins || []).slice(0, 40)) { const l = el('div', 'mkPin'); l.append(el('b', '', p.color), el('span', '', p.a || ''), el('span', '', p.b || '')); box.append(l); }
          const l = el('div', 'mkFiles'); l.append(fileBtn('Drawings PDF', d.wire_pdf), fileBtn('Cut list CSV', d.wire_csv)); box.append(l); return box;
        }
        const say = [r.size_mm && `${r.size_mm.map((v) => Math.round(v * 10) / 10).join(' × ')} mm`, r.tool && `Fits your ${r.tool}`, (r.have || []).length && `You have ${r.have.map((h) => `${h.quantity == null ? 'some' : h.quantity} in ${h.where}`).join(', ')}`].filter(Boolean); if (say.length) box.append(el('div', 'mdNote', say.join('. ')));
        const l = el('div', 'mkFiles');
        if (x.kind === 'boards') for (const [t, e] of [['Gerbers', '_gerbers.zip'], ['Placement', '_cpl.csv'], ['Parts list', '_bom.csv'], ['STEP', '.step']]) { const f = has(r, e); if (f) l.append(fileBtn(t, f)); }
        else { const pdf = has(r, '.pdf'); if (pdf) l.append(fileBtn('Drawing PDF', pdf)); const dxf = has(r, '.dxf'); if (dxf) l.append(fileBtn('Flat DXF', dxf)); for (const f of d.formats) l.append(fileBtn(d.format_names[f], has(r, `.${f}`), { file: r.file, body: r.body, format: f })); }
        box.append(l);
        const svg = x.kind !== 'boards' && has(r, '.svg'); const pdf = has(r, '.pdf');
        if (svg && ready(svg)) {
          const svgUrl = href(svg); const cacheKey = `${pid0}|${svgUrl}`;
          const showSvg = (t) => {
            if (!box.isConnected) return;
            const a = ready(pdf) ? link('', href(pdf), 'mkPic', true) : el('div', 'mkPic');
            if (ready(pdf)) a.title = 'Open the PDF';
            const im = el('img'); im.alt = `Drawing of ${x.name}`;
            const blobUrl = URL.createObjectURL(new Blob([t], { type: 'image/svg+xml' }));
            im.onload = im.onerror = () => URL.revokeObjectURL(blobUrl);
            im.src = blobUrl; a.append(im); box.append(a);
          };
          if (svgCache.has(cacheKey)) showSvg(svgCache.get(cacheKey));
          else fetch(svgUrl).then((q) => (q.ok ? q.text() : Promise.reject())).then((t) => { svgCache.set(cacheKey, t); showSvg(t); }).catch(() => {});
        }
        return box;
      };
      const list = () => {
        const q = find.value.trim().toLowerCase(); S.makeFind = find.value; table.replaceChildren();
        const isFiltered = !!(q || S.makeKind);
        const matchCount = filteredRows().length;
        csv.textContent = isFiltered ? `Download filtered BOM (${matchCount})` : 'Download BOM';
        const head = el('div', 'mkRow mkCols'); head.setAttribute('role', 'row'); for (const t of ['Part', 'Spec', 'Qty', 'Cost', 'Get it']) { const c = el('span', '', t); c.setAttribute('role', 'columnheader'); if (t === 'Cost') { const s = btn('Cost', () => { S.makeDear = !S.makeDear; list(); }, 'mkSort'); s.title = S.makeDear ? 'Back to the usual order' : 'Most expensive first'; s.setAttribute('aria-pressed', !!S.makeDear); if (S.makeDear) s.append(' ↓'); c.replaceChildren(s); } head.append(c); } table.append(head); let n = 0;
        for (const [k, title] of S.makeDear ? [['', 'Most expensive first']] : kinds) {
          if (k && S.makeKind && S.makeKind !== k) continue;
          const some = rows.filter((r) => (k ? r.kind === k : !S.makeKind || r.kind === S.makeKind) && (!q || `${r.name} ${r.spec}`.toLowerCase().includes(q))); if (!some.length) continue; n += some.length; if (S.makeDear) some.sort((a, b) => (total(b) || 0) - (total(a) || 0));
          const sec = el('div', 'mkSec'); const sub1 = some.reduce((t, x) => t + (total(x) || 0), 0); sec.append(el('b', '', title), el('span', 'mdNote', `${some.length}${sub1 ? `, $${Math.round(sub1).toLocaleString()}` : ''}`));
          if (k === 'buy' && buy.rows.length) { sec.append(btn(likes.length ? `${likes.slice(0, 2).map(shopName).join(', ')}${likes.length > 2 ? '…' : ''}` : 'Choose your shops', () => { S.makeShops = !S.makeShops; list(); }, 'mkSet')); }
          table.append(sec); if (k === 'buy' && buy.rows.length && S.makeShops) table.append(shops());
          for (const x of some) {
            const row = el('div', 'mkRow'); row.setAttribute('role', 'row'); row.tabIndex = 0; const warn = x.b ? x.b.wrong : ((x.r.problems || [])[0]);
            const name = el('span', 'mkName'); name.append(el('b', '', x.name)); if (warn) { const w = el('i', 'mkWarn', '!'); w.title = warn; name.append(w); }
            const get = el('span', 'mkGet');
            if (x.b) { const l = best(x.b); if (l) { const a = link(`${l.shop} ↗`, l.url, 'mkBuy'); a.title = l.title; get.append(a); } else { const s = likes[0] || (buy.shops.find((q1) => q1.name === x.b.shop) || {}).id; get.append(s && x.b.search && x.b.search[s] ? link(`Search ${shopName(s)}`, x.b.search[s], 'mkSearch') : el('span', 'mdNote', x.b.shop)); } }
            else if (x.only) get.append(el('span', 'mdNote', x.r.shop)); else if (x.kind === 'wires') get.append(el('span', 'mdNote', plural((x.r.pins || []).length || (x.r.colors || []).length, 'wire'))); else if (x.kind === 'boards') get.append(el('span', 'mdNote', x.r.files ? 'Gerbers' : '')); else if (x.kind === 'buy') get.append(el('span', 'mdNote', (x.r.have || []).length ? 'In stock' : '')); else get.append(el('span', 'mdNote', has(x.r, '.pdf') ? 'Drawing, CAD' : 'CAD'));
            row.append(name, el('span', 'mkSpec', x.spec), el('span', 'mkQty', String(x.qty * sets())), (() => { const c = costOf(x); const v = total(x); const m = el('span', `mkUsd${c && (c.by === 'shop' || c.by === 'set') ? '' : ' soft'}`, v != null ? money(v) : c && c.by === 'spool' ? 'Filament' : '–'); m.title = whence(c); return m; })(), get);
            const flip = () => { const was = S.makeOpen === x.id; S.makeOpen = was ? '' : x.id; for (const o of table.querySelectorAll('.mkRow.on')) o.classList.remove('on'); for (const o of table.querySelectorAll('.mkMore')) o.remove(); if (!was) { row.classList.add('on'); row.after(detail(x)); } if (x.r && x.r.bodies) show(was ? null : x.r.bodies); };
            row.onclick = flip; row.onkeydown = (e) => { if (e.target === row && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); flip(); } };
            table.append(row); if (S.makeOpen === x.id) { row.classList.add('on'); table.append(detail(x)); }
          }
          if (k === 'buy' && buy.rows.length) { const left = buy.rows.filter((b) => !b.links.some((l) => l.checked)).length; if (left) { const f = el('div', 'mkAsk'); f.append(el('span', 'mdNote', `${left} of ${buy.rows.length} have no checked link yet.`)); if (!snap) f.append(btn('Ask the AI to find them', async (e) => { const b = e.currentTarget; b.disabled = true; try { await bridge.api('/comments', { text: `Find links for the ${left} bought parts with no checked link in ${buy.bom}. Prefer ${likes.length ? likes.map(shopName).join(', then ') : 'the supplier the BOM names'}. Open each product page and compare size, length, material and voltage with the BOM line before you write it to buying.yaml with the price, the pack size and today’s date. If a part number is wrong, say so and don’t guess.`, anchor: {}, picture: '' }); bridge.toast('Sent to the AI'); } catch (_) { b.disabled = false; } }, 'bt')); table.append(f); } }
        }
        if (!n) table.append(el('div', 'mdBox mdNote', 'No part matches that.'));
      };
      if (buy.rows.length && !likes.length && !S.makeAsked && S.makeKind === 'buy') S.makeShops = true;
      find.oninput = () => { clearTimeout(makeFindT); makeFindT = setTimeout(list, 150); };
      list();
    }

    function folded(title, inside, open) {
      const d = el('details', 'mdFold2');
      d.open = !!open || S.unfolded.has(title);
      d.ontoggle = () => { S.unfolded[d.open ? 'add' : 'delete'](title); };
      d.append(el('summary', '', title), inside);
      return d;
    }

    /** Solved results (stress, flow, heat) with their controls, in the same 3D view as the model. */
    function results() {
      const all = bridge.scenes().map((x, i) => [x, i]);
      const solved = all.filter(([x]) => !isModel(x) && !/replay|assembleab/i.test(x.kind || ''));
      if (!solved.length) return [];
      const cur = (bridge.scene() || {}).scene_id;
      const box = el('div', 'mdBox mdRes');
      const links = el('div', 'mdLinks');
      box.append(el('h2', '', 'Solved results'), links);
      const model = all.find(([x]) => isModel(x));
      const name = (x) => x.label || x.scene_id;
      for (const [x, i] of [...solved, ...(model && !isModel(bridge.scene() || {}) ? [model] : [])]) {
        const b = btn(isModel(x) ? 'Back to the model' : name(x), () => { showLoading(); bridge.openScene(i); }, '');
        if (x.scene_id === cur) { b.style.background = 'var(--pick)'; b.setAttribute('aria-current', 'true'); }
        links.append(b);
      }
      const vp = bridge.vp();
      if (!solved.some(([x]) => x.scene_id === cur) || !vp || !vp.getResultFields) return [box];
      let details1 = null;
      const data = bridge.data() || {};
      const f = (v) => (typeof v !== 'number' ? String(v) : v === 0 ? '0' : Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : String(+v.toPrecision(3)));
      const unit = (v, u) => f(v) + (u ? `${u === '%' || u === 'x' ? '' : ' '}${u}` : '');
      const over = (r) => r.ok === false || (r.limit != null && typeof r.value === 'number' && (r.sense === 'min' ? r.value < r.limit : r.value > r.limit));
      const lim = (data.readout || []).filter((r) => r.limit != null);
      if (lim.length) {
        const band = el('div', `mdBand ${lim.some(over) ? 'bad' : 'ok'}`);
        for (const r of lim.slice(0, 2)) { const a = el('div'); a.append(el('b', '', unit(r.value, r.unit)), el('span', `mdSt ${over(r) ? 'bad' : 'ok'}`, over(r) ? 'Over the limit' : 'Estimated pass')); const b = el('div', 'mdNote'); b.append(el('span', '', r.label), el('span', '', `${r.sense === 'min' ? 'Needs' : 'Limit'} ${unit(r.limit, r.unit)}`)); band.append(a, b); }
        box.prepend(band); band.style.margin = '-14px -16px 14px';
      }
      const top2 = lim.slice(0, 2);
      const [first, ...rest] = (data.readout || []).filter((r) => !top2.includes(r));
      if (first && !top2.length) {
        const big = el('div', `mdBig${over(first) ? ' bad' : ''}`, unit(first.value, first.unit)); big.style.marginTop = '14px';
        const dl = el('dl', 'mdFacts');
        for (const r of rest) dl.append(el('dt', '', r.label), el('dd', over(r) ? 'mdSt bad' : '', unit(r.value, r.unit) + (r.limit != null ? ` (${r.sense === 'min' ? 'needs' : 'limit'} ${unit(r.limit, r.unit)})` : '')));
        box.append(big, el('div', 'mdNote', first.label + (first.limit != null ? `, ${first.sense === 'min' ? 'needs at least' : 'limit'} ${unit(first.limit, first.unit)}` : '')), dl);
      } else if (first) details1 = facts([first, ...rest].map((r) => [r.label, unit(r.value, r.unit) + (r.limit != null ? ` (${r.sense === 'min' ? 'needs' : 'limit'} ${unit(r.limit, r.unit)})` : '')]));
      const fields = vp.getResultFields();
      const slider = (label, min, max, value, step, text, run) => {
        const l = el('label', '', label); const o = el('output', '', text(value)); const r = el('input'); Object.assign(r, { type: 'range', min, max, step, value });
        r.oninput = () => { o.textContent = text(+r.value); run(+r.value); };
        l.append(o, r); box.append(l); return r;
      };
      if (fields.length) {
        let F = fields.find((x) => x.name === S.field) || fields[0];
        const hi = Math.max(F.max, F.vmax);
        const fKey = `${cur}/${F.name}`;
        const savedF = S.fieldState[fKey] || {};
        let top = savedF.top != null ? Math.max(F.vmin, Math.min(hi, savedF.top)) : F.vmax;
        let flag = savedF.flag != null ? savedF.flag : F.limit != null;
        const ramp = el('div', 'mdRamp'); ramp.style.background = window.__VERIMENT_3D__.cssGradientForColormap(F.cmap);
        const ends = el('div', 'mdEnds'); const topText = el('span'); ends.append(el('span', '', unit(F.vmin, F.unit)), el('span', '', fields.length > 1 ? '' : F.name), topText);
        const paint = () => {
          S.fieldState[fKey] = { top, flag };
          vp.setResultField(F.name, F.vmin, top, flag ? F.limit : null);
          topText.textContent = unit(top, F.unit);
        };
        if (fields.length > 1) {
          const l = el('label', '', 'Show'); const pickF = el('select', 'in');
          for (const x of fields) pickF.append(new Option(x.name, x.name, false, x === F));
          pickF.onchange = () => { S.field = pickF.value; const at = body.scrollTop; drawChecks(); body.scrollTop = at; };
          l.append(pickF); box.append(l);
        }
        box.append(ramp, ends);
        if (hi > F.vmin) slider('Top of the color scale', F.vmin + (hi - F.vmin) * 0.02, hi, top, (hi - F.vmin) / 200, (v) => unit(v, F.unit), (v) => { top = v; paint(); });
        if (F.limit != null) {
          const l = el('label'); const c = el('input'); c.type = 'checkbox'; c.checked = flag; c.onchange = () => { flag = c.checked; paint(); };
          l.append(c, ` Mark everything above ${unit(F.limit, F.unit)} in magenta`); box.append(l);
        }
        paint();
      }
      const bend = Math.max(0, ...(data.bodies || []).map((b) => b.default_disp_scale || 0));
      if (bend) slider('Exaggerated bending', 0, bend * 2, vp.dispScale != null ? vp.dispScale : bend, bend / 50, (v) => `${f(v)}×`, (v) => vp.setDispScale(v));
      const how2 = window.VMMethod && window.VMMethod.make(data); if (how2) box.append(how2); const out = [box]; if (details1) { const d = el('div', 'mdBox'); d.append(details1); out.push(folded('Numbers', d)); }
      return out;
    }

    function resolveFindingBodies(f) {
      if (f.bodies && f.bodies.length) return f.bodies;
      const ent = String(f.entity || '').trim();
      if (!ent) return [];
      const low = ent.toLowerCase();
      for (const p of S.parts) {
        if (p.name && p.name.toLowerCase() === low) return p.bodies || [];
        for (const b of p.bodies || []) if (b.toLowerCase() === low) return [b];
      }
      return [];
    }
    function showCheck() {
      const k = ((S.checks || {}).checks || []).find((x) => x.check_id === S.openItem);
      const bad = new Set();
      const all = [];
      for (const f of k ? k.findings : []) for (const b of resolveFindingBodies(f)) { all.push(b); if (/FAIL|CRIT|ERROR/i.test(f.severity)) bad.add(b); }
      show(all, 'warn');
      for (const b of bad) if (marks.has(b)) marks.set(b, (isLight() ? LIGHT : COLORS).fail);
      repaint();
    }

    const rough = (x) => /^cad_blockout_/.test((x || {}).scene_id || '');
    const isModel = (x) => /^cad_/i.test(x.scene_id || '') || x._src === 'mdl';

    /** Talk to the AI about one finding, right under it. The finding goes along, so nobody has to describe it again. */
    const talks = new Set(); const drafts = new Map();
    const flat = (t) => String(t || '').split(/\s+/).join(' ').trim();
    function tell(kind, id, title, text, bodies) {
      for (const old of [...talks]) if (!old.isConnected) talks.delete(old);
      const box = el('div', 'mdTell'); const key = `${kind}/${id}/${flat(text).slice(0, 900)}`; const draftKey = `${bridge.pid()}|${key}`; const cm = () => bridge.cm; const snap = !!window.__VERIMENT_SNAPSHOT__;
      const mine = () => ((cm() && cm().list && cm().list()) || []).filter((c) => { const q = (c.anchor || {}).about; return q && `${q.kind}/${q.id}/${q.text}` === key; });
      const draw = () => {
        const l = mine(); const typing = drafts.get(draftKey); box.replaceChildren(); box.classList.toggle('has', !!l.length || typing != null);
        for (const c of l) { const t = el('div', 'mdTalk'); t.append(el('div', 'me', c.text), ...c.replies.map((q) => el('div', q.author === 'user' ? 'me' : 'ai', q.text)), el('div', 'mdNote', c.status === 'resolved' ? 'Closed' : c.status === 'done' ? 'Done, please check' : c.replies.some((q) => q.author !== 'user') ? 'Answered' : c.seen_by.length ? 'The AI has seen this' : 'Waiting for the AI')); if (c.status !== 'resolved') t.append(btn(c.status === 'done' ? 'Looks good' : 'Close', () => cm().act(c.number, { status: 'resolved' }), 'bt gh')); box.append(t); }
        if (typing == null) { box.append(btn(l.length ? 'Add to this' : 'Tell the AI', () => { drafts.set(draftKey, ''); draw(); const i = box.querySelector('textarea'); if (i) i.focus(); }, 'mdTellB')); return; }
        const quick = el('div', 'mdQuick'); const area = el('textarea', 'in'); area.rows = 2; area.value = typing; area.placeholder = 'What should happen with this?'; area.setAttribute('aria-label', 'Message to the AI about this finding'); area.oninput = () => drafts.set(draftKey, area.value); for (const ev of ['keyup', 'keypress']) area.addEventListener(ev, (e) => e.stopPropagation());
        const send = async (t) => {
          if (!t.trim()) return area.focus();
          if (snap) { await window.__VERIMENT_PASS__.trip(`About “${title}”: ${flat(text)}\n${t}`, box, go1, box, () => { drafts.delete(draftKey); area.readOnly = true; quick.remove(); r.replaceChildren(btn('Done', draw, 'bt gh')); }); return; }
          go1.disabled = true; try { await cm().say(t, { kind, id, title, text: flat(text).slice(0, 900) }, (bodies || [])[0]); drafts.delete(draftKey); draw(); } catch (e) { go1.disabled = false; bridge.toast(e.message || 'That was not sent.'); }
        };
        for (const [w, full] of [['Fix this', 'Fix this.'], ['Give me options', 'Give me two or three ways to fix this, with what each one costs.'], ['Explain it', 'Explain what this means and how sure you are.']]) quick.append(btn(w, () => send(full), ''));
        quick.append(btn('It’s fine because…', () => { area.value = 'This is fine because '; drafts.set(draftKey, area.value); area.focus(); area.setSelectionRange(area.value.length, area.value.length); }, ''));
        const go1 = btn(snap ? window.__VERIMENT_PASS__.label() : 'Send', () => send(area.value), 'bt pri'); area.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(area.value); } if (e.key === 'Escape') { drafts.delete(draftKey); draw(); } };
        const r = el('div', 'mdBtns'); r.append(go1, btn('Cancel', () => { drafts.delete(draftKey); draw(); }, 'bt gh')); box.append(quick, area, r);
      };
      box._draw = draw; talks.add(box); draw(); return box;
    }
    bridge.talked = () => { for (const b of [...talks]) if (b.isConnected) { if (!b.contains(document.activeElement)) b._draw(); } else talks.delete(b); };
    /** Go to what a comment is about. */
    bridge.about = (q) => { if (q.kind === 'check') { S.openItem = q.id; go('checks'); } else if (q.kind === 'build') { go('build'); if (S.asm && S.asm.steps) toStep(S.asm.steps.findIndex((x) => x.id === q.id), false); } else { S.openItem = q.id; go('wiring'); if (D) D.pick('link', q.id); pickIn('link', q.id); } };

    function checkDetail(k) {
      const more = el('div', 'mdMore');
      const sum = el('div', 'mdNote mdClamp', k.summary); sum.onclick = () => sum.classList.toggle('mdClamp');
      if (k.title !== plainCheck(k)) more.append(el('div', '', k.title)); more.append(sum);
      const spots = [];
      let at = -1;
      if (k.findings.filter((f) => f.bodies.length).length > 1) {
        const step = el('div', 'mdBtns');
        const go2 = (d) => { at = (at + d + spots.length) % spots.length; spots[at].click(); spots[at].scrollIntoView({ block: 'nearest' }); };
        step.append(btn('Previous', () => go2(at < 0 ? 0 : -1)), btn('Next finding', () => go2(1), 'bt pri')); more.append(step);
      }
      if (k.metrics.length) {
        const d = el('dl', 'mdFacts');
        for (const m of k.metrics) d.append(el('dt', '', m.name), el('dd', m.status === 'FAIL' ? 'mdSt bad' : m.status === 'WARN' ? 'mdSt warn' : '', `${m.value} ${m.unit || ''}${m.limit != null && m.limit !== '' ? ` (limit ${m.limit})` : ''}`));
        more.append(d);
      }
      for (const f of k.findings) {
        const fbodies = resolveFindingBodies(f);
        const n = el('button', 'mdFind');
        n.type = 'button';
        n.setAttribute('aria-pressed', 'false');
        const msg = el('div', 'mdClamp', f.message);
        n.append(el('b', '', fbodies.length === 1 && whole(f.entity, fbodies[0]) ? called(fbodies[0]) : f.entity), msg);
        n.title = f.entity;
        if (fbodies.length) spots.push(n);
        if (f.fix) n.append(el('div', 'mdNote', `Fix: ${f.fix}`));
        n.onclick = () => {
          const wasOn = n.classList.contains('on');
          for (const o of more.querySelectorAll('.mdFind.on')) { o.classList.remove('on'); o.setAttribute('aria-pressed', 'false'); }
          if (fbodies.length) {
            if (wasOn) {
              at = -1;
              msg.classList.add('mdClamp');
              showCheck();
            } else {
              at = spots.indexOf(n);
              n.classList.add('on');
              n.setAttribute('aria-pressed', 'true');
              msg.classList.remove('mdClamp');
              show(fbodies, /FAIL|CRIT|ERROR/i.test(f.severity) ? 'fail' : 'warn', !f.xyz_mm);
              if (f.xyz_mm) point(f.xyz_mm);
            }
          } else {
            const onNow = !wasOn;
            n.classList.toggle('on', onNow);
            n.setAttribute('aria-pressed', String(onNow));
            msg.classList.toggle('mdClamp', !onNow);
          }
        };
        const w = el('div', 'mdF1'); w.append(n, tell('check', k.check_id, plainCheck(k), `${f.entity}: ${f.message}`, fbodies)); more.append(w);
      }
      if (!k.findings.length || k.findings.length > 1) more.append(tell('check', k.check_id, plainCheck(k), k.summary || k.title, []));
      if (k.when) more.append(el('div', 'mdNote', `Checked ${new Date(k.when).toLocaleString()}${k.ran_on ? ` on ${k.ran_on}` : ''}`));
      return more;
    }

    // --- Build -----------------------------------------------------------------

    let names = null; // text a guide may use -> bodies

    function nameIndex() {
      names = new Map();
      for (const p of S.parts) {
        for (const b of p.bodies) names.set(b, [b]);
        names.set(p.name, p.bodies);
        if (p.part_file) { const k = file(p.part_file).replace(/\.sc$/i, ''); names.set(k, [...(names.get(k) || []), ...p.bodies]); }
      }
      for (const h of (S.wiring || {}).harnesses || []) { const b = h.routes.flatMap((r) => r.bodies); if (b.length) names.set(h.id, b); }
    }

    function mentioned(text) {
      const out = new Set();
      for (const [k, bs] of names) {
        if (whole(text, k)) bs.forEach((b) => out.add(b));
      }
      return [...out];
    }

    const whole = (text, k) => { for (let i = text.indexOf(k); i >= 0; i = text.indexOf(k, i + 1)) if (!/[\w-]/.test(text[i - 1] || '') && !/[\w-]/.test(text[i + k.length] || '')) return true; return false; };

    /** What you need in hand for each harness a step uses: its length, both ends, and whether it reaches. */
    function harnessCards(text) {
      return ((S.wiring || {}).harnesses || []).filter((h) => whole(text, h.id)).map((h) => {
        const bodies = h.routes.flatMap((r) => r.bodies);
        const n = el(bodies.length ? 'button' : 'div', 'mdFind');
        const [t, tone] = lengthText(h);
        const hd = el('div', 'mdHead');
        hd.append(el('b', '', h.id), el('span', `mdSt ${tone}`, h.cut_mm && t !== mm(h.cut_mm) ? `${mm(h.cut_mm)}, ${t}` : t));
        n.append(hd);
        for (const d of h.details) if (/(^|\W)(end|connector|from|to)(\W|$)/i.test(d.label)) n.append(el('div', '', `${d.label}: ${d.value}`));
        if (bodies.length) { n.title = 'Show the route'; n.onclick = () => { shell.classList.remove('tall'); show(bodies, h.state === 'short' ? 'fail' : 'show'); }; }
        return n;
      });
    }

    // --- Build: the plan, played in 3D -----------------------------------------

    const STYLE_KEY = 'veriment_builder';
    let asmTimer = 0;
    /** Ask for the checked plan. The first time the model has to be measured, so this asks again until it is there. */
    async function loadPlan(quiet1) {
      const pid = bridge.pid(); const model = (bridge.scene() || {}).scene_id || ''; clearTimeout(asmTimer);
      if (!S.asmStyle) S.asmStyle = store(STYLE_KEY) || ''; let a;
      try { a = await bridge.api(`/assembly?model=${encodeURIComponent(model)}&style=${encodeURIComponent(S.asmStyle)}`); } catch (e) { a = { error: e.message }; }
      if (pid !== bridge.pid()) return;
      if (a && a.working) { S.asmWait = a.since; asmTimer = setTimeout(() => loadPlan(quiet1), 500); if (!S.asm && S.mode === 'build') drawBuild(); return; }
      S.asmWait = 0; const was = S.asm && S.asm.steps && S.asm.steps[S.step] && S.asm.steps[S.step].id; S.asm = a || { error: 'No answer' };
      if (S.asm.steps) { if (B3) B3.load(S.asm); if (was) S.step = S.asm.steps.findIndex((q) => q.id === was); if (S.wantStep) { S.step = S.asm.steps.findIndex((q) => q.id === S.wantStep); S.wantStep = ''; } }
      if (a && a.thinking) asmTimer = setTimeout(async () => { try { const q = await bridge.api(`/assembly?model=${encodeURIComponent(model)}&style=${encodeURIComponent(S.asmStyle)}`); if (S.asm !== a || !q || q.working) return; if (q.thinking) return void (asmTimer = setTimeout(() => loadPlan(quiet1), 1500)); a.ideas = q.ideas; a.thinking = false; if (S.mode === 'build' && S.step < 0) drawBuild(); } catch (_) { /* the plan is shown, only suggestions are missing */ } }, 1200);
      if (S.mode === 'build') { drawTree(); await drawBuild(); if (S.step >= 0) play(S.step, false); }
    }
    const partName = (n) => nice(n, prefix);
    const donePlan = () => S.progress['assembly.yaml'] || {};
    function play(i, go1) { if (!B3 || !S.asm || !S.asm.steps) return; marks = new Map(); only = null; if (i < 0) { B3.all(); repaint(); return; } if (B3.at !== i || go1) B3.step(i, go1); lightStep(); }
    function lightStep() { const q = S.asm.steps[S.step]; if (!q) return; marks = new Map(S.moving ? q.bodies.map((b) => [b, isLight() ? 0x0b2a52 : 0x10294a]) : []); for (const x of q.issues1 || []) if (x.kind === 'reach' && x.level === 'fail') for (const b of x.bodies) marks.set(b, isLight() ? LIGHT.fail || 0x8a1f1a : 0x8a1f1a); if (S.screw) marks.set(S.screw, isLight() ? LIGHT.show : PICKED); repaint(); }
    function toStep(i, go1 = true) { S.step = i; S.guideOn = false; drawTree(); drawBuild(); play(i, go1); body.scrollTop = 0; }
    async function savePlan(b, ok) { try { await bridge.api('/assembly', b); if (ok) bridge.toast(ok); await loadPlan(); } catch (e) { bridge.toast(e.message); } }

    function toOverview() { S.step = -1; S.screw = ''; S.guideOn = false; drawTree(); drawBuild(); play(-1); body.scrollTop = 0; const v = bridge.vp(); if (v) roomy(v, true); }

    // Rough hands-on seconds. These are typical figures, not timed on this machine.
    const SECS = { step: 60, part: 30, tight: 60, swap: 15, wire: 240, held: 10, press: 20, insert: 40, none: 60, late: 15, tool: { power: 15, reach: 20, angle: 25, hand: 30, bent: 60, nut: 25, heat: 40, robot: 10 }, work: { crimp: 600, solder: 600, plug: 60, glue: 300, insert: 300, tap: 300, test: 600, note: 60 } };
    function stepSecs(q) {
      let t = SECS.step + (q.units || []).length * SECS.part + ((q.by || []).length ? SECS.tight : 0) + (q.wires || []).length * SECS.wire;
      for (const d of q.do || []) t += SECS.work[d.what] || 60;
      for (const x of q.screws || []) { const g = x.tool && S.asm.gear[x.tool]; t += x.kind === 'press' || x.kind === 'insert' ? SECS[x.kind] : g ? SECS.tool[g.kind] || 30 : x.held ? SECS.held : SECS.none; if (x.late) t += SECS.late; }
      return t + new Set((q.screws || []).map((x) => x.tool).filter(Boolean)).size * SECS.swap;
    }
    const allSecs = (l) => l.reduce((t, q) => t + stepSecs(q), 0);
    /** A range, from working steadily to doing it for the first time. */
    function span(secs) {
      const lo = secs / 60; const hi = lo * 1.8; const hours = hi >= 90; const r = (v) => (hours ? Math.max(0.5, Math.round(v / 30) / 2) : v < 20 ? Math.max(1, Math.round(v)) : Math.round(v / 5) * 5);
      const a = r(lo); const b = r(hi); return `${a === b ? `about ${a}` : `${a} to ${b}`} ${hours ? 'h' : 'min'}`;
    }
    function timeBox() {
      const a = S.asm; const done = donePlan(); const left = a.steps.filter((q) => !done[q.id]); const b = el('div', 'mdBox'); const stages = new Map();
      for (const q of a.steps) { const k = q.stage || 'Other steps'; stages.set(k, [...(stages.get(k) || []), q]); }
      if (left.length && left.length < a.steps.length) b.append(el('div', '', `Still to do: ${span(allSecs(left))}`));
      const l = el('div', 'mdLinks'); for (const [k, qs] of stages) { const r = el('div', 'mdTool'); r.style.cursor = 'default'; r.append(el('span', '', k), el('span', '', span(allSecs(qs)))); l.append(r); }
      b.append(l, el('div', 'mdNote', 'Worked out from typical times for each part, screw, tool change, wire and handwork job in this plan. The low end is steady work, the high end a first build. Nothing was timed on this machine. Printing, machining, glue drying, breaks and fixing mistakes are not included.')); return folded('Where the time goes', b);
    }

    function drawSteps() {
      const a = S.asm; const done = donePlan(); const rows = []; let stage1 = null;
      const all = btn('', toOverview, `mdStepRow mdOver${S.step < 0 ? ' on' : ''}`); all.append(el('i', '', ''), el('b', '', 'Overview'), el('span')); rows.push(all);
      a.steps.forEach((q, i) => {
        if (q.stage !== stage1) { stage1 = q.stage; if (stage1) rows.push(el('div', 'mdStage', `${stage1}${q.bench ? ', on the bench' : ''}`)); }
        const mine = a.issues.filter((x) => x.step === q.id); q.issues1 = mine; const bad = mine.some((x) => x.level === 'fail') ? 'fail' : mine.some((x) => x.level === 'warn') ? 'warn' : '';
        const b = btn('', () => { S.screw = ''; toStep(i); }, `mdStepRow${S.step === i ? ' on' : ''}${done[q.id] ? ' done' : ''}`); const dot = el('em', bad); if (bad) dot.title = mine.map((x) => x.text).join('\n'); b.append(el('i', '', done[q.id] ? '✓' : i + 1), el('span', '', q.title), dot); rows.push(b);
      });
      partsBox.replaceChildren(...rows); const on1 = partsBox.querySelector('.on'); if (on1) on1.scrollIntoView({ block: 'nearest' });
    }

    function who() {
      const w = el('div', 'mdWho'); const cur = S.asm.style;
      for (const [k, t] of Object.entries(S.asm.styles)) { const b = btn(t.label, async () => { S.asmStyle = k; store(STYLE_KEY, k); for (const q of w.children) q.classList.toggle('on', q === b); b.classList.add('mdWait'); await loadPlan(); }, k === cur ? 'on' : ''); b.title = t.note; w.append(b); }
      return w;
    }
    function planOverview() {
      const a = S.asm; const c = a.count; const box = el('div', 'mdBox');
      box.append(el('h1', '', a.title || 'How it goes together'));
      if (a.draft) box.append(el('div', 'dmWarn', 'This order is a first draft worked out from the model. Save it, then change it or let the AI refine it.'));
      box.append(el('div', 'mdNote', 'Who is building it?'), who(), el('div', 'mdNote', a.styles[a.style].note));
      const n = el('div', 'mdNums'); const num = (v, t, bad) => { const d = el('div', bad ? 'bad' : ''); d.append(el('b', '', v), el('span', '', t)); n.append(d); };
      num(span(allSecs(a.steps)), 'hands-on time, rough estimate'); n.lastChild.style.gridColumn = '1 / -1'; num(`${c.reached} of ${c.screws}`, a.style === 'robot' ? 'screws a robot can reach' : 'screws a tool can reach', c.reached < c.screws && a.style !== 'robot'); num(c.fail, c.fail === 1 ? 'problem' : 'problems', c.fail > 0); num(c.swaps, 'tool changes'); num(`${c.robot} of ${c.steps}`, 'steps a robot could do'); box.append(n);
      const acts = el('div', 'mdBtns'); acts.append(btn('Start building', () => { const k = a.steps.findIndex((q) => !donePlan()[q.id]); toStep(k < 0 ? 0 : k); }, 'bt pri')); if (a.draft) acts.append(btn('Save this plan', () => savePlan({ what: 'draft', model: a.model }, 'Saved as assembly.yaml'))); if (bridge.markdown().length) acts.append(btn('Written guide', () => { S.guideOn = true; if (B3) B3.close(); drawBuild(); })); box.append(acts); body.append(box);
      for (const x of a.problems) box.append(el('div', 'dmBad', x));
      body.append(timeBox(), toolBox());
      if (a.thinking) { const b = el('div', 'mdBox'); b.append(el('div', 'mdNote', 'Trying other orders…')); body.append(b); }
      if ((a.ideas || []).length) { const b = el('div', 'mdBox'); b.append(el('h2', '', 'Easier orders'), el('div', 'mdNote', 'Each one was tried before it is shown here.')); for (const q of a.ideas.slice(0, 5)) { const g = q.gain; const it = el('div', 'mdFind'); it.append(el('b', '', q.text), el('div', 'mdNote', [g.fail < 0 ? `${plural(-g.fail, 'problem')} fewer` : '', g.reached > 0 ? `${plural(g.reached, 'more screw', 'more screws')} reached` : '', g.first > 0 ? `${plural(g.first, 'screw')} get a better tool` : '', g.swaps > 0 ? `${plural(g.swaps, 'more tool change')}` : g.swaps < 0 ? `${plural(-g.swaps, 'tool change')} fewer` : ''].filter(Boolean).join(', '))); if (!a.draft) it.append(btn('Use this order', () => savePlan({ what: 'order', order: q.order }, 'Order changed'), 'bt')); b.append(it); } body.append(b); }
      const bad = a.issues.filter((x) => x.level === 'fail'); const soft = a.issues.filter((x) => x.level !== 'fail');
      const row = (x) => { const k = a.steps.findIndex((q) => q.id === x.step); const b = btn('', () => { if (k >= 0) toStep(k, false); }, 'mdFind'); b.append(el('b', '', k >= 0 ? `${k + 1}. ${a.steps[k].title}` : 'Whole plan'), el('div', 'mdNote', x.text)); return b; };
      if (bad.length) { const b = el('div', 'mdBox'); b.append(el('h2', '', 'Problems'), ...bad.map(row)); body.append(b); }
      if (soft.length) { const b = el('div', 'mdBox'); b.append(...soft.map(row)); body.append(folded(`${plural(soft.length, 'thing')} to know`, b)); }
      body.append(el('div', 'mdBox mdNote', 'Checked: every part slides in past what is there, and each tool\'s real shape fits at its screw. Not checked: hands, parts that bend, and tilting a part in. Tool sizes are typical ones. Add your own drill and bits above to check with the real lengths.'));
    }
    // Tools you own. They are yours, not the project's, so they are kept in your Veriment home and used everywhere.
    const Art = () => window.__VERIMENT_ART__;
    const have = (id) => { const k = S.asm.kit; const robot = S.asm.gear[id].kind === 'robot'; return robot ? S.asm.style === 'robot' : S.asm.style !== 'robot' && (k.own ? k.own.includes(id) : S.asm.style === 'shop' || k.usual.includes(id) || k.favor.includes(id)); };
    const likes = (id) => S.asm.kit.favor.includes(id);
    const turned = (q) => q.screws.filter((x) => x.kind === 'screw' || x.kind === 'nut');
    /** Pick a tool for every screw again, from what you own, the way the server does. The server then checks it and answers. */
    function repick() {
      const a = S.asm; const ok = a.order.filter(have); const best = [...a.kit.favor.filter((i) => ok.includes(i)), ...ok.filter((i) => !likes(i))]; const want = new Map(((a.plan || {}).steps || []).map((q) => [q.id, q.tool])); const used = [];
      for (const q of a.steps) { const mine = want.get(q.id); const l = mine && have(mine) ? [mine, ...best] : best; for (const x of turned(q)) { if (!Object.keys(x.ways).length) { if (x.tool) used.push(x.tool); continue; } const t = l.find((i) => i in x.ways) || null; x.tool = t; x.turn = t ? x.ways[t] : null; x.late = false; if (t) used.push(t); } }
      const need = a.steps.flatMap(turned); Object.assign(a.count, { reached: need.filter((x) => x.tool || x.held).length, swaps: used.filter((t, i) => i && t !== used[i - 1]).length, tools: new Set(used).size });
    }
    async function saveKit(more) {
      const k = S.asm.kit; repick(); drawBuild(); if (S.step >= 0 && B3) { B3.again(); }
      if (window.__VERIMENT_SNAPSHOT__) return void bridge.toast('Changed on this page only. The real workbench remembers your tools.');
      try { await bridge.api('/assembly', { what: 'kit', own: k.own, favor: k.favor, ...(more || {}) }); if (more) bridge.toast('Measuring where it fits…'); await loadPlan(true); } catch (e) { bridge.toast(e.message); }
    }
    const own = (id, yes) => { const k = S.asm.kit; const l = k.own || Object.keys(S.asm.gear).filter((i) => k.usual.includes(i) || k.favor.includes(i)); k.own = yes ? [...new Set([...l, id])] : l.filter((i) => i !== id); if (!yes) k.favor = k.favor.filter((i) => i !== id); saveKit(); };
    const prefer = (id, yes) => { const k = S.asm.kit; k.favor = yes ? [id, ...k.favor.filter((i) => i !== id)] : k.favor.filter((i) => i !== id); if (yes && k.own && !k.own.includes(id)) k.own.push(id); saveKit(); };
    const icon = (t) => { const i = el('span', 'mdPic'); if (Art()) i.append(Art().tool(t, 70, 28)); return i; };

    /** What you own, and how much of this machine each tool reaches. */
    function toolBox() {
      const a = S.asm; const need = a.steps.flatMap(turned); const nuts = need.filter((x) => x.kind === 'nut').length; const rows = a.order.filter((i) => !['heat'].includes(a.gear[i].kind)).map((id) => ({ id, t: a.gear[id], n: need.filter((x) => id in x.ways).length, used: new Set(a.steps.filter((q) => turned(q).some((x) => x.tool === id)).map((q) => q.id)).size })).filter((r) => r.n || a.gear[r.id].yours);
      const card = el('div', 'mdBox'); const robot = a.style === 'robot'; card.append(el('h2', '', robot ? 'Toolheads' : 'Your tools'), el('div', 'mdNote', robot ? 'How many screws each toolhead reaches.' : 'How many screws each one reaches. Tap the star on a tool you like, and it is used wherever it fits.'));
      const line = (r) => {
        const d = el('div', `mdKit${r.used ? ' on' : ''}`); const w = el('div'); w.append(el('b', '', r.t.label), el('div', 'mdNote', `${r.n} of ${r.t.kind === 'nut' ? nuts : need.length - nuts}${r.used ? `, in ${plural(r.used, 'step')}` : ''}`)); d.append(icon(r.t), w); d.title = [r.t.note, r.t.cost].filter(Boolean).join(' ');
        if (robot) return d; const star = btn(likes(r.id) ? '★' : '☆', () => prefer(r.id, !likes(r.id)), `mdStar${likes(r.id) ? ' on' : ''}`); star.title = likes(r.id) ? 'Used first. Tap to stop' : 'Use this first'; star.setAttribute('aria-label', `${star.title}: ${r.t.label}`); star.setAttribute('aria-pressed', String(likes(r.id)));
        const x = btn('×', () => own(r.id, false), 'mdStar'); x.title = 'I don’t have this'; x.setAttribute('aria-label', `I don’t have this: ${r.t.label}`); d.append(star, x); return d;
      };
      const mine = rows.filter((r) => have(r.id)).sort((x, y) => likes(y.id) - likes(x.id) || y.used - x.used || y.n - x.n); const rest = rows.filter((r) => !have(r.id) && (robot ? r.t.kind === 'robot' : r.t.kind !== 'robot')).sort((x, y) => y.n - x.n); const top = mine.filter((r, i) => r.used || likes(r.id) || i < 4); const more = mine.filter((r) => !top.includes(r));
      card.append(...top.map(line)); if (more.length) { const b = el('div'); b.append(...more.map(line)); card.append(folded(`${more.length} more you have`, b)); }
      if (!robot) card.append(folded('Add your drill and bits', setup())); if (rest.length) { const b = el('div'); b.append(...rest.map((r) => { const d = line(r); while (d.lastChild.tagName === 'BUTTON') d.lastChild.remove(); d.append(el('span'), btn('I have it', () => own(r.id, true), 'bt gh')); return d; })); card.append(folded('Tools you don’t have', b)); }
      return card;
    }
    /** A drill with your own bit and extender lengths, drawn as you type. */
    function setup() {
      const v = { label: 'My drill', bit: 50, bit_dia: 4.5, ext: 150, ext_dia: 10.5 }; const f = el('div', 'mdSetup'); const pic = el('div', 'mdPic big');
      const show1 = () => { const back = v.bit + v.ext; pic.replaceChildren(); if (Art()) pic.append(Art().tool({ shape: [{ from: [0, 0, 0], to: [0, 0, v.bit], dia: v.bit_dia }, ...(v.ext ? [{ from: [0, 0, v.bit], to: [0, 0, back], dia: v.ext_dia }] : []), { from: [0, 0, back], to: [0, 0, back + 168], dia: 54 }, { from: [0, 0, back + 114], to: [118, 0, back + 114], dia: 36 }, { from: [138, 0, back + 73], to: [138, 0, back + 155], dia: 40 }] }, 300, 96)); };
      const field = (k, name, unit) => { const l = el('label', '', name); const i = el('input', 'in'); if (unit) Object.assign(i, { type: 'number', min: 0, step: 'any', inputMode: 'decimal' }); i.value = v[k]; i.oninput = () => { v[k] = unit ? Math.max(0, +i.value || 0) : i.value; show1(); }; const w = el('span'); w.append(i, unit ? el('em', '', unit) : ''); l.append(w); f.append(l); };
      field('label', 'Name'); field('bit', 'Bit sticks out', 'mm'); field('bit_dia', 'Bit thickness', 'mm'); field('ext', 'Extender length (0 for none)', 'mm'); field('ext_dia', 'Extender thickness', 'mm'); show1();
      f.append(pic, btn('Save and use it first', () => { if (window.__VERIMENT_SNAPSHOT__) return void bridge.toast('This page can’t measure a new tool. The real workbench can.'); saveKit({ tool: { ...v } }); }, 'bt pri')); return f;
    }

    /** The tools for this step, or for the one screw that was picked. The ones that work come first. */
    function toolPicker(q) {
      const a = S.asm; const list = turned(q).filter((x) => !S.screw || x.body === S.screw); if (!list.length) return null; const box = el('div', 'mdBox'); const use = new Map(); for (const x of list) if (x.tool) use.set(x.tool, (use.get(x.tool) || 0) + 1);
      const kinds = new Set(list.map((x) => (x.kind === 'nut' ? 'nut' : 'screw'))); const rows = a.order.filter((id) => list.some((x) => id in x.ways || id in x.no)).map((id) => ({ id, t: a.gear[id], n: list.filter((x) => id in x.ways).length, of: kinds.size > 1 ? list.filter((x) => (x.kind === 'nut') === (a.gear[id].kind === 'nut')).length : list.length }));
      const pick = (id) => { for (const x of list) if (id in x.ways) { x.tool = id; x.turn = x.ways[id]; x.late = false; } drawBuild(); if (B3) { B3.again(); B3.step(S.step, true); } if (!a.draft && !S.screw && !window.__VERIMENT_SNAPSHOT__) bridge.api('/assembly', { what: 'step', id: q.id, tool: id }).catch((e) => bridge.toast(e.message)); };
      const row = ({ id, t, n, of }) => { const b = btn('', () => n && pick(id), `mdKit${use.has(id) ? ' on' : ''}${n ? '' : ' no'}`); const why = [...new Set(list.flatMap((x) => x.no[id] || []))].sort((x, y) => (x === 'torque') - (y === 'torque')); const w = el('div'); w.append(el('b', '', t.label), el('div', 'mdNote', n === of ? (of > 1 ? `Fits all ${n}` : 'Fits') : n ? `Fits ${n} of ${of}` : why[0] === 'torque' ? 'Too weak' : `Blocked${why[0] ? ` by ${partName(why[0])}` : ''}`)); b.append(icon(t), w, el('span', 'mdStar on', likes(id) ? '★' : '')); b.title = [t.note, t.cost].filter(Boolean).join(' '); return b; };
      const fit = rows.filter((r) => r.n && have(r.id)).sort((x, y) => use.has(y.id) - use.has(x.id) || likes(y.id) - likes(x.id) || y.n - x.n); const buy = rows.filter((r) => r.n && !have(r.id)).sort((x, y) => y.n - x.n); const no = rows.filter((r) => !r.n && have(r.id));
      box.append(el('h2', '', 'Tools that work here')); const stuck = list.filter((x) => !x.tool && !x.held); const held = list.filter((x) => !x.tool && x.held).length;
      if (held) box.append(el('div', 'mdNote', `${plural(held, 'nut')} held by a pocket, so no tool is needed.`)); if (stuck.length) box.append(el('div', 'dmBad', stuck.some((x) => Object.keys(x.ways).length) ? `None of your tools reaches ${plural(stuck.length, 'screw')}.` : `No tool reaches ${plural(stuck.length, 'screw')}.`));
      box.append(...fit.slice(0, 5).map(row)); const cur = fit[0]; if (cur && use.has(cur.id) && !likes(cur.id) && a.style !== 'robot') box.append(btn('Use this wherever it fits', () => prefer(cur.id, true), 'bt gh'));
      if (list.some((x) => x.late)) box.append(el('div', 'dmWarn', 'There is room to finish these screws, but not to start them with this tool. Start them by hand.'));
      const fold = (t, l) => { if (!l.length) return; const b = el('div'); b.append(...l.map(row)); box.append(folded(t, b)); }; fold(`${fit.length - 5} more of yours`, fit.slice(5)); fold('Would work, but you don’t have it', buy); fold('Doesn’t fit here', no); return box;
    }

    /** Every fastener in the step, drawn to size, with what it goes through and into. */
    function fasteners(q) {
      if (!q.screws.length || !Art()) return null; const A = Art(); const groups = new Map(); const unitOf = (b) => { const p = S.parts.find((x) => x.bodies.includes(b)); return p ? p.name : b; };
      for (const x of q.screws) { const h = (x.holds || []).map(unitOf); const k = [A.named(x), ...h].join('|'); if (!groups.has(k)) groups.set(k, { x, h: [...new Set(h)], all: [], raw: x.holds || [] }); const g = groups.get(k); g.all.push(x.body); for (const b of x.holds || []) if (!g.raw.includes(b)) g.raw.push(b); }
      const paint = new Map(((bridge.data() || {}).bodies || []).filter((b) => b.color_rgb).map((b) => [b.name, `rgb(${b.color_rgb.map((c) => Math.round(c * 255)).join(' ')})`]));
      const box = el('div', 'mdBox'); box.append(el('h2', '', 'Fasteners')); const spot1 = (l) => { lightStep(); const on1 = isLight() ? LIGHT.show : PICKED; for (const b of l) marks.set(b, on1); repaint(); };
      for (const g of groups.values()) {
        const f = el('div', 'mdFast'); const top = btn('', () => { S.screw = S.screw === g.x.body ? '' : g.x.body; spot1([...g.all, ...g.raw]); }, 'mdFastTop'); const w = el('div'); w.append(el('b', '', `${g.all.length} × ${A.named(g.x)}`)); const say = [g.x.bit, g.x.torque ? `${g.x.torque} N·m` : '', { metal: 'into tapped metal', insert: 'into a brass insert', plastic: 'cuts its own thread' }[g.x.kind === 'screw' ? q.thread : ''] || ''].filter(Boolean).join(', '); if (say) w.append(el('div', 'mdNote', say)); top.append(w, A.fastener(g.x)); f.append(top);
        if (g.h.length) { const p = el('div', 'mdThru'); g.h.forEach((n, i) => { const last = i === g.h.length - 1; const bs = (S.parts.find((z) => z.name === n) || { bodies: [n] }).bodies; const c = btn('', () => spot1(bs), ''); const sw = el('i', 'mdSw'); sw.style.background = bs.map((z) => paint.get(z)).find(Boolean) || 'var(--ink3)'; c.append(sw, el('span', '', partName(n))); if (i) p.append(document.createTextNode(' ')); p.append(el('em', '', g.h.length === 1 ? 'in' : last ? 'into' : i ? 'and' : 'through'), document.createTextNode(' '), c); }); f.append(p); }
        box.append(f);
      }
      return box;
    }
    function planStep() {
      const a = S.asm; const q = a.steps[S.step]; const box = el('div', 'mdBox'); const done = !!donePlan()[q.id];
      const at1 = el('div', 'mdStepAt'); at1.append(el('div', 'mdNote', `Step ${S.step + 1} of ${a.steps.length}${q.stage ? `, ${q.stage}` : ''}${q.bench ? '. Built on the bench, on its own' : ''}`), btn('Overview', toOverview));
      box.append(at1, el('h1', '', q.title), el('div', 'mdNote', `Roughly ${span(stepSecs(q)).replace('about ', '')}`));
      for (const x of (q.issues1 || a.issues.filter((y) => y.step === q.id)).filter((y) => y.level !== 'note')) box.append(el('div', x.level === 'fail' ? 'dmBad' : 'dmWarn', x.text), tell('build', q.id, q.title, x.text, x.bodies));
      if (q.note) { const n = el('div', '', q.note); n.style.marginTop = '10px'; box.append(n); } if (q.why) box.append(el('div', 'mdNote', `Why now: ${q.why}`));
      const side1 = (v) => { const k = v.map(Math.abs); const m = k.indexOf(Math.max(...k)); return k[m] < 0.98 ? 'at an angle' : [['from the left', 'from the right'], ['from the front', 'from the back'], ['from below', 'from above']][m][v[m] > 0 ? 1 : 0]; };
      const list = (q.each || []).length ? q.each.map((e) => [partName(e.unit), e.path.length ? `${side1(e.path[e.path.length - 1])}, then round a corner` : side1(e.from)]) : q.units.map((u) => [partName(u), q.bodies.length && S.step ? (q.by.length ? (q.wide > 6 ? 'no straight way in' : 'a tight fit') : q.path ? `${side1(q.path[q.path.length - 1])}, then round a corner` : side1(q.from_)) : '']);
      if (list.length) { const l = el('div', 'mdLinks'); for (const [n, w] of list) { const b = el('div', 'mdTool'); b.style.cursor = 'default'; b.append(el('span', '', n), el('span', '', w)); l.append(b); } l.style.marginTop = '12px'; box.append(l); }
      for (const d of q.do) { const f = el('div', 'mdFind'); f.append(el('b', '', `${({ crimp: 'Crimp', solder: 'Solder', plug: 'Plug in', glue: 'Glue', insert: 'Press in inserts', tap: 'Tap holes', test: 'Test', note: 'Note' }[d.what] || d.what || 'Work')}${d.harness ? ` ${d.harness}` : ''}`)); if (d.note) f.append(el('div', 'mdNote', d.note)); box.append(f); }
      body.append(box); const fa = fasteners(q); if (fa) body.append(fa); const t = toolPicker(q); if (t) body.append(t);
      if (q.wires.length) {
        const w = el('div', 'mdBox'); w.append(el('h2', '', 'Wires')); const here = new Set(q.bodies); { const at = new Map(); for (const x of a.steps.slice(0, S.step)) { for (const b of x.bodies) at.set(b, x.bench); for (const j of x.joins) for (const [b, h] of at) if (h === j) at.set(b, x.bench); } for (const [b, h] of at) if (h === q.bench) here.add(b); }
        const later = [...new Set(q.wires.flatMap((h) => h.round || []))].filter((b) => !here.has(b));
        if (later.length) {
          const names = new Map(); for (const b of later) { const n = called(b); names.set(n, [...(names.get(n) || []), b]); }
          w.append(el('div', 'mdNote', B3 && !B3.around ? 'These wires go around parts that join later.' : 'The see-through parts join later. The wires go around them.'));
          const c = el('div', 'mdThru'); for (const [n, bs] of [...names].slice(0, 3)) { if (c.childNodes.length) c.append(document.createTextNode(' ')); c.append(btn(n, () => { lightStep(); for (const b of bs) marks.set(b, isLight() ? LIGHT.show : PICKED); repaint(); }, '')); } if (names.size > 3) c.append(document.createTextNode(' '), el('span', 'mdNote', `and ${names.size - 3} more`)); w.append(c);
          if (B3) w.append(btn(B3.around ? 'Hide them' : 'Show them', () => { B3.around = !B3.around; B3.step(S.step, false); lightStep(); drawBuild(); }, 'bt gh'));
        } for (const h of q.wires) { const f = el('div', 'mdFind'); f.append(el('b', '', h.id)); const ol = el('ol'); ol.style.cssText = 'margin:6px 0 0;padding-left:20px'; for (const o of h.order) ol.append(el('li', '', o)); if (h.order.length) f.append(ol); for (const x of h.issues) f.append(el('div', 'mdNote', x.text)); f.append(btn('Pins and plugs', () => { S.openItem = h.id; go('wiring'); toSheet(h.id); if (D) D.pick('link', h.id); pickIn('link', h.id); }, 'bt gh')); w.append(f); } body.append(w); }
      const foot = el('div', 'mdBox'); if (q.robot || q.robot_ok) foot.append(el('div', 'mdNote', q.robot_ok ? 'A robot could do this step. That is an estimate from reach, size and flat faces.' : `Not for a robot: ${q.robot || (q.wires.length ? 'wires bend' : q.do.length ? 'it includes handwork' : 'its tools don\'t reach every screw')}.`));
      const acts = el('div', 'mdBtns');
      const doneBtn = btn(done ? 'Not done yet' : S.step < a.steps.length - 1 ? 'Done, next step' : 'Done', async () => {
        doneBtn.disabled = true;
        let saved = false;
        try { S.progress = (await bridge.api('/progress', { guide: 'assembly.yaml', step: q.id, done: !done })).progress; saved = true; }
        catch (_) { bridge.toast('That was not saved. Is the workbench still running?'); doneBtn.disabled = false; return; }
        if (saved && !done && S.step < a.steps.length - 1) { S.screw = ''; toStep(S.step + 1); } else { drawTree(); drawBuild(); }
      }, 'bt pri');
      acts.append(doneBtn);
      if (!a.draft) { const move = (d) => { const o = a.steps.map((x) => x.id); const k = S.step + d; [o[S.step], o[k]] = [o[k], o[S.step]]; savePlan({ what: 'order', order: o }); }; if (S.step) acts.append(btn('Do it earlier', () => move(-1))); if (S.step < a.steps.length - 1) acts.append(btn('Do it later', () => move(1))); }
      foot.append(acts); body.append(foot);
    }
    function drawBuild() {
      const a = S.asm; const on1 = !!(a && a.steps && a.steps.length && !S.guideOn);
      shell.classList.toggle('building', on1); shell.classList.toggle('stepPlay', on1 && S.step >= 0); treeB.textContent = on1 ? 'Steps' : 'Parts';
      if (!a && !S.guideOn) { const w1 = el('div', 'mdBox'); w1.append(waiting('plan', S.asmWait ? 'Measuring where tools fit' : 'Reading the build plan')); body.replaceChildren(w1); if (!S.asmWait) loadPlan(); return Promise.resolve(); }
      if (!on1) { if (B3) B3.close(); return drawGuide(); }
      body.replaceChildren(); if (S.step < 0) planOverview(); else planStep(); return Promise.resolve();
    }

    async function drawGuide() {
      const mine = ++turn;
      const guides = bridge.markdown();
      const steps = bridge.replay();
      body.replaceChildren();
      const top = el('div', 'mdBox');
      if (S.asm && S.asm.steps && S.asm.steps.length) { const b1 = el('div', 'mdBtns'); b1.append(btn('Back to the 3D steps', () => { S.guideOn = false; drawTree(); drawBuild(); play(S.step); })); top.append(b1); } else if (S.asm && S.asm.error) top.append(el('div', 'mdNote', S.asm.error));
      body.append(top);
      const full = bridge.canvases().map((c, i) => [c, i]).filter(([c]) => c.kind === 'build');
      const extra = el('div', 'mdBtns');
      extra.append(...full.map(([c, i]) => btn(c.label, () => bridge.openCanvas(i))));
      const tall = btn('', () => { shell.classList.toggle('tall'); label(); }, 'bt mdTallB');
      const label = () => { tall.textContent = shell.classList.contains('tall') ? 'Show 3D' : 'Hide 3D'; };
      label();
      if (matchMedia('(max-width:860px)').matches) extra.append(tall);
      if (!guides.length) {
        top.append(el('h2', '', 'Build'), extra);
        if (!steps.length) return void top.append(el('div', 'mdNote', 'No build guide yet. Ask the AI to write one as a Markdown file in docs, with "build_guide" in its name.'));
        for (const [i, s] of steps.entries()) {
          const it = el('button', 'mdItem');
          it.append(el('b', '', `${i + 1}. ${s.title}`), el('div', 'mdNote', [s.instruction, s.tool && `Tool: ${s.tool}`].filter(Boolean).join(' ')));
          it.onclick = () => bridge.step(s.step_index != null ? s.step_index : i);
          body.append(it);
        }
        return;
      }
      const MD = await bridge.markdownLib();
      if (mine !== turn || !MD) return;
      nameIndex();
      const g = guides[S.guide] || guides[0];
      const list = pages(g.content);
      if (!list.length) {
        top.append(el('h2', '', g.label || 'Build guide'), el('div', 'mdNote', 'This guide has no content yet.'), extra);
        return;
      }
      S.page = Math.max(0, Math.min(S.page, list.length - 1));
      const p = list[S.page];
      const done = S.progress[g.rel_path] || {};

      if (guides.length > 1) {
        const pickG = el('select', 'in'); pickG.setAttribute('aria-label', 'Guide');
        guides.forEach((x, i) => pickG.append(new Option(x.label, i, false, i === S.guide)));
        pickG.onchange = () => { S.guide = +pickG.value; S.page = 0; show(null); drawGuide(); };
        pickG.style.marginBottom = '6px';
        top.append(pickG);
      }
      const nav = el('div', 'mdNav');
      const to = (i) => { S.page = i; show(null); drawGuide().then(() => { body.scrollTop = 0; }); };
      const back = btn('‹', () => to(S.page - 1)); back.disabled = !S.page; back.setAttribute('aria-label', 'Previous page');
      const next = btn('›', () => to(S.page + 1)); next.disabled = S.page >= list.length - 1; next.setAttribute('aria-label', 'Next page');
      const sel = el('select', 'in'); sel.setAttribute('aria-label', 'Section');
      list.forEach((x, i) => sel.append(new Option(x.title, i, false, i === S.page)));
      sel.onchange = () => to(+sel.value);
      nav.append(back, sel, next);
      top.append(nav);

      const page = el('div', 'mdGuide');
      page.innerHTML = MD.render(p.text, (s) => bridge.guideImage(g, s)); // the renderer escapes the guide's own text
      for (const im of page.querySelectorAll('img')) im.onclick = () => window.open(im.src, '_blank', 'noopener');
      const seen = {};
      const items = [...page.children].filter((n) => n.tagName === 'OL').flatMap((ol) => { ol.classList.add('mdSteps'); return [...ol.children].map((li, i) => [li, (ol.start || 1) + i]); });
      const bar = el('div', 'mdBar'); const fill = el('i'); bar.append(fill);
      const count = el('div', 'mdNote');
      const ids = [];
      const marks2 = [];
      /** One step at a time: the rest shrink, and this step's parts light up. */
      const focus = (i, quiet) => {
        items.forEach(([n], k) => n.classList.toggle('cur', k === i));
        if (quiet || !items[i]) return;
        const bs = mentioned(marks2[i].text);
        show(bs.length ? bs : null, 'show');
        items[i][0].scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth' });
      };
      const tally = () => { const k = ids.filter((x) => (S.progress[g.rel_path] || {})[x]).length; count.textContent = `${k} of ${plural(ids.length, 'step')} done in this section`; fill.style.width = `${ids.length ? (100 * k) / ids.length : 0}%`; };
      for (const [n0, [li, num]] of items.entries()) {
        const text = li.textContent;
        marks2.push({ text });
        let id = `s${hash(`${p.title}|${text}`)}`; // edited steps need doing again, moved ones don't
        seen[id] = (seen[id] || 0) + 1;
        if (seen[id] > 1) id += `-${seen[id]}`;
        ids.push(id);
        const bodies = mentioned(text);
        li.classList.add('mdStep');
        li.classList.toggle('done', !!done[id]);
        const head = el('div', 'mdStepTop');
        const lab = el('label');
        const box = el('input'); box.type = 'checkbox'; box.checked = !!done[id];
        lab.append(box, `Step ${num}`);
        box.onchange = async () => {
          ticks++;
          let ok = false;
          try { S.progress = (await bridge.api('/progress', { guide: g.rel_path, step: id, done: box.checked })).progress; ok = true; } catch (_) { box.checked = !box.checked; bridge.toast('That was not saved. Is the workbench still running?'); }
          li.classList.toggle('done', box.checked); tally();
          return ok;
        };
        head.append(lab);
        if (bodies.length) head.append(el('span', 'mdNote', plural(bodies.length, 'part')));
        li.onclick = (e) => { if (!li.classList.contains('cur') && !e.target.closest('input,a')) focus(n0); };
        li.prepend(head);
        const cards = harnessCards(text);
        if (cards.length) li.append(el('h4', '', cards.length === 1 ? 'Harness for this step' : 'Harnesses for this step'), ...cards);
        const end = el('div', 'mdBtns mdFind'); end.style.cssText = 'background:none;padding:0;margin-top:12px';
        const last = n0 === items.length - 1;
        const stepBtn = btn(last ? 'Done' : 'Done, next step', async () => {
          let ok = true;
          if (!box.checked) { stepBtn.disabled = true; box.checked = true; ok = await box.onchange(); stepBtn.disabled = false; }
          if (ok && !last) focus(n0 + 1);
        }, 'bt pri');
        end.append(stepBtn, ...(bodies.length ? [btn('Show the parts', () => { shell.classList.remove('tall'); label(); show(bodies, 'show'); })] : []));
        li.append(end);
      }
      if (ids.length) { top.append(bar, count); tally(); const next1 = ids.findIndex((x) => !done[x]); focus(next1 < 0 ? 0 : next1, true); }
      top.append(extra);
      const hs = (S.wiring || {}).harnesses || [];
      const loose = hs.filter((h) => !whole(g.content, h.id));
      if (loose.length) {
        const d = el('details', 'mdNote');
        d.append(el('summary', '', loose.length === hs.length ? 'No step names a harness by its ID' : `${plural(loose.length, 'harness', 'harnesses')} not named in this guide`),
          el('div', '', `${loose.map((h) => h.id).join(', ')}. A step that names a harness by its ID shows its length, both ends and its route.`));
        top.append(d);
      }
      if (p.above) page.prepend(el('div', 'mdNote', p.above));
      if (S.page < list.length - 1) { const n = el('div', 'mdBtns'); n.append(btn(`Next: ${list[S.page + 1].title}`, () => to(S.page + 1), 'bt pri')); page.append(n); }
      body.append(page);
    }

    // --- Sharing between computers ---------------------------------------------

    const lockOn = (path) => (path && S.sync && S.sync.shared && S.sync.locks.find((k) => k.path.toLowerCase() === path.toLowerCase())) || null;
    const redraw = () => { drawTree(); if (S.mode === 'changes') drawChanges(); else if (S.mode === 'design') card(); };

    function count() {
      const n = S.sync && S.sync.shared ? S.sync.update.files.length : 0;
      const b = (nav.querySelector('[data-mode="changes"]') || sub.querySelector('[data-mode="changes"]'));
      let c = b && b.querySelector('.mdCount');
      if (!b) return;
      if (!c) { c = el('span', 'mdCount'); b.append(c); }
      c.textContent = n || '';
      b.title = n ? `An update with ${plural(n, 'file')} is ready` : '';
    }

    /** Ask the server who has what. It asks the shared copy by itself about once a minute. */
    async function sync() {
      const pid = bridge.pid();
      if (!pid) return;
      let s;
      try { s = await bridge.api('/sync'); } catch (_) { return; }
      if (pid !== bridge.pid()) return;
      const plain = (x) => JSON.stringify(x && { ...x, checked: 0 });
      const same = plain(s) === plain(S.sync);
      const had = S.sync && S.sync.shared ? S.sync.update.files.length : 0;
      S.sync = s;
      count();
      if (s.shared && !had && s.update.files.length) bridge.toast('An update is ready. See Changes.');
      if (!same && !side.contains(document.activeElement)) redraw();
    }

    /** A bar that says how long is left. `key` is the one in env_core/waits.py. */
    const waiting = (key, text) => (window.VMWait ? window.VMWait.bar(key, text) : el('div', 'mdNote mdWait', text));

    /** One action at a time. `key` says which row shows the progress. */
    async function share(what, paths, key, text) {
      if (S.working) return;
      const pid = bridge.pid();
      Object.assign(S, { working: key, workText: text, failed: null, sure: '' });
      redraw();
      try {
        const r = await waitJob((await bridge.api('/sync', { what, paths, note: S.notes[key] || '' })).job);
        delete S.notes[key];
        S.failed = r && r.warnings.length ? { key: 'all', text: r.warnings.join('. ') } : null;
        bridge.toast({ check_out: 'Checked out', take_over: 'Checked out', release: 'No longer checked out', check_in: 'Checked in', update: 'Updated', refresh_links: 'Assembly refreshed', fix_links: 'Links fixed', slim: 'Ready to commit', release_rev: 'Released', revise: 'Ready to change', combine: 'Combined' }[what]);
      } catch (e) { if (pid === bridge.pid()) S.failed = { key, text: e.message }; }
      const fresh = S.mode === 'changes' && pid === bridge.pid() ? await bridge.api('/changes').catch(() => null) : null; // or the old list would flash up again
      S.working = '';
      if (pid !== bridge.pid()) return;
      if (fresh) S.changes = fresh;
      await sync();
      redraw();
      if (S.mode === 'changes') load(true);
      if (!S.failed || S.failed.key === 'all') if (/update|check_in|refresh_links|fix_links|combine/.test(what)) bridge.reload().then(() => load(true)); // drawing the model can take a minute, so nothing waits for it
    }

    function say(box, key) {
      if (S.working === key) box.append(waiting('job:*', S.workText.replace(/…$/, '')));
      else if (S.failed && S.failed.key === key) box.append(el('div', 'dmBad', S.failed.text));
      if (S.working) box.querySelectorAll('button,input').forEach((n) => { n.disabled = true; });
      return box;
    }

    /** Who has this file, and what you can do about it. */
    function checkOut(path) {
      const k = lockOn(path);
      const box = el('div');
      const row = el('div', 'mdBtns');
      if (!k) {
        box.append(el('div', 'mdNote', S.sync.loose.includes(path) ? 'Changed on this computer, but not checked out.' : 'Nobody has this part checked out.'));
        row.append(btn('Check out', () => share('check_out', [path], path, 'Checking out…')));
      } else if (k.mine) {
        box.append(el('div', 'mdNote', `You have it checked out${k.changed ? '' : '. Nothing has changed yet'}.`));
        if (k.changed) {
          const n = el('input', 'in'); n.placeholder = 'What changed (optional)'; n.value = S.notes[path] || ''; n.oninput = () => { S.notes[path] = n.value; };
          n.setAttribute('aria-label', 'What changed');
          if (k.together.length) box.append(el('div', 'mdNote', `Goes together with ${k.together.map(file).join(', ')}, because they share an assembly.`));
          box.append(n);
          row.append(btn('Check in', () => share('check_in', [path], path, 'Sending to the shared copy…'), 'bt pri'));
        }
        row.append(btn('Undo check-out', () => share('release', [path], path, 'Giving it up…')));
        if (k.changed) box.append(el('div', 'mdNote', `Check in commits and pushes to ${S.sync.branch}. Undo check-out keeps your change on this computer only.`));
      } else {
        box.append(el('div', 'mdNote', `${k.who} has it checked out on ${k.computer} since ${new Date(k.since).toLocaleString()}${k.note ? `: ${k.note}` : ''}.`));
        if (S.sure === path) {
          box.append(el('div', 'dmWarn', `${k.who} won't be able to send their changes to this file. Ask them first.`));
          row.append(btn('Take it over', () => share('take_over', [path], path, 'Taking it over…')), btn('Cancel', () => { S.sure = ''; redraw(); }));
        } else row.append(btn('Take over…', () => { S.sure = path; redraw(); }));
      }
      box.append(row);
      return say(box, path);
    }

    function sharing(line) {
      const s = S.sync;
      if (!s) return [];
      if (!s.shared) { const b = el('div', 'mdBox'); b.append(el('h2', '', 'Not shared'), el('div', 'mdNote', s.why)); return [b]; }
      const out = [];
      const u = s.update;
      if (u.files.length || u.why) {
        const b = el('div', 'mdBox');
        const who = [...new Set(u.commits.map((c) => c.who))];
        b.append(el('h2', '', u.files.length ? `Update from ${who.slice(0, 3).join(', ') || 'the shared copy'}` : 'Update'));
        for (const c of u.commits.slice(0, 5)) b.append(el('div', '', c.title));
        b.append(...u.files.slice(0, 12).map((f) => line(f, u.blocked.includes(f) ? 'Changed here too' : '')));
        if (u.files.length > 12) b.append(el('div', 'mdNote', `and ${u.files.length - 12} more`));
        if (u.why) b.append(el('div', 'dmBad', u.why));
        else if (u.blocked.length) { b.append(el('div', 'dmWarn', `${u.blocked.map(file).join(', ')} changed both here and there.`)); if (u.blocked.every((x) => /\.sc$/i.test(x))) { const g = el('div', 'mdBtns'); g.append(btn('Combine both', () => share('combine', [u.blocked.length === 1 ? u.blocked[0] : ''], 'update', 'Putting both changes in one part…'), 'bt pri')); b.append(g, el('div', 'mdNote', 'This works when you changed different things. If not, it says what clashes and changes nothing.')); } else b.append(el('div', 'mdNote', 'Choose which version to keep. The connected AI can help.')); }
        else { const g = el('div', 'mdBtns'); g.append(btn('Get update', () => share('update', [], 'update', 'Getting the files…'), 'bt pri')); b.append(g); }
        out.push(say(b, 'update'));
      }
      const b = el('div', 'mdBox');
      b.append(el('h2', '', 'Checked out'));
      const all = [...s.locks].sort((x, y) => y.mine - x.mine);
      for (const path of [...all.map((k) => k.path), ...s.loose]) { const n = el('div', 'mdFind'); n.append(el('b', '', file(path)), checkOut(path)); b.append(n); }
      if (!all.length && !s.loose.length) b.append(el('div', 'mdNote', 'Nobody has anything checked out. Click a part in Design to check it out.'));
      b.append(el('div', s.error ? 'dmWarn' : 'mdNote', s.error || (s.checked ? `Checked ${new Date(s.checked * 1000).toLocaleTimeString()}` : 'Asking the shared copy…')));
      out.push(say(b, 'all'));
      return out;
    }

    function oldLinks(list) {
      return (list || []).filter((a) => a.parts.length || a.state === 'error').map((a) => {
        const b = el('div', 'mdBox');
        b.append(el('h2', '', a.state === 'error' ? `Could not check ${file(a.path)}` : `${file(a.path)} holds older parts`));
        if (a.state === 'error') { b.append(el('div', 'mdNote', a.error)); return b; }
        b.append(el('div', 'mdNote', `${plural(a.parts.length, 'part file')} changed after the assembly last took ${a.parts.length === 1 ? 'it' : 'them'} in, so the 3D view shows the older shape:`));
        b.append(...a.parts.map((p) => { const bs = S.parts.filter((x) => x.part_file === p).flatMap((x) => x.bodies); const n = el(bs.length ? 'button' : 'div', 'mdFind', file(p)); if (bs.length) n.onclick = () => show(bs, 'show'); return n; }));
        const g = el('div', 'mdBtns');
        g.append(btn('Refresh the assembly', () => share('refresh_links', [a.path], a.path, 'Putting the current parts in. This can take a minute…')));
        b.append(g, el('div', 'mdNote', 'A backup of the assembly is kept. Close it in SolidCraft first.'));
        return say(b, a.path);
      });
    }

    // --- Changes ---------------------------------------------------------------

    async function waitJob(job) {
      const pid = bridge.pid();
      for (;;) {
        await new Promise((ok) => setTimeout(ok, 500));
        if (bridge.pid() !== pid) throw new Error('The project was switched');
        const j = await bridge.api(`/edit/${job}`);
        if (j.state === 'done') return j.result;
        if (j.state === 'error') throw new Error(j.error);
      }
    }

    let volT = 0;
    /** What this branch did to the machine: results first, then parts, harnesses and build steps. */
    function story(q, line) {
      const out = []; const box = el('div', 'mdBox'); box.append(el('h1', '', q.said.length === 1 ? q.said[0] : 'What changed'), el('div', 'mdNote', `Compared with ${q.from}`)); if (q.said.length > 1) { const u = el('ul', 'mdSaid'); for (const t of q.said) u.append(el('li', '', t)); box.append(u); }
      const n = el('div', 'mdThen'); const row = (name, a, z, good) => { const d = el('div'); d.append(el('span', '', name), el('b', '', a), el('i', '', '→'), el('b', good == null ? '' : good ? 'ok' : 'bad', z)); n.append(d); };
      const [ra, rz] = (q.build || { results: [] }).results; if (ra && rz) { row('Screws a tool reaches', `${ra.reached} of ${ra.screws}`, `${rz.reached} of ${rz.screws}`, rz.screws - rz.reached <= ra.screws - ra.reached); row('Build problems', ra.fail, rz.fail, rz.fail <= ra.fail); }
      const hb = q.wiring.filter((h) => h.bad); if (hb.length) { const s1 = hb.reduce((t, h) => t + h.bad[0], 0); const s2 = hb.reduce((t, h) => t + h.bad[1], 0); if (s1 || s2) row('Wiring problems', s1, s2, s2 <= s1); } if (n.childNodes.length) box.append(n); out.push(box);
      if (q.parts.length) { const b = el('div', 'mdBox'); b.append(el('h2', '', plural(q.parts.length, 'CAD file')), ...q.parts.map((p) => { const v = p.volume; const d = v ? v[1] - v[0] : 0; return line(p.path, [{ new: 'New', gone: 'Removed', changed: 'Changed' }[p.state], v ? (Math.abs(d) < 1 ? 'same volume' : `${Math.abs(d / 1000).toFixed(1)} cm³ ${d < 0 ? 'less' : 'more'} material`) : ''].filter(Boolean).join(', ')); })); out.push(b); }
      if (q.wiring.length) { const filled = (h) => h.state === 'changed' && h.what.length && h.what.every((w) => w[1] === 'not given'); /* only written down now, not a different wire */ const card1 = (h) => { const f = btn('', () => { S.openItem = h.id; go('wiring'); toSheet(h.id); if (D) D.pick('link', h.id); pickIn('link', h.id); }, 'mdFind'); f.append(el('b', '', h.id)); if (h.state !== 'changed') f.append(el('div', 'mdNote', h.state === 'new' ? 'New' : 'Removed')); for (const [k, x, y] of h.what) { const d = el('div', 'mdWas'); d.append(el('span', '', `${k}: `), el('s', '', x), document.createTextNode(` ${y}`)); f.append(d); } return f; }; const b = el('div', 'mdBox'); const real = q.wiring.filter((h) => !filled(h)); const noted = q.wiring.filter(filled); if (real.length) b.append(el('h2', '', plural(real.length, 'harness', 'harnesses')), ...real.map(card1)); if (noted.length) { const l = el('div'); l.append(...noted.map(card1)); b.append(folded(`${plural(noted.length, 'harness', 'harnesses')} with details filled in`, l)); } out.push(b); }
      if (q.build && (q.build.steps.length || q.build.new)) { const b = el('div', 'mdBox'); b.append(el('h2', '', q.build.new ? 'A build plan was added' : plural(q.build.steps.length, 'build step'))); for (const x of q.build.steps) { const go2 = () => { const k = S.asm && S.asm.steps ? S.asm.steps.findIndex((z) => z.id === x.id) : -1; go('build'); if (k >= 0) toStep(k); else S.wantStep = x.id; }; const f = x.state === 'gone' ? el('div', 'mdFind') : btn('', go2, 'mdFind'); f.append(el('b', '', x.title), el('div', 'mdNote', { new: 'New step', gone: 'Removed', moved: 'Moved to another place in the order', changed: 'Changed' }[x.state])); b.append(f); } out.push(b); }
      if (q.others) out.push(el('div', 'mdBox mdNote', `${plural(q.others, 'other file')} changed too, such as documents and scripts.`));
      return out;
    }

    // --- Versions: the tree of commits, and what each did to the CAD ----------------------------

    const LANE = ['#2c6fd6', '#d9822b', '#8447c9', '#1f9d8b', '#c2417c', '#7a8794']; let askT = 0;
    /** Lay one version over another. `peek` shows it only if it is already drawn. */
    async function compareCad(a, b, id, peek, only1) {
      const pid = bridge.pid();
      clearTimeout(askT); if (!peek) { S.cmp = { a, b, id, only1, state: 'working' }; if (DF) DF.close(); cmpBar(); drawChanges(); }
      const mine = () => pid === bridge.pid() && S.mode === 'changes' && (peek ? !S.cmp && S.openItem === id : !!S.cmp && S.cmp.a === a && S.cmp.b === b && S.cmp.only1 === only1);
      let waits = 0;
      const ask = async () => {
        if (!mine()) return;
        const model = encodeURIComponent((bridge.scenes().find(isModel) || {}).scene_id || ''); let d;
        try { d = await bridge.api(`/cad_diff?model=${model}&a=${a}&b=${b}${peek ? '&peek=1' : ''}${only1 ? `&file=${encodeURIComponent(only1)}` : ''}`); } catch (e) { d = { error: e.message || 'That comparison didn’t load.' }; }
        if (!mine() || (peek && !d.rows)) return;
        if (peek && d.rows && !d.rows.length) { const cs = (S.tree && S.tree.commits) || []; const n = cs.slice(cs.findIndex((x) => x.id === id) + 1).find((x) => x.cad && x.cad.length && x.from.length); if (n) { S.openItem = n.id; drawChanges(); compareCad(n.from[0], n.id, n.id, true); return; } } /* a version that moved no shapes is a dull thing to open on */
        if (d.working) { askT = setTimeout(ask, 2500); return; }
        if (d.rows && DF) {
          const v = bridge.vp();
          if (!isModel(bridge.scene() || {}) || !v || !v._bodyRecords || !v._bodyRecords.length) {
            if (++waits <= 15) { askT = setTimeout(ask, 800); return; }
            d = { error: 'No 3D model is loaded to compare.' };
          } else {
            hook(); show(null); try { await DF.open(d); if (d.alone && d.rows.length) DF.one(0); } catch (e) { d = { error: 'This browser couldn’t draw the comparison.' }; } if (!mine()) { DF.close(); return; }
          }
        }
        S.cmp = { a, b, id, only1, state: d.rows ? 'ready' : 'error', error: d.error, d }; drawChanges(); cmpBar();
      };
      ask();
    }
    function endCompare() { clearTimeout(askT); S.cmp = null; if (DF) DF.close(); cmpBar(); }
    const cmpEl = el('div'); cmpEl.id = 'mdCmp'; cmpEl.hidden = true; bridge.host.append(cmpEl);
    /** Before and after, on the 3D view. */
    function cmpBar() {
      const on = S.mode === 'changes' && S.cmp && S.cmp.state === 'ready' && DF && DF.data && S.cmp.d.rows.length; cmpEl.hidden = !on; shell.classList.toggle('comparing', !!on); if (!on) return;
      const slide = (left, right, value, run, name) => { const w = el('div', 'cmS'); const r = el('input'); Object.assign(r, { type: 'range', min: 0, max: 1, step: 0.01, value }); r.setAttribute('aria-label', name); r.oninput = () => run(+r.value); const L = el('button', 'cmL', left); L.onclick = () => { r.value = 0; run(0); }; const Z = el('button', 'cmL', right); Z.onclick = () => { r.value = 1; run(1); }; w.append(L, r, Z); return w; };
      const legend = el('div', 'cmK'); for (const [c, t] of [['#e0463a', 'Removed'], ['#27a567', 'Added']]) { const s = el('span', '', t); const i = el('i'); i.style.background = c; s.prepend(i); legend.append(s); }
      const x = btn('✕', () => { endCompare(); drawChanges(); }, 'cmX'); x.title = 'Stop comparing'; x.setAttribute('aria-label', 'Stop comparing');
      cmpEl.replaceChildren(legend, slide('Before', 'After', DF.mix, (v) => { DF.mix = v; }, 'Fade from the version before to the one after'), slide('Changes only', 'Whole model', DF.rest, (v) => { DF.rest = v; }, 'How visible the unchanged parts are'), x);
    }
    const volume = (r) => { if (r.state === 'moved') return `Moved ${r.by < 10 ? r.by : Math.round(r.by)} mm`; const [a, z] = r.volume || [0, 0]; const d = z - a; if (r.state === 'new') return `New, ${(z / 1000).toFixed(1)} cm³`; if (r.state === 'gone') return 'Removed'; const n = Math.abs(d); return n < 1 ? 'Reshaped, same volume' : `${n < 100 ? `${Math.round(n)} mm³` : `${(n / 1000).toFixed(1)} cm³`} ${d < 0 ? 'less' : 'more'}`; };
    function cadRows() {
      const box = el('div', 'mdCad'); const c = S.cmp;
      if (c.state === 'working') { box.append(waiting(`diff:${c.a}:${c.b}`, window.__VERIMENT_SNAPSHOT__ ? 'Loading that version' : 'Drawing that version')); return box; }
      if (c.state === 'error') { box.append(el('div', 'dmBad', c.error)); return box; }
      const rows = c.d.rows; if (c.only1) box.append(btn(`‹ The whole model`, () => compareCad(c.a, c.b, c.id), 'bt gh'), el('div', 'mdNote', file(c.only1))); if (!rows.length) { box.append(el('div', 'mdNote', 'The CAD looks the same in both.')); if (c.only1) return box; }
      const same = new Map(); rows.forEach((r, i) => { const k = `${r.name.replace(/ \(\d+\)$/, '').replace(/([_ ])\d+$/, '')}|${volume(r)}`; same.set(k, [...(same.get(k) || []), [r, i]]); });
      const all = [...same.values()]; const draw1 = (l) => { const [r, i] = l[0]; const b = btn('', () => { const on = DF && DF.picked === String(i); if (DF) DF.one(on ? null : i); drawChanges(); }, `mdRow1${DF && DF.picked === String(i) ? ' on' : ''}`); const dot = el('i', r.state); b.append(dot, el('span', '', nice(r.name, prefix) + (l.length > 1 ? ` and ${l.length - 1} like it` : '')), el('span', 'mdNote', volume(r))); return b; };
      box.append(...all.slice(0, 14).map(draw1)); if (all.length > 14) { const rest1 = el('div'); rest1.append(...all.slice(14).map(draw1)); box.append(folded(`${all.length - 14} more`, rest1)); }
      const inside = new Set(S.parts.map((p) => p.part_file)); const model1 = `${((bridge.scenes().find(isModel) || {}).label || '').replace(/^CAD: /, '')}.sc`; const commit = S.tree && S.tree.commits.find((x) => x.id === c.id); const others = c.only1 || c.b === 'now' || !commit ? [] : commit.cad.filter((f) => !inside.has(f) && file(f) !== model1).slice(0, 12);
      if (others.length && !window.__VERIMENT_SNAPSHOT__) { const l = el('div'); l.append(...others.map((f) => btn(file(f), () => compareCad(c.a, c.b, c.id, false, f), 'mdFind'))); box.append(folded(`${plural(others.length, 'file')} outside this model`, l)); }
      return box;
    }
    let treeRO = null;
    function treeBox() {
      if (treeRO) { treeRO.disconnect(); treeRO = null; }
      const t = S.tree; const box = el('div', 'mdBox mdTreeB'); box.append(el('h1', '', 'Versions')); if (!t || !t.commits.length) { box.append(el('div', 'mdNote', t ? 'Nothing is committed yet.' : 'Reading the history…')); return box; }
      const W = 16; const wide = Math.min(6, Math.max(...t.commits.map((c) => c.wide))); const x = (n) => 10 + Math.min(n, 5) * W; const NS = 'http://www.w3.org/2000/svg'; const s = (tag, at) => { const n = document.createElementNS(NS, tag); for (const k in at) n.setAttribute(k, at[k]); return n; };
      const list = el('div', 'mdVer'); list.style.setProperty('--g', `${x(wide - 1) + 12}px`); const row = new Map(); const at = new Map(t.commits.map((c, i) => [c.id, i]));
      const few = !S.treeAll && t.commits.length > 24 ? t.commits.slice(0, 24) : t.commits;
      if (t.dirty || (S.changes && S.changes.git && S.changes.git.files || []).some((f) => /\.sc$/i.test(f.path))) { const h = t.commits.find((c) => c.here) || t.commits[0]; const r = btn('', () => { S.openItem = 'now'; compareCad(h.id, 'now', 'now'); }, `mdV now${S.openItem === 'now' ? ' on' : ''}`); r.append(el('b', '', 'Not saved yet'), el('div', 'mdNote', 'CAD changes since the last commit')); list.append(r); if (S.openItem === 'now' && S.cmp) list.append(cadRows()); }
      few.forEach((c) => {
        const open = S.openItem === c.id; const cad = c.cad.length > 0 || (c.from.length > 1); const r = btn('', () => { if (S.openItem === c.id) { S.openItem = ''; endCompare(); drawChanges(); return; } S.openItem = c.id; if (cad && c.from.length) compareCad(c.from[0], c.id, c.id); else { endCompare(); drawChanges(); } }, `mdV${open ? ' on' : ''}${cad ? ' cad' : ''}`);
        const tags = el('span', 'mdTags'); for (const q of c.refs) { const g = el('span', c.here ? 'here' : '', q); tags.append(g); }
        r.append(el('b', '', c.title), el('div', 'mdNote', [new Date(c.when).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }), c.cad.length ? plural(c.cad.length, 'CAD file') : plural(c.files, 'file')].join(' · '))); if (c.refs.length) r.append(tags); row.set(c.id, r); const cell = el('div'); cell.append(r); list.append(cell);
        if (open) {
          const more = el('div', 'mdMore'); const now = S.cmp && S.cmp.b === 'now'; const seg = el('div', 'mdSeg');
          if (cad && c.from.length) for (const [w, a, b, on] of [['What it changed', c.from[0], c.id, !now], ['Everything since', c.id, 'now', now]]) { const q = btn(w, () => compareCad(a, b, c.id), on ? 'on' : ''); q.setAttribute('aria-pressed', String(!!on)); seg.append(q); }
          if (seg.childNodes.length) more.append(seg); if (S.cmp && S.cmp.id === c.id) more.append(cadRows()); else if (!c.from.length) more.append(el('div', 'mdNote', 'The first version. Compare it with the files now:'), btn('Everything since', () => compareCad(c.id, 'now', c.id), 'bt')); else if (!cad) more.append(el('div', 'mdNote', 'No CAD changed here.'));
          cell.append(more);
        }
      });
      if (few.length < t.commits.length) list.append(btn(`Show ${t.commits.length - few.length} older`, () => { S.treeAll = true; drawChanges(); }, 'bt gh'));
      box.append(list);
      /** Lines between the dots, once the rows have their heights. */
      const lines = () => {
        if (!list.isConnected) return; const old = list.querySelector('svg'); if (old) old.remove(); const top0 = list.getBoundingClientRect().top; const y = (id) => { const r = row.get(id); return r ? r.getBoundingClientRect().top - top0 + 17 : null; }; const H = list.offsetHeight; const g = s('svg', { width: x(wide - 1) + 10, height: H, 'aria-hidden': 'true' });
        few.forEach((c) => c.from.forEach((p, k) => { const y0 = y(c.id); let y1 = y(p); const q = t.commits[at.get(p)]; if (y1 == null) y1 = H; const x0 = x(c.lane); const x1 = x(q ? q.lane : c.lane); const col = LANE[(k ? (q || c).lane : Math.max(c.lane, q ? q.lane : 0)) % LANE.length]; const d = x0 === x1 ? `M${x0} ${y0}V${y1}` : k ? `M${x0} ${y0}C${x0} ${y0 + 16} ${x1} ${y0 + 6} ${x1} ${y0 + 24}V${y1}` : `M${x0} ${y0}V${y1 - 24}C${x0} ${y1 - 6} ${x1} ${y1 - 16} ${x1} ${y1}`; g.append(s('path', { d, fill: 'none', stroke: col, 'stroke-width': 2 })); }));
        few.forEach((c) => { const cad = c.cad.length || c.from.length > 1; g.append(s('circle', { cx: x(c.lane), cy: y(c.id), r: cad ? 5.5 : 3.5, fill: c.here ? 'var(--accent)' : cad ? LANE[c.lane % LANE.length] : 'var(--panel)', stroke: LANE[c.lane % LANE.length], 'stroke-width': 2 })); });
        list.prepend(g);
      };
      requestAnimationFrame(lines);
      treeRO = new ResizeObserver(() => requestAnimationFrame(lines));
      treeRO.observe(list);
      return box;
    }

    function drawChanges() {
      const c = S.changes;
      body.replaceChildren();
      if (!c) return void body.append(el('div', 'mdBox mdNote', 'Looking for changes…'));
      const bodiesOf = (path) => S.parts.filter((p) => p.part_file && p.part_file === path).flatMap((p) => p.bodies);
      const line = (path, note) => {
        const bs = bodiesOf(path);
        const n = el(bs.length ? 'button' : 'div', 'mdFind');
        n.append(el('b', '', file(path)), el('div', 'mdNote', [note, path.includes('/') ? path.slice(0, path.lastIndexOf('/')) : ''].filter(Boolean).join(', in ')));
        if (bs.length) n.onclick = () => show(bs, 'show');
        return n;
      };
      body.append(...cadCare(), treeBox());
      if (c.story && c.story.found && !c.story.empty) { const w = el('div'); w.append(...story(c.story, line)); body.append(folded(`This branch since ${c.story.from}`, w)); }
      if (c.story && c.story.measuring) {
        const pid = bridge.pid();
        clearTimeout(volT);
        volT = setTimeout(async () => {
          try { const q = await bridge.api('/changes'); if (q && pid === bridge.pid() && S.mode === 'changes') { S.changes = q; drawChanges(); } } catch (_) { /* the sizes just stay out */ }
        }, 4000);
      }
      body.append(...sharing(line), ...oldLinks(c.links));
      const outdatedList = c.outdated || [];
      if (outdatedList.length) {
        const box = el('div', 'mdBox');
        const sure = outdatedList.filter((o) => o.sure).length;
        box.append(el('h2', '', 'Checks to run again'), el('div', 'mdNote', sure === outdatedList.length ? 'The CAD changed after these ran.' : 'The CAD files are newer than these results, so they may not match.'));
        box.append(...outdatedList.map((o) => btn(plainCheck(o), () => { S.openItem = o.check_id; go('checks'); }, 'mdFind')));
        body.append(box);
      }
      const ed = (c.edits || []).filter((e) => !e.undone);
      if (ed.length) {
        const box = el('div', 'mdBox');
        box.append(el('h2', '', 'Dimensions changed here'));
        for (const [i, e] of ed.entries()) {
          const n = line(e.part_file, new Date(e.at_utc).toLocaleString());
          for (const x of e.changes) n.append(el('div', '', `${x.param}: ${x.old} → ${x.new}`));
          box.append(n);
          if (i === 0) {
            const note = el('div', 'mdNote');
            const u = btn('Undo this change', async () => {
              u.disabled = true; note.textContent = 'Putting the old files back…';
              try { await waitJob((await bridge.api(`/edits/${e.id}/undo`, {})).job); await bridge.reload(); await load(true); bridge.toast('Change undone'); } catch (x) { note.className = 'dmBad'; note.textContent = x.message; u.disabled = false; }
            });
            const b = el('div', 'mdBtns'); b.append(u); box.append(b, note);
          }
        }
        body.append(box);
      }
      const g = c.git || { found: false };
      if (!g.found) return void body.append(el('div', 'mdBox mdNote', 'This project has no Git history, so earlier versions can’t be shown.'));
      const box = el('div', 'mdBox');
      box.append(el('h2', '', g.file_count ? `${plural(g.file_count, 'file')} not committed yet` : 'Everything is committed'));
      box.append(el('div', 'mdNote', [`Branch ${g.branch || '(none)'}`, g.to_send ? `${plural(g.to_send, 'commit')} not pushed` : '', g.to_get && !(S.sync && S.sync.shared) ? `${plural(g.to_get, 'commit')} to pull, as of the last fetch` : ''].filter(Boolean).join(' · ')));
      const gitFiles = g.files || [];
      const cad = gitFiles.filter((f) => /\.sc$/i.test(f.path));
      const rest = gitFiles.filter((f) => !/\.sc$/i.test(f.path));
      const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : '');
      box.append(...cad.slice(0, 40).map((f) => line(f.path, cap(f.kind))), ...rest.slice(0, 12).map((f) => line(f.path, cap(f.kind))));
      const left = g.file_count - Math.min(cad.length, 40) - Math.min(rest.length, 12);
      if (left > 0) box.append(el('div', 'mdNote', `and ${left} more`));
      body.append(box);
    }

    // --- Views the project adds ------------------------------------------------

    const V = () => window.__VERIMENT_VIEWS__;
    const viewBox = el('div'); viewBox.id = 'mdView'; viewBox.hidden = true;
    bridge.host.parentElement.append(viewBox);
    if (V()) { const st = el('style'); st.textContent = V().CSS; document.head.append(st); }
    let D = null; // the diagram on screen
    let frameEl = null; // or the page
    const inTab = (mode) => inArea(S.views || []).filter((v) => (mode === 'wiring' ? v.tab === 'wiring' : `view:${v.tab}` === mode));
    const current = () => { const l = inTab(S.mode); return l.find((v) => v.id === S.view) || l[0] || null; };
    const partsIn = (v) => [...new Set([...v.nodes, ...v.links].flatMap((x) => x.parts))];
    const harness = (id) => S.wiring && S.wiring.harnesses.find((h) => h.id === id);
    const wiresOf = (id) => { const v = current(); const l = v && v.links.find((x) => x.id === id); const h = harness(id); return [...new Set([...((l && l.parts) || []), ...((h && h.routes.flatMap((r) => r.bodies)) || [])])]; };

    const HUES = ['#2f7fe0', '#e2742b', '#22a06b', '#b04bd0', '#d8a100', '#d93f5b', '#13a3b8', '#8a63d2', '#7a9a1f', '#c2559a', '#4a6fa5', '#a8622a'];
    /** Every harness that is drawn in CAD gets its own color, the same in 3D and in the list. */
    function hueOf(id) { const v = current(); const ids = [...new Set([...((v && v.links) || []).filter((l) => (l.parts || []).length).map((l) => l.id), ...((S.wiring && S.wiring.harnesses) || []).filter((h) => h.routes.length).map((h) => h.id)])]; const i = ids.indexOf(id); return i < 0 ? '' : HUES[i % HUES.length]; }
    function harnessOf(b) { const v = current(); const l = v && v.kind === 'harness' && v.links.find((q) => (q.parts || []).includes(b)); if (l) return l.id; const h = S.wiring && S.wiring.harnesses.find((q) => q.routes.some((x) => x.bodies.includes(b))); return h ? h.id : ''; }
    function tintWires() { const v = current(); if (S.mode !== 'wiring') return; for (const b of marks.keys()) { const c = hueOf(harnessOf(b)); if (c) marks.set(b, parseInt(c.slice(1), 16)); } repaint(); }

    /** Nothing picked: light what this tab is about, and fade the rest of the machine. */
    function rest() {
      const v = current();
      if (v && v.kind === 'play') { show(null); return; }
      if (v && v.kind === 'page') { if (painted && frameEl) { show([...painted.keys()], 'show', false); marks = new Map(painted); repaint(); } else show(null); return; }
      const list = v ? partsIn(v) : [];
      show(S.mode === 'wiring' ? [...new Set([...list, ...((S.wiring && S.wiring.wires) || []).map((w) => w.body)])] : list, 'show', false);
      if (S.mode === 'wiring') { for (const b of [...marks.keys()]) if (!harnessOf(b)) marks.delete(b); tintWires(); }
    }

    function pickIn(kind, id) {
      const v = current(); if (!v) return;
      S.openItem = kind ? id : '';
      if (kind) info(true);
      if (S.mode === 'wiring') { const at = body.scrollTop; drawWiring(); const on = body.querySelector('.mdItem.on'); if (on) on.scrollIntoView({ block: 'nearest' }); else body.scrollTop = at; } else drawView(kind);
      if (kind && D) requestAnimationFrame(() => D && D.reveal());
      const nodeFound = kind === 'node' ? (v.nodes || []).find((n) => n.id === id) : null;
      const parts = kind === 'link' ? wiresOf(id) : nodeFound ? (nodeFound.parts || []) : [];
      const lit = parts.length && show(parts, 'show'); if (!lit) rest(); else { tintWires(); if (v.kind === 'harness') quiet(false); }
    }

    function drawHarness(v) {
      const look = store('veriment_wiring_look') || {};
      D = V().harness(viewBox, v, { simple: !!look.simple, sheet: S.sheet[v.id] || 0, corner: () => quiet(!shell.classList.contains('quiet')), change: (c) => {
        if ('simple' in c) store('veriment_wiring_look', { simple: c.simple }); else S.sheet[v.id] = c.sheet;
        drawHarness(v); if (S.openItem) D.pick(v.nodes.some((n) => n.id === S.openItem) ? 'node' : 'link', S.openItem);
      } }, pickIn);
    }
    /** The small 3D view stays away from a wiring drawing until something is lit in it. */
    function quiet(on) { shell.classList.toggle('quiet', on); const b = viewBox.querySelector('[data-corner]'); if (b) b.classList.toggle('on', !on); requestAnimationFrame(() => { const vp = bridge.vp(); if (vp && !on) { vp.resize(); if (only) frame([...only]); } }); }
    /** A harness picked from the list may be on another sheet. */
    function toSheet(id) { const v = current(); if (!v || v.kind !== 'harness' || !D || D.has(id)) return; const i = v.sheets.findIndex((q) => [...q.runs, ...q.wires].some((r) => r.harness === id)); if (i >= 0) { S.sheet[v.id] = i; drawHarness(v); } }

    /** Views that share a tab: a list to pick from. */
    function which(v) {
      const all = inTab(S.mode); if (!v || all.length < 2) return;
      const q = el('select', 'mdWhich'); q.setAttribute('aria-label', 'View'); for (const o of all) q.append(new Option(o.title, o.id, false, o === v)); q.onchange = () => { S.view = q.value; S.openItem = ''; DRAWN(); rest(); }; viewBox.append(q);
    }
    /** A circuit board: its layers, its parts in 3D and its schematic (assets/board.js). */
    let pcb = null;
    async function drawPcb(v) {
      const key = viewBox.dataset.key;
      if (!v.board_url || !window.VMBoard) {
        viewBox.append(el('div', 'mdBox dmBad', !v.board_url ? 'No board file is configured for this view.' : 'Board viewer failed to load.'));
        return;
      }
      const note = el('div', 'mdNote'); note.style.cssText = 'position:absolute;inset:0;display:grid;place-content:center'; note.append(waiting('board', 'Reading the board')); viewBox.append(note);
      let d; try { d = await bridge.api(v.board_url); } catch (e) { d = { error: e.message }; }
      if (viewBox.dataset.key !== key) return;
      if (d.error) { note.replaceChildren(el('div', 'dmBad', `The board couldn't be read: ${d.error}`)); return; }
      note.remove(); const look = store('veriment_board_look') || {};
      pcb = window.VMBoard.make(viewBox, d, { pick: (kind, id) => { S.openItem = id; if (kind) info(true); drawView(); }, mode: (m) => store('veriment_board_look', { mode: m }), inset: () => { const q = shell.classList.contains('info') && innerWidth > 900 && body.getBoundingClientRect(); return q && q.width ? Math.max(0, viewBox.getBoundingClientRect().right - q.left + 8) : 0; } });
      const go1 = look.mode && look.mode !== 'board' && (look.mode !== 'schematic' || d.schematic) ? look.mode : ''; if (go1) pcb.mode(go1); drawView();
    }

    /** Put this tab's diagram or page in the main area, or clear it. The 3D view moves to the corner. */
    function stage() {
      const cur = V() ? current() : null;
      const v = cur && (cur.kind === 'play' || (cur.kind === 'page' && cur.layout === 'card')) ? null : cur;
      const was = shell.className;
      const has3d = v && (S.mode === 'wiring' ? S.wiring && S.wiring.wires.length : 0 || partsIn(v).length || S.lit === v.id);
      shell.classList.toggle('hasView', !!v);
      shell.classList.toggle('viewPage', !!(v && v.kind === 'page'));
      shell.classList.toggle('no3d', !!v && !has3d);
      if (!v || v.kind !== 'harness') shell.classList.remove('quiet');
      if (!v) shell.classList.remove('swap');
      viewBox.hidden = !v;
      const key = cur ? `${bridge.pid()}/${cur.id}/${cur.stamp}` : '';
      if (key !== viewBox.dataset.key) {
        viewBox.dataset.key = key; if (pcb) { pcb.stop(); pcb = null; } D = null; frameEl = null; painted = null; viewBox.replaceChildren();
        if (cur && cur.kind === 'play') openRun(cur); else if (PY) PY.close();
        if (cur && cur.kind === 'page' && cur.page_url) {
          frameEl = el('iframe'); frameEl.title = cur.title; frameEl.setAttribute('sandbox', 'allow-scripts'); frameEl.src = cur.page_url; frameEl.onload = () => { themePage(); sendModel(); }; if (v) viewBox.append(frameEl);
          which(v);
        } else if (v && v.kind === 'board') { drawPcb(v); which(v); } else if (v && v.kind === 'harness' && v.sheets.length) { drawHarness(v); quiet(true); }
        else if (v && v.nodes.length) { D = V().diagram(viewBox, v, pickIn); }
      }
      if (cur) saw(`view:${cur.id}`, cur.stamp);
      if (was !== shell.className) requestAnimationFrame(() => { const vp = bridge.vp(); if (vp) { vp.resize(); if (!only) roomy(vp, true); } });
    }
    const dimPictures = () => viewBox.style.setProperty('--dim', isLight() ? 1 : 0.84);
    const themePage = () => { if (frameEl && frameEl.contentWindow) frameEl.contentWindow.postMessage({ veriment: 'theme', theme: isLight() ? 'light' : 'dark' }, '*'); };
    /** What a page may know about the model: names, material and volume. */
    function sendModel() {
      if (!frameEl || !frameEl.contentWindow) return;
      frameEl.contentWindow.postMessage({ veriment: 'model', parts: S.parts.map((p) => ({ name: p.name, label: nice(p.name, prefix), bodies: p.bodies, material: p.material || '', process: p.process || '', group: p.group || '', volume_cm3: p.bodies.reduce((t, b) => t + ((S.sizes[b] || {}).volume_mm3 || 0), 0) / 1000 })) }, '*');
    }
    addEventListener('message', (e) => { // from the page on screen, and only what it is allowed to ask for
      const d = e.data;
      if (!frameEl || e.source !== frameEl.contentWindow || !d || !(S.mode === 'wiring' || S.mode.startsWith('view:'))) return;
      if (d.veriment === 'height' && frameEl.parentNode === body && d.height > 0) frameEl.style.height = `${Math.min(4000, Math.ceil(d.height))}px`;
      const v = current();
      const reveal = () => { if (v && S.lit !== v.id) { S.lit = v.id; stage(); } };
      if (d.veriment === 'show' && Array.isArray(d.parts)) { if (show(d.parts.slice(0, 400).map(String), 'show')) reveal(); else rest(); }
      if (d.veriment === 'paint' && d.colors && typeof d.colors === 'object') {
        const l = Object.entries(d.colors).filter(([, c]) => /^#[0-9a-f]{6}$/i.test(c)).slice(0, 2000);
        show(l.map(([b]) => b), 'show', false);
        for (const [b, c] of l) if (marks.has(b)) marks.set(b, parseInt(c.slice(1), 16));
        painted = new Map(marks); repaint(); if (l.length) reveal();
      }
    });
    let painted = null;
    let resizeT = 0;
    addEventListener('resize', () => {
      clearTimeout(resizeT);
      resizeT = setTimeout(() => { if (D && !viewBox.hidden) D.fit(); aside(); }, 120);
    });

    /** Several views in one tab, what is wrong with this one, and its headline number. */
    function viewHead(v) {
      const out = [];
      const box = el('div', 'mdBox');
      box.append(el('h1', '', v.title));
      if (v.summary) box.append(el('div', 'mdNote', v.summary));
      const h = v.values && v.values.headline;
      if (h && h.text) { const b = el('div', `mdBig ${/^(ok|warn|bad)$/.test(h.state) ? h.state : ''}`, h.text); b.style.marginTop = '14px'; box.append(b); if (h.label) box.append(el('div', 'mdNote', h.label)); }
      if (v.values && v.values.old && v.values.old.length) box.append(el('div', 'mdSt warn', `The numbers are out of date: ${v.values.old.join(', ')} changed since. Run ${v.values.made_by || 'the solver'} again.`));
      for (const p of v.problems) box.append(el('div', 'dmBad', p));
      const others = inTab(S.mode).filter((o) => o !== v);
      if (others.length) { const l = el('div', 'mdLinks'); l.style.marginTop = '10px'; l.append(...others.map((o) => btn(o.title, () => { S.view = o.id; S.openItem = ''; DRAWN(); rest(); }, ''))); box.append(l); }
      out.push(box);
      return out;
    }

    /** A recorded run, played on the model (assets/play.js). */
    let run = null;
    async function openRun(v) {
      if (!PY || !v.play_url) return; const key = viewBox.dataset.key; PY.close(); run = null;
      let d; try { d = await bridge.api(v.play_url); } catch (e) { d = null; }
      if (viewBox.dataset.key !== key) return;
      if (!d || !d.tracks) { bridge.toast('The run could not be read'); return; }
      run = d; shell.classList.add('playing'); PY.open(d, v.speed); drawView(); only = null; const c = v.camera; const vp = bridge.vp();
      if (c && vp) { vp._camAnim = null; vp.camera.position.fromArray(c.from); vp.controls.target.fromArray(c.at); vp.controls.update(); bridge.synced(); } else frame(PY.parts());
    }
    function drawRun(v) {
      const at = body.scrollTop; const b = el('div', 'mdBox'); b.append(el('h1', '', v.title)); if (v.summary) b.append(el('div', 'mdNote', v.summary)); for (const x of v.problems) b.append(el('div', 'dmWarn', x));
      if (run) run.steps.forEach((s, i) => { const r = el('button', `mdStepRow${PY.step === i ? ' on' : ''}`); r.append(el('i', '', String(i + 1)), el('span', '', s.say), el('i', '', window.__VERIMENT_PLAY__.clock(s.t))); r.onclick = () => { PY.jump(i); PY.start(); }; b.append(r); });
      else if (v.play_url) b.append(el('div', 'mdNote', 'Reading the run'));
      body.replaceChildren(b); body.scrollTop = at;
    }

    function drawView(kind) {
      stage();
      const v = current();
      if (v && v.kind === 'play') { drawRun(v); return; }
      if (v && frameEl && v.layout === 'card') {
        const others = inTab(S.mode).filter((o) => o !== v);
        if (frameEl.parentNode !== body || Number(body.dataset.cardSibs || 0) !== others.length) {
          body.dataset.cardSibs = String(others.length);
          const headNodes = [];
          if (others.length) {
            const sw = el('div', 'mdBox');
            const l = el('div', 'mdLinks');
            l.append(...inTab(S.mode).map((o) => {
              const b = btn(o.title, () => { S.view = o.id; S.openItem = ''; DRAWN(); rest(); }, '');
              if (o === v) { b.style.background = 'var(--pick)'; b.setAttribute('aria-current', 'true'); }
              return b;
            }));
            sw.append(l); headNodes.push(sw);
          }
          body.replaceChildren(...headNodes, ...v.problems.map((x) => el('div', 'dmBad', x)), frameEl);
        }
        return;
      }
      if (!v) { body.replaceChildren(el('div', 'mdBox mdNote', 'This view is gone, or belongs to another line of work.')); return; }
      if (v.kind === 'board') { const at = body.scrollTop; const same = body.dataset.pcb === S.openItem; body.dataset.pcb = S.openItem || ''; body.replaceChildren(...v.problems.map((x) => el('div', 'dmBad', x)), ...(pcb ? pcb.panel(v.title) : [])); body.scrollTop = same ? at : 0; return; }
      body.replaceChildren(...viewHead(v));
      const vals = (v.values && v.values.items) || {};
      const name = (id) => (v.nodes.find((n) => n.id === id) || {}).label || id;
      const list = (title, rows, k) => {
        if (!rows.length) return;
        const more1 = el('div');
        for (const x of rows) {
          const open = S.openItem === x.id;
          const it = el('button', `mdItem${open ? ' on' : ''}`); const hd = el('div', 'mdHead'); const val = vals[x.id];
          hd.append(el('b', '', x.label || x.id), el('span', `mdSt ${val && /^(ok|warn|bad)$/.test(val.state) ? (val.state === 'ok' ? '' : val.state) : ''}`, val ? val.text : x.count || ''));
          it.append(hd); if (k === 'link') it.append(el('div', 'mdNote', `${name(x.from)} to ${name(x.to)}`));
          it.onclick = () => { const off = S.openItem === x.id; if (D) D.pick(off ? null : k, x.id); pickIn(off ? null : k, x.id); };
          (open ? body : more1).append(it);
          if (open) { const m = el('div', 'mdMore'); if (x.note) m.append(el('div', '', x.note)); if (x.warn) m.append(el('div', 'mdSt warn', x.warn)); if (x.parts.length) m.append(el('div', 'mdNote', `In CAD: ${x.parts.map((b) => nice(b, prefix)).join(', ')}`)); if (m.childNodes.length) body.append(m); }
        }
        if (more1.childNodes.length) later.push(folded(title, more1));
      };
      const later = [];
      list('Lines', v.links, 'link'); list('Equipment', v.nodes, 'node');
      body.append(...later);
      const on = body.querySelector('.mdItem.on'); if (kind && on) on.scrollIntoView({ block: 'nearest' });
      const how1 = window.VMMethod && window.VMMethod.make(v); if (how1) { const b = el('div', 'mdBox'); b.append(how1); body.append(b); }
      if (v.values && v.values.made_by) body.append(el('div', 'mdBox mdNote', `Numbers from ${v.values.made_by}`));
    }

    // --- What is new, and whose work it is -------------------------------------

    const WHOLE = 'Whole project';
    const checkArea = (k) => ({ mech: 'Mechanical', elec: 'Electrical', sw: 'Software', sys: WHOLE }[k.check_id.split('.')[0]] || WHOLE);
    const inArea = (list, of = (x) => x.area) => (S.area ? list.filter((x) => of(x) === S.area || of(x) === WHOLE) : list);
    const store = (k, v) => { try { if (v === undefined) return JSON.parse(localStorage.getItem(k) || 'null'); localStorage.setItem(k, JSON.stringify(v)); } catch (_) { /* private window */ } return null; };
    let seen0 = { pid: '', base: {}, at: {} };
    const seenKey = () => `veriment_seen_${bridge.pid()}`;
    function memory() { if (seen0.pid !== bridge.pid()) seen0 = { base: {}, at: {}, ...(store(seenKey()) || {}), pid: bridge.pid() }; return seen0; }
    /** Everything that can be new: views, solved results and check outcomes. */
    function things() {
      const out = [];
      for (const v of S.views || []) out.push({ sort: 'view', key: `view:${v.id}`, stamp: v.stamp, title: v.title, area: v.area, what: v.kind === 'page' ? 'Page' : v.kind === 'play' ? 'Animation' : v.kind === 'board' ? 'Board' : 'Diagram', tab: v.tab === 'wiring' ? 'wiring' : `view:${v.tab}`, open: () => { S.view = v.id; go(v.tab === 'wiring' ? 'wiring' : `view:${v.tab}`); } });
      for (const k of (S.checks && S.checks.checks) || []) out.push({ sort: 'check', key: `check:${k.check_id}`, stamp: `${k.status}/${k.findings.length}/${hash(k.summary || '')}`, title: plainCheck(k), area: checkArea(k), what: `Check ${(WORD[k.status] || k.status).toLowerCase()}`, tone: TONE[k.status], open: () => { S.openItem = k.check_id; if (S.mode === 'checks') { drawChecks(); showCheck(); } else go('checks'); } });
      bridge.scenes().forEach((x, i) => { if (!isModel(x) && !/replay|assembleab/i.test(x.kind || '')) out.push({ sort: 'result', key: `result:${x.scene_id}`, stamp: String(x.updated_ts || x.updated_at_utc || ''), title: x.label || x.scene_id, area: x.area || (/pcb/i.test(x.kind || x.scene_id) ? 'Electrical' : /fea/i.test(x.kind || x.scene_id) ? 'Mechanical' : WHOLE), what: 'Solved result', open: () => { go('checks'); showLoading(); bridge.openScene(i); } }); });
      return out;
    }
    /** What changed since this person last looked, in this browser. The first visit counts everything as seen. */
    function fresh() {
      const m = memory(); const all = things(); let grew = false;
      for (const [sort, ready] of [['view', S.views], ['check', S.checks], ['result', S.views]]) if (ready && !m.base[sort]) { m.base[sort] = 1; for (const t of all) if (t.sort === sort) m.at[t.key] = t.stamp; grew = true; }
      if (grew) store(seenKey(), m);
      return inArea(all.filter((t) => m.base[t.sort] && m.at[t.key] !== t.stamp).map((t) => ({ ...t, first: !(t.key in m.at) })));
    }
    function saw(key, stamp) { const m = memory(); if (m.base[key.split(':')[0]] && m.at[key] !== stamp) { m.at[key] = stamp; store(seenKey(), m); tabs(); } }
    function newsBox() {
      const list = fresh(); if (!list.length) return null;
      const box = el('div', 'mdBox');
      box.append(el('h2', '', 'New since you last looked'));
      const by = new Map(); for (const n of list) by.set(n.area, [...(by.get(n.area) || []), n]);
      for (const [area, l] of by) {
        if (by.size > 1 || !S.area) box.append(el('div', 'mdArea', area));
        const links = el('div', 'mdLinks');
        const rank = (n) => (n.tone === 'bad' ? 0 : n.sort === 'view' ? 1 : 2);
        l.sort((a, b) => rank(a) - rank(b));
        for (const n of l.slice(0, 4)) { const b = btn('', () => { saw(n.key, n.stamp); n.open(); }, ''); b.append(el('span', '', n.title), el('span', `mdSt ${n.tone === 'bad' ? 'bad' : ''}`, `${n.what}${n.first ? '' : ', updated'}`)); links.append(b); }
        box.append(links);
        if (l.length > 4) box.append(el('div', 'mdNote', `and ${l.length - 4} more`));
      }
      const acts = el('div', 'mdBtns'); acts.append(btn('Mark all as seen', () => { for (const n of list) { memory().at[n.key] = n.stamp; } store(seenKey(), memory()); tabs(); overview(); })); box.append(acts);
      return box;
    }

    // --- Switching -------------------------------------------------------------

    const DRAW = {
      design: () => { body.replaceChildren(cardBox, ...(motion ? [motion.box] : []), dock, drawings); card(); drawDrawings(); },
      goals: () => body.replaceChildren(), blockouts: () => body.replaceChildren(), wiring: () => { stage(); drawWiring(); }, checks: drawChecks, build: drawBuild, make: drawMake, changes: drawChanges,
    };
    /** Draw the current tab. Project tabs aren't in the table above, because the project names them. */
    const DRAWN = () => { if (!inTab(S.mode).length) stage(); return (DRAW[S.mode] || drawView)(); };

    nav = bridge.nav;
    const badge = nav.querySelector('#sfC');
    const plus = btn('', () => (menu ? shut() : openMenu()), ''); plus.id = 'mdPlus'; plus.innerHTML = '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg>'; plus.title = 'New view'; plus.setAttribute('aria-label', 'New view'); plus.setAttribute('aria-haspopup', 'dialog'); plus.setAttribute('aria-expanded', 'false');
    let menu = null;
    const away = (e) => { if (menu && !menu.contains(e.target) && e.target !== plus) shut(); };
    function shut() { if (menu) menu.remove(); menu = null; plus.classList.remove('on'); plus.setAttribute('aria-expanded', 'false'); removeEventListener('pointerdown', away, true); }
    /** Closing hides a tab in this browser only. The view stays in the project, and + brings it back. */
    function closeTab(k) { const key = `veriment_closed_${bridge.pid()}`; store(key, [...new Set([...(store(key) || []), ...(S.views || []).filter((v) => `view:${v.tab}` === k).map((v) => v.id)])]); go('design'); }
    function openMenu() {
      closeMore(); editing = false; closeFolder(); closeGroupPops();
      menu = el('div'); menu.id = 'mdMenu'; menu.setAttribute('role', 'dialog'); menu.setAttribute('aria-label', 'New view'); document.body.append(menu); plus.classList.add('on'); plus.setAttribute('aria-expanded', 'true');
      const r = plus.getBoundingClientRect(); menu.style.top = `${r.bottom + 8}px`; menu.style.left = `${Math.max(8, Math.min(r.left, innerWidth - 318))}px`;
      const opt = (t, note, run) => { const b = btn('', run, 'opt'); b.append(el('b', '', t), el('span', 'mdNote', note)); menu.append(b); return b; };
      const kind = S.area && S.area !== WHOLE ? S.area : '';
      const ask = (t, hint, how) => () => {
        const f = el('form'); const x = el('textarea'); x.placeholder = hint; x.setAttribute('aria-label', 'What should it show?');
        const snap = !!window.__VERIMENT_SNAPSHOT__; const send = btn(snap ? window.__VERIMENT_PASS__.label() : 'Ask for it', null, 'bt pri'); send.type = 'submit';
        f.append(el('b', '', t), x, send);
        f.onsubmit = async (e) => { e.preventDefault(); if (!x.value.trim()) { x.focus(); return; } if (snap) { await window.__VERIMENT_PASS__.trip(`New view for the workbench: ${x.value.trim()}`, plus, send, f, () => { x.readOnly = true; f.append(btn('Done', shut)); }); return; } send.disabled = true; try { await bridge.api('/comments', { text: `Add a view to this project's workbench. ${how} What it should show: ${x.value.trim()}${kind ? ` Line of work: ${kind}.` : ''} ${S.folders ? `The folders are ${S.folders.folders.map((f) => f.id).join(', ')}. Put it in the one that fits, with env-view new --folder. ` : ''}The format is at the top of env_core/views.py. Finish with env-view check.`, anchor: {}, picture: '' }); bridge.toast('Sent. The tab appears when it is ready.'); shut(); } catch (_) { send.disabled = false; } };
        menu.replaceChildren(f); x.focus();
      };
      const gone = store(`veriment_closed_${bridge.pid()}`) || [];
      for (const f of ((S.folders || {}).folders || []).filter((x) => hiddenNow().includes(x.id))) opt(f.name, 'Show this hidden folder again', () => { shut(); hide(f, false); });
      for (const v of (S.views || []).filter((q) => gone.includes(q.id))) opt(v.title, 'Open this closed tab again', () => { store(`veriment_closed_${bridge.pid()}`, gone.filter((g) => g !== v.id)); shut(); go(`view:${v.tab}`); });
      // First what this project is missing, then the general kinds
      if (S.wiring && S.wiring.harnesses.length && !(S.views || []).some((v) => v.tab === 'wiring')) opt('Wiring diagram', `Draw the ${S.wiring.harnesses.length} harnesses`, ask('Wiring diagram', 'Anything it should leave out or stress?', 'Make it a diagram with tab: wiring.'));
      for (const k of inArea((S.checks && S.checks.never) || [], checkArea).slice(0, 2)) opt(plainCheck(k), 'Never checked in this project', async (e) => {
        const words = `Run the check ${k.check_id} for this project and show me the result.`; const b = e.currentTarget;
        if (window.__VERIMENT_SNAPSHOT__) { const f = el('form'); f.onsubmit = (q) => q.preventDefault(); const s = btn(window.__VERIMENT_PASS__.label(), null, 'bt pri'); f.append(el('b', '', plainCheck(k)), s); menu.replaceChildren(f); await window.__VERIMENT_PASS__.trip(words, plus, s, f, () => f.append(btn('Done', shut))); return; }
        b.disabled = true; try { await bridge.api('/comments', { text: words, anchor: {}, picture: '' }); bridge.toast('Sent to the AI'); shut(); } catch (_) { b.disabled = false; }
      });
      opt('Diagram', 'Fluids, signals, air, anything with lines', ask('New diagram', 'For example: the cooling loop, from the pump to the cold plates', 'Make it kind: diagram, with real part names so it lights up in 3D.'));
      opt('Calculator or chart', 'Sliders and results, tied to the 3D model', ask('New calculator or chart', 'For example: belt tension against tooth load', 'Make it kind: page with layout: card, and use window.veriment to light parts in 3D. If it needs real solving, write a solver that calls write_values.'));
      opt('Animation', 'The machine doing its job, on the 3D model', ask('New animation', 'For example: the arm picks a part and puts it in the box', 'Make it kind: play, recorded with env_core/play.py.'));
      opt('Something else', 'Describe it to your AI', ask('New view', 'What do you need to see?', 'Pick the kind that fits.'));
      if (!window.__VERIMENT_SNAPSHOT__ || window.__VERIMENT_TRY__) opt('Folder', 'For a part of the project with several tabs', () => { const f = el('form'); const x = el('input'); x.placeholder = 'Name, such as Gripper'; x.maxLength = 32; x.setAttribute('aria-label', 'Name'); const y = btn('Add folder', null, 'bt pri'); y.type = 'submit'; f.append(el('b', '', 'New folder'), x, y); f.onsubmit = async (e) => { e.preventDefault(); if (!x.value.trim()) return; shut(); await editFolder('new', { name: x.value }); }; menu.replaceChildren(f); x.focus(); });
      addEventListener('pointerdown', away, true); const b0 = menu.querySelector('button'); if (b0) b0.focus();
    }
    // --- Folders. The project's layout is in S.folders (env_core/folders.py)
    /** One drawing per folder symbol; the names are in env_core/folders.py */
    const SYM = {
      list: '<path d="M1.8 4.2l1.2 1.2 2-2.4M1.8 11l1.2 1.2 2-2.4M7.5 4.4h6.7M7.5 11.2h6.7"/>',
      shapes: '<rect class="f" x="1.8" y="6.6" width="7.4" height="7.4" rx="1"/><circle class="f" cx="10.4" cy="5.6" r="3.8"/>',
      cube: '<path class="f" d="M8 1.6l5.6 3.1v6.6L8 14.4l-5.6-3.1V4.7z"/><path d="M2.4 4.7L8 7.9l5.6-3.2M8 7.9v6.5"/>',
      gauge: '<path class="f" d="M3 12.9a6.3 6.3 0 1 1 10 0z"/><path d="M8 9.6l2.7-3.4"/>',
      wrench: '<path class="f" d="M13.9 4.3l-2.3 2.2-2-.4-.4-2 2.2-2.3a3.9 3.9 0 0 0-5 5l-4.5 4.4a1.6 1.6 0 0 0 2.4 2.3l4.4-4.4a3.9 3.9 0 0 0 5.2-4.8z"/>',
      folder: '<path class="f" d="M1.5 4.2c0-.8.6-1.4 1.4-1.4h3l1.5 1.7h5.7c.8 0 1.4.6 1.4 1.4v5.9c0 .8-.6 1.4-1.4 1.4H2.9c-.8 0-1.4-.6-1.4-1.4z"/>',
      chip: '<rect class="f" x="4" y="4" width="8" height="8" rx="1"/><path d="M6.3 4V1.7M9.7 4V1.7M6.3 14.3V12M9.7 14.3V12M4 6.3H1.7M4 9.7H1.7M14.3 6.3H12M14.3 9.7H12"/>',
      bolt: '<path class="f" d="M9 1.6L3.2 9H7.6L6.8 14.4 12.8 7H8.4z"/>', drop: '<path class="f" d="M8 1.7c2.6 3 4.4 5.2 4.4 7.9a4.4 4.4 0 0 1-8.8 0C3.6 6.9 5.4 4.7 8 1.7z"/>',
      flame: '<path class="f" d="M8.4 1.6c.4 2.6 4.2 4.2 4.2 8a4.6 4.6 0 0 1-9.2 0c0-1.7.9-2.8 1.8-3.7.2 1.100.7 1.700 1.400 2C6.500 5.600 6.900 3.300 8.400 1.600z"/>',
      gear: '<circle class="f" cx="8" cy="8" r="4.300"/><circle cx="8" cy="8" r="1.500"/><path d="M8 3.700V1.500M8 14.500v-2.200M3.700 8H1.500M14.500 8h-2.200M4.960 4.960L3.400 3.400M12.600 12.600l-1.560-1.560M4.960 11.040L3.400 12.600M12.600 3.400l-1.560 1.560"/>',
      star: '<path class="f" d="M8 1.800l1.900 4 4.400.6-3.200 3 .8 4.400L8 11.700l-3.900 2.100.8-4.400-3.200-3 4.400-.6z"/>' };
    const symbol = (k) => `<svg class="fdI" viewBox="0 0 16 16" aria-hidden="true">${SYM[k] || SYM.folder}</svg>`; const TICK = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8.5l3.2 3L13 4.5"/></svg>';
    const folderOf = (k) => { const f = S.folders && S.folders.folders.find((x) => x.tabs.includes(k)); return f ? f.id : ''; };
    let popFor = ''; let pop = null; let editing = false; let P = null;
    const folderDrafts = new Map();
    let folderEditQueue = Promise.resolve();
    function closeGroupPops() {
      for (const o of document.querySelectorAll('.mbPop:not(.fdPop)')) o.hidden = true;
      for (const g of nav.querySelectorAll('.mbG')) g.setAttribute('aria-expanded', 'false');
    }
    function closeFolder() {
      if (pop) pop.remove();
      pop = null; popFor = '';
      for (const fb of nav.querySelectorAll('.fdB[aria-expanded="true"]')) fb.setAttribute('aria-expanded', 'false');
    }
    function editFolder(op, a) {
      const pid = bridge.pid();
      folderEditQueue = folderEditQueue.then(async () => {
        if (pid !== bridge.pid()) return;
        try { const res = await bridge.api('/folders', { op, ...a }); if (pid === bridge.pid()) { S.folders = res; tabs(); } }
        catch (e) { if (pid === bridge.pid()) bridge.toast(String((e && e.message) || e).replace(/^Error:\s*/, '')); }
      });
      return folderEditQueue;
    }
    const nameOf = (k) => (([...PLAN, ...MODES].find((m) => m[0] === k) || [])[1]) || ((S.views || []).find((v) => `view:${v.tab}` === k) || {}).title || k;
    /** Every folder keeps its name. When the open folder's tabs don't fit beside them, they get a row of their own. */
    const sub = el('div'); sub.id = 'mdSub'; sub.hidden = true; nav.closest('#topbar').after(sub);
    const line = () => { sub.style.paddingLeft = `${nav.offsetLeft}px`; };
    const room = () => {
      const f = nav.querySelector('.fd.open'); if (f && sub.childElementCount && sub.dataset.folder === f.dataset.folder) f.append(...sub.children); sub.replaceChildren(); sub.hidden = true;
      if (!f || innerWidth <= 860 || nav.scrollWidth <= nav.clientWidth + 1) return;
      const t = [...f.querySelectorAll('.mb')]; if (!t.some((b) => !b.hidden)) return;
      sub.dataset.folder = f.dataset.folder; sub.style.setProperty('--fc', f.style.getPropertyValue('--fc')); sub.append(...t); sub.hidden = false; line();
    };
    { let w = 0; const ro = new ResizeObserver(() => { const n = nav.parentElement.clientWidth * 1e4 + [...nav.parentElement.children].reduce((a, x) => a + (x === nav ? 0 : x.offsetWidth), 0); if (n !== w) { w = n; room(); mark(); } line(); }); ro.observe(nav.previousElementSibling); ro.observe(nav.parentElement); for (const x of nav.parentElement.parentElement.querySelectorAll('select,.r')) ro.observe(x); }
    /** Folders this person put away. One comes back by itself while the next step is in it, and from + at any time. */
    const hiddenNow = () => store(`veriment_hidden_${bridge.pid()}`) || [];
    const hide = (f, on) => { store(`veriment_hidden_${bridge.pid()}`, on ? [...new Set([...hiddenNow(), f.id])] : hiddenNow().filter((x) => x !== f.id)); if (!on) { tabs(); if (f.tabs[0]) go(f.tabs[0]); return; } closeFolder(); if (folderOf(S.mode) === f.id) { const to = S.folders.folders.find((x) => x.id === S.folders.at && x.id !== f.id && x.tabs.length); go(to ? to.tabs[0] : f.id === 'design' ? 'goals' : 'design'); } tabs(); bridge.toast(`${f.name} is hidden. + brings it back.`); };
    /** What a folder is for and what is left. Edit lets the person change it. */
    function openFolder(id, h) {
      closeMore(); shut(); closeGroupPops();
      const was = popFor === id && pop; const prevAct = was && document.activeElement && was.contains(document.activeElement) ? document.activeElement.dataset.fld : ''; const keep = was ? pop.scrollTop : 0; closeFolder(); const f = S.folders.folders.find((x) => x.id === id); if (!f) return; popFor = id;
      if (h) h.setAttribute('aria-expanded', 'true');
      pop = el('div', 'mbPop fdPop'); pop.style.setProperty('--fc', `var(--f-${f.color})`); pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', f.name); document.body.append(pop);
      const again = () => openFolder(id, h); const snap = !!window.__VERIMENT_SNAPSHOT__ && !window.__VERIMENT_TRY__;
      if (!editing) {
        pop.append(el('b', '', f.name)); if (f.for) pop.append(el('div', 'fdFor', f.for));
        if (f.steps.length) { const u = el('ul', 'fdSteps'); for (const s of f.steps) { const li = el('li', s.ok ? 'ok' : ''); const m = el('i'); m.innerHTML = s.ok ? TICK : ''; const t = el('div', '', s.text); if (s.left) t.append(el('div', 'mdNote', s.left)); li.append(m, t); u.append(li); } pop.append(u); }
        for (const t of f.tabs.filter((x) => x.startsWith('view:'))) { const it = el('div', 'mbItem'); const b = btn(nameOf(t), () => { closeFolder(); go(t); }, ''); const x = btn('×', () => { closeFolder(); closeTab(t); }, 'mbPin'); x.title = 'Close this tab. + brings it back'; x.setAttribute('aria-label', x.title); it.append(b, x); pop.append(it); }
        { const n = S.folders.next; if (!(n && n.who !== 'done' && f.tabs.includes(n.go))) { const b = btn('Hide it from the bar', () => hide(f, true)); b.title = 'It comes back when there is something to do in it'; b.style.marginRight = '6px'; pop.append(b); } }
        if (!snap) pop.append(btn('Edit folder', () => { editing = true; again(); }));
      } else {
        const draft = folderDrafts.get(id) || {};
        const n = el('input'); n.dataset.fld = 'name'; n.value = draft.name != null ? draft.name : f.name; n.maxLength = 32; n.setAttribute('aria-label', 'Name');
        n.oninput = () => { const cur = folderDrafts.get(id) || {}; cur.name = n.value; folderDrafts.set(id, cur); };
        n.onchange = () => { const cur = folderDrafts.get(id) || {}; delete cur.name; folderDrafts.set(id, cur); if (n.value.trim() && n.value.trim() !== f.name) editFolder('rename', { id, name: n.value }); };
        const w = el('textarea'); w.dataset.fld = 'about'; w.value = draft.about != null ? draft.about : (f.for || ''); w.rows = 2; w.placeholder = 'What goes in it'; w.setAttribute('aria-label', 'What goes in it');
        w.oninput = () => { const cur = folderDrafts.get(id) || {}; cur.about = w.value; folderDrafts.set(id, cur); };
        w.onchange = () => { const cur = folderDrafts.get(id) || {}; delete cur.about; folderDrafts.set(id, cur); editFolder('about', { id, text: w.value }); };
        const c = el('div', 'fdCols'); for (const k of S.folders.colors) { const b = btn('', () => editFolder('color', { id, color: k }), ''); b.style.background = `var(--f-${k})`; b.title = k; b.setAttribute('aria-label', `Color: ${k}`); b.setAttribute('aria-pressed', k === f.color); c.append(b); }
        const y = el('div', 'fdSyms'); for (const k of S.folders.symbols || []) { const b = btn('', () => editFolder('symbol', { id, symbol: k }), ''); b.innerHTML = symbol(k); b.title = k; b.setAttribute('aria-label', `Symbol: ${k}`); b.setAttribute('aria-pressed', k === f.symbol); y.append(b); }
        pop.append(n, w, c, y);
        const pins = store(`veriment_pins_${bridge.pid()}`) || [];
        for (const t of f.tabs) { const l = el('div', 'fdMove'); const m = el('select'); m.setAttribute('aria-label', `Folder for ${nameOf(t)}`); for (const g of S.folders.folders) m.append(new Option(g.name, g.id, false, g.id === id)); m.onchange = () => editFolder('move', { id: m.value, tab: t }); const on = pins.includes(t); const pn = btn(on ? 'Unpin' : 'Pin', () => { store(`veriment_pins_${bridge.pid()}`, on ? pins.filter((x) => x !== t) : [...pins, t]); tabs(); }, 'bt'); pn.title = 'A pinned tab stays on the bar when its folder is closed'; l.append(el('span', '', nameOf(t)), pn, m); pop.append(l); }
        const row = el('div', 'fdRow'); row.append(btn('Move left', () => editFolder('shift', { id, way: 'left' })), btn('Move right', () => editFolder('shift', { id, way: 'right' }))); if (f.own && !f.tabs.length) row.append(btn('Remove', () => { folderDrafts.delete(id); closeFolder(); editing = false; editFolder('remove', { id }); })); row.append(btn('Done', () => { folderDrafts.delete(id); editing = false; closeFolder(); }, 'bt pri')); pop.append(row);
        if (prevAct) { const fEl = pop.querySelector(`[data-fld="${prevAct}"]`); if (fEl) requestAnimationFrame(() => fEl.focus()); }
      }
      const b = h.getBoundingClientRect(); pop.style.top = `${b.bottom + 6}px`; pop.style.left = `${Math.max(8, Math.min(b.left, innerWidth - pop.offsetWidth - 8))}px`; pop.scrollTop = keep;
    }
    addEventListener('pointerdown', (e) => {
      if (pop && !e.target.closest('.fdPop,.fd.open .fdB') && !(e.target.closest('.fdB') && e.target.closest('.fd').dataset.folder === popFor)) { editing = false; closeFolder(); }
      if (!e.target.closest('.mbPop:not(.fdPop),.mbG')) closeGroupPops();
    }, true);
    addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      if (pop) { e.preventDefault(); editing = false; closeFolder(); return; }
      const openG = [...document.querySelectorAll('.mbPop:not(.fdPop)')].filter((o) => !o.hidden);
      if (openG.length) { e.preventDefault(); closeGroupPops(); }
    });
    addEventListener('keydown', (e) => { if (e.key === 'Escape' && menu) { e.preventDefault(); shut(); plus.focus(); } });
    /** Tabs come from what the project holds: the built-in ones that have something to show, then the project's own. */
    function tabs() {
      drawNext();
      const gone = store(`veriment_closed_${bridge.pid()}`) || [];
      const mine = inArea(S.views || []).filter((v) => !gone.includes(v.id) || v.tab === 'wiring' || S.mode === `view:${v.tab}`);
      const own = [];
      for (const v of mine) if (v.tab !== 'wiring' && !own.some((o) => o[0] === `view:${v.tab}`)) own.push([`view:${v.tab}`, mine.filter((o) => o.tab === v.tab).length > 1 && v.tab !== v.id ? v.tab[0].toUpperCase() + v.tab.slice(1).replace(/-/g, ' ') : v.title]); // views that share a tab are named by it
      const w = S.wiring;
      const wired = !w || w.harnesses.length || w.missing_table || mine.some((v) => v.tab === 'wiring') || bridge.canvases().some((c) => c.kind === 'wiring');
      const news = new Set(fresh().filter((n) => n.tab).map((n) => n.tab));
      const can = new Map([...PLAN, ...MODES].filter(([k]) => k !== 'wiring' || wired)); for (const [k, l] of own) can.set(k, l);
      const pins = store(`veriment_pins_${bridge.pid()}`) || [];
      if (!S.folders) {
        const flatModes = [['design', 'Design'], ['wiring', 'Wiring'], ['checks', 'Checks'], ['build', 'Build'], ['make', 'Make'], ['changes', 'Changes']];
        const pinned = own.filter(([k]) => pins.includes(k));
        const loose = own.filter(([k]) => !pins.includes(k));
        const groupOf = (k) => { const v = mine.find((o) => `view:${o.tab}` === k); return (v && v.group) || (v && (/^(board|harness)$/.test(v.kind) || v.area === 'Electrical') ? 'Electrical' : v && v.kind === 'diagram' ? 'Diagrams' : 'Analysis'); };
        const groups = new Map(); if (wired) groups.set('Electrical', [flatModes[1]]); for (const o of loose) { const g = groupOf(o[0]); groups.set(g, [...(groups.get(g) || []), o]); }
        const flat = [flatModes[0], ...pinned, ...[...groups].flatMap(([g, l]) => (l.length === 1 ? l : [[`group:${g}`, g, l]])), ...flatModes.slice(2)];
        const fKey = JSON.stringify(['flat', flat, [...news], pins]);
        if (fKey !== nav.dataset.key) {
          nav.dataset.key = fKey; closeFolder();
          for (const o of document.querySelectorAll('.mbPop:not(.fdPop)')) o.remove();
          const pin = (k) => { const on = pins.includes(k); const b = btn('', (e) => { e.stopPropagation(); store(`veriment_pins_${bridge.pid()}`, on ? pins.filter((x) => x !== k) : [...pins, k]); tabs(); mark(); }, 'mbPin'); b.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="M9 3h6l-1 6 4 4v2H6v-2l4-4zM12 15v6"/></svg>'; b.setAttribute('aria-pressed', on); b.title = on ? 'Take off the bar' : 'Keep on the bar'; b.setAttribute('aria-label', b.title); return b; };
          const makeFlat = ([k, l, inside]) => {
            if (inside) {
              const g = btn('', () => { const was = !gPop.hidden; for (const o of document.querySelectorAll('.mbPop:not(.fdPop)')) o.hidden = true; for (const ob of nav.querySelectorAll('.mbG')) ob.setAttribute('aria-expanded', 'false'); if (was) return; const r = g.getBoundingClientRect(); gPop.hidden = false; gPop.style.top = `${r.bottom + 6}px`; gPop.style.left = `${Math.max(8, Math.min(r.left, innerWidth - gPop.offsetWidth - 8))}px`; g.setAttribute('aria-expanded', 'true'); }, 'mb mbG');
              g.dataset.group = l; g.append(el('span', '', l)); if (inside.some(([q]) => news.has(q))) g.append(el('span', 'mdTag', 'New')); g.setAttribute('aria-expanded', 'false');
              const gPop = el('div', 'mbPop'); gPop.hidden = true; gPop.dataset.group = l;
              for (const [q, t] of inside) { const it = el('div', 'mbItem'); const b = btn(t, () => { gPop.hidden = true; g.setAttribute('aria-expanded', 'false'); go(q); }, ''); b.dataset.mode = q; if (news.has(q)) b.append(el('span', 'mdTag', 'New')); it.append(b); if (q.startsWith('view:')) { it.append(pin(q)); const x = btn('×', () => { gPop.hidden = true; g.setAttribute('aria-expanded', 'false'); closeTab(q); }, 'mbPin'); x.title = 'Close this view'; x.setAttribute('aria-label', x.title); it.append(x); } gPop.append(it); }
              document.body.append(gPop); return g;
            }
            const b = btn(l, () => go(k), 'mb'); b.dataset.mode = k; if (news.has(k)) b.append(el('span', 'mdTag', 'New')); if (k === 'checks' && badge) b.append(badge);
            if (k.startsWith('view:')) { const x = el('span', 'mdX', '×'); x.title = pins.includes(k) ? 'Take off the bar' : 'Close this tab'; x.onclick = (e) => { e.stopPropagation(); if (pins.includes(k)) { store(`veriment_pins_${bridge.pid()}`, pins.filter((q) => q !== k)); tabs(); mark(); } else closeTab(k); }; b.append(x); } return b;
          };
          sub.replaceChildren(); sub.hidden = true; nav.replaceChildren(...flat.map(makeFlat), plus); mark();
        }
      } else {
        const at = bridge.tab() !== '3d' ? '' : folderOf(S.mode);
        const list = S.folders.folders.map((f) => ({ ...f, show: f.tabs.filter((t) => can.has(t)) })).filter((f) => f.show.length || (f.own && !S.area));
        const lost = [...can.keys()].filter((k) => !list.some((f) => f.show.includes(k))); if (lost.length && list.length) list[list.length - 1].show.push(...lost); // never lose a tab
        const needs = S.folders.next && S.folders.next.who !== 'done' ? S.folders.next.go : ''; const put = hiddenNow(); if (put.length) { const keep = list.filter((f) => !put.includes(f.id) || f.id === at || f.show.includes(needs)); if (keep.length) list.splice(0, list.length, ...keep); }
        const key = JSON.stringify([list, S.folders.at, [...news], pins, at]);
        if (key !== nav.dataset.key) {
          const redo = popFor; nav.dataset.key = key; closeFolder();
          for (const o of document.querySelectorAll('.mbPop:not(.fdPop)')) o.remove();
          const tab = (k, l, one) => {
            const b = btn(l, () => go(k), 'mb'); b.dataset.mode = k; if (news.has(k)) b.append(el('span', 'mdTag', 'New')); if (one) { b.hidden = true; return b; }
            if (!window.__VERIMENT_SNAPSHOT__ || window.__VERIMENT_TRY__) { b.draggable = true; b.ondragstart = (e) => { e.dataTransfer.setData('text/veriment-tab', k); e.dataTransfer.effectAllowed = 'move'; nav.classList.add('drag'); }; b.ondragend = () => nav.classList.remove('drag'); }
            return b;
          };
          const make = (f) => {
            const open = f.id === at; const n = el('div', `fd${open ? ' open' : ''}`); n.dataset.folder = f.id; n.style.setProperty('--fc', `var(--f-${f.color})`); const one = f.show.length === 1;
            const h = btn('', () => { if ((bridge.tab() === '3d' && folderOf(S.mode) === f.id) || !f.show.length) { if (popFor === f.id) { editing = false; closeFolder(); } else { editing = !f.show.length && f.own; openFolder(f.id, h); } return; } const last = (store(`veriment_last_${bridge.pid()}`) || {})[f.id]; go(f.show.includes(last) ? last : f.show[0]); }, 'fdB');
            h.innerHTML = symbol(f.symbol); h.append(el('span', '', f.name)); if (f.done) { const d = el('i', 'fdOk'); d.innerHTML = TICK; d.title = 'Done'; h.append(d); } if (f.show.includes('checks') && badge) h.append(badge); if (!open && f.show.some((t) => news.has(t))) h.append(el('span', 'mdTag', 'New'));
            h.title = open ? `${f.name}: what goes here, and what is left` : `${f.name}${f.for ? `. ${f.for}` : ''}`; h.setAttribute('aria-label', `${f.name} folder${f.done ? ', done' : ''}`); if (open) { h.append(el('i', 'fdV')); h.setAttribute('aria-haspopup', 'dialog'); } h.setAttribute('aria-expanded', 'false');
            n.append(h, ...f.show.map((k) => { const b = tab(k, can.get(k), one); if (!open && !pins.includes(k)) b.hidden = true; return b; }));
            n.ondragover = (e) => { if ([...e.dataTransfer.types].includes('text/veriment-tab')) { e.preventDefault(); n.classList.add('over'); } }; n.ondragleave = (e) => { if (!n.contains(e.relatedTarget)) n.classList.remove('over'); };
            n.ondrop = (e) => { e.preventDefault(); n.classList.remove('over'); nav.classList.remove('drag'); const t = e.dataTransfer.getData('text/veriment-tab'); if (t && !f.tabs.includes(t)) editFolder('move', { id: f.id, tab: t }); };
            return n;
          };
          sub.replaceChildren(); nav.replaceChildren(...list.map(make), plus); room(); mark();
          if (redo) { const escId = window.CSS && CSS.escape ? CSS.escape(redo) : redo.replace(/["\\]/g, '\\$&'); const h = nav.querySelector(`.fd[data-folder="${escId}"] .fdB`); if (h) openFolder(redo, h); }
        }
      }
      const areas = [...new Set([...(S.views || []).map((v) => v.area), ...((S.checks && [...S.checks.checks, ...S.checks.never]) || []).map(checkArea)])].filter((a) => a !== WHOLE).sort();
      areaB.hidden = areas.length < 2 && !S.area;
      const want = JSON.stringify([areas, S.area]);
      if (areaB.dataset.key !== want) { areaB.dataset.key = want; areaB.replaceChildren(new Option('All work', ''), ...[...new Set([...areas, ...(S.area ? [S.area] : [])])].map((a) => new Option(a, a, false, a === S.area))); areaB.value = S.area; }
      areaB.classList.toggle('on', !!S.area); moreNow();
    }
    nav.id = 'mTb';
    const treeB = btn('Parts', () => {
      const opening = !shell.classList.contains('treeOpen');
      if (opening && innerWidth <= 860 && shell.classList.contains('info')) info(false);
      shell.classList.toggle('treeOpen', opening);
      syncPanelBtns();
      drawTree(); aside();
    }, 'fl'); treeB.id = 'mdTreeB'; treeB.setAttribute('aria-pressed', 'false');
    const infoB = btn('Details', () => { info(!shell.classList.contains('info')); if (S.mode === 'design' && shell.classList.contains('info')) card(); }, 'fl'); infoB.id = 'mdInfoB'; infoB.setAttribute('aria-pressed', 'false');
    const exB = btn('Explode', () => { const on = shell.classList.toggle('exp'); exB.classList.toggle('on', on); if (!on) { expR.value = 0; const vp = bridge.vp(); if (vp) vp.setExplode(0); } }, 'fl mdIc'); exB.id = 'mdExB'; exB.title = 'Explode'; exB.setAttribute('aria-label', 'Explode');
    const fit = btn('Fit', () => { const vp = bridge.vp(); if (!vp) return; home = null; if (only) show(null); roomy(vp, true); }, 'fl');
    /** The usual view, a little further back when the 3D area is narrow, so nothing is cut off. */
    /** How far back the camera has to be, from where it looks now, to see the whole model. `fx` and `fy`: how much of the picture is free. */
    function farOff(vp, aspect, fx = 1, fy = 1) {
      const c = vp.camera; const t = vp.controls.target; const b = vp.replaySteps && vp.replaySteps.length ? vp._getVisibleBodiesBox() : vp._bounds; if (!b || b.isEmpty()) return 0;
      c.updateMatrixWorld(); const v = Math.tan((c.fov * Math.PI) / 360); let more = -Infinity; const p = t.clone();
      for (const x of [b.min.x, b.max.x]) for (const y of [b.min.y, b.max.y]) for (const z of [b.min.z, b.max.z]) { p.set(x, y, z).applyMatrix4(c.matrixWorldInverse); more = Math.max(more, Math.abs(p.x) / (v * aspect * 0.86 * fx) + p.z, Math.abs(p.y) / (v * 0.8 * fy) + p.z); }
      return Math.max(1, c.position.distanceTo(t) + more);
    }
    const stepBack = (vp, k) => { const t = vp.controls.target; vp.camera.position.sub(t).multiplyScalar(k).add(t); vp.controls.update(); };
    /** The whole model, as large as fits beside the open panels. */
    const roomy = (vp, reset) => {
      if (reset) vp.setViewPreset('iso'); const c = vp.camera; if (!c || !(vp._lastW > 0)) return; aside(); vp._mdAsp = c.aspect;
      for (let i = 0; i < 2; i++) { const d = farOff(vp, c.aspect, Math.min(1, cam.fx / cam.fit), Math.min(1, cam.fy / cam.fit)); if (d) stepBack(vp, d / c.position.distanceTo(vp.controls.target)); }
    };
    /** When the 3D view changes shape, keep the same angle and the same share of the model in it. */
    new ResizeObserver(() => { const vp = bridge.vp(); if (!vp || !vp.camera || !vp.renderer) return; vp.resize(); const a = vp.camera.aspect; const was = vp._mdAsp; vp._mdAsp = a; if (was && Math.abs(was / a - 1) > 0.005) { const d0 = farOff(vp, was); const d1 = farOff(vp, a); if (d0 && d1) stepBack(vp, d1 / d0); } }).observe(document.getElementById('stage3dMount'));
    let seen = '';
    fit.id = 'mdFit'; fit.classList.add('mdIc'); fit.setAttribute('aria-label', 'See the whole model'); fit.title = 'See the whole model';
    const exp = el('label'); exp.id = 'mdExp';
    const expR = el('input'); Object.assign(expR, { type: 'range', min: 0, max: 100, value: 0 }); expR.setAttribute('aria-label', 'Explode');
    expR.oninput = () => { const vp = bridge.vp(); if (vp) vp.setExplode(+expR.value / 100); };
    exp.append(el('span', '', 'Explode'), expR);
    bridge.bar.prepend(fit, exB, exp); bridge.bar.append(el('span', 'mdSplit'), treeB, infoB);
    for (const [id, t] of [['ctB', 'Cut through the model'], ['msB', 'Measure']]) { const b = document.getElementById(id); if (b) { b.title = t; b.setAttribute('aria-label', t); } }
    const loadNote = el('div'); loadNote.id = 'mdLoad'; loadNote.setAttribute('role', 'status');
    if (window.VMWait) { window.VMWait.init((p) => bridge.api(p)); loadNote.append(window.VMWait.bar('model', 'Loading the 3D model', 'big')); } else loadNote.append(el('span', '', 'Loading the 3D model'), el('i'));
    bridge.host.append(loadNote);
    let there = 0; let loadT = 0;
    function watchLoad() {
      if (loadT || loadNote.hidden) return;
      there = 0;
      loadT = setInterval(() => {
        const e = document.getElementById('e3d');
        if (loadNote.hidden) { clearInterval(loadT); loadT = 0; there = 0; return; }
        there = bridge.up && bridge.up() ? there + 1 : 0;
        if ((e && !e.classList.contains('hi')) || there > 1) { loadNote.hidden = true; clearInterval(loadT); loadT = 0; }
      }, 500);
    }
    const showLoading = () => { loadNote.hidden = false; watchLoad(); };
    watchLoad();
    const back = btn('‹ Back to 3D', () => bridge.show3d()); back.id = 'mdBack';
    const themeB = btn('', () => { const r = document.documentElement; const dark = (r.dataset.theme || (matchMedia('(prefers-color-scheme:dark)').matches ? 'dark' : 'light')) === 'dark'; r.dataset.theme = dark ? 'light' : 'dark'; try { localStorage.setItem('veriment_theme', r.dataset.theme); } catch (_) { /* private window */ } tint(); }, 'bt gh');
    themeB.title = 'Light or dark'; themeB.setAttribute('aria-label', 'Switch between light and dark'); themeB.id = 'mdTheme'; themeB.innerHTML = '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><circle cx="8" cy="8" r="6"/><path d="M8 2a6 6 0 0 1 0 12z" fill="currentColor"/></svg>';
    nav.nextElementSibling.prepend(back, ...[window.__VERIMENT_BUGS__ && window.__VERIMENT_BUGS__.init(bridge, () => (S.mode.startsWith('view:') ? 'a project view' : S.mode))].filter(Boolean), themeB);
    try { const t = localStorage.getItem('veriment_theme'); if (/^(light|dark)$/.test(t)) document.documentElement.dataset.theme = t; } catch (_) { /* private window */ }
    /** The 3D background, views, and highlights follow the page's colors. */
    let lastPageTheme = '';
    function tint() {
      const c = getComputedStyle(bridge.host).backgroundColor;
      if (lastPageTheme !== c) {
        lastPageTheme = c;
        dimPictures(); themePage(); if (pcb) pcb.theme();
      }
      const vp = bridge.vp();
      if (!vp || !vp.scene) return;
      if (vp._mdTint === c) return;
      vp._mdTint = c;
      if (vp.scene.background && vp.scene.background.set) vp.scene.background.set(c);
      vp.renderer.setClearColor(c, 1);
      repaint();
    }
    matchMedia('(prefers-color-scheme:dark)').addEventListener('change', () => tint());
    tint();
    const asideRO = new ResizeObserver(() => aside());
    asideRO.observe(tree); asideRO.observe(side);
    grip(tree, 'the parts list', 'right'); grip(tree, 'the parts list', 'low'); grip(side, 'the details', 'left'); grip(side, 'the details', 'low'); grip(side, 'the details', 'up');
    /** The one next step, and whose turn it is. Closing it hides it until the step changes. */
    const nextB = el('div'); nextB.id = 'mdNext'; nextB.setAttribute('role', 'status'); nextB.hidden = true; bridge.shell.append(nextB);
    function drawNext() {
      const n = (S.folders || {}).next; const key = `veriment_next_${bridge.pid()}`; const id = n ? `${n.who}:${n.text}` : '';
      if (!n || (window.__VERIMENT_SNAPSHOT__ && !window.__VERIMENT_TRY__) || store(key) === id || (n.who !== 'ai' && S.mode === n.go)) { nextB.hidden = true; nextB.dataset.step = ''; shell.classList.remove('hasNext'); return; }
      if (!nextB.hidden && nextB.dataset.step === id) { shell.classList.add('hasNext'); return; }
      nextB.dataset.step = id; nextB.className = n.who;
      const t = el('div'); t.append(el('b', '', n.who === 'you' ? 'Your turn' : n.who === 'ai' ? 'Next' : 'Done'), el('span', '', n.text)); const close = () => { store(key, id); nextB.hidden = true; shell.classList.remove('hasNext'); };
      const run = n.who === 'ai' ? btn('Ask my AI', async () => { run.disabled = true; try { await bridge.api('/comments', { text: n.ask, anchor: {}, picture: '' }); bridge.toast('Sent to your AI'); close(); } catch (_) { run.disabled = false; bridge.toast('That didn’t send. Try again.'); } }, 'bt pri') : btn(n.who === 'you' ? 'Go' : 'See', () => { go(n.go); }, 'bt pri');
      const x = btn('×', close, 'mdNextX'); x.setAttribute('aria-label', 'Hide until the next step'); nextB.replaceChildren(t, run, x); nextB.hidden = false; shell.classList.add('hasNext');
      requestAnimationFrame(() => { if (!nextB.hidden && nextB.offsetHeight) shell.style.setProperty('--nextH', `${nextB.offsetHeight}px`); });
    }
    const pill = el('div'); pill.id = 'mdPill'; bridge.host.parentElement.append(pill);
    /** The one or two things worth knowing before anything is opened. */
    function drawPill() {
      const out = []; const c = S.checks && inArea(S.checks.checks, checkArea); const n = fresh().length;
      const say = (t, tone, run) => { const b = btn('', run, ''); b.append(el('span', tone, t)); out.push(b); };
      const open = () => { if (S.mode !== 'design') go('design'); info(true); card(); };
      if (S.mode === 'design' && rough(bridge.scene())) say('A blockout. The real model isn’t started', '', () => go('blockouts'));
      const v = S.mode === 'wiring' || S.mode.startsWith('view:') ? current() : null; const hl = v && v.values && v.values.headline;
      if (hl && hl.text) say(hl.text, hl.state === 'ok' ? '' : hl.state || '', () => info(true));
      if (n && !v) say(`${n} new`, '', open);
      if (c && S.mode === 'design') { const b = c.filter((k) => TONE[k.status] === 'bad').length; if (b) say(`${plural(b, 'check')} failed`, 'bad', () => go('checks')); }
      pill.replaceChildren(...out);
    }
    shell.classList.add('modes');

    const infoV = btn('Details', () => { info(!shell.classList.contains('info')); }, 'bt'); infoV.id = 'mdInfoV'; infoV.setAttribute('aria-pressed', 'false'); bridge.host.parentElement.append(infoV);
    if (window.MutationObserver) {
      new MutationObserver(() => syncPanelBtns()).observe(shell, { attributes: true, attributeFilter: ['class'] });
      const pdEl = document.getElementById('peekDrawer');
      if (pdEl) new MutationObserver(() => shell.classList.toggle('flagOpen', !pdEl.classList.contains('hi'))).observe(pdEl, { attributes: true, attributeFilter: ['class'] });
    }
    const isFlagOpen = () => { const pd = document.getElementById('peekDrawer'); return !!(pd && !pd.classList.contains('hi')); };
    function closeFlag() { if (isFlagOpen()) { const tg = document.getElementById('pTg'); if (tg) tg.click(); } }
    function closeCmFloat() {
      if (!shell.classList.contains('cmFloat')) return;
      shell.classList.remove('cmFloat');
      if (dock.parentNode === bridge.main) dock.remove();
      bridge.docked(false);
      const cb = document.getElementById('cmBtn');
      if (cb) cb.setAttribute('aria-pressed', 'false');
    }
    function closeBottomTools(keep) {
      if (keep !== 'cut' && INS && INS.cutting()) INS.cut(false);
      if (keep !== 'measure' && INS && INS.measuring()) INS.measure(false);
      if (keep !== 'draw' && bridge.cm && bridge.cm.closeDraw) bridge.cm.closeDraw();
      if (keep !== 'flag') closeFlag();
      if (keep !== 'comments') { closeCmFloat(); if (bridge.cm && bridge.cm.close) bridge.cm.close(); }
    }
    dock.addEventListener('click', (e) => {
      if (shell.classList.contains('cmFloat') && e.target.closest('#cmHead button')) closeCmFloat();
    });
    bridge.bar.addEventListener('click', (e) => {
      const cb = e.target.closest('#cmBtn');
      if (cb && S.mode !== 'design') {
        e.stopPropagation(); e.preventDefault();
        if (shell.classList.contains('cmFloat')) { closeCmFloat(); return; }
        closeBottomTools('comments');
        shell.classList.add('cmFloat');
        bridge.main.append(dock);
        bridge.docked(true);
        cb.setAttribute('aria-pressed', 'true');
        const ta = dock.querySelector('#cmNew textarea');
        if (ta) requestAnimationFrame(() => ta.focus());
        return;
      }
      const dw = e.target.closest('#dwBtn');
      if (dw && !shell.classList.contains('drawing')) closeBottomTools('draw');
    }, true);
    document.addEventListener('click', (e) => {
      if (e.target.closest('#mFlg')) { closeBottomTools('flag'); return; }
      if (e.target.closest('#pTg') && !isFlagOpen()) { closeBottomTools('flag'); return; }
      if (e.target.closest('#pFl')) {
        closeBottomTools('comments');
        queueMicrotask(() => { if (S.mode === 'design') { info(true); shell.classList.add('writing'); const ta = side.querySelector('#cmNew textarea'); if (ta) ta.focus(); } });
        return;
      }
      if (e.target.closest('.cmPin')) {
        queueMicrotask(() => { if (S.mode === 'design') info(true); });
      }
    }, true);
    const areaB = el('select'); areaB.id = 'mdArea'; areaB.hidden = true; areaB.setAttribute('aria-label', 'Show work from');
    areaB.onchange = () => { S.area = areaB.value; store(`veriment_area_${bridge.pid()}`, S.area); tabs(); if (S.mode.startsWith('view:') && !inTab(S.mode).length) go('design'); else { DRAWN(); if (S.mode === 'wiring' || S.mode.startsWith('view:')) rest(); } };
    /** The buttons nobody needs all the time live in one menu, so the folders get the room. */
    const more = el('div'); more.id = 'mdMore'; more.hidden = true; more.setAttribute('role', 'dialog'); more.setAttribute('aria-label', 'More');
    function closeMore() { more.hidden = true; moreB.setAttribute('aria-expanded', 'false'); }
    const moreB = btn('', () => { const opening = more.hidden; if (opening) { shut(); editing = false; closeFolder(); closeGroupPops(); } more.hidden = !opening; moreB.setAttribute('aria-expanded', String(opening)); if (opening) { const r = moreB.getBoundingClientRect(); more.style.top = `${r.bottom + 6}px`; more.style.left = `${Math.max(8, Math.min(r.right - 236, innerWidth - 244))}px`; } }, 'bt gh'); moreB.id = 'mdMoreB'; moreB.setAttribute('aria-expanded', 'false');
    const label = (b, t) => { if (b) { b.classList.remove('sq'); b.append(el('span', '', t)); more.append(b); } };
    more.append(areaB); label(document.getElementById('bgB'), 'Something’s wrong?'); label(themeB, 'Light or dark'); label(document.getElementById('fsB'), 'Full screen');
    more.addEventListener('click', (e) => { if (e.target.closest('button')) closeMore(); }); areaB.addEventListener('change', () => closeMore());
    addEventListener('pointerdown', (e) => { if (!more.hidden && !more.contains(e.target) && !moreB.contains(e.target)) closeMore(); }, true); addEventListener('keydown', (e) => { if (e.key === 'Escape' && !more.hidden) { e.preventDefault(); closeMore(); moreB.focus(); } });
    document.body.append(more); nav.nextElementSibling.append(moreB);
    const moreNow = () => { moreB.innerHTML = '<svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><circle cx="3" cy="8" r="1.4"/><circle cx="8" cy="8" r="1.4"/><circle cx="13" cy="8" r="1.4"/></svg>'; if (S.area) moreB.append(el('span', '', S.area)); moreB.classList.toggle('on', !!S.area); moreB.title = S.area ? `Showing ${S.area} only` : 'More'; moreB.setAttribute('aria-label', moreB.title); }; moreNow();
    const swap = btn('Larger 3D', () => { const on = shell.classList.toggle('swap'); swap.textContent = on ? 'Back to diagram' : 'Larger 3D'; requestAnimationFrame(() => { const vp = bridge.vp(); if (vp) { vp.resize(); if (only) frame([...only]); else roomy(vp, true); } if (D && !on) D.fit(); }); }, 'fl'); swap.id = 'vwSwap';
    bridge.bar.prepend(swap);
    if (window.__VERIMENT_PLAY__) PY = window.__VERIMENT_PLAY__.init({ vp: hook, host: bridge.host }, { step: () => { const v = current(); if (v && v.kind === 'play') drawRun(v); } });
    if (window.__VERIMENT_BUILD3D__) B3 = window.__VERIMENT_BUILD3D__.init({ vp: hook, host: bridge.host }, { step: (i) => { S.screw = ''; S.picked = ''; toStep(i); }, moving: (v) => { S.moving = v; if (S.mode === 'build' && S.step >= 0 && S.asm && S.asm.steps) lightStep(); } });
    if (window.__VERIMENT_DIFF3D__) DF = window.__VERIMENT_DIFF3D__.init({ vp: hook });
    if (window.__VERIMENT_INSPECT__) {
      const c = document.getElementById('ctB'); const m = document.getElementById('msB');
      INS = window.__VERIMENT_INSPECT__.init({ vp: hook, host: bridge.host }, () => { c.classList.toggle('on', INS.cutting()); m.classList.toggle('on', INS.measuring()); shell.classList.toggle('tooling', INS.cutting() || INS.measuring()); });
      if (INS) for (const [b, run] of [
        [c, () => { const want = !INS.cutting(); if (want) closeBottomTools('cut'); INS.cut(want); }],
        [m, () => { const want = !INS.measuring(); if (want) closeBottomTools('measure'); INS.measure(want); }],
      ]) if (b) b.addEventListener('click', (e) => { e.stopPropagation(); e.preventDefault(); run(); }, true);
    }
    P = window.__VERIMENT_PLAN__ ? window.__VERIMENT_PLAN__.init(bridge, { split: divide, go: (k) => go(k), loading: showLoading, fit: () => { const v = bridge.vp(); if (v) { v.resize(); roomy(v, true); } }, changed: async () => { try { S.folders = await bridge.api('/folders'); tabs(); } catch (_) { /* the next look gets it */ } } }) : null;
    tabs();

    function mark() {
      const off = bridge.tab() !== '3d';
      for (const b of [...nav.querySelectorAll('[data-mode]'), ...sub.children, ...document.querySelectorAll('.mbPop:not(.fdPop) .mbItem>[data-mode]')]) {
        const on = !off && b.dataset.mode === S.mode;
        (b.closest('.mbItem') || b).classList.toggle('on', on);
        if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
      }
      for (const g of nav.querySelectorAll('.mbG')) {
        const at1 = off ? null : [...document.querySelectorAll('.mbPop:not(.fdPop)')].filter((o) => o.dataset.group === g.dataset.group).map((o) => o.querySelector('.mbItem.on>button'))[0];
        const inside = !!at1;
        g.classList.toggle('on', inside);
        if (g.firstChild) g.firstChild.textContent = inside ? at1.firstChild.textContent : g.dataset.group;
      }
      const at = nav.querySelector('.fd.open') || nav.querySelector('.mb.on'); if (at) { const on = nav.querySelector('.mb.on:not([hidden])') || at; nav.scrollLeft = on.offsetLeft - nav.offsetLeft - (nav.clientWidth - on.offsetWidth) / 2; } // a narrow window scrolls the tabs
    }

    function top() {
      if (!shell.classList.contains('swap')) swap.textContent = 'Larger 3D';
      const page = bridge.tab() !== '3d';
      if (page) {
        closeMore(); shut(); editing = false; closeFolder(); closeGroupPops(); closeCmFloat(); closeFlag();
        if (pcb) { pcb.stop(); pcb = null; delete viewBox.dataset.key; }
      }
      shell.classList.toggle('page', page);
      shell.classList.toggle('inDesign', S.mode === 'design');
      tabs(); drawPill();
      mark();
    }

    function go(mode, stay) {
      closeMore(); shut(); editing = false; closeFolder(); closeGroupPops(); closeCmFloat(); closeFlag();
      const same = mode === S.mode;
      if (!same) {
        if (bridge.cm && bridge.cm.closeDraw) bridge.cm.closeDraw();
        const v = bridge.vp(); if (v && v.setHoveredTarget) v.setHoveredTarget(null, false); const chip = document.getElementById('hoverChip'); if (chip) chip.classList.add('hi');
      }
      if (!same && S.group) { S.group = null; drawTree(); }
      if (!same && mode === 'build') { S.hadTree = shell.classList.contains('treeOpen'); if (innerWidth > 860) { shell.classList.add('treeOpen'); syncPanelBtns(); } }
      if (!same && S.mode === 'build') { if (B3) B3.close(); S.screw = ''; shell.classList.remove('building', 'stepPlay'); treeB.textContent = 'Parts'; if (!S.hadTree) { shell.classList.remove('treeOpen'); syncPanelBtns(); } }
      const page = bridge.tab() !== '3d';
      const leaving = S.mode; S.mode = mode; shell.classList.toggle('making', mode === 'make'); { const h = folderOf(mode); if (h) store(`veriment_last_${bridge.pid()}`, { ...(store(`veriment_last_${bridge.pid()}`) || {}), [h]: mode }); }
      const plan = /^(goals|blockouts)$/.test(mode); shell.classList.toggle('planning', plan); if (P) P.show(plan ? mode : '');
      if (plan && INS) { if (INS.cutting()) INS.cut(false); if (INS.measuring()) INS.measure(false); }
      if (leaving === 'blockouts' && !same) { const l = bridge.scenes(); const m = Math.max(0, l.findIndex((x) => isModel(x) && !rough(x))); if (l[m] && l[m].scene_id !== (bridge.scene() || {}).scene_id) { showLoading(); bridge.openScene(m); } } // back to the real model
      if (!same) {
        turn++;
        expR.value = 0; { const vp = bridge.vp(); if (vp && vp.explodeFrac) vp.setExplode(0); }
        if (PY) { PY.close(); run = null; shell.classList.remove('playing'); delete viewBox.dataset.key; }
        if (motion) motion.home(); // checks, wires and steps are about the drawn pose
        show(null);
        shell.classList.remove('tall');
        body.scrollTop = 0;
      }
      if (page && !stay) bridge.show3d();
      if (!same && mode !== 'checks') { const all = bridge.scenes(); const m = all.findIndex(isModel); if (m >= 0 && all.some((x) => x.scene_id === (bridge.scene() || {}).scene_id && !isModel(x) && !/replay|assembleab/i.test(x.kind || ''))) bridge.openScene(m); } // solved results belong to Checks
      top();
      const lit = mode === 'wiring' || mode.startsWith('view:');
      if (!same) { S.openItem = lit ? '' : S.openItem; const v = lit && current(); info(plan ? false : mode === 'design' ? !!S.picked : !v || v.layout === 'card' || v.problems.length > 0); }
      if (!same || page) { DRAWN(); if (lit) { if (D) D.pick(null); rest(); } if (mode === 'checks' && S.openItem) showCheck(); }
      bridge.docked(mode === 'design');
      if (!same) drawTree();
      if (!same && mode === 'make') info(true);
      if (!same && mode === 'build' && S.asm && S.asm.steps) { info(true); if (!S.guideOn) play(S.step, false); }
      if (!same) endCompare();
      if ((!same || !S.changes) && mode === 'changes') { S.changes = null; S.tree = null; S.openItem = ''; lastPayloads.delete('changes'); lastPayloads.delete('cad_tree'); drawChanges(); }
      if (!same || (mode === 'changes' && !S.changes)) load(mode === 'changes' || mode === 'checks');
      requestAnimationFrame(() => { const vp = bridge.vp(); if (vp) vp.resize(); });
    }

    let loading = 0;
    let inFlight = 0;
    let treeDue = false;
    let ticks = 0;
    let first = true;
    const lastPayloads = new Map();
    /** Fetch what the current mode shows. The tree, checks and wiring are shared by all of them. */
    async function load(fresh_) {
      const pid = bridge.pid();
      if (!pid) return;
      const mine = ++loading;
      const model = encodeURIComponent((bridge.scene() || {}).scene_id || '');
      const get = async (p, fallback) => { try { return await bridge.api(p); } catch (_) { return fallback; } };
      const jobs = [];
      let changed = false;
      const track = (k, val, force) => { const s = JSON.stringify(val); if (force || lastPayloads.get(k) !== s) { lastPayloads.set(k, s); changed = true; return true; } return false; };
      if (fresh_ || !S.parts.length) jobs.push(get(`/tree?model=${model}`, { parts: [], measures: {} }).then((r) => () => { if (track('tree', r, !S.parts.length)) { S.parts = r.parts; S.sizes = r.measures; S.groups = r.groups || []; learnPrefix(); } }));
      if (fresh_ || !S.checks) jobs.push(get(`/checks?model=${model}`, { checks: [], never: [] }).then((r) => () => { if (track('checks', r, !S.checks)) S.checks = r; }));
      if (fresh_ || !S.wiring) jobs.push(get(`/wiring?model=${model}`, { harnesses: [], wires: [], tables: [] }).then((r) => () => { if (track('wiring', r, !S.wiring)) S.wiring = r; }));
      if (fresh_ || !S.views) jobs.push(get('/views', { views: [] }).then((r) => () => { if (track('views', r.views, !S.views)) S.views = r.views; }));
      if (fresh_ || !S.folders) jobs.push(get('/folders', S.folders).then((r) => () => { if (r && track('folders', r, !S.folders)) S.folders = r; }));
      const t0 = ticks;
      jobs.push(get('/progress', { progress: S.progress }).then((r) => () => { if (t0 === ticks && track('progress', r.progress)) S.progress = r.progress; })); // a step ticked meanwhile is newer
      if (S.mode === 'changes') jobs.push(get('/changes', { edits: [], outdated: [], links: [], git: { found: false } }).then((r) => () => { if (track('changes', r, !S.changes)) S.changes = r; }));
      if (S.mode === 'changes') jobs.push(get('/cad_tree', { commits: [] }).then((r) => () => { const first1 = !S.tree; if (track('cad_tree', r, !S.tree)) S.tree = r; if (first1 && !S.cmp && r.commits) { const c = r.commits.find((q) => q.cad.length && q.from.length); if (c) { S.openItem = c.id; compareCad(c.from[0], c.id, c.id, true); } } }));
      inFlight++;
      const set = await Promise.all(jobs).finally(() => { inFlight--; });
      if (mine !== loading || pid !== bridge.pid()) return;
      if (lastPayloads.get('mode') !== S.mode) { lastPayloads.set('mode', S.mode); changed = true; }
      set.forEach((f) => f());
      if (!changed && !first) return; // redrawing would undo what the user has just opened
      const start = first && S.folders && S.mode === 'design' && !bridge.scenes().some((x) => isModel(x) && !rough(x)) ? { requirements: 'goals', blockout: 'blockouts' }[S.folders.at] : ''; first = false;
      if (start) { top(); go(start); return; } // a new project opens where the work is
      drawTree(); top(); sendModel();
      const at = body.scrollTop;
      await DRAWN();
      body.scrollTop = at;
      if (S.mode === 'checks' && S.openItem) showCheck();
    }

    if (!window.__VERIMENT_SNAPSHOT__) {
      setInterval(() => { if (!document.hidden && !S.working) sync(); }, 15000);
      setInterval(async () => { // another chat may have added or changed a view
        if (document.hidden || S.working || inFlight || !bridge.pid()) return;
        const pid = bridge.pid(); let r; let fo; try { [r, fo] = await Promise.all([bridge.api('/views'), bridge.api('/folders')]); } catch (_) { return; }
        if (pid === bridge.pid() && fo && !editing && JSON.stringify(fo) !== JSON.stringify(S.folders)) { S.folders = fo; lastPayloads.set('folders', JSON.stringify(fo)); tabs(); }
        if (pid !== bridge.pid() || JSON.stringify(r.views) === JSON.stringify(S.views)) return;
        S.views = r.views; lastPayloads.set('views', JSON.stringify(r.views)); top(); if (S.mode === 'design' || inTab(S.mode).length || S.mode.startsWith('view:')) { const at = body.scrollTop; DRAWN(); body.scrollTop = at; }
      }, 5000);
      setInterval(() => { if (!document.hidden && !S.working && !inFlight && S.mode === 'changes' && S.changes && (S.changes.links || []).some((a) => a.state === 'checking')) load(); }, 3000);
    }

    let treeFindT = 0;
    find.oninput = () => { clearTimeout(treeFindT); treeFindT = setTimeout(() => { S.filter = find.value.trim(); drawTree(); elsewhere(); }, 80); };
    find.onkeydown = (e) => {
      if (e.key === 'Escape' && find.value) { e.stopPropagation(); clearTimeout(treeFindT); find.value = ''; S.filter = ''; drawTree(); elsewhere(); return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        const list = [...partsBox.querySelectorAll('.mdRow .mdName')];
        if (!list.length) return;
        e.preventDefault();
        (e.key === 'ArrowDown' ? list[0] : list[list.length - 1]).focus();
      }
    };
    partsBox.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
      const list = [...partsBox.querySelectorAll('.mdRow .mdName')];
      const i = list.indexOf(document.activeElement);
      if (i < 0) return;
      e.preventDefault();
      const next = i + (e.key === 'ArrowDown' ? 1 : -1);
      if (next < 0) find.focus(); else if (next < list.length) list[next].focus();
    });
    /** The same words in every CAD file on this computer: file names, bodies, materials and notes. */
    const farBox = el('div'); farBox.id = 'mdAway'; tree.append(farBox); let awayT = 0;
    function elsewhere() {
      clearTimeout(awayT); const q = S.filter; if (q.length < 3 || window.__VERIMENT_SNAPSHOT__) { farBox.replaceChildren(); return; }
      const pid = bridge.pid();
      awayT = setTimeout(async () => {
        let d; try { d = await bridge.api(`/find?q=${encodeURIComponent(q)}`); } catch (_) { return; } if (S.filter !== q || pid !== bridge.pid()) return; const rows = d.rows.slice(0, 20); const bodiesIn = (r) => (r.project === d.here ? S.parts.filter((p) => p.part_file === r.path).flatMap((p) => p.bodies) : []);
        farBox.replaceChildren(...(rows.length ? [el('h3', '', 'Files'), ...rows.map((r) => { const bs = bodiesIn(r); const n = el(bs.length ? 'button' : 'div', 'mdFind'); if (bs.length) n.onclick = () => show(bs, 'show'); n.append(el('b', '', file(r.path)), el('div', 'mdNote', [r.project === d.here ? '' : r.project, r.revision === 'In work' ? '' : r.revision, r.kind === 'file' ? '' : r.match].filter(Boolean).join(' · '))); n.title = r.path; return n; })] : []));
      }, 350);
    }

    return {
      dock, top, go,
      mode: () => S.mode,
      picked: (p) => pick(p),
      /** The 3D view finished drawing a scene. */
      there: () => { loadNote.hidden = true; }, // asked for the model that is already up
      drawn: () => { loadNote.hidden = true; expR.value = 0; hook(); tint(); { const id = `${bridge.pid()}/${(bridge.scene() || {}).scene_id}`; if (id !== seen && bridge.vp()) { seen = id; bridge.vp().resize(); roomy(bridge.vp(), true); } } repaint(); if (INS) INS.reset(); if (S.asm && S.mode !== 'checks') { if (S.mode === 'build') loadPlan(); else S.asm = null; } load(true); if (S.mode === 'checks') drawChecks(); if ((S.mode === 'wiring' || (S.mode || '').startsWith('view:')) && !S.openItem) rest(); if (motion) motion.drawn(); if (PY && run) { const v = current(); if (v && v.kind === 'play') PY.open(run, v.speed); } },
      repaint,
      hiddenChanged: () => { if (S.mode && !treeDue) { treeDue = true; requestAnimationFrame(() => { treeDue = false; drawTree(); }); } }, // hiding a part reports once per body
      project: () => {
        if (bridge.cm && bridge.cm.closeDraw) bridge.cm.closeDraw();
        clearTimeout(asmTimer); clearTimeout(volT); clearTimeout(askT); clearTimeout(awayT); clearTimeout(treeFindT); clearTimeout(makeFindT); clearTimeout(resizeT);
        turn++; loading++;
        if (B3) B3.close();
        endCompare();
        if (pcb) { pcb.stop(); pcb = null; }
        if (PY) { PY.close(); run = null; shell.classList.remove('playing'); }
        if (INS) INS.reset();
        if (motion) motion.project();
        if (treeRO) { treeRO.disconnect(); treeRO = null; }
        shut(); editing = false; closeFolder(); closeGroupPops(); closeMore(); closeCmFloat(); closeFlag(); folderDrafts.clear();
        D = null; frameEl = null; painted = null; delete viewBox.dataset.key; viewBox.replaceChildren(); viewBox.hidden = true;
        shell.classList.remove('hasView', 'viewPage', 'no3d', 'quiet', 'swap', 'building', 'stepPlay', 'making', 'planning', 'picked', 'writing', 'tall', 'comparing', 'exp', 'hasNext', 'cmFloat', 'flagOpen');
        exB.classList.remove('on'); expR.value = 0; treeB.textContent = 'Parts'; syncPanelBtns();
        nextB.hidden = true; nextB.dataset.step = '';
        usedIn.clear(); drafts.clear(); talks.clear(); svgCache.clear(); lastPayloads.clear();
        bodyToPart = new Map(); worstCache = { ref: null, val: null };
        find.value = ''; farBox.replaceChildren();
        Object.assign(S, {
          group: null, sheet: {}, parts: [], sizes: {}, groups: [], picked: '', at: null,
          checks: null, wiring: null, changes: null, views: null, folders: null, view: '',
          area: store(`veriment_area_${bridge.pid()}`) || '', progress: {}, openItem: '',
          guide: 0, page: 0, sync: null, notes: {}, sure: '', working: '', workText: '',
          failed: null, field: '', fieldState: {}, lit: '', asm: null, asmWait: 0,
          step: -1, screw: '', guideOn: false, wantStep: '', moving: false,
          tree: null, treeAll: false, cmp: null, compute: undefined, computeOpen: false,
          make: null, makeOf: '', makeFind: '', makeKind: '', makeOpen: '', makeDear: false,
          makeShops: false, makeFold: false, filter: '', checkFind: '', checkFilter: '',
        });
        S.open.clear(); S.unfolded.clear();
        count(); sync(); if (P) P.reset();
        showLoading(); marks = new Map(); only = null;
        if (S.mode) { DRAWN(); if (S.mode !== 'design') go('design'); first = true; load(true); }
      },
    };
  }

  window.__VERIMENT_MODES__ = { init, pages, nice, pinRows };
})();
