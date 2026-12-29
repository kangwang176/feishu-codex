"use strict";
const $=id=>document.getElementById(id), all=q=>document.querySelectorAll(q);
const paths={
 home:"M3 3h7v8H3z M14 3h7v5h-7z M3 15h7v6H3z M14 12h7v9h-7z",
 users:"M3 21v-2a6 6 0 0 1 12 0v2 M5 7a4 4 0 1 0 8 0a4 4 0 1 0-8 0 M17 4q6 3 0 7 M18 14q4 1 4 7",
 time:"M3 12a9 9 0 1 0 9-9a9 9 0 0 0-9 9 M12 7v5l4 2",
 flow:"M9 2h6v5H9z M2 17h6v5H2z M16 17h6v5h-6z M12 7v5 M5 17v-5h14v5",
 gear:"M3 6h8m4 0h6 M3 18h3m4 0h11 M3 12h13m4 0h1 M11 4h4v4h-4z M6 16h4v4H6z M16 10h4v4h-4z",
 folder:"M2 5h7l2 2h11v13H2z M2 10h20",
 reload:"M3 11a9 9 0 1 1 2 7 M3 4v7h7",
 send:"M2 10 22 2l-7 20-4-9z M11 13 22 2"
};
for(const icon of all("[data-icon]")){
 const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg"),path=document.createElementNS(ns,"path");
 svg.setAttribute("viewBox","0 0 24 24");path.setAttribute("d",paths[icon.dataset.icon]);svg.append(path);icon.append(svg);
}
let state,mode="single",page="home",reading=0,loading=false,sending=false,roster="",exiting=false;
function el(tag,text,cls=""){const node=document.createElement(tag);node.textContent=text;node.className=cls;return node}
function warn(text=""){$("alert").textContent=text;$("alert").hidden=!text}
const storageKey="feishu-codex.browser.v1";
let restarting=false,wasPending=false,devicesKey="";
function credential(){return localStorage.getItem(storageKey)||""}
async function api(action,data={}){
 if(["unbind","robot-note"].includes(action))data.instance=state?.instance;
 if(["submit","project","thread","history","projects","select-project"].includes(action))data.projectToken=state?.projectToken;
 const headers={"Content-Type":"application/json"};
 const token=credential();
 if(token)headers.Authorization="Bearer "+token;
 const res=await fetch("/api/"+action,{method:"POST",credentials:"omit",redirect:"error",headers,body:JSON.stringify(data),signal:AbortSignal.timeout(["history","projects","select-project"].includes(action)?70000:12000)});
 const value=await res.json();
 if(!res.ok)throw Object.assign(Error(value.error||"请求失败。"),{status:res.status});
 return value;
}
function error(e){warn(e.name==="TypeError"||e.name==="TimeoutError"?"无法连接本机后台，请检查助手是否运行。":e.message)}
function gate(online,code){
 if(state&&online){location.reload();return}
 $("secret").value="";
 $("pinCode").textContent="";$("pinCode").hidden=true;
 $("qr").removeAttribute("src");$("qr").hidden=true;
 state=null;
 $("projectName").textContent=$("robotTitle").textContent=$("robotMark").textContent="";
 $("robotButton").hidden=$("trialNotice").hidden=$("feishu").hidden=true;
 $("robotNote").value="";delete $("robotNote").dataset.edited;
 $("workspaceName").value="";delete $("workspaceName").dataset.edited;
 $("deleteGuide").open=$("robotActions").open=$("noteEditor").open=false;
 document.title="Feishu Codex · 本机控制台";
 $("pickProject").hidden=$("feishuScope").hidden=true;
 document.querySelector("nav").hidden=$("notice").hidden=true;
 if(page!=="access")show("access");
 $("connection").textContent=online?"后台在线":restarting?"后台重启中":"后台不可达";
 $("dot").className=online?"up":"";
 $("accessTitle").textContent=online?(code?"等待确认":"此浏览器尚未授权"):restarting?"后台正在重启…":"暂时无法连接后台";
 $("accessHelp").textContent=online?(code?"确认后会自动进入控制台。":wasPending?"请求已被拒绝或过期，可重新申请。":"此浏览器首次使用需要确认。授权保存在本机浏览器中，关闭标签页不会退出后台。"):"正在自动重连。若已退出，请双击 FeishuCodex.exe 启动。";
 $("enroll").hidden=!online||!!code;
 $("waiting").hidden=!online||!code;
 $("code").textContent=code||"";
 if(code)wasPending=true;
 $("send").disabled=true;
}
function deviceRow(d,pending){
 const row=el("div","","line accessRow");
 row.append(el("span",d.name+(d.current?" · 当前浏览器":"")),el("small",pending?"请求编号 "+d.code:d.since));
 function action(label,allow){
  const btn=el("button",label);
  btn.onclick=async()=>{
   if(allow===true&&!confirm("已在目标浏览器核对编号 "+d.code+"，允许它长期管理助手？"))return;
   if(!pending&&!confirm("撤销「"+d.name+"」的管理权限？该浏览器需要重新申请。"))return;
   try{
    await api(pending?"access/decide":"access/revoke",{id:d.id,allow});
    if(d.current){localStorage.removeItem(storageKey);location.reload();return}
    await refresh();
   }catch(e){error(e)}
  };
  row.append(btn);
 }
 if(pending){action("允许",true);action("拒绝",false)}else action(d.current?"退出登录":"撤销");
 return row;
}
function identity(s){
 const profile=s.trial?"试用配置":"默认配置";
 const suffix=s.appSuffix?" · 尾号 "+s.appSuffix:"";
 const name=s.robotName||((s.configured||s.paired)?"飞书机器人"+suffix:"连接机器人");
 return {name,profile,title:s.robotNote||name,suffix};
}
function robot(s){
 const {name,profile,title,suffix}=identity(s);
 const connected=s.online?"飞书在线":"飞书离线";
 $("robotButton").hidden=!s.paired&&!s.configured;
 $("robotTitle").textContent=title;
 $("robotButton").title=title+" · "+profile+" · 机器人管理";
 $("robotMark").textContent=Array.from(title.toUpperCase())[0]||"F";
 $("robotMark").className=s.trial?"trial":"";
 document.title=title+" · "+profile+" · Feishu Codex";
 $("profile").textContent=profile;
 $("trialNotice").hidden=!s.trial;
 $("feishu").hidden=!s.paired&&!s.configured;
 $("feishu").textContent=connected;
 $("feishu").className=s.online?"online":"offline";
 $("robotInfo").hidden=!s.paired;
 $("robotHeading").textContent=s.paired||s.configured?"机器人管理":s.pairing?"私聊配对":"连接飞书";
 $("officialName").textContent=s.robotName?s.robotName+suffix:name;
 $("organization").textContent=s.organization||"未获取，可在飞书后台核对";
 $("robotProject").textContent=s.feishuProject||s.project||"待选择";
 $("robotStatus").textContent=connected+" · "+(s.paired?"已绑定本人":"待配对");
 $("privacy").hidden=!!s.configured;
 $("robotActions").hidden=!s.configured;
 if(!$("robotNote").dataset.edited)$("robotNote").value=s.robotNote||"";
}
function settings(s){
 robot(s);
 $("codex").textContent="Codex · "+s.codex;
 $("detail").textContent=s.paired&&s.online?"":s.detail||"";
 const setup=!s.paired&&!s.configured;
 document.querySelector("nav").hidden=setup;
 document.querySelector("#settings h1").hidden=setup;
 document.querySelector("header").hidden=setup;
 $("logs").textContent=s.logs.join("\n");
 $("setup").hidden=!s.setup;
 $("pairing").hidden=!s.pairing;
 if(!s.pairing){$("pinCode").textContent="";$("pinCode").hidden=true}
 $("unbind").hidden=!s.configured;
 $("bootLine").hidden=s.startup==null;
 $("trayLine").hidden=s.tray==null;
 $("unbind").disabled=$("restart").disabled=!!(s.running||s.managing);
 $("project").disabled=$("thread").disabled=!s.paired;
 $("thread").textContent=s.handoff?"取消交接 · "+(s.roles.find(r=>r.key===s.handoff)?.name||"等待中"):"在 Codex 中打开";
 $("cancel").hidden=!s.scanning;
 $("register").disabled=$("connect").disabled=!!s.scanning;
 $("qr").hidden=!s.qr;
 if(s.qr&&$("qr").getAttribute("src")!==s.qr)$("qr").src=s.qr;
 if(!s.qr)$("qr").removeAttribute("src");
 const key=JSON.stringify([s.devices,s.requests]);
 if(key!==devicesKey){
  devicesKey=key;
  $("notice").hidden=!s.requests.length;
  $("accessNotice").textContent=s.requests.length+" 个浏览器请求授权 · 前往核对 →";
  $("requests").replaceChildren(...s.requests.map(d=>deviceRow(d,true)));
  $("devices").replaceChildren(...s.devices.map(d=>deviceRow(d,false)));
 }
}
function show(name){
 page=name;warn();
 if(name==="access")document.querySelector("header").hidden=true;
 for(const n of all("section"))n.hidden=n.id!==page;
 for(const b of all("nav button")){
  b.classList.toggle("on",b.dataset.page===page);
  if(b.dataset.page===page)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
 }
 if(name==="history")read();
 window.scrollTo(0,0);
}
function options(id,roles){
 const select=$(id),prev=select.value;
 const keys=JSON.stringify(roles.map(r=>[r.key,r.name]));
 if(select.dataset.keys===keys)return;
 select.dataset.keys=keys;
 select.replaceChildren(...roles.map(r=>new Option(r.name,r.key)));
 select.value=roles.find(r=>r.key===prev)?.key||roles.find(r=>r.selected)?.key||roles[0]?.key||"";
}
function participants(){
 const roles=state.roles,chosen=roles.find(r=>r.key===$("role").value);
 const review=roles.find(r=>r.key==="review");
 if(mode==="team")return [roles.find(r=>r.key==="main"),...roles.filter(r=>r.custom),review].filter(Boolean);
 return (mode==="pair"?[chosen,review]:[chosen]).filter(Boolean);
}
function compose(){
 if(!state)return;
 for(const b of all("[data-mode]"))b.classList.toggle("on",mode===b.dataset.mode);
 const roles=state.roles, pair=mode==="pair",team=mode==="team";
 options("role",roles.filter(r=>!pair||r.custom));
 $("role").hidden=team;
 const targets=participants(),desktop=$("transport").value==="desktop";
 $("participants").textContent=team?"主会话 → 成员 → 独立复核":pair?"起草 → 独立复核 → 确认":"";
 $("scope").textContent=desktop?"使用桌面权限和额度，审批在电脑处理。结果写入原会话并返回网页。":"仅文字 · 使用 Codex 额度 · 仅回网页";
 $("sendLabel").textContent=desktop?"确认并投递":"发送任务";
 const elsewhere=targets.filter(r=>r.owner==="external").map(r=>r.name);
 const loaded=targets.filter(r=>r.owner==="desktop").map(r=>r.name);
 const unavailable=targets.filter(r=>r.owner!=="desktop"||r.activity!=="idle");
 let reason=!state.paired?"请先在连接与设置中完成配对。":state.running||state.managing?"助手正在处理其他请求，请稍后再试。":pair&&!$("role").value?"请先在飞书用 /new 创建一位成员。":targets.some(r=>!r.bound||r.activity==="invalid")?"请检查会话绑定后重试。":"";
 if(!reason&&!targets.length)reason="请先在飞书初始化会话。";
 if(!reason&&desktop&&unavailable.length)reason="桌面投递需要全部参与者已加载且空闲。"+unavailable.map(r=>r.name+"（"+(r.owner==="desktop"?r.status:r.ownerLabel)+"）").join("、");
 if(!reason&&desktop&&$("prompt").value.trim().length>1200)reason="桌面任务请限制在 1200 字以内。";
 let note="";
 if(!desktop&&loaded.length)note=loaded.length===targets.length?"桌面已加载，可选桌面队列。直连最多等 120 秒。":loaded.join("、")+" 已在桌面加载，直连最多等待 120 秒。";
 if(!desktop&&elsewhere.length)note=elsewhere.join("、")+" 被其他程序占用，直连最多等待 120 秒。";
 $("hint").textContent=reason||note;
 $("send").disabled=!!reason||sending||!$("prompt").value.trim();
}
function renderAgents(roles){
 const key=JSON.stringify(roles);
 if(roster===key)return;
 roster=key;
 options("reader",roles.filter(r=>r.bound));
 $("roster").replaceChildren(...roles.map(r=>{
  const a=el("article",""),top=el("div","","line"),bottom=el("div","","line");
  top.append(el("span",r.name[0],"avatar"),el("h2",r.name));
  const info=el("div","","owner"),desktop=r.owner==="desktop";
  const tone={running:"run",queued:"queued",idle:desktop?"good":"",invalid:"fail",unknown:"warn"};
  info.append(el("span",r.ownerLabel,r.owner==="external"?"tag warn":""),el("span",r.status,"tag "+(tone[r.activity]||"")));
  const chat=el("button",desktop?"桌面对话":"网页对话"),view=el("button","查看记录");
  chat.onclick=()=>{mode="single";$("transport").value=desktop?"desktop":"direct";compose();$("role").value=r.key;show("home");compose();$("prompt").focus()};
  view.onclick=()=>{$("reader").value=r.key;show("history")};
  view.disabled=chat.disabled=!r.bound;
  bottom.append(chat,view);
  a.append(top,info,el("p",r.duty),el("small",["直连模型",r.model,r.effort,r.selected?"飞书当前私聊":""].filter(Boolean).join(" · ")),bottom);
  return a;
 }));
}
function list(id,rows){
 $(id).replaceChildren(...(rows?.length?[...rows].reverse().map(([at,who,text])=>{
 const row=el("div","","event");row.append(el("time",at),el("b",who),el("span",text));return row
 }):[el("p","暂无记录")]));
}
let picking=false,items=[];
function renderPicker(s){
 $("pickProject").hidden=$("picker").hidden=!s.paired;
 $("projectIntro").hidden=!s.paired||s.projectChosen!==false;
 $("projectName").textContent=s.project||"选择项目";
 $("pickProject").title="网页专用项目 · "+$("projectName").textContent+" · 选择项目";
 $("selection").textContent="飞书 · "+(s.feishuProject||s.project)+"　网页专用项目 · "+s.project;
 if(s.projectSuggestion&&!$("workspaceName").dataset.edited)$("workspaceName").value=s.projectSuggestion;
 for(const id of ["listProjects","selectExisting","createProject","useDefault"])
  $(id).disabled=!!(picking||s.running||s.managing||s.handoff||!s.paired);
}
$("workspaceName").oninput=()=>{$("workspaceName").dataset.edited="yes"};
function openPanel(id){
 show("settings");
 const target=$(id);
 if(target.tagName==="DETAILS")target.open=true;
 target.scrollIntoView?.({block:"start"});
}
$("chooseFirst").onclick=$("pickProject").onclick=()=>openPanel("picker");
$("robotButton").onclick=()=>openPanel("robotPanel");
$("robotNote").oninput=()=>{$("robotNote").dataset.edited="yes";$("noteStatus").textContent="仅保存在本机，不修改飞书名称。留空保存可清除。"};
$("saveNote").onclick=async()=>{
 $("saveNote").disabled=true;
 try{
  const result=await api("robot-note",{note:$("robotNote").value});
  delete $("robotNote").dataset.edited;
  $("noteStatus").textContent=result.note?"本机备注已保存。":"已清除本机备注。";
  await refresh();
 }catch(e){$("noteStatus").textContent=e.message}
 finally{$("saveNote").disabled=false}
};
$("existing").onchange=()=>{$("chosenPath").textContent=items[$("existing").selectedIndex]?.folder||""};
async function pick(key){
 if(picking||!state?.paired)return;
 const name=$("workspaceName").value.trim(),item=items[$("existing").selectedIndex];
 if(key==="create"&&!name){$("workspaceName").focus();$("pickerNote").textContent="请填写项目名，可以用机器人名称。";return}
 if(key==="existing"&&!item)return;
 if(key!=="list"){
  const target=key==="create"?"新建专用项目「"+name+"」并切换飞书和网页？":key==="default"?"飞书和网页都使用默认项目 feishu-codex？":
   (item.dedicated?"飞书和网页一起切换到专用项目":"仅飞书切换到桌面项目")+"「"+item.name+"」？\n"+item.folder;
  if(!confirm(target+"\n原会话和文件保留，当前任务视图将重置。"))return;
 }
 picking=true;renderPicker(state);
 $("pickerNote").textContent="正在核对本机项目…";
 try{
  if(key==="list"){
   const token=state.projectToken,result=await api("projects");
   if(token!==state?.projectToken)return;
   items=result.items;
   $("existing").replaceChildren(...items.map(p=>new Option((p.dedicated?"专用 · ":"桌面 · ")+p.name+" · "+p.token,p.token)));
   $("choices").hidden=!items.length;$("existing").onchange();
   $("pickerNote").textContent=items.length?"核对目录后再切换。":"未找到其他本机单目录项目。";
  }else{
   const result=await api("select-project",{key:key==="existing"?item.token:key,name:key==="create"?name:undefined,confirmed:true});
   await refresh();$("pickerNote").textContent=result.text;
  }
 }catch(e){$("pickerNote").textContent=e.message}
 finally{picking=false;if(state)renderPicker(state)}
}
for(const [id,key] of Object.entries({listProjects:"list",selectExisting:"existing",createProject:"create",useDefault:"default"}))$(id).onclick=()=>pick(key);
function render(s){
 if(state?.instance&&state.instance!==s.instance){location.reload();return}
 const pairedNow=state?.pairing&&s.paired;
 if(state&&state.projectToken!==s.projectToken){
  reading++;roster="";items=[];$("choices").hidden=true;
  $("messages").replaceChildren();$("existing").replaceChildren();$("chosenPath").textContent=$("pickerNote").textContent="";
  $("diagnosis").hidden=true;$("answerBody").textContent="";
  $("role").value=$("reader").value="";delete $("role").dataset.keys;delete $("reader").dataset.keys;
  mode="single";$("transport").value="direct";
  if($("prompt").value)warn("项目已切换。发送草稿前，请重新核对项目和收件角色。");
 }
 state=s;
 renderPicker(s);
 settings(s);
 if(pairedNow&&page==="settings")openPanel("picker");
 $("dot").className="up";
 $("connection").textContent="后台在线";
 $("phase").textContent=s.running?(s.task?.nodes.some(n=>n.state==="busy")?"等待会话":"进行中"):s.phase||(s.configured?"等待连接":"待配对");
 const bound=s.roles.filter(r=>r.bound).length;
 $("count").textContent=bound;
 $("composer").hidden=!bound||!s.paired;
 $("welcome").hidden=!$("composer").hidden;
 $("welcomeTitle").textContent=!s.paired?"先连接飞书机器人":s.feishuProject?"飞书已切换到桌面项目":"从飞书发起第一次对话";
 $("welcomeHelp").textContent=!s.paired?"完成配对后，就可以在这里查看任务和对话。":s.feishuProject?
  "网页使用专用项目「"+s.project+"」，这里还没有绑定的角色。":
  "私聊「"+identity(s).name+"」发送一个问题，收到回复后就能在这里继续。提问会使用 Codex 额度。";
 $("guideAction").hidden=!!s.paired&&!s.feishuProject;
 $("guideAction").textContent=s.paired?"选择项目":"连接与设置";
 $("guideAction").onclick=()=>openPanel(s.paired?"picker":"robotPanel");
 $("loaded").textContent=s.roles.filter(r=>r.owner==="desktop").length;
 $("folder").textContent=s.folder;
 $("feishuScope").hidden=!s.feishuProject;
 $("firstReview").hidden=!s.paired||!!s.feishuProject;
 $("feishuScope").textContent=s.feishuProject?"飞书 · "+s.feishuProject+"（"+(s.feishuRoles.join("、")||"未绑定，请在飞书发 /sessions")+"）　网页 · "+s.project:"";
 $("bind").textContent=(s.paired?"已绑定本人":s.configured?"已保存绑定":"尚未配对")+(s.receipt?" · "+s.receipt:"");
 $("boot").checked=!!s.startup;$("boot").disabled=s.startup==null||!s.paired;
 $("tray").checked=!!s.tray;$("tray").disabled=s.tray==null;
 $("exit").disabled=!!(s.running||s.managing);
 $("exitNote").textContent=$("exit").disabled?"任务处理中，请稍后退出。":"关网页不影响后台。退出后保留绑定。";
 $("probe").disabled=!s.paired;
 renderAgents(s.roles);compose();
 $("answer").hidden=!s.answer;
 if(s.answer){$("answerTitle").textContent="网页答复 #"+s.answer.number;if($("answerBody").textContent!==s.answer.text)$("answerBody").textContent=s.answer.text}
 const t=s.task;
 $("recentTask").hidden=!t;
 $("taskTitle").textContent=t?[t.source,t.project,t.desktop?"桌面队列":"",t.mode,"#"+t.number,t.clock].filter(Boolean).join(" · "):"等待第一项任务";
 $("stop").hidden=!s.running;
 $("stop").dataset.number=t?.number??"";
 $("approval").textContent=s.pending?"等待本人确认，请在飞书中操作。":"";
 $("nodes").replaceChildren();
 for(const n of t?.nodes||[]){
  const item=el("div",n.name,"node "+n.state);item.append(el("small",n.label));
  if($("nodes").childElementCount)$("nodes").append(el("span","→"));
  $("nodes").append(item);
 }
 list("cards",t?.cards);list("events",t?.events);list("recent",t?.events.slice(-3));
}
$("copyExample").onclick=async()=>{
 try{
  await navigator.clipboard.writeText($("exampleText").textContent);
  $("copyNote").textContent="已复制。粘贴到飞书机器人私聊，核对后发送。";
 }catch{
  $("copyNote").textContent="浏览器未允许复制，请手动选中上面的示例文字。";
 }
};
async function refresh(){
 if(loading||exiting)return;loading=true;
 try{
  if(!state){
   const a=await api("access/status");
   if(!a.authorized){gate(true,a.code);return}
  }
  const s=await api("state");
  if(exiting)return;
  if(!state){
   warn();restarting=false;devicesKey="";
   document.querySelector("nav").hidden=false;
   show(s.paired?"home":"settings");
  }
  render(s);
 }catch(e){
  if(exiting)return;
  if(e.status===403){gate(true);return}
  if(e.name==="TypeError"||e.name==="TimeoutError"){gate(false);return}
  error(e);
 }finally{loading=false}
}
async function read(){
 const request=++reading,role=$("reader").value;
 $("messages").replaceChildren(el("p",role?"读取中…":"请先选择已绑定的角色。"));
 if(!role)return;
 try{
  const {rows}=await api("history",{role});
  if(request!==reading||role!==$("reader").value)return;
  $("messages").replaceChildren(...(rows.length?rows.reverse().map(([name,text])=>el("pre",name+"\n"+text,name==="你"?"mine":"")):[el("p","暂无记录")]));
 }catch(e){if(request===reading){$("messages").replaceChildren();error(e)}}
}
for(const b of all("nav button"))b.onclick=()=>show(b.dataset.page);
for(const b of all("[data-mode]"))b.onclick=()=>{mode=b.dataset.mode;compose()};
$("read").onclick=$("reader").onchange=read;
$("transport").onchange=$("role").onchange=$("prompt").oninput=compose;
$("reload").onclick=()=>{warn();refresh()};
$("details").onclick=()=>show("trace");
$("send").onclick=async()=>{
 if(sending||!state||$("send").disabled)return;
 const transport=$("transport").value,targets=participants(),desktop=transport==="desktop";
 if(desktop&&!confirm("交给 Windows Codex 执行本次任务？\n\n"+targets.map(r=>r.name).join("、")+"\n\n沿用桌面模型和权限。仅用提示词限制工具，操作审批在桌面完成。停止后，已投递的消息仍可能执行。结果保存在原会话并返回网页，不发到飞书。"))return;
 sending=true;compose();warn();
 const text=$("prompt").value;
 try{await api("submit",{role:$("role").value,mode,text,transport,confirmed:desktop,targets:targets.map(r=>r.key)});if(text===$("prompt").value)$("prompt").value="";await refresh()}
 catch(e){error(e)}finally{sending=false;compose()}
};
$("stop").onclick=async()=>{
 const number=Number($("stop").dataset.number);
 if(!confirm("确定停止任务 #"+number+" 吗？"+(state?.task?.desktop?"已投递的桌面消息仍可能执行。":"")))return;
 try{await api("stop",{number});await refresh()}catch(e){error(e)}
};
$("browserName").value=/Edg\//.test(navigator.userAgent)?"Edge":/Firefox/.test(navigator.userAgent)?"Firefox":/Chrome/.test(navigator.userAgent)?"Chromium 浏览器":"本机浏览器";
$("request").onclick=async()=>{
 $("request").disabled=true;warn();
 try{
  const result=await api("access/request",{name:$("browserName").value.trim()});
  if(result.token){localStorage.setItem(storageKey,result.token);gate(true,result.code)}
  await refresh();
 }catch(e){error(e)}finally{$("request").disabled=false}
};
$("windows").onclick=async()=>{
 try{await api("access/windows");warn("请在 Windows 确认窗口核对编号。")}catch(e){error(e)}
};
$("accessNotice").onclick=()=>openPanel("authorization");
async function perform(action,data={}){
 warn();
 try{await api(action,data);await refresh()}catch(e){error(e)}
}
$("project").onclick=()=>perform("project");
$("thread").onclick=()=>{
 if(!state)return;
 if(state.handoff)return perform("thread",{cancel:true});
 if(state.running&&!confirm("本次任务结束后在 Windows Codex 打开该角色的固定会话？可在此处取消交接。"))return;
 perform("thread",{role:$("reader").value,wait:state.running,number:state.task?.number});
};
$("register").onclick=()=>{
 if(confirm("仅用于创建新应用。确认已检查企业身份和同名应用，继续获取飞书二维码？"))perform("register",{confirmed:true,images:$("images").checked});
};
$("cancel").onclick=()=>perform("cancel");
$("connect").onclick=()=>{
 const secret=$("secret").value.trim();$("secret").value="";
 perform("connect",{app:$("app").value.trim(),secret});
};
$("pin").onclick=async()=>{
 if(!$("pinCode").hidden){$("pinCode").textContent="";$("pinCode").hidden=true;return}
 try{$("pinCode").textContent=(await api("pin")).pin;$("pinCode").hidden=false}catch(e){error(e)}
};
$("tray").onchange=()=>perform("tray",{enable:$("tray").checked});
for(const [action,question] of Object.entries({
 restart:"重启后台？飞书将短暂离线，本页会自动重连。",
 exit:"退出后台并断开飞书连接？双击 FeishuCodex.exe 可再次启动。",
 unbind:"将清除当前配置的本机凭据和全部浏览器授权，并退出后台。飞书应用和 Codex 会话会保留。"
})){
 $(action).onclick=async()=>{
  const id=identity(state);
  const target=[id.profile,state.robotName||"名称未获取",state.appSuffix?"应用尾号 "+state.appSuffix:"",state.organization,state.robotNote?"本机备注 "+state.robotNote:""].filter(Boolean).join(" · ");
  if(!confirm(action==="unbind"?"确认解除本机绑定？\n"+target+"\n\n"+question:question))return;
  exiting=true;
  try{
   await api(action,{confirmed:true});
   if(action==="restart"){exiting=false;restarting=true;gate(false);return}
   if(action==="unbind")localStorage.removeItem(storageKey);
   document.body.replaceChildren(el("main",""));
   document.querySelector("main").append(el("h1",action==="unbind"?"已解除绑定":"已请求退出后台"),el("p","可以关闭此页。双击 FeishuCodex.exe 可重新启动。"));
  }catch(e){exiting=false;error(e);await refresh()}
 };
}
$("boot").onchange=async()=>{try{await api("startup",{enable:$("boot").checked})}catch(e){error(e)}await refresh()};
$("probe").onclick=async()=>{
 $("diagnosis").hidden=false;$("diagnosis").textContent="正在检查…";
 try{$("diagnosis").textContent=(await api("probe")).text}catch(e){$("diagnosis").textContent="检查未完成";error(e)}
};
$("send").disabled=true;show("access");refresh();
setInterval(()=>{if(!document.hidden)refresh()},2500);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
