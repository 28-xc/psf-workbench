import React,{useState} from 'react';

export function RouteMap({events,question,query,scale}:{events:any[],question:string,query:string,scale:number}){
 const [selected,select]=useState('root');
 type Node={id:string,name:string,body:string,status:string,col:number,row:number};
 const nodes:Node[]=[{id:'root',name:'原始问题',body:question,status:'冻结前的原文',col:0,row:0}];
 const edges:[string,string][]=[];
 let line=0;
 const seenDecisions=new Set<string>();
 const decisions=events.filter(e=>{
   if(!Array.isArray(e.payload?.routes))return false;
   const key=e.payload.decision_id||JSON.stringify([e.payload.round,e.payload.routes]);
   if(seenDecisions.has(key))return false;
   seenDecisions.add(key);return true;
 });
 for(const decision of decisions){
   for(const [index,route] of decision.payload.routes.entries()){
     const id='r'+decision.n+'-'+index;
     const candidate=events.find(e=>e.n>decision.n&&e.payload?.route?.method===route.method&&
       (!decision.payload.decision_id||e.payload.decision_id===decision.payload.decision_id)&&
       (!route.direction||route.direction===e.payload.direction));
     const lemmas=candidate?.payload?.lemmas||[];
     nodes.push({id,name:route.method,body:[route.reason,candidate?.text,candidate?.payload?.strategy].filter(Boolean).join('\n\n'),
       status:candidate?'已展开':'已规划',col:1,row:line});
     edges.push(['root',id]);
     for(const [k,l] of lemmas.entries()){
       const trials=events.filter(e=>e.payload?.statement===l.statement&&e.n>=candidate.n);
       const accepted=trials.some(e=>e.payload?.status==='kernel_accepted');
       const failed=trials.some(e=>e.payload?.error);
       const lid=id+'-l'+k;
       nodes.push({id:lid,name:l.name,body:l.statement+'\n\n'+l.reason,status:accepted?'Lean 已接受':failed?'尝试未通过':'待证明',col:2,row:line+k});
       edges.push([id,lid]);
     }
     line+=Math.max(1,lemmas.length);
   }
 }
 const get=(id:string)=>nodes.find(n=>n.id===id)!;
 const current=get(selected)||nodes[0];
 const x=(n:Node)=>10+n.col*216, y=(n:Node)=>16+n.row*78;
 return <><div className="graph"><svg role="img" aria-label="根据实际规划记录绘制的研究路线" width={660*scale} height={(Math.max(1,line)*78+15)*scale}>
 <g transform={'scale('+scale+')'}>{edges.map(([a,b])=><path key={a+b} d={'M'+(x(get(a))+186)+' '+(y(get(a))+22)+' L'+x(get(b))+' '+(y(get(b))+22)} stroke="#99a398" fill="none"/>)}
 {nodes.map(n=><g role="button" tabIndex={0} key={n.id} onClick={()=>select(n.id)} onKeyDown={e=>e.key==='Enter'&&select(n.id)} opacity={query&&!(n.name+n.body).toLowerCase().includes(query.toLowerCase())?.3:1}>
 <rect x={x(n)} y={y(n)} width="186" height="49" rx="5" fill={n.id===selected?'#e3ebe1':'#f5f6f3'} stroke="#c6cec5"/>
 <text x={x(n)+8} y={y(n)+18}>{n.name.slice(0,19)}</text><text x={x(n)+8} y={y(n)+37} fill="#677168">{n.status}</text><title>{n.name}</title>
 </g>)}</g></svg></div><article><h3>{current.name}</h3><p>{current.body}</p></article></>
}
