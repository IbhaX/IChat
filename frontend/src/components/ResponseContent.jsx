import React,{useMemo} from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import rehypeHighlight from 'rehype-highlight';
const mdPlugins=[remarkGfm,remarkMath],htmlPlugins=[rehypeKatex,rehypeHighlight];
const safeUrl=v=>{try{const u=new URL(String(v||''));return ['http:','https:'].includes(u.protocol)?u.href:''}catch{return ''}};

// Repair near-valid JSON from models: raw newlines/tabs inside strings, trailing commas,
// text after the closing brace, and truncated output (unterminated string/array/object).
function repairJson(src){
 const start=src.indexOf('{');if(start<0)return null;
 let out='',inStr=false,esc=false;const stack=[];
 for(let i=start;i<src.length;i++){
  const ch=src[i];
  if(inStr){
   if(esc){out+=ch;esc=false;continue}
   if(ch==='\\'){out+=ch;esc=true;continue}
   if(ch==='"'){out+=ch;inStr=false;continue}
   if(ch==='\n'){out+='\\n';continue}
   if(ch==='\r'){continue}
   if(ch==='\t'){out+='\\t';continue}
   out+=ch;continue;
  }
  if(ch==='"'){inStr=true;out+=ch;continue}
  if(ch==='{'||ch==='['){stack.push(ch==='{'?'}':']');out+=ch;continue}
  if(ch==='}'||ch===']'){
   out=out.replace(/,\s*$/,'');
   if(stack.length&&stack[stack.length-1]===ch){stack.pop();out+=ch;if(!stack.length)break;continue}
   continue;
  }
  out+=ch;
 }
 if(inStr){if(esc)out=out.slice(0,-1);out+='"'}
 out=out.replace(/,\s*$/,'').replace(/:\s*$/,':null');
 while(stack.length){out=out.replace(/,\s*$/,'');out+=stack.pop()}
 return out;
}
const tryJson=c=>{try{return JSON.parse(c)}catch{}const r=repairJson(c);if(r){try{return JSON.parse(r)}catch{}}return undefined};
function parseEnvelope(value){
 if(value&&typeof value==='object'&&!Array.isArray(value)){
  const parsed={...value};
  if(typeof parsed.components==='string'){try{parsed.components=JSON.parse(parsed.components)}catch{parsed.components=[]}}
  if(parsed.response&&typeof parsed.response==='object')return {...parsed,...parsed.response};
  return parsed.response_type||Array.isArray(parsed.components)?parsed:null;
 }
 if(typeof value!=='string')return null;
 let raw=value.trim();
 if(raw.charCodeAt(0)===0xFEFF)raw=raw.slice(1);
 const candidates=[raw];
 const firstBrace=raw.indexOf('{');if(firstBrace>0&&raw.includes('response_type'))candidates.push(raw.slice(firstBrace));
 // Research answers can contain explanatory prose followed by a fenced
 // nova-response/JSON envelope. Extract that envelope without losing prose.
 const fenced=[...raw.matchAll(/```(?:nova[-_ ]?response|json)?\s*\n([\s\S]*?)```/gi)];
 for(const match of fenced.reverse())candidates.unshift(match[1].trim());
 if(raw.startsWith('```')){
  const first=raw.indexOf(String.fromCharCode(10)),last=raw.lastIndexOf('```');
  if(first>=0&&last>first)candidates.unshift(raw.slice(first+1,last).trim());
 }
  const openFence=raw.match(/^```[a-z_\- ]*\r?\n/i);
 if(openFence&&!/```\s*$/.test(raw.slice(openFence[0].length)))candidates.unshift(raw.slice(openFence[0].length).trim());
 for(const candidate of candidates){
  let parsed=tryJson(candidate);
  if(parsed===undefined)continue;
  if(typeof parsed==='string'){parsed=tryJson(parsed);if(parsed===undefined)continue}
  if(parsed&&typeof parsed==='object'&&!Array.isArray(parsed)){
   if(typeof parsed.components==='string'){try{parsed.components=JSON.parse(parsed.components)}catch{parsed.components=[]}}
   if(typeof parsed.response==='string'){try{parsed.response=JSON.parse(parsed.response)}catch{}}
   if(parsed.response_type||Array.isArray(parsed.components))return parsed;
  }
 }
 return null;
}
const dataOf=c=>{let d=c?.data;if(typeof d==='string'){try{d=JSON.parse(d)}catch{d={text:d}}}return d&&typeof d==='object'?d:Object.fromEntries(Object.entries(c||{}).filter(([k])=>k!=='type'))};
const displayValue=x=>x==null?'':typeof x==='object'?(x.label||x.name||x.title||x.text||x.value||''):String(x);
function Md({children}){return <ReactMarkdown remarkPlugins={mdPlugins} rehypePlugins={htmlPlugins}>{String(children??'')}</ReactMarkdown>}
function List({data}){let items=data.items??data.values??[];if(typeof items==='string'){try{items=JSON.parse(items)}catch{items=items.split(/\n+/).filter(Boolean)}}if(!Array.isArray(items))items=[items];const Tag=data.ordered||data.type==='ordered'?'ol':'ul';return <section className="structured-list">{data.title&&<h3>{data.title}</h3>}<Tag>{items.map((v,i)=><li key={i}>{v&&typeof v==='object'?<><strong>{v.text||v.label||v.title||v.name||v.value}</strong>{(v.description||v.detail||v.subtitle)&&<span>{v.description||v.detail||v.subtitle}</span>}</>:String(v)}</li>)}</Tag></section>}
function SearchResults({data}){return <section className="structured-search">{(data.title||data.query)&&<h3>{data.title||'Results for '+data.query}</h3>}{(data.results||data.items||[]).map((r,i)=>{const url=safeUrl(r.url),fav=safeUrl(r.favicon);return <article className="structured-search-item" key={i}>{fav&&<img src={fav} alt=""/>}<div><a href={url||undefined} target="_blank" rel="noopener noreferrer">{r.title||r.url||'Source'}</a>{r.source&&<small>{r.source}</small>}<p>{r.description||r.snippet||''}</p></div></article>})}</section>}
function Component({component:c}){const type=c?.type||'paragraph',d=dataOf(c),v=d.text??d.content??d.message??d.value??'';switch(type){
case 'heading':{const Tag='h'+Math.max(1,Math.min(4,Number(d.level)||2));return <Tag className="structured-heading">{v||d.title}</Tag>}
case 'paragraph':return <div className="structured-paragraph"><Md>{v}</Md></div>;
case 'list':case 'bullet_list':case 'steps':return <List data={d}/>;
case 'table':if(d.markdown)return <Md>{d.markdown}</Md>;return <div className="structured-table-wrap"><table><thead><tr>{(d.headers||d.columns||[]).map((h,i)=><th key={i}>{typeof h==='object'?h.label||h.name:h}</th>)}</tr></thead><tbody>{(d.rows||d.data||[]).map((r,i)=><tr key={i}>{(Array.isArray(r)?r:(d.headers||d.columns||[]).map(h=>r[h.key||h])).map((x,j)=><td key={j}>{displayValue(x)}</td>)}</tr>)}</tbody></table></div>;
case 'code':return <pre className="structured-code"><code>{d.code??d.text??''}</code></pre>;
case 'quote':return <blockquote className="structured-quote">{v||d.quote}</blockquote>;
case 'callout':case 'warning':case 'success':case 'error':return <aside className={'structured-callout '+type}><strong>{d.title||({tip:'Key takeaway',info:'Note',warning:'Heads up',success:'Good to know',error:'Problem',danger:'Warning'}[d.variant||type]||'Note')}</strong><Md>{v}</Md></aside>;
case 'divider':return <hr className="structured-divider"/>;
case 'badge':return <span className="structured-badge">{v||d.label}</span>;
case 'metric_card':case 'stat_grid':{const vals=Array.isArray(d)?d:(d.items||d.stats||[d]);return <div className="structured-metrics">{vals.map((x,i)=><div className="structured-metric" key={i}><small>{x.label||x.title}</small><strong>{x.value??'—'} {x.unit||''}</strong>{x.delta!=null&&<span>{x.delta}{x.delta_unit||'%'}</span>}</div>)}</div>}
case 'search_result':return <SearchResults data={{...d,results:d.results||d.items||d.sources||[]}}/>;
case 'card':return <section className="structured-card">{d.title&&<h3>{d.title}</h3>}<Md>{d.content||d.description||v}</Md></section>;
case 'keyvalue':{const pairs=d.pairs||d.items||d.values;const entries=Array.isArray(pairs)?pairs.map(x=>[x.key||x.label||x.name||'Item',x.value??x.text??x.description??'']):Object.entries(d.data||d).filter(([k])=>!['title','pairs'].includes(k));return <section className="structured-kv-wrap">{d.title&&<h3>{d.title}</h3>}<dl className="structured-kv">{entries.map(([k,x],i)=><React.Fragment key={i}><dt>{k}</dt><dd>{displayValue(x)}</dd></React.Fragment>)}</dl></section>}
case 'json_viewer':return <pre className="structured-code">{JSON.stringify(d.data??d,null,2)}</pre>;
case 'progress':{const n=Math.max(0,Math.min(100,Number(d.value)||0));return <div className="structured-progress"><div><span>{d.label||'Progress'}</span><b>{Math.round(n)}%</b></div><progress max="100" value={n}/>{d.status&&<small>{d.status}</small>}</div>}
case 'instructions':{const steps=d.steps||d.items||[];return <section className="structured-instructions">{d.title&&<h3>{d.title}</h3>}<ol>{steps.map((step,i)=><li key={i}><b>{typeof step==='object'?(step.title||step.label||'Step '+(i+1)):'Step '+(i+1)}</b><span>{typeof step==='object'?(step.description||step.detail||step.text||''):String(step)}</span></li>)}</ol></section>}
case 'comparison':return <div className="structured-table-wrap">{d.title&&<h3 className="structured-component-title">{d.title}</h3>}<table><thead><tr>{(d.columns||[]).map((h,i)=><th key={i}>{displayValue(h)}</th>)}</tr></thead><tbody>{(d.rows||[]).map((r,i)=><tr key={i}>{(Array.isArray(r)?r:Object.values(r)).map((x,j)=><td key={j}>{displayValue(x)}</td>)}</tr>)}</tbody></table></div>;
case 'timeline':return <section className="structured-timeline">{d.title&&<h3>{d.title}</h3>}{(d.events||[]).map((e,i)=><div key={i}><small>{e.date||e.time||''}</small><b>{e.title||e.label||'Event'}</b><p>{e.description||e.detail||''}</p></div>)}</section>;
case 'chart':{const rows=d.data||d.points||[],numeric=rows.length?Object.keys(rows[0]||{}).find(k=>typeof rows[0][k]==='number'):null;const key=d.value_key||d.valueKey||numeric;const max=Math.max(1,...rows.map(r=>Number(r[key])||0));return <section className="structured-chart">{d.title&&<h3>{d.title}</h3>}{rows.length&&key?rows.map((r,i)=><div className="structured-chart-row" key={i}><span>{r.label||r.name||r.x||r.category||'Item '+(i+1)}</span><div><i style={{width:Math.max(2,(Number(r[key])||0)/max*100)+'%'}}/></div><b>{displayValue(r[key])}</b></div>):<p>Chart data is unavailable.</p>}</section>}
case 'gauge':{const n=Number(d.value)||0,max=Number(d.max)||100,pct=Math.max(0,Math.min(100,n/max*100));return <div className="structured-gauge"><div style={{'--gauge-value':pct+'%'}}><b>{n}{d.unit||''}</b></div><span>{d.label||'Progress'}</span></div>}
case 'spacer':return <div style={{height:12}}/>;
case 'key_concept':case 'highlight_box':case 'key_takeaway':case 'did_you_know':case 'important_note':case 'warning_box':case 'remember_this':case 'real_world':case 'think_about':case 'quick_check':case 'case_study':case 'summary':case 'vocabulary_card':case 'formula_card':case 'quote_card':case 'image_illustration':case 'diagram':case 'flowchart':case 'infographic':case 'timeline':case 'comparison_table':case 'statistics_card':case 'references':{
 const title=d.title||d.label||d.term||type.replaceAll('_',' ');const body=d.text||d.description||d.definition||d.question||d.expression||d.caption||'';
 if(type==='quote_card')return <blockquote className="structured-quote">{d.text||d.quote||''}{d.author&&<footer>{d.author}</footer>}</blockquote>;
 if(type==='statistics_card')return <Component component={{type:'stat_grid',data:{title,stats:d.stats||d.items||[]}}}/>;
 if(type==='comparison_table')return <Component component={{type:'comparison',data:d}}/>;
 if(type==='timeline')return <Component component={{type:'timeline',data:d}}/>;
 if(type==='references')return <SearchResults data={{title,results:d.items||d.references||[]}}/>;
 return <aside className={'structured-callout '+(type==='warning_box'?'warning':type==='key_takeaway'?'success':'info')}><strong>{title}</strong>{body&&<Md>{body}</Md>}{Array.isArray(d.points)&&<List data={{items:d.points}}/>}{Array.isArray(d.steps)&&<List data={{items:d.steps,ordered:true}}/>}{Array.isArray(d.labels)&&<List data={{items:d.labels}}/>}</aside>;
}
default:{const fallback=typeof v==='string'&&v?v:d.title||d.description||d.label||'';return <section className="structured-card">{d.title&&<h3>{d.title}</h3>}{fallback?<Md>{fallback}</Md>:Array.isArray(d.items)?<List data={d}/>:<span>{type.replaceAll('_',' ')}</span>}</section>}
}}
const researchTypeMap={chapter_intro:'paragraph',section:'card',code_block:'code',image_gallery:'card',quiz:'instructions',flashcards:'instructions',lets_understand:'instructions',summary:'summary'};
export function ResearchBlock({block}){if(!block)return null;const type=researchTypeMap[block.type]||block.type;const d=block.data||{};return <><Component component={{type,data:d}}/>{(block.blocks||[]).map((child,i)=><ResearchBlock key={child.id||i} block={child}/>)}</>}

export default function ResponseContent({text,onPrompt}){const env=useMemo(()=>parseEnvelope(text),[text]);if(!env){const partial=typeof text==='string'&&text.trim().startsWith('{')&&text.includes('response_type');return partial?<div className="structured-loading"><span className="spinner"/>Preparing structured response…</div>:<Md>{text||''}</Md>}const payload=env.response&&typeof env.response==='object'?{...env,...env.response}:env;const comps=Array.isArray(payload.components)?payload.components:[],sources=payload.sources||[],results=payload.results||[],prompts=payload.suggested_prompts||[];return <div className="structured-response">{payload.content&&<div className="structured-prose"><Md>{payload.content}</Md></div>}{comps.map((c,i)=><Component key={(c.type||'component')+'-'+i} component={c}/>)}{payload.visualization&&<Component component={{type:'chart',data:payload.visualization}}/>}{results.length>0&&!comps.some(c=>c.type==='search_result')&&<SearchResults data={{title:payload.title||'Search results',results}}/>}{!results.length&&sources.length>0&&!comps.some(c=>c.type==='search_result')&&<SearchResults data={{title:'Sources',results:sources}}/>}{prompts.length>0&&<div className="structured-prompts">{prompts.map((p,i)=><button key={i} onClick={()=>onPrompt?.(p)}>{p}</button>)}</div>}</div>}
