import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";

const html=fs.readFileSync(new URL("./index.html",import.meta.url),"utf8");
const js=fs.readFileSync(new URL("./app.js",import.meta.url),"utf8");

test("futures panel contains live controls and no simulation interface",()=>{
  assert.ok(html.includes('id="futuresLiveOn"')&&html.includes('id="futuresLiveOff"'));
  assert.ok(html.includes('id="panel-futures"'));
  for(const term of ["futuresResume","futuresPause","futuresPaperWalletCard","futuresPaperEquity","开启模拟交易","关闭模拟交易"])
    assert.ok(!html.includes(term),term);
  assert.ok(!js.includes("futuresControl("));
  assert.ok(!js.includes("simulatedBalance"));
});

test("real Binance futures wallet balances remain visible",()=>{
  for(const id of ["futuresRealWalletCard","futuresRealUsdt","futuresFreeUsdt",
    "futuresRealUsdc","futuresFreeUsdc","futuresRealTotal","futuresWalletState"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.futuresWallet","assets.USDT","assets.USDC","usdt.walletBalance",
    "usdc.walletBalance","usdt.availableBalance","usdc.availableBalance"])
    assert.ok(js.includes(field),field);
});

test("live-only status and trade history do not fall back to paper PnL",()=>{
  for(const id of ["futuresState","futuresLiveState","futuresPositions","futuresClosed",
    "futuresPnL","futuresPositionList","futuresHistory","futuresLossStreak"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.livePositions","s.liveTrades","s.liveRealizedPnL",
    "s.liveClosedTrades","s.liveConsecutiveLosses"])
    assert.ok(js.includes(field),field);
  assert.ok(!js.includes("s.simulatedPnL"));
  assert.ok(!js.includes("s.simulatedBalance"));
});

test("real trading requires explicit confirmation; automatic consecutive-loss lock is disabled in entry-only mode",()=>{
  assert.ok(js.includes('futuresLiveControl(true)')&&js.includes('futuresLiveControl(false)'));
  assert.ok(js.includes('action:enabled?"live_on":"live_off"'));
  assert.ok(js.includes('s.dailyStopLossLimit==null?null:Number(s.dailyStopLossLimit)'));
  assert.ok(js.includes('lossLimit===null?"不启用自动止损次数锁定"'));
  assert.ok(!js.includes('Number(s.dailyStopLossLimit)||10'));
  assert.ok(js.includes('liveOn.disabled=futuresBusy||!liveReady||s.liveHalted===true||s.halted===true||liveEnabled'));
  assert.ok(js.includes('liveOff.disabled=futuresBusy||!liveReady||!liveEnabled'));
});

test("signal direction and current strategy panel remain available",()=>{
  assert.ok(html.includes('id="eSignal"'));
  assert.ok(html.includes('id="eReason"'));
  assert.ok(html.includes('id="eLiveModelName"'));
  assert.ok(js.includes('put("eSignal"'));
});

test("live readiness code is not shown as an unresolved restriction after owner confirmation",()=>{
  assert.ok(js.includes('blocker==="ready_for_explicit_owner_confirmation"&&live'));
  assert.ok(js.includes("负责人确认已生效；实盘下单开关已开启"));
  assert.ok(js.includes('blocker==="ready_for_explicit_owner_confirmation"&&!live'));
  assert.ok(js.includes("等待你在 App 点击“开启实盘”完成最终确认"));
  assert.ok(js.includes('else if(blocker) notice="实盘尚未满足开启条件："+blocker'));
});

test("live panel accurately displays structural TP-only for new entries and preserves old manual positions",()=>{
  assert.ok(html.includes("新开仓由机器人设置一个结构位止盈委托，不创建止损委托；已有持仓不自动补设或改动保护单。"));
  assert.ok(js.includes("未记录（旧仓手动管理）"));
  assert.ok(html.includes("每日亏损锁定"));
  assert.ok(html.includes("不启用"));
  assert.ok(html.includes("新开仓：结构位自动止盈，不设置止损"));
  assert.ok(html.includes("新开仓自动止盈，不设置止损"));
  assert.ok(js.includes('put("futuresSignalStops","新开仓：结构位自动止盈；不设置止损")'));
});

test("BTCUSDC page connection badge follows futures status, not EVENT10, and polling has a timeout",()=>{
  assert.ok(js.includes('if(location.hash==="#futures")return;'));
  assert.ok(js.includes('setHeaderConnection(true,"永续服务已连接")'));
  assert.ok(js.includes('setHeaderConnection(false,"永续连接异常")'));
  assert.ok(js.includes('setTimeout(()=>controller.abort(),8000)'));
  assert.ok(js.includes('e?.name==="AbortError"?"状态接口请求超时（8秒）"'));
});

test("live panel exposes current signal scan and concrete no-entry diagnostics",()=>{
  for(const id of ["futuresSignalStatus","futuresSignalSide","futuresSignalPrices","futuresSignalStops",
    "futuresCheck30m","futuresCheck15m","futuresCheck5m","futuresCheck1m","futuresSignalReason"])
    assert.ok(html.includes('id="'+id+'"'),id);
  for(const field of ["s.liveSignal","scan.reason","scan.checks","scan.updatedAt"])
    assert.ok(js.includes(field),field);
});

test("futures check cards never pass an empty CSS class token",()=>{
  assert.ok(js.includes('const tone=/^通过/.test(message)?"pass":/^未满足|等待|数据不足/.test(message)?"wait":null;'));
  assert.ok(js.includes("if(tone)card.classList.add(tone);"));
  assert.ok(!js.includes('card.classList.add(/^通过/.test(message)?"pass":/^未满足|等待|数据不足/.test(message)?"wait":"")'));
});

test("live panel diagnostics are wired to V5.6 four timeframes, not legacy 3m",()=>{
  for(const id of ["futuresCheck30m","futuresCheck15m","futuresCheck5m","futuresCheck1m"]) assert.ok(html.includes(`id="${id}"`),id);
  assert.ok(!html.includes("futuresCheck3m"));
  assert.ok(js.includes('["30m","15m","5m","1m"].map(tf=>tf+'));
  for(const key of ["30m趋势","15m趋势确认","5m入场形态","1m入场确认"]) assert.ok(js.includes(key),key);
  assert.ok(js.includes("scan.klineCount") && js.includes("scan.requiredKlines"));
});

test("front-end entry rules follow the live backend version and never retain stale hardcoded versions",()=>{
  assert.ok(html.includes('id="futuresChecks" aria-label="当前策略入场判断"'));
  assert.ok(html.includes('id="futuresEntryRules"'));
  assert.ok(html.includes("15分钟辅助方向（不作硬性否决）"));
  assert.ok(html.includes("5分钟入场形态（必须通过）"));
  assert.ok(html.includes("1分钟入场确认（必须通过）"));
  assert.ok(js.includes('const activeStrategyVersion=scan.strategyVersion||s.strategyVersion||null;'));
  assert.ok(js.includes('const versionLabel=activeStrategyVersion||"版本待核验";'));
  assert.ok(js.includes('put("futuresEntryRules",activeStrategyVersion'));
  assert.ok(js.includes("策略版本待核验：服务端尚未返回有效版本，暂不展示具体版本规则。"));
  assert.ok(!html.includes("V5.6入场规则"));
  assert.ok(!html.includes('aria-label="V5.6入场策略判断"'));
  assert.ok(js.includes('scan.strategyVersion||s.strategyVersion||"版本待核验"'));
  assert.ok(!js.includes('scan.strategyVersion||s.strategyVersion||"V5.3"'));
  assert.ok(js.includes('const APP_VERSION="1.5.1"'));
});
