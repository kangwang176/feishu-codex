// Offline classroom exercise. Uses the same optional jsdom install as test_web_ui.cjs.
const fs=require("fs"),{JSDOM}=require("../build/ui-test/node_modules/jsdom"),assert=require("node:assert/strict");
const dom=new JSDOM(fs.readFileSync("docs/office-drill.html","utf8"),{runScripts:"dangerously"});
const $=id=>dom.window.document.getElementById(id);
const md=fs.readFileSync("docs/office-drill.md","utf8");
assert(md.includes("/desktop team "+$("brief").value));
assert($("brief").value.length<1186);
$("reveal").click();
assert(!$("exercise").hidden);
for(const [id,expected] of [["reset","丙"],["add","没有"],["late","没有"],["alternate","乙"]]){
 $(id).click();assert($("decision").textContent.includes(expected));
 console.log(id,$("rows").rows[1].cells[2].textContent,$("decision").textContent);
}
let total=0;
for(let n=0;n<=8;n++)for(let m=15;m<=50;m++)for(const deal of [true,false]){
 dom.window.preset(n,m,deal);
 const row=$("rows").rows;
 assert.equal(row[0].className,"");
 assert.equal(row[1].className,deal&&n<=6&&m<=45?"ok":"");
 assert.equal(row[2].className,n<=2&&m<=25?"ok":"");
 total++;
}
console.log("All",total,"scenarios passed");dom.window.close()
