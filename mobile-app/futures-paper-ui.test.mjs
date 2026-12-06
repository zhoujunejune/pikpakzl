import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const html=fs.readFileSync(new URL("./index.html",import.meta.url),"utf8");
const js=fs.readFileSync(new URL("./app.js",import.meta.url),"utf8");

test("BTCUSDC futures panel has visible enable/disable controls",()=>{
  assert.ok(html.includes('id="futuresResume"')&&html.includes("开启模拟交易"));
  assert.ok(html.includes('id="futuresPause"')&&html.includes("关闭模拟交易"));
  assert.ok(html.includes('id="panel-futures"'));
  assert.ok(js.includes('addEventListener("click",()=>void futuresControl("pause"))'));
  assert.ok(js.includes('addEventListener("click",()=>void futuresControl("resume"))'));
  assert.ok(js.includes('body:JSON.stringify({action})'));
});

test("paper wallet displays initial balance, balance, equity and available margin",()=>{
  for(const id of ["futuresPaperEquity","futuresPaperStarting","futuresPaperBalance",
    "futuresPaperFree","futuresPaperReserved","futuresPaperUnrealized","futuresPaperRealized"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.startingBalance","s.simulatedBalance","s.simulatedPnL",
    "s.paperFreeMargin","s.paperReservedMargin","estimatedNetPnl"])
    assert.ok(js.includes(field),field);
  assert.ok(js.includes("paperBalance+floatingPnl"));
});

test("total PnL and closed count use cumulative backend fields",()=>{
  assert.ok(js.includes('put("futuresPnL",futuresMoney(s.simulatedPnL))'));
  assert.ok(js.includes('put("futuresClosed",String(s.closedTrades??closed.length))'));
});

test("paper controls remain isolated and live controls are explicit",()=>{
  assert.ok(js.includes('const canControl=s.mode==="paper"&&s.workerRunning===true&&ctl.emergency_stop!==true'));
  assert.ok(js.includes('resume.disabled=futuresBusy||!canControl||ctl.entry_enabled!==false'));
  assert.ok(js.includes('pause.disabled=futuresBusy||!canControl||ctl.entry_enabled!==true'));
  assert.ok(html.includes('id="futuresLiveOn"')&&html.includes('id="futuresLiveOff"'));
  assert.ok(js.includes('futuresLiveControl(true)')&&js.includes('futuresLiveControl(false)'));
  assert.ok(js.includes('action:enabled?"live_on":"live_off"'));
});

test("live switch buttons are recalculated after refresh releases the busy lock",()=>{
  assert.ok(js.includes("function syncFuturesButtons(){"));
  assert.ok(js.includes("futuresSnapshot=s;"));
  const start=js.indexOf("async function refreshFutures()");
  const end=js.indexOf("async function futuresControl(action)",start);
  const refresh=js.slice(start,end);
  assert.ok(refresh.includes("futuresSnapshot=null;"));
  assert.ok(refresh.includes('futuresBusy=false;\n  $("futuresRefresh").disabled=false;'));
  assert.ok(refresh.includes("syncFuturesButtons();"));
  assert.ok(refresh.indexOf("futuresBusy=false;")<refresh.lastIndexOf("syncFuturesButtons();"));
});
