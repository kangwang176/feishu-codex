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
 state.trial=true;state.setup=true;state.paired=false;$("reload").click();await tick();
 assert(!$("trialNotice").hidden&&!$("setup").hidden&&$("pairing").hidden);
 state.setup=false;state.pairing=true;$("reload").click();await tick();
 assert($("setup").hidden&&!$("pairing").hidden);
 state.pairing=false;state.paired=true;state.trial=false;$("reload").click();await tick();
 assert($("trialNotice").hidden&&$("pairing").hidden&&$("setup").hidden);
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
async function firstRobot(){
 const {win,$,tick,state}=fixture();
 try{
  Object.assign(state,{roles:[],paired:false,trial:true,configured:false,setup:true,
    running:false,online:false,task:null,scanning:false,pairing:false,startup:null});
  let registered=0,readPin=0;
  win.localStorage.setItem('feishu-codex.browser.v1','test');
  win.scrollTo=()=>{};win.confirm=()=>false;
  win.fetch=async(path,opts)=>{
   const body=JSON.parse(opts.body);
   let result={};
   switch(path){
    case "/api/access/status": result={authorized:true};break;
    case "/api/state": result=state;break;
    case "/api/register":
     assert.deepEqual(body,{confirmed:true,images:false});registered++;
     state.scanning=true;state.qr="data:image/png;base64,AAAA";break;
    case "/api/pin": readPin++;result={pin:"synthetic-pin"};break;
    default: throw Error(path);
   }
   return {ok:true,json:async()=>result};
  };
  win.eval(fs.readFileSync("web/ui.js","utf8"));
  await tick();assert(!$("settings").hidden&&!$("trialNotice").hidden);
  assert($("robotActions").hidden);
  assert(!$("deleteGuide").closest("[hidden]"),"guide stays available without a binding");
  $("register").click();await tick();assert.equal(registered,0);
  win.confirm=()=>true;$("register").click();await tick();
  assert.equal(registered,1);assert(!$("qr").hidden&&$("register").disabled);
  Object.assign(state,{setup:false,online:true,scanning:false,qr:"",pairing:true});
  $("reload").click();await tick();
  assert($("qr").hidden&&!$("pairing").hidden);assert.equal(readPin,0);
  $("pin").click();await tick();assert.equal($("pinCode").textContent,"synthetic-pin");
  Object.assign(state,{paired:true,configured:true,pairing:false});
  $("reload").click();await tick();
  assert($("setup").hidden&&$("pinCode").hidden&&$("boot").disabled);
  assert.equal($("pinCode").textContent,"");assert($("bind").textContent.includes("已绑定本人"));
  assert.equal(registered,1);assert.equal(readPin,1);
  console.log("OK: trial setup, creation confirmation, QR, explicit pairing, cleanup");
 }finally{win.close()}
}
async function picker(){
 const {win,$,tick,state}=fixture();
 try{
  const changes=[];
  Object.assign(state,{running:false,project:"feishu-codex",projectChosen:false,projectToken:"a",projectSuggestion:"feishu-trial"});
  win.scrollTo=()=>{};win.confirm=()=>false;
  win.fetch=async(path,opts)=>{
   const body=JSON.parse(opts.body);
   let result={authorized:true};
   if(path==="/api/state")result={...state};
   if(path==="/api/projects")result={items:[{name:"<img src=x>",token:"P1234567890",folder:"local"}]};
   if(path==="/api/select-project"){
    assert.equal(body.projectToken,state.projectToken);assert(body.confirmed);
    changes.push(body.key);
    state.projectToken+="b";state.projectChosen=true;
    if(body.key==="create")state.project=body.name;
    if(body.key==="default")state.project="feishu-codex";
    state.feishuProject=body.key.startsWith("P")?"external":"";state.feishuRoles=[];
    result={text:"已选择"};
   }
   return {ok:true,json:async()=>result};
  };
  win.eval(fs.readFileSync("web/ui.js","utf8"));await tick();
  assert(!$("projectIntro").hidden);$("chooseFirst").click();
  assert(!$("settings").hidden);assert.equal($("workspaceName").value,"feishu-trial");
  $("createProject").click();await tick();assert.equal(changes.length,0);
  $("messages").textContent="old";win.confirm=()=>true;
  $("createProject").click();await tick();
  assert.equal($("projectName").textContent,"feishu-trial");assert.equal($("messages").textContent,"");
  assert($("projectIntro").hidden);
  $("listProjects").click();await tick();
  assert.equal($("existing").querySelector("img"),null);assert.equal($("chosenPath").textContent,"local");
  $("selectExisting").click();await tick();
  assert($("feishuScope").textContent.includes("feishu-trial")&&$("feishuScope").textContent.includes("/sessions"));
  $("useDefault").click();await tick();
  assert.deepEqual(changes,["create","P1234567890","default"]);
  assert.equal($("projectName").textContent,"feishu-codex");
  console.log("OK: pairing project picker, confirmation, project isolation and desktop selection");
 }finally{win.close()}
}
async function robots(){
 const {win,$,tick,state}=fixture();
 try{
  Object.assign(state,{instance:"test",configured:true,trial:true,running:false,robotName:"<img src=x>🤖",
   organization:"示例组织",appSuffix:"ae46",project:"项目一",projectChosen:true});
  let confirmed="",unbind=0;
  win.scrollTo=()=>{};win.confirm=q=>{confirmed=q;return false};
  win.fetch=async(path,opts)=>{
   const data=JSON.parse(opts.body);
   if(path==="/api/unbind")unbind++;
   if(path==="/api/robot-note"){
    assert.equal(data.instance,"test");
    state.robotNote=data.note;
    return {ok:true,json:async()=>({note:data.note})};
   }
   return {ok:true,json:async()=>path==="/api/access/status"?{authorized:true}:{...state}};
  };
  win.eval(fs.readFileSync("web/ui.js","utf8"));await tick();
  assert.equal($("robotTitle").textContent,state.robotName);
  assert(!$("officialName").querySelector("img"));
  assert(!$("advanced").open&&!$("firstReview").open&&!$("robotActions").open);
  $("robotButton").click();assert(!$("settings").hidden);
  const guide=$("deleteGuide");
  assert(!guide.open&&!guide.closest("[hidden]"));
  assert.equal(guide.querySelector("summary").textContent,"如何删除飞书机器人");
  guide.querySelector("summary").click();await tick();
  assert(guide.open&&!confirmed&&!unbind);
  assert(!guide.querySelector("button,form,#unbind"));
  const steps=Array.from(guide.querySelectorAll("ol>li"));
  assert.deepEqual(steps.map(step=>step.querySelector("a").href),
   ["https://www.feishu.cn/admin","https://open.feishu.cn/app"]);
  assert.match(steps[0].textContent,/工作台.*应用管理.*配置.*已启用.*停用/);
  assert.match(steps[1].textContent,/凭证与基础信息.*底部.*删除应用/);
  for(const label of ["无法恢复","从未发布","个人版","解除本机绑定"])assert(guide.textContent.includes(label));
  for(const link of guide.querySelectorAll("a")){
   assert.equal(link.target,"_blank");
   assert(link.relList.contains("noopener")&&link.relList.contains("noreferrer"));
  }
  assert.equal($("organization").textContent,"示例组织");
  assert.equal($("profile").textContent,"试用配置");
  $("robotNote").value="二号助手";$("robotNote").dispatchEvent(new win.Event("input"));
  $("reload").click();await tick();assert.equal($("robotNote").value,"二号助手");
  $("saveNote").click();await tick();assert.equal($("robotTitle").textContent,"二号助手");
  assert($("officialName").textContent.includes("ae46"));
  assert(guide.open,"state refresh must not collapse the instructions");
  $("robotActions").querySelector("summary").click();
  $("unbind").click();await tick();
  for(const detail of ["ae46","示例组织","二号助手","试用配置"])assert(confirmed.includes(detail));
  assert.equal(unbind,0);
  Object.assign(state,{robotNote:"",robotName:"",organization:"",online:false,roles:[]});
  $("reload").click();await tick();
  assert($("robotTitle").textContent.includes("ae46"));
  assert($("organization").textContent.includes("未获取"));
  assert($("composer").hidden&&!$("welcome").hidden);
  assert.equal($("feishu").textContent,"飞书离线");
  console.log("OK: robot identity, scoped label, fallback, deletion guide and separate unbind confirmation");
 }finally{win.close()}
}
workspace().then(enrollment).then(firstRobot).then(picker).then(robots).catch(e=>{console.error(e);process.exitCode=1});
