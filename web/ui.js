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
const token=location.hash.slice(1)||sessionStorage.getItem("session");
if(location.hash){history.replaceState(null,"","/");sessionStorage.setItem("session",token)}
let state,mode="single",page="home",reading=0,loading=false,sending=false,roster="";
function el(tag,text,cls=""){const node=document.createElement(tag);node.textContent=text;node.className=cls;return node}
function warn(text=""){$("alert").textContent=text;$("alert").hidden=!text}
async function api(action,data={}){
 if(!token)throw Error("请点击系统托盘图标打开控制台。");
 const res=await fetch("/api/"+action,{method:"POST",credentials:"omit",headers:{"Content-Type":"application/json",Authorization:"Bearer "+token},body:JSON.stringify(data),signal:AbortSignal.timeout(action==="history"?70000:12000)});
 const value=await res.json();
 if(!res.ok)throw Error(value.error||"请求失败。");
 return value;
}
function error(e){warn(e.name==="TypeError"||e.name==="TimeoutError"?"连接中断，请检查助手状态，并从托盘重新打开。":e.message)}
function show(name){
 page=name;warn();
 for(const n of all("section"))n.hidden=n.id!==page;
 for(const b of all("nav button"))b.classList.toggle("on",b.dataset.page===page);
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
function compose(){
 if(!state)return;
 for(const b of all("[data-mode]"))b.classList.toggle("on",mode===b.dataset.mode);
 const roles=state.roles, pair=mode==="pair",team=mode==="team";
 options("role",roles.filter(r=>!pair||r.custom));
 $("role").hidden=team;
 const targets=roles.filter(r=>team||r.key===$("role").value||(pair&&r.key==="review"));
 $("participants").textContent=team?"主会话分工 → 成员协作 → 独立复核":pair?"起草 → 独立复核 → 确认":"使用原会话";
 const busy=targets.filter(r=>r.status==="其他进程占用").map(r=>r.name);
 const reason=!state.paired?"请先在连接与设置中完成配对。":state.running||state.managing?"助手正在处理其他请求，请稍后再试。":pair&&!$("role").value?"请先在飞书用 /new 创建一位成员。":targets.some(r=>!r.bound)?"包含尚未绑定的角色，无法启动。":"";
 $("hint").textContent=reason||(busy.length?busy.join("、")+" 被占用，发送后最多等待 120 秒。":"");
 $("send").disabled=!!reason||sending||!$("prompt").value.trim();
}
function renderAgents(roles){
 const key=JSON.stringify(roles);
 if(roster===key)return;
 roster=key;
 options("reader",roles.filter(r=>r.bound));
 $("roster").replaceChildren(...roles.map(r=>{
  const a=el("article",""),top=el("div","","line"),bottom=el("div","","line");
  top.append(el("span",r.name[0],"avatar"),el("h2",r.name),el("span",r.status,"tag "+(r.status==="未见占用"?"good":"warn")));
  const chat=el("button","网页对话"),view=el("button","查看记录");
  chat.onclick=()=>{mode="single";compose();$("role").value=r.key;show("home");compose();$("prompt").focus()};
  view.onclick=()=>{$("reader").value=r.key;show("history")};
  view.disabled=chat.disabled=!r.bound;
  bottom.append(chat,view);
  a.append(top,el("p",r.duty),el("small",[r.model,r.effort,r.selected?"飞书当前私聊":""].filter(Boolean).join(" · ")),bottom);
  return a;
 }));
}
function list(id,rows){
 $(id).replaceChildren(...(rows?.length?[...rows].reverse().map(([at,who,text])=>{
 const row=el("div","","event");row.append(el("time",at),el("b",who),el("span",text));return row
 }):[el("p","暂无记录")]));
}
function render(s){
 state=s;
 $("clock").textContent="更新于 "+new Date().toLocaleTimeString("zh-CN",{hour12:false});
 $("dot").className=s.online?"up":"";
 $("connection").textContent=s.online?"飞书已连接":"飞书未连接";
 $("phase").textContent=s.running?(s.task?.nodes.some(n=>n.state==="busy")?"等待会话":"进行中"):s.phase||"待配对";
 $("count").textContent=s.roles.filter(r=>r.bound).length;
 $("locked").textContent=s.roles.filter(r=>r.status==="其他进程占用").length;
 $("folder").textContent=s.folder;
 $("bind").textContent=(s.paired?"已绑定本人":"尚未配对")+(s.receipt?" · "+s.receipt:"");
 $("boot").checked=!!s.startup;$("boot").disabled=s.startup==null||!s.paired;
 $("probe").disabled=!s.paired;
 renderAgents(s.roles);compose();
 $("answer").hidden=!s.answer;
 if(s.answer){$("answerTitle").textContent="网页答复 #"+s.answer.number;if($("answerBody").textContent!==s.answer.text)$("answerBody").textContent=s.answer.text}
 const t=s.task;
 $("taskTitle").textContent=t?[t.source,t.mode,"#"+t.number,t.clock].join(" · "):"等待第一项任务";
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
async function refresh(){
 if(loading)return;loading=true;
 try{const s=await api("state");if(!state)warn();render(s)}
 catch(e){state=null;error(e);$("send").disabled=true;$("connection").textContent="控制台已断开";$("dot").className=""}
 finally{loading=false}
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
$("role").onchange=$("prompt").oninput=compose;
$("reload").onclick=()=>{warn();refresh()};
$("details").onclick=()=>show("trace");
$("send").onclick=async()=>{
 if(sending)return;
 sending=true;compose();warn();
 const text=$("prompt").value;
 try{await api("submit",{role:$("role").value,mode,text});if(text===$("prompt").value)$("prompt").value="";await refresh()}
 catch(e){error(e)}finally{sending=false;compose()}
};
$("stop").onclick=async()=>{
 const number=Number($("stop").dataset.number);
 if(!confirm("确定停止任务 #"+number+" 吗？"))return;
 try{await api("stop",{number});await refresh()}catch(e){error(e)}
};
$("native").onclick=()=>api("native").catch(error);
$("boot").onchange=async()=>{try{await api("startup",{enable:$("boot").checked})}catch(e){error(e)}await refresh()};
$("probe").onclick=async()=>{
 $("diagnosis").hidden=false;$("diagnosis").textContent="正在检查…";
 try{$("diagnosis").textContent=(await api("probe")).text}catch(e){$("diagnosis").textContent="检查未完成";error(e)}
};
$("send").disabled=true;show("home");refresh();
setInterval(()=>{if(!document.hidden)refresh()},2500);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh()});
