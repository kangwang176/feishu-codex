// Optional offline browser regression. Run from the repository root.
// npm install --prefix build/ui-test jsdom@26.1.0
// node tests/test_web_ui.cjs
const {JSDOM}=require("../build/ui-test/node_modules/jsdom"),fs=require("fs"),assert=require("node:assert/strict");

function fixture(){
const dom=new JSDOM(fs.readFileSync("web/index.html","utf8"),{url:"http://127.0.0.1:19510/",runScripts:"outside-only",pretendToBeVisual:true});
const win=dom.window,doc=win.document,$=id=>doc.getElementById(id),tick=()=>new Promise(r=>setImmediate(r));
const roles=["main","review","风控员","研究员"].map((key,i)=>({key,name:["主会话","独立复核"][i]||key,custom:i>1,duty:"demo",bound:true,model:"demo",selected:i===2,status:"空闲",owner:"desktop",ownerLabel:"桌面已加载",activity:"idle"}));
const state={devices:[],requests:[],logs:[],codex:'ok',online:true,paired:true,startup:false,tray:false,roles,running:true,phase:"空闲",folder:"project",task:{number:9,mode:"指定复核",source:"飞书",clock:"20:30:05",events:[["20:30","复核","正在处理"]],cards:[],nodes:[{name:"复核",label:"进行中",state:"run"}]}};

 return {win,doc,$,tick,state,roles};
}

async function workspace(){
 const {win,doc,$,tick,state,roles}=fixture();
 try{
let calls=[];win.localStorage.setItem('feishu-codex.browser.v1','fake');
win.scrollTo=()=>{};win.confirm=()=>true;win.fetch=async(path,opts)=>{
 assert.equal(opts.headers.Authorization,"Bearer fake");
 let data=JSON.parse(opts.body);calls.push([path,data]);
 return {ok:true,json:async()=>path==="/api/access/status"?{authorized:true}:path==="/api/state"?state:{rows:[["Codex","<img src=x onerror='danger()'>"]],text:"loaded"}};
};
win.eval(fs.readFileSync("web/ui.js","utf8"));

 await tick();
 assert($("exit").disabled); assert.equal($("loaded").textContent,"4");assert.equal($("count").textContent,"4");assert.equal(win.location.hash,"");
 assert.equal($("nodes").children.length,1);
 assert(!$("firstReview").hidden);
 $("copyExample").click();await tick();assert($("copyNote").textContent.includes("手动"));
 let copied="";
 Object.defineProperty(win.navigator,"clipboard",{value:{writeText:async text=>{copied=text}}});
 $("copyExample").click();await tick();
 assert(copied.startsWith("复核：")&&copied.includes("73"));
 assert(!calls.some(([p])=>p==="/api/submit"));
 state.feishuProject="其他项目";state.feishuRoles=[];$("reload").click();await tick();
 assert($("firstReview").hidden);
 state.feishuProject="";$("reload").click();await tick();
 $("stop").click();await tick();assert(calls.some(([p,d])=>p==="/api/stop"&&d.number===9));
 state.running=false;$("reload").click();await tick();
 doc.querySelector('[data-page="agents"]').click();assert.equal($("roster").children.length,4);
 $("roster").querySelector("button").click();assert.equal($("role").value,"main");assert.equal($("transport").value,"desktop");
 doc.querySelector('[data-mode="pair"]').click();assert.equal($("role").options.length,2);
 $("prompt").value="check";$("prompt").dispatchEvent(new win.Event("input"));$("send").click();await tick();
 assert(calls.some(([p,d])=>p==="/api/submit"&&d.mode==="pair"&&d.role==="风控员"&&d.confirmed&&d.targets.join(",")==="风控员,review"));
 doc.querySelector('[data-page="history"]').click();await tick();
 assert.equal($("messages").querySelector("img"),null);assert($("messages").textContent.includes("onerror"));
 $("probe").click();await tick();assert.equal($("diagnosis").textContent,"loaded");
 doc.querySelector('[data-mode="team"]').click(); $("prompt").value="team";
 roles[0].activity="queued";roles[0].status="等待执行"; $("reload").click();await tick();assert($("send").disabled); assert($("hint").textContent.includes("等待执行"));
 roles[0].activity="idle";roles[0].status="空闲";$("reload").click();await tick();
 win.confirm=()=>false;$("send").click();await tick();assert.equal(calls.filter(c=>c[0]==="/api/submit").length,1);
 win.confirm=()=>true;$("send").click();await tick();assert(calls.some(([p,d])=>p==="/api/submit"&&d.targets.join(",")==="main,风控员,研究员,review"));
 $("tray").click();await tick();assert(calls.some(([p,d])=>p==="/api/tray"&&d.enable));
 $("exit").click();await tick(); assert(calls.some(([p,d])=>p==="/api/exit"&&d.confirmed));assert.equal(win.localStorage.length,1);
 console.log("JS DOM tests passed: state, navigation, submit, stop, history, diagnostics, untrusted markup");

 }finally{win.close()}
}

async function enrollment(){
 const {win,$,tick,state}=fixture();
 try{
let allowed=false,waiting=false,offline=false,requests=0;
win.scrollTo=()=>{};win.confirm=()=>true;
win.fetch=async(path,opts)=>{
 if(offline)throw TypeError();
 const h=opts.headers.Authorization;
 if(path==="/api/access/request"){waiting=true;requests++;return {ok:true,json:async()=>({token:"dummy",code:"000000"})}}
 if(path==="/api/access/status")return {ok:true,json:async()=>({authorized:allowed&&h==="Bearer dummy",code:waiting?"000000":null})};
 if(path==="/api/access/windows"){allowed=true;waiting=false;return {ok:true,json:async()=>({})}}
 assert(allowed&&h==="Bearer dummy");
 return {ok:true,json:async()=>state};
};
win.eval(fs.readFileSync("web/ui.js","utf8"));

 await tick();assert(!$("enroll").hidden&&$("home").hidden);
 $("request").click();await tick();assert(!$("waiting").hidden&&$("devices").childElementCount===0);
 $("windows").click();await tick();$("reload").click();await tick();assert(!$("home").hidden);
 offline=true;$("reload").click();await tick();assert(!$("access").hidden&&$("home").hidden);
 offline=false;$("reload").click();await tick();assert(!$("home").hidden&&requests===1);
 state.running=false;state.devices=[{id:"test",name:"abc",current:true}];state.requests=[{id:"t",name:"test",code:"000001"}];
 $("reload").click();await tick();assert(!$("notice").hidden);assert.equal($("devices").childElementCount,1);
 $("restart").click();await tick();assert(!$("access").hidden);$("reload").click();await tick();assert(!$("home").hidden&&requests===1);
 console.log("OK: authorization, reconnect, pending browser, restart");

 }finally{win.close()}
}
workspace().then(enrollment).catch(e=>{console.error(e);process.exitCode=1});
