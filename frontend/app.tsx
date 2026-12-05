import React, {useState, useEffect, useRef} from 'react';
import {createRoot} from 'react-dom/client';
import katex from 'katex';
import {RouteMap} from './route-map';
import 'katex/dist/katex.min.css';
import './style.css';

type Item = Record<string,any>;
const status:Item={queued:'等待调度',running:'研究中',paused:'已暂停',blocked:'等待恢复',unresolved:'尚未解决',clarify:'待确认定义',error:'运行异常',proved:'已证明',refuted:'已证伪',stopped:'已结束',kernel_accepted:'Lean 检查通过'};
const mainTabs=['研究','知识库','成果','设置'];
const studyTabs=['研究过程','证明图','智能体','实验','文件'];
const clock=(v:string)=>v ? new Date(v).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit'}) : '';
async function api(path:string, body?:unknown){
  const r=await fetch(path,body===undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const j=await r.json(); if(!r.ok) throw Error(j.error||String(r.status)); return j;
}
function MathText({text}:{text:string}){
  const parts=(text||'').split(/(\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$[^$\n]+\$)/g);
  return <div className="prose">{parts.map((v,i)=>{
    const block=v.startsWith('$$')||v.startsWith('\\[');
    const inline=v.startsWith('$')||v.startsWith('\\(');
    if(block||inline){
      const n=block||v.startsWith('\\(')?2:1;
      return <span key={i} dangerouslySetInnerHTML={{__html:katex.renderToString(v.slice(n,-n),{displayMode:block,throwOnError:false,trust:false})}}/>;
    }return <React.Fragment key={i}>{v}</React.Fragment>;
  })}</div>
}
function Code({value}:{value:string}){
 const [copied,copy]=useState(false);
 return <div className="code"><button className="copy" onClick={()=>navigator.clipboard.writeText(value).then(()=>{copy(true);setTimeout(()=>copy(false),1200)})}>{copied?'已复制':'复制'}</button><pre>{value.split(/(\b(?:theorem|let|by|fun|intro|have|exact|simp|rw|example|namespace|end|import|Prop|Bool|Nat)\b)/g).map((s,i)=>i%2?<strong key={i}>{s}</strong>:s)}</pre></div>
}
function Badge({v}:{v:string}){return <span className={'badge '+v}>{status[v]||v}</span>}
async function attachments(files:File[]){
 return Promise.all(files.map(async f=>({name:f.name,base64:await new Promise<string>((resolve,reject)=>{
   const r=new FileReader();r.onload=()=>resolve(String(r.result).split(',')[1]);r.onerror=reject;r.readAsDataURL(f)
 })})))
}
function NewStudy({onCreate,fail}:{onCreate:(id:string)=>void,fail:(x:string)=>void}){
 const [q,set]=useState(''),[files,choose]=useState<File[]>([]),[busy,work]=useState(false);
 async function create(){try{work(true);const r=await api('/api/projects',{question:q,files:await attachments(files)});onCreate(r.id)}catch(e){fail(String(e))}finally{work(false)}}
 return <section className="newstudy"><h1>新建研究</h1><textarea autoFocus aria-label="数学问题" placeholder="输入数学问题、定义及需要证明的结论…" value={q} onChange={e=>set(e.target.value)}/>
 <div className="actions"><label className="filebtn">＋ 添加参考资料<input type="file" multiple accept=".pdf,.txt,.md,.lean" onChange={e=>choose([...files,...Array.from(e.target.files||[])])}/></label>
 <button className="primary" disabled={!q.trim()||busy} onClick={create}>{busy?'正在提交…':'开始研究'}</button></div>
 {files.map((f,i)=><button className="chip" key={i} onClick={()=>choose(files.filter((_,j)=>i!==j))}>{f.name} ×</button>)}</section>
}
function FilePane({id,path,liveLog,setPath,fail}:{id:string,path:string,liveLog:boolean,setPath:(s:string)=>void,fail:(s:string)=>void}){
 const [files,list]=useState<string[]>([]),[content,show]=useState(''),[filter,search]=useState('');
 const rel='/api/projects/'+id+'/file?path='+encodeURIComponent(path.replaceAll('\\','/'));
 useEffect(()=>{let gone=false;api('/api/projects/'+id+'/files').then(x=>{if(!gone)list(x)}).catch(e=>fail(e.message));return()=>{gone=true}},[id,path]);
 useEffect(()=>{
   show('');
   if(!path||path.endsWith('.pdf'))return;
   const controller=new AbortController();
   let timer:number|undefined;
   async function read(){
     try {
       const response=await fetch(rel,{signal:controller.signal,cache:'no-store'});
       if(!response.ok)throw Error('读取文件失败（HTTP '+response.status+'）');
       const value=await response.text();
       if(!controller.signal.aborted)show(value);
     }catch(error){if(!controller.signal.aborted)fail(String(error))}
     if(liveLog&&!controller.signal.aborted)timer=window.setTimeout(read,2000);
   }
   read();
   return()=>{controller.abort();window.clearTimeout(timer)};
 },[rel,path,liveLog,fail]);
 return <div className="files"><div><input aria-label="筛选文件" placeholder="筛选文件" value={filter} onChange={e=>search(e.target.value)}/><div className="filelist">{files.filter(f=>f.includes(filter)).map(f=><button key={f} className={f===path?'selected':''} onClick={()=>setPath(f)}>{f}</button>)}</div></div>
 <article>{path?<><div className="row"><b>{path.split('/').pop()}</b><a href={rel+'&download=1'}>下载</a></div>{content&&<Code value={content}/>}</>:<p>选择文件查看内容。</p>}</article></div>
}
function EventLine({e,open}:{e:Item,open:(path:string)=>void}){
 const d=e.payload||{};return <div className="event"><div className="by">{e.actor} <time>{clock(e.at)}</time>{d.status&&<Badge v={d.status}/>}</div>
 {d.instance&&<small>{d.instance}</small>}<MathText text={e.text}/>{d.statement&&<Code value={d.statement}/>}
 {d.assumptions&&<p>{d.assumptions}</p>}{d.strategy&&<MathText text={d.strategy}/>}
 {d.routes?.map((r:Item,i:number)=><p key={i}><b>{r.method}</b>　{r.reason}</p>)}
 {d.lemmas?.map((l:Item,i:number)=><details key={i}><summary>{l.name} · 候选引理</summary><Code value={l.statement}/><p>{l.reason}</p></details>)}
 {d.error&&<details><summary>查看错误</summary><Code value={d.error}/></details>}
 {d.model&&d.effort&&<small>{d.call_state==='completed'||d.usage?'实际模型':'请求模型'}　{d.model} · {d.effort}
 {d.usage&&<> · 输入 {d.usage.input_tokens} / 输出 {d.usage.output_tokens} tokens</>}</small>}
 {(d.file||d.receipt)&&<button className="link" onClick={()=>open(d.file||d.receipt)}>查看{d.file?'源码或记录':'调用回执'}</button>}
 </div>
}
function Agents({events,open}:{events:Item[],open:(path:string)=>void}){
 const calls=events.filter(e=>e.payload?.call||e.payload?.thread||e.payload?.call_state);
 if(!calls.length)return <p>尚无模型调用。</p>;
 return <>{Array.from(new Set(calls.map(e=>e.actor))).map(role=>{
   const rows=calls.filter(e=>e.actor===role);
   const instances=Array.from(new Set(rows.map(e=>e.payload.instance||'历史调用')));
   return <section key={role}><h2>{role}</h2>{instances.map(name=><details key={name}><summary>{name}</summary>
     {rows.filter(e=>(e.payload.instance||'历史调用')===name).map(e=><EventLine key={e.n} e={e} open={open}/>)}
   </details>)}</section>;
 })}</>;
}
function Settings({data}:{data:Item}){
 const duties:Item[]=data.duties||[];
 return <><h1>设置</h1><dl>{Object.entries({'认证':data.auth,'证明验证器':'Lean '+data.lean,'本地数据目录':data.data}).map(
   ([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{String(v)}</dd></React.Fragment>
 )}</dl>{Array.from(new Set(duties.map(d=>d.role))).map(role=><section key={role}><h2>{role}</h2><dl>
   <dt>模型</dt><dd>{duties.find(d=>d.role===role)?.model||data.model}</dd>
   {['max','xhigh','high'].map(effort=>{
     const labels=duties.filter(d=>d.role===role&&d.effort===effort).map(d=>d.task);
     const names:Record<string,string>={max:'Max',xhigh:'Extra High',high:'High'};
     return labels.length?<React.Fragment key={effort}><dt>{names[effort]}</dt><dd>{labels.join('、')}</dd></React.Fragment>:null
   })}</dl></section>)}</>;
}
function Graph({data,events,open}:{data:Item,events:Item[],open:(p:string)=>void}){
 const [mode,set]=useState('正式依赖'),[query,find]=useState(''),[scale,zoom]=useState(1),[choice,pick]=useState('');
 const edges:Item=data.final?.graph.edges||Object.fromEntries((data.admitted||[]).map((e:Item)=>[e.name,e.dependencies]));
 const all=[...(data.admitted||[]),...(data.library||[]),...(data.final?[data.final.entry]:[])];
 const levels:Item={};function level(n:string):number{if(levels[n]!==undefined)return levels[n];return levels[n]=1+Math.max(-1,...(edges[n]||[]).map(level))}
 Object.keys(edges).forEach(level);const coords:Item={},counts:Item={};
 for(const n of Object.keys(levels)){const x=levels[n];coords[n]=[x*270+12,(counts[x]||0)*74+18];counts[x]=(counts[x]||0)+1}
 const entry=all.find((e:Item)=>e.name===choice);
 return <><div className="toolbar">{['正式依赖','研究路线'].map(t=><button key={t} className={mode===t?'active':''} onClick={()=>set(t)}>{t}</button>)}<input placeholder="查找引理或路线" value={query} onChange={e=>find(e.target.value)}/><button onClick={()=>zoom(Math.max(.6,scale-.1))}>−</button><button onClick={()=>zoom(Math.min(2,scale+.1))}>＋</button></div>
 {mode==='研究路线'?<RouteMap events={events} question={data.project.question} query={query} scale={scale}/>:Object.keys(edges).length?<><div className="graph"><svg width={(Math.max(...Object.values(levels) as number[])+1)*270*scale} height={(Math.max(...Object.values(counts) as number[])*76+14)*scale}><g transform={'scale('+scale+')'}>{Object.keys(edges).flatMap(n=>(edges[n]||[]).map((dep:string)=>coords[dep]&&<path key={dep+n} d={'M'+(coords[dep][0]+226)+' '+(coords[dep][1]+20)+' L'+coords[n][0]+' '+(coords[n][1]+20)} stroke="#97a098" fill="none"/>))}{Object.keys(edges).map(n=><g key={n} tabIndex={0} role="button" onKeyDown={e=>e.key==='Enter'&&pick(n)} onClick={()=>pick(n)} opacity={query&&!n.toLowerCase().includes(query.toLowerCase())?.3:1}><rect x={coords[n][0]} y={coords[n][1]} width="226" height="40" rx="5" fill={n===choice?'#d6e8db':'#edf3ed'} stroke="#bdcbbf"/><text x={coords[n][0]+10} y={coords[n][1]+25}>{n.replace(/^p[0-9a-f]+_/,'').slice(0,29)}</text><title>{n}</title></g>)}</g></svg></div>{choice&&<article><h3>{choice}</h3>{entry?<><Code value={entry.declaration}/><MathText text={entry.argument}/></>:<p>跨课题引理，见知识库。</p>}<small>直接依赖　{(edges[choice]||[]).join('、')||'无项目内引理'}</small></article>}</>:<p>尚无经 Lean 检查的声明。</p>}</>
}
function Workspace({id,fail,changed}:{id:string,fail:(s:string)=>void,changed:()=>void}){
 const [data,load]=useState<Item|null>(null),[events,logs]=useState<Item[]>([]),[tab,select]=useState(studyTabs[0]);
 const [note,compose]=useState(''),[path,setPath]=useState(''),[search,filter]=useState('');const cursor=useRef(0);
 useEffect(()=>{let gone=false,timer:any;cursor.current=0;logs([]);load(null);select(studyTabs[0]);setPath('');filter('');
 async function sync(){try{const d=await api('/api/projects/'+id+'/detail?after='+cursor.current);if(gone)return;
 load(d);if(d.events.length){cursor.current=d.events.at(-1).n;logs(a=>a.concat(d.events))}}catch(e){if(!gone)fail(String(e))}finally{if(!gone)timer=setTimeout(sync,1800)}}
 sync();return()=>{gone=true;clearTimeout(timer)}},[id]);
 const open=(p:string)=>{setPath(p.replaceAll('\\','/'));select('文件')};
 async function act(action:string){try{await api('/api/projects/'+id+'/control',{action});changed()}catch(e){fail(String(e))}}
 async function send(){try{await api('/api/projects/'+id+'/note',{text:note});compose('')}catch(e){fail(String(e))}}
 if(!data)return <p>读取研究记录…</p>;
 const row=data.project,done=['stopped','proved','refuted'].includes(row.status);
 const latestCalls=new Map<string,Item>();
 for(const e of events)if(e.payload?.receipt)latestCalls.set(e.payload.receipt,e);
 const pending=[...latestCalls.values()].filter(e=>e.payload.call_state==='running'||(!e.payload.call_state&&e.payload.call&&!e.payload.thread));
 const liveLog=row.status==='running'&&/\/(CLI|stderr)\.log$/.test(path)&&pending.some(e=>
   path.startsWith(e.payload.receipt.replaceAll('\\','/').replace(/调用\.yaml$/,'')));
 return <><h1>{row.title}</h1><div className="row meta"><span><Badge v={row.status}/>　{new Date(row.created).toLocaleString('zh-CN')}</span><span>{['queued','running'].includes(row.status)&&<button onClick={()=>act('pause')}>暂停</button>}
 {['paused','unresolved','blocked','error'].includes(row.status)&&<button onClick={()=>act('resume')}>恢复</button>}
 {!done&&<button onClick={()=>act('stop')}>结束</button>}
 <a href={'/api/projects/'+id+'/export'}>导出</a></span></div>
 {row.status==='running'&&pending.length>0&&<small>{pending.map(e=>[e.actor,e.payload.task,e.payload.instance,e.payload.effort_requested].filter(Boolean).join(' · ')).join('　/　')} 正在处理</small>}
 {['blocked','clarify','unresolved','paused','error'].includes(row.status)&&<p className="notice">{row.reason}</p>}
 <div className="tabs">{studyTabs.map(t=><button key={t} className={tab===t?'active':''} onClick={()=>select(t)}>{t}</button>)}</div>
 {tab==='研究过程'&&<>{data.final&&<article className="paper"><h2>数学结论</h2><MathText text={data.final.report.proof}/><p>{data.final.report.scope}</p><button className="link" onClick={()=>open('04_Lean证明/Proof.lean')}>查看最终 Lean 证明</button></article>}
 <div className="filters"><input placeholder="搜索研究记录" aria-label="搜索研究记录" value={search} onChange={e=>filter(e.target.value)}/></div>
 {events.filter(e=>search?JSON.stringify(e).toLowerCase().includes(search.toLowerCase()):!e.payload?.call&&!e.payload?.thread&&!e.payload?.call_state).map(e=><EventLine key={e.n} e={e} open={open}/>)}</>}
 {tab==='证明图'&&<Graph data={data} events={events} open={open}/>}
 {tab==='智能体'&&<Agents events={events} open={open}/>}
 {tab==='实验'&&data.experiment?.method==='integer_search'&&<article><h2>有限整数枚举</h2><MathText text={data.experiment.plan.meaning}/><p>共 {data.experiment.tested} 个赋值，{data.experiment.applicable} 个满足假设，{data.experiment.failing} 个违反结论。</p><button onClick={()=>open('06_计算证书/有限整数.yaml')}>查看证书</button> <button onClick={()=>open('05_计算程序/finite_search.py')}>查看计算程序</button></article>}
 {tab==='实验'&&data.experiment?.method==='field_ddt'&&<article><h2>有限域差分分布表</h2><p>GF(2^{data.experiment.degree})，幂指数 {data.experiment.power}，差分均匀度 {data.experiment.differential_uniformity}。</p><p>{data.experiment.basis}</p><button onClick={()=>open('06_计算证书/差分表.yaml')}>查看差分表和见证</button></article>}
 {tab==='实验'&&!['integer_search','field_ddt'].includes(data.experiment?.method)&&(data.experiment?.tables?<article><h2>布尔真值表枚举</h2><dl>{Object.entries({'变量数':data.experiment.variables,'真值表数':data.experiment.tables,'满足':data.experiment.satisfying,'不满足':data.experiment.failing,'证书':data.experiment.status}).map(([k,v])=><React.Fragment key={k}><dt>{k}</dt><dd>{String(v)}</dd></React.Fragment>)}</dl>
 {data.experiment.witness&&<p>反例真值表　{data.experiment.witness.values.join('、')}</p>}<button onClick={()=>open('06_计算证书/真值表.yaml')}>查看证书</button> <button onClick={()=>open('05_计算程序/truth_tables.py')}>查看计算程序</button></article>:<p>本课题尚无精确枚举记录。</p>)}
 {tab==='文件'&&<FilePane id={id} path={path} liveLog={liveLog} setPath={setPath} fail={fail}/>}
 {!done&&<div className="composer"><textarea aria-label="补充思路" placeholder="补充数学思路或澄清定义…" value={note} onChange={e=>compose(e.target.value)}/><div className="actions"><label className="filebtn">＋ 添加资料<input type="file" accept=".pdf,.txt,.md,.lean" onChange={async e=>{try{for(const f of await attachments(Array.from(e.target.files||[])))await api('/api/projects/'+id+'/upload',f)}catch(x){fail(String(x))}}}/></label><button disabled={!note.trim()} onClick={send}>发送</button></div></div>}
 </>
}
function App(){
 const [tab,top]=useState('研究'),[id,select]=useState(location.hash.slice(1)),[rows,projects]=useState<Item[]>([]),[data,record]=useState<any>(null);
 const [q,search]=useState(''),[error,fail]=useState('');
 const [kind,kindOf]=useState('定理');
 const refresh=()=>api('/api/projects').then(projects).catch(e=>fail(e.message));
 useEffect(()=>{const change=()=>{select(location.hash.slice(1));top('研究')};window.addEventListener('hashchange',change);return()=>window.removeEventListener('hashchange',change)},[]);
 useEffect(()=>{refresh();const t=setInterval(refresh,3500);return()=>clearInterval(t)},[]);
 useEffect(()=>{let gone=false;record(null);if(tab==='知识库'||tab==='设置')api('/api/'+(tab==='知识库'?(kind==='定理'?'knowledge':'knowledge/records'):'settings')).then(x=>{if(!gone)record(x)}).catch(e=>{if(!gone)fail(e.message)});return()=>{gone=true}},[tab,kind]);
 function choose(x:string){select(x);location.hash=x;top('研究');fail('');refresh()}
 return <><header><span className="brand">PSF</span><nav>{mainTabs.map(t=><button key={t} className={tab===t?'active':''} onClick={()=>{top(t);search('')}}>{t}</button>)}</nav></header>
 {error&&<div className="error" role="alert">{error} <button onClick={()=>fail('')}>关闭</button></div>}
 <div className="layout"><aside><button className="new" onClick={()=>choose('')}>＋ 新建研究</button><h2>研究记录</h2>{rows.map(r=><button key={r.id} className={'study '+(id===r.id?'selected':'')} onClick={()=>choose(r.id)}><i className={r.status}></i>{r.title}</button>)}</aside><main>
 {tab==='研究'&&(id?<Workspace key={id} id={id} changed={refresh} fail={fail}/>:<NewStudy onCreate={choose} fail={fail}/>)}
 {tab==='知识库'&&<><h1>知识库</h1><div className="toolbar">{['定理','文献','实验','候选'].map(k=><button key={k} className={k===kind?'active':''} onClick={()=>kindOf(k)}>{k}</button>)}<input placeholder="搜索名称、命题或数学主题" value={q} onChange={e=>search(e.target.value)}/></div>{Array.isArray(data)&&(kind==='定理'?data.filter(t=>t.name&&[t.name,t.statement,t.category].join(' ').toLowerCase().includes(q.toLowerCase())).map(t=><details key={t.name}><summary>{t.category}　{t.name}</summary><MathText text={t.argument}/><Code value={t.declaration}/><button onClick={()=>choose(t.project)}>打开来源课题</button></details>):data.filter(t=>t.kind===kind&&JSON.stringify(t).toLowerCase().includes(q.toLowerCase())).map((t,i)=><article key={i}><small>{t.status}</small><h3>{t.title}</h3><MathText text={t.text}/>{t.citations?.map((c:string)=><p key={c}>{c}</p>)}<button onClick={()=>choose(t.project)}>打开来源课题</button></article>))}</>}
 {tab==='成果'&&<><h1>研究成果</h1>{rows.filter(r=>['proved','refuted','unresolved','stopped','blocked','error'].includes(r.status)).map(r=><article key={r.id}><Badge v={r.status}/><h3><button className="link" onClick={()=>choose(r.id)}>{r.title}</button></h3><p>{r.reason}</p><a href={'/api/projects/'+r.id+'/export'}>导出研究材料</a></article>)}</>}
 {tab==='设置'&&data&&!Array.isArray(data)&&<Settings data={data}/>}
 </main></div></>
}
createRoot(document.getElementById('root')!).render(<App/>);
