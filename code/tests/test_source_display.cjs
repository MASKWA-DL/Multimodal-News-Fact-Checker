// Standalone offline smoke test. No browser, server, sockets or third-party packages.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const html = fs.readFileSync(path.join(__dirname, '../webapp/static/index.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
new vm.Script(script, {filename:'index.html'}); // compile the whole UI, including trace views

function section(from,to) {
  const start=script.indexOf(from), end=script.indexOf(to,start);
  assert.ok(start>=0 && end>start);
  return script.slice(start,end);
}

const nodes={};
function node() {
  return {children:[],classList:{contains:()=>false},setAttribute(){},append(el){this.children.push(el);}};
}
function $(key) {
  if(!nodes[key])nodes[key]={...node(),firstElementChild:node(),lastElementChild:node()};
  return nodes[key];
}
const context={$, document:{createElement:node}, icon:()=>'', TOOL_NAMES:{web_search:'网页检索'},
  statuses:{failed:'核验失败',completed:'已完成'}, verdicts:{NEI:'证据不足',SUPPORTED:'有证据支持'}};
vm.runInNewContext(section('const qualityLabels','const state =') +
  section('function escapeText','async function loadResult'), context);

const example={name:'反向图片检索',attempts:[],status:'disabled',reason:'未启用该工具',impact:'缺少历史出处'};
const evidence={title:'公告',url:'https://example.org/news',action:'web_search',quality:{status:'accepted',entry_id:'2:1'},
  provenance:{attribution:'<invalid> & credits',publisher:{organization:'新闻社'}},
  assessment:{group:'G1',relation:'derived',shows:'statement',grade:'C',quote:'<q>statement</q>',
              links:[{source:'1:1',basis:'link'}]}};
context.renderResult('sample',{meta:{status:'completed'},result:{
  verdict:'NEI',evidence:[evidence],tool_status:{reverse_search:example},source_groups:[{id:'G1',sources:['1:1','2:1']}]}});
const report=$('resultBody').innerHTML, sources=$('evidenceBody').lastElementChild.innerHTML;
assert.match(report,/反向图片检索 · 未启用 · 0 次/);
assert.match(report,/缺少历史出处/);
assert.match(report,/等级不决定真伪/);
assert.match(sources,/G1 · 转述或转载 · 仅证实发布或表态/);
assert.match(sources,/与 1:1 同组（指向同一篇原文）/);
assert.match(sources,/&lt;invalid&gt; &amp; credits/);
assert.doesNotMatch(sources,/<invalid>|<q>/);
context.renderResult('failed',{meta:{status:'failed',tool_status:{reverse_search:{...example,status:'failed',attempts:[{}]}}}});
assert.match($('resultBody').innerHTML,/反向图片检索 · 失败 · 1 次/);
assert.doesNotMatch($('resultBody').innerHTML,/证据不足/);
context.renderResult('legacy',{meta:{status:'completed'},result:{verdict:'SUPPORTED',evidence:[{title:'旧来源'}]}});
assert.match($('evidenceBody').lastElementChild.innerHTML,/旧来源/);
assert.doesNotMatch($('resultBody').innerHTML,/检索工具与证据贡献|undefined/);
console.log('PASS: full JS syntax, tool summary, traceable source groups, escape, failed and old runs');
