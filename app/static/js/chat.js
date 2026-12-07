/* Chat page logic - conversations, streaming, models, agents. */
(function(){
// --- Models ---------------------------------------------------------------
const MODELS=[
  {id:'auto',name:'auto',desc:'Gateway routes to any healthy provider',color:'linear-gradient(135deg,#faff69,#e6eb52)',tag:'Au',text:'#0a0a0a'},
];
const PALETTE=['#6366f1','#ef5b6e','#34d399','#f0a04b','#8b5cf6','#059669','#e5534b','#5e6ad2'];
function modelCost(m){
  const p=m&&m.pricing;
  if(!p||typeof p!=='object')return m&&m.owned_by==='gateway'?'routed':'cost n/a';
  const i=+p.input_per_mtok||0,o=+p.output_per_mtok||0;
  if(i===0&&o===0)return 'free';
  const fmt=v=>v<1?'$'+v.toFixed(2):'$'+v.toFixed(2).replace(/0+$/,'').replace(/\.$/,'');
  return `${fmt(i)} in / ${fmt(o)} out per Mtok`;
}
async function loadModels(silent){
  try{
    const r=await fetch(API_BASE+'/v1/models?usable=1',{headers:apiHeaders()});
    if(r.status===401){
      const j=await r.json().catch(()=>({}));
      if(window.NovaAuth)NovaAuth.on401(j);
    }
    if(!r.ok)throw new Error('HTTP '+r.status);
    const data=((await r.json()).data||[]).filter(m=>m.usable!==false);
    if(data.length){
      MODELS.length=0;
      data.forEach((m,i)=>{
        const c=PALETTE[i%PALETTE.length];
        const cost=modelCost(m);
        MODELS.push({id:m.id,name:m.id,desc:(m.owned_by||'')+' · '+cost,cost,
          color:`linear-gradient(135deg,${c},${PALETTE[(i+3)%PALETTE.length]})`,
          tag:(m.owned_by||m.id).slice(0,2)});
      });
      const prevId=state.model&&state.model.id;
      state.model=MODELS.find(m=>m.id===prevId)||state.model;
      $('#modelName').textContent=state.model.name;
      $('#modelIcon').style.background=state.model.color;
      updateModelVia();
      renderModels();
      if(!silent)toast(`Connected - ${data.length} models`,'ok');
    }
  }catch(e){toast('Gateway unreachable - check server','err');}
}

// --- State ----------------------------------------------------------------
const state={model:MODELS[0],conversations:[],current:null,streaming:false,abort:null,agent:null,group:null,groupMode:false,multiMode:'parallel',researchMode:false,depth:'auto'};
try{state.rpChar=JSON.parse(localStorage.getItem('nova_rp_char')||'null')||null;}catch(_){state.rpChar=null;}
window.__chatState=state; // wizard.js reads agent
const STORE_KEY='nova_chat_state_v1';
let pendingMode=null;
function saveState(){
  try{
    if(state.current)state.current.t=Date.now();
    const cur=state.current?state.current.id:null;
    const payload={
      modelId:state.model.id,depth:state.depth,conversations:state.conversations,currentId:cur,
      researchMode:pendingMode?pendingMode.researchMode:!!state.researchMode,
      agentId:pendingMode?pendingMode.agentId:(state.agent?state.agent.id:null),
      multiMode:pendingMode?pendingMode.multiMode:state.multiMode,
      groupMode:pendingMode?pendingMode.groupMode:!!state.groupMode,
      groupIds:pendingMode?pendingMode.groupIds:(state.group?state.group.agents.map(a=>a.id):[])};
    try{localStorage.setItem(STORE_KEY,JSON.stringify(payload));}
    catch(_){
      // Quota exceeded - cached html and image dataURLs are the bulk.
      // Persist a text-only copy; messages re-render on load.
      payload.conversations=payload.conversations.map(c=>({...c,
        msgs:(c.msgs||[]).map(m=>({...m,html:undefined,images:undefined}))}));
      try{localStorage.setItem(STORE_KEY,JSON.stringify(payload));}catch(_){}
    }
  }catch(_){}
  syncToServer();
}

// --- Server persistence (best-effort; localStorage is the source of truth) --
let _syncT=null;
function syncToServer(){
  clearTimeout(_syncT);
  _syncT=setTimeout(async()=>{
    for(const c of state.conversations){
      try{
        // Text-only payload - html/images are render caches, not data.
        const msgs=(c.msgs||[]).map(m=>({
          role:m.role,text:m.text,t:m.t,model:m.model,
          agentName:m.agentName,person:m.person||null,failed:!!m.failed}));
        await fetch(API_BASE+'/v1/conversations/'+c.id,{
          method:'PUT',headers:apiHeaders(),
          body:JSON.stringify({name:c.name,messages:msgs})});
      }catch(_){/* offline */}
    }
  },800);
}
async function fetchServerConversations(){
  try{
    const r=await fetch(API_BASE+'/v1/conversations',{headers:apiHeaders()});
    if(!r.ok)return;
    const remote=await r.json();
    const localIds=new Set(state.conversations.map(c=>c.id));
    let added=0;
    for(const rc of remote){
      if(localIds.has(rc.client_id))continue;
      try{
        const fr=await fetch(API_BASE+'/v1/conversations/'+rc.client_id,{headers:apiHeaders()});
        if(!fr.ok)continue;
        const d=await fr.json();
        if(d.messages&&d.messages.length){
          state.conversations.push({id:d.client_id,name:d.name||'Chat',
            msgs:d.messages.map(m=>({role:m.role,text:m.text||'',html:m.html||'',t:m.t||Date.now(),model:m.model,agentName:m.agentName,person:m.person||null})),
            t:Date.parse(d.updated_at||'')||Date.now()});
          added++;
        }
      }catch(_){}
    }
    if(!state.current&&state.conversations.length)state.current=state.conversations[0];
    // Fresh browser (seed welcome only) + server transcripts → open the
    // newest real conversation instead of the empty welcome chat.
    else if(added&&state.current&&state.current.name==='Welcome chat'
      &&(state.current.msgs||[]).length<=1){
      state.current=[...state.conversations]
        .sort((a,b)=>(b.t||0)-(a.t||0))[0];
    }
  }catch(_){}
}
function loadState(){
  try{
    const raw=localStorage.getItem(STORE_KEY);if(!raw)return false;
    const s=JSON.parse(raw);
    if(!s.conversations||!s.conversations.length)return false;
    state.conversations=s.conversations;
    // Resume the session the user was in - only fall back to a fresh chat
    // when the stored session is gone or the state is stale (>30 days).
    const STALE_MS=30*24*3600*1000;
    const prev=s.currentId&&state.conversations.find(c=>c.id===s.currentId);
    const newest=[...state.conversations].sort((a,b)=>(b.t||0)-(a.t||0))[0];
    const live=(prev||newest);
    if(live&&(live.t||0)>Date.now()-STALE_MS){state.current=live;}
    else{const fresh=mkConv('New conversation');state.conversations.unshift(fresh);state.current=fresh;}
    if(['auto','quick','standard','deep'].includes(s.depth))state.depth=s.depth;
    pendingMode={researchMode:!!s.researchMode,agentId:s.agentId||null,
      multiMode:s.multiMode||(s.pipelineMode?'pipeline':'parallel'),
      groupMode:!!s.groupMode,groupIds:Array.isArray(s.groupIds)?s.groupIds:[]};
    paintDepth();paintModeChips();
    const m=MODELS.find(x=>x.id===s.modelId)||(typeof s.modelId==='string'&&s.modelId ? {...MODELS[0],id:s.modelId,name:s.modelId} : null);
    if(m){state.model=m;$('#modelName').textContent=m.name;$('#modelIcon').style.background=m.color;updateModelVia();}
    return true;
  }catch(_){return false;}
}
function mkConv(name){return{id:Math.random().toString(36).slice(2,9),name,msgs:[],t:Date.now()};}
function seed(){
  const c=mkConv('Welcome chat');
  c.msgs.push({role:'assistant',t:Date.now(),
    text:"Welcome to **iChat Chat** - powered by your iChat Gateway.\n\nTry:\n- Asking me anything (I stream replies)\n- Typing `/` for commands\n- Agents & modes from **＋** in the message box\n- Switching models in the top bar"});
  state.conversations.push(c);state.current=c;
}

// --- Markdown + rich blocks ------------------------------------------------
function mdTable(rows){
  const parse=l=>l.trim().replace(/^\||\|$/g,'').split('|').map(c=>c.trim());
  const head=parse(rows[0]);
  const body=rows.slice(2).map(parse).filter(r=>r.length&&r.some(c=>c));
  return `<div style="overflow-x:auto;margin:10px 0"><table class="ui-table" style="font-size:12.5px"><thead><tr>${head.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${body.map(r=>`<tr>${head.map((_,i)=>`<td>${r[i]||''}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
function richBlock(lang,code){
  const txt=code.trim();
  try{
    const j=JSON.parse(txt);
    const items=Array.isArray(j)?j:(j.items||j.cards||null);
    if(lang==='carousel'&&items){
      const cards=items.map((it,i)=>`
        <div class="ui-card ui-card-pad" style="min-width:200px;flex:none;scroll-snap-align:start">
          ${it.icon?`<div style="font-size:20px;margin-bottom:6px">${it.icon}</div>`:''}
          <b style="font-size:13px;display:block;margin-bottom:4px">${esc(it.title||'')}</b>
          <div class="t-xs tx-2">${esc(it.body||it.description||'')}</div>
          ${it.badge?`<span class="pill info" style="margin-top:6px">${esc(it.badge)}</span>`:''}
        </div>`).join('');
      return `<div class="rich-wrap"><div class="codehead"><span>carousel · ${items.length} items</span><span><button class="car-btn" data-d="-1">‹</button><button class="car-btn" data-d="1">›</button></span></div>
        <div class="carousel" style="display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory;padding:10px 2px">${cards}</div></div>`;
    }
    if((lang==='cards'||lang==='json')&&items){
      return `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin:10px 0">`+
        items.map(it=>`<div class="ui-card ui-card-pad">${it.icon?`<div style="font-size:18px;margin-bottom:5px">${it.icon}</div>`:''}<b style="font-size:12.5px;display:block;margin-bottom:3px">${esc(it.title||'')}</b><div class="t-xs tx-2">${esc(it.body||it.description||'')}</div>${it.badge?`<span class="pill info" style="margin-top:6px">${esc(it.badge)}</span>`:''}</div>`).join('')+`</div>`;
    }
    if(lang==='table'&&items){
      const keys=[...new Set(items.flatMap(o=>Object.keys(o)))];
      return `<div style="overflow-x:auto;margin:10px 0"><table class="ui-table" style="font-size:12.5px"><thead><tr>${keys.map(k=>`<th>${esc(k)}</th>`).join('')}</tr></thead><tbody>${items.map(it=>`<tr>${keys.map(k=>`<td>${esc(it[k]??'')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    }
  }catch(_){}
  if(lang==='table'){ // markdown table text
    const rows=txt.split('\n').filter(l=>l.includes('|'));
    if(rows.length>=2&&/^[\s|:-]+$/.test(rows[1]))return mdTable(rows);
  }
  return null;
}
function md(src){
  // Rich path: marked + DOMPurify when CDN loaded; custom fallback otherwise.
  if(window.marked&&window.DOMPurify){
    try{
      if(window.hljs&&!marked.__hl){marked.setOptions({highlight:(c,l)=>
        window.hljs.getLanguage(l)?window.hljs.highlight(c,{language:l}).value:window.hljs.highlightAuto(c).value});
        marked.__hl=true;}
      const rich=[];
      let pre=src.replace(/```(\w*)\n?([\s\S]*?)```/g,(m,lang,code)=>{
        const r=richBlock(lang,code);
        if(r){rich.push(r);return ` ${rich.length-1} `;}
        return m;
      });
      let html=DOMPurify.sanitize(marked.parse(pre,{breaks:true}),{USE_PROFILES:{html:true}});
      html=html.replace(/ (\d+) /g,(m,i)=>rich[+i]);
      return html;
    }catch(_){/* fall through to custom */}
  }
  let html=esc(src);
  // fenced blocks: rich renderers first, else code
  html=html.replace(/```(\w*)\n?([\s\S]*?)```/g,(m,lang,code)=>{
    const rich=richBlock(lang,code);
    if(rich)return rich;
    return `<div class="codeblock"><div class="codehead"><span>${lang||'code'}</span><button class="copy-code">copy</button></div><pre><code>${code.trimEnd()}</code></pre></div>`;
  });
  // inline markdown tables | a | b |\n|---|---|
  html=html.replace(/((?:^\|[^\n]+\|\s*$\n?){2,})/gm,block=>{
    const rows=block.trim().split('\n');
    if(rows.length>=2&&/^\|[\s|:-]+\|$/.test(rows[1]))return mdTable(rows);
    return block;
  });
  html=html.replace(/`([^`\n]+)`/g,'<code class="ic">$1</code>');
  html=html.replace(/\*\*([^*]+)\*\*/g,'<b>$1</b>');
  html=html.replace(/_([^_\n]+)_/g,'<i>$1</i>');
  html=html.replace(/(?:^|\n)- ([^\n]+)/g,'\n<ul><li>$1</li></ul>');
  html=html.replace(/(?:^|\n)(\d+)\. ([^\n]+)/g,'\n<ul><li>$1. $2</li></ul>');
  html=html.replace(/<\/ul>\n<ul>/g,'');
  html=html.split(/\n{2,}/).map(p=>{
    const t=p.trim();
    return /^<div class="codeblock"|^<ul>/.test(t)?t:`<p>${p.replace(/\n/g,'<br>')}</p>`;
  }).join('');
  return html;
}
const timeStr=t=>new Date(t).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'});
function errText(e){
  let s=typeof e==='string'?e:(e.message||JSON.stringify(e));
  try{const j=JSON.parse(s);return j.message||j.error?.message||s;}catch(_){return s.slice(0,300);}
}
function reasoningEl(r){
  return `<details class="ui-acc" style="margin-bottom:8px;opacity:.8"><summary class="t-xs tx-3" style="cursor:pointer">🧠 Reasoning</summary><div class="acc-body t-xs tx-2" style="padding-top:6px;white-space:pre-wrap">${esc(r.slice(0,3000))}${r.length>3000?'…':''}</div></details>`;
}

// --- Rendering -------------------------------------------------------------
/* One-line plain-text preview: structured envelopes show their prose (or
   first component title), never the raw ```nova-response JSON. */
function previewText(text){
  let t=String(text||'');
  try{
    const plan=window.NovaRender&&NovaRender.ResponseClassifier?NovaRender.ResponseClassifier.classify(t):null;
    if(plan&&plan.kind==='envelope'){
      const env=plan.envelope||{};
      const c0=(env.components||[])[0]||{};
      const d=c0.data||c0;
      t=(plan.prose||env.content||d.title||d.message||'').trim()||'(structured reply)';
    }
  }catch(_){}
  return t.replace(/```[\s\S]*?(```|$)/g,' ').replace(/[#*_>`|]+/g,'').replace(/\s+/g,' ').trim().slice(0,60)||'(empty)';
}
function renderSidebar(filter=''){
  const list=$('#convoList');list.innerHTML='';
  const convs=state.conversations.filter(c=>!filter||c.name.toLowerCase().includes(filter));
  if(!convs.length){list.innerHTML='<div class="conv-label">No chats</div>';return;}
  list.innerHTML='<div class="conv-label">Chats</div>';
  for(const c of convs){
    const el=document.createElement('div');
    el.className='conv'+(c===state.current?' active':'');
    const last=c.msgs[c.msgs.length-1];
    el.innerHTML=`<div class="conv-dot"></div>
      <div style="min-width:0;flex:1">
        <div class="conv-name">${esc(c.name)}</div>
        <div class="conv-prev">${esc(last?previewText(last.text):'Empty')}</div>
      </div>
      <span class="conv-time">${timeStr(c.t)}</span>
      <button class="conv-x" title="Delete">✕</button>`;
    el.querySelector('.conv-x').onclick=e=>{e.stopPropagation();delConv(c);};
    el.onclick=()=>{state.current=c;renderAll();checkLive(c);if(innerWidth<1024)closeSidebar();};
    list.appendChild(el);
  }
  if(!renderSidebar._painted&&convs.length){
    renderSidebar._painted=1;
    if(window.NovaMotion)NovaMotion.stagger(list.querySelectorAll('.conv'),
      {x:-8,y:0,dur:NovaMotion.D.fast,stagger:.03});
  }
}
function delConv(c){
  state.conversations=state.conversations.filter(x=>x!==c);
  fetch(API_BASE+'/v1/conversations/'+c.id,{method:'DELETE',headers:apiHeaders()}).catch(()=>{});
  if(state.current===c)state.current=state.conversations[0]||null;
  if(!state.conversations.length){const n=mkConv('New conversation');state.conversations.push(n);state.current=n;}
  renderAll();
}
function renderChat(){
  const inner=$('#chatInner');inner.innerHTML='';
  const c=state.current;
  $('#chatName').textContent=c.name;
  if(!c.msgs.length){const h=heroEl();inner.appendChild(h);
    if(window.NovaMotion){
      NovaMotion.enter(h.querySelector('.hero'),{y:10});
      NovaMotion.stagger(h.querySelectorAll('.hero-cards > *'),
        {y:14,dur:NovaMotion.D.med,stagger:.06,delay:.08});
      NovaMotion.liftAll('.hero-cards > *',h);
    }return;}
  for(const m of c.msgs)inner.appendChild(msgEl(m));
  scrollBottom(false);
}
function heroEl(){
  const d=document.createElement('div');
  const agentNote=state.agent?`<p style="color:var(--accent)">Chatting as agent <b>${esc(state.agent.name)}</b></p>`:'';
  d.innerHTML=`<div class="hero"><div class="logo">N</div>
    <h1>How can I help today?</h1>
    <p>Streaming replies · markdown · code blocks · slash commands · attachments</p>
    ${agentNote}
    <div class="hero-cards">
      <div class="ui-card ui-card-pad ui-card-hover" data-q="Explain how streaming APIs work" style="cursor:pointer;text-align:left"><b class="t-sm">Explain a concept</b><div class="t-xs tx-2" style="margin-top:4px">How do streaming APIs work under the hood?</div></div>
      <div class="ui-card ui-card-pad ui-card-hover" data-q="Write a python function to chunk text" style="cursor:pointer;text-align:left"><b class="t-sm">Write some code</b><div class="t-xs tx-2" style="margin-top:4px">A Python function to chunk text for embeddings</div></div>
      <div class="ui-card ui-card-pad ui-card-hover" data-q="Design a rate limiter for my API" style="cursor:pointer;text-align:left"><b class="t-sm">Design a system</b><div class="t-xs tx-2" style="margin-top:4px">Sketch a rate limiter for a public API</div></div>
      <div class="ui-card ui-card-pad ui-card-hover" data-q="Compare REST vs gRPC" style="cursor:pointer;text-align:left"><b class="t-sm">Compare options</b><div class="t-xs tx-2" style="margin-top:4px">REST vs gRPC - tradeoffs and when to pick each</div></div>
    </div></div>`;
  d.querySelectorAll('[data-q]').forEach(el=>el.onclick=()=>{$('#input').value=el.dataset.q;send();});
  return d;
}
// --- Person cards ---------------------------------------------------------
function appendPersonCard(bubble,person){
  try{
    bubble.querySelectorAll('.nova-person').forEach(n=>n.closest('.nova-comp-slot')?.remove()||n.remove());
    const slot=document.createElement('div');
    bubble.insertBefore(slot,bubble.querySelector('.nova-msg-actions')||null);
    NovaRender.ResponseRenderer.renderComponent({type:'person_card',data:person},slot);
  }catch(_){}
}
function personQueryName(text){
  const t=String(text||'').trim();
  if(t.length>140)return null;
  const m=t.match(/^(?:who\s+(?:is|was|are|were)\b|who's\b|whos\b|tell me about\b|what do you know about\b|introduce\s+me\s+to\b)\s+(.+)$/i);
  if(!m)return null;
  let name=m[1].trim().replace(/[?.!]+$/,'').replace(/^the\s+/i,'');
  name=name.split(/\s+(?:and|who|what|when|where|why|how|because)\b/i)[0].trim();
  if(name.split(/\s+/).length>5)return null;
  if(/\b(?:of|the|a|an|in|on|for|to|and|or|is|was|are|were|capital|city|country|meaning|definition|difference|between)\b/i.test(name))return null;
  if(!/[A-Za-z]/.test(name)||name.length<3||name.length>80)return null;
  return name;
}
function maybeAttachPerson(c,msg,bubble){
  if(state.rpChar||state.researchMode||msg.failed)return;
  if(!msg.text||msg.text==='_(empty response)_')return;
  const users=c.msgs.filter(m=>m.role==='user'&&m.text);
  const last=users[users.length-1];
  if(!last)return;
  const name=personQueryName(last.text);
  if(!name)return;
  fetch(API_BASE+'/v1/person/lookup?name='+encodeURIComponent(name),{headers:apiHeaders()})
    .then(r=>r.ok?r.json():null)
    .then(d=>{
      if(!d||!d.found||!d.person)return;
      if(state.current!==c)return;
      msg.person=d.person;
      if(window.NovaRender&&NovaRender.ResponseRenderer){
        NovaRender.ResponseRenderer.renderMessage(msg,bubble,{showActions:true});
        appendPersonCard(bubble,msg.person);
        msg.html=bubble.innerHTML;
      }
      saveState();
    })
    .catch(()=>{});
}
function msgEl(m){
  const row=document.createElement('div');
  row.className='msg-row '+(m.role==='user'?'row-user':'row-ai');
  const name=m.role==='user'?'You':(m.agentName||state.agent?.name||'iChat');
  row.innerHTML=`<div class="msg-av ${m.role==='user'?'me':'ai'}">${m.role==='user'?'A':((m.agentName||state.agent)?'🤖':'N')}</div>
    <div class="msg-col">
      <div class="msg-meta"><b>${esc(name)}</b><time>${timeStr(m.t)}</time>${m.model?`<time>· ${esc(m.model)}</time>`:''}</div>
      ${m.reasoning?reasoningEl(m.reasoning):''}
      <div class="bubble"></div>
      ${m.regen?`<div class="regen-note">Regenerated ×${m.regen}</div>`:''}
    </div>`;
  const bubble=row.querySelector('.bubble');
  // Use the iChat Render Engine when available; fall back to legacy md().
  if(window.NovaRender&&NovaRender.ResponseRenderer){
    NovaRender.ResponseRenderer.renderMessage(m,bubble,{showActions:true});
    if(m.person)appendPersonCard(bubble,m.person);
    // Wire iChat action events to existing chat handlers.
    bubble.addEventListener('nova:action',e=>{
      const{action,message}=e.detail;
      if(action==='regen'||action==='retry')regenerate(m,row);
      else if(action==='edit')editUserMessage(m);
    });
    bubble.addEventListener('nova:suggest',e=>{
      $('#input').value=e.detail.prompt;send();
    });
    bubble.addEventListener('nova:interactive',e=>{
      const{action,values}=e.detail;
      const summary=Object.entries(values).map(([k,v])=>`${k}: ${v}`).join(', ');
      $('#input').value=`[${action}] ${summary}`;send();
    });
  }else{
    bubble.innerHTML=m.html||md(m.text);
    const acts=document.createElement('div');
    acts.className='msg-actions';
    acts.innerHTML=`<button data-a="copy">⧉ copy</button>
      ${m.role==='user'?'<button data-a="edit">✏️ edit</button>':''}
      <button data-a="like">👍</button>
      <button data-a="dislike">👎</button>
      ${m.role==='assistant'?'<button data-a="regen">↻ regenerate</button>':''}
      ${m.failed?'<button data-a="retry" style="color:var(--error)">↻ retry</button>':''}`;
    bubble.append(acts);
    acts.querySelector('[data-a=copy]').onclick=()=>{navigator.clipboard.writeText(m.text);toast('Copied');};
    const ed=acts.querySelector('[data-a=edit]');
    if(ed)ed.onclick=()=>editUserMessage(m);
    for(const a of ['like','dislike'])
      acts.querySelector(`[data-a=${a}]`).onclick=e=>e.currentTarget.classList.toggle('reacted');
    const rg=acts.querySelector('[data-a=regen]');
    if(rg)rg.onclick=()=>regenerate(m,row);
    const rt=acts.querySelector('[data-a=retry]');
    if(rt)rt.onclick=()=>regenerate(m,row);
  }
  return row;
}
function scrollBottom(smooth=true){
  $('#chatScroll').scrollTo({top:$('#chatScroll').scrollHeight,behavior:smooth?'smooth':'auto'});
}
function renderAll(){renderSidebar($('#convSearch').value.toLowerCase());renderChat();saveState();}

// --- Send / stream -----------------------------------------------------------
async function send(){
  let q=$('#input').value.trim();
  if(!q||state.streaming)return;
  const c=state.current;
  if(c.msgs.length===0)c.name=q.slice(0,34)+(q.length>34?'…':'');
  // @agent mention → delegate this turn end-to-end: the named agent runs
  // the task with its own model, tools and skills via /v1/agents/:id/chat.
  // A pinned agent (state.agent) already delegates every turn.
  let _delegate=null;
  if(!state.agent&&q.includes('@')){
    await loadMentions();
    for(const _mt of q.matchAll(/@(?:(agent|skill|tool)s?:)?([A-Za-z][\w-]*)/g)){
      const _k=(_mt[1]||'').replace(/s$/,'');
      if((_k===''||_k==='agent')&&_agentMap.has(_mt[2])){
        _delegate=_agentMap.get(_mt[2]);
        q=q.replace(_mt[0],'').trim()||'help with this';
        break;
      }
    }
  }
  // Auto-route: no mention, no pinned agent → delegate to the specialist
  // whose name/description best matches the query, when one clearly wins.
  if(!_delegate&&!q.includes('@')&&!state.agent
     &&!state.groupMode&&!state.researchMode&&q.split(/\s+/).length>=3){
    await loadMentions();
    _delegate=_autoRoute(q);
    if(_delegate)toast(`Routing to @${_delegate.name}`);
  }
  const chips=[...$('#chipRow').children];
  const atts=chips.map(x=>x.dataset.name);
  const imgs=chips.map(x=>x._file).filter(f=>f&&f.type.startsWith('image/'));
  const txts=chips.map(x=>x._file).filter(f=>f&&!f.type.startsWith('image/'));
  let text=q;
  if(atts.length)text+=`\n\n📎 ${atts.join(', ')}`;
  // Inline readable file contents (text-like, < 200KB each, max 3 files).
  for(const f of txts.slice(0,3)){
    if(f.size>200*1024)continue;
    try{
      const body=await f.text();
      text+=`\n\n--- file: ${f.name} ---\n${body.slice(0,20000)}${body.length>20000?'\n…(truncated)':''}`;
    }catch(_){}
  }
  // A detached job may still be answering - attach to it instead of
  // stacking a second send onto the same conversation.
  const live=await liveStatus(c.id);
  if(live&&live.running){toast('Still answering the previous message…');resumeLive(c);return;}
  const userMsg={role:'user',text,t:Date.now()};
  if(imgs.length){
    try{
      userMsg.images=await Promise.all(imgs.map(fileToDataURL));
    }catch(_){/* keep text only */}
  }
  c.msgs.push(userMsg);
  $('#input').value='';autogrow();$('#chipRow').innerHTML='';$('#slashMenu').classList.remove('open');
  if(q.startsWith('/')){handleSlash(q);renderAll();return;}
  renderAll();
  if(state.researchMode&&!state.groupMode){streamResearchReply(c);return;}
  if(state.groupMode&&state.group&&state.group.agents.length){streamGroupReply(c);return;}
  if(_delegate)toast(`Delegating to @${_delegate.name}…`);
  streamAPIReply(c,false,_delegate);
}
function handleSlash(q){
  const c=state.current;
  if(q==='/clear'){c.msgs=[];toast('Chat cleared');return;}
  if(q==='/summary'){
    c.msgs.push({role:'assistant',t:Date.now(),
      text:`This chat has ${c.msgs.length} messages. Recent topics: ${c.msgs.slice(-4).map(m=>m.text.split(' ').slice(0,5).join(' ')).join(' · ')||'none yet'}.`});
    return;
  }
  if(q.startsWith('/remember')){
    const fact=q.slice(9).trim();
    if(!fact){c.msgs.push({role:'assistant',t:Date.now(),text:'Usage: `/remember <fact>`'});return;}
    adminFetch('/admin/memories',{method:'POST',body:JSON.stringify({content:fact})})
      .then(()=>{c.msgs.push({role:'assistant',t:Date.now(),text:`🧠 Saved to memory: "${fact}"`});renderAll();})
      .catch(()=>toast('Memory save failed','err'));
    return;
  }
  if(q==='/memories'){
    adminFetch('/admin/memories').then(async r=>{
      const list=await r.json();
      const text=list.length
        ?'🧠 **Saved memories:**\n'+list.map(m=>`- [${m.id}] ${m.content}`).join('\n')
        :'No memories saved yet. Use `/remember <fact>`.';
      c.msgs.push({role:'assistant',t:Date.now(),text});renderAll();
    });
    return;
  }
  if(q.startsWith('/forget')){
    const id=q.slice(7).trim();
    if(!id){c.msgs.push({role:'assistant',t:Date.now(),text:'Usage: `/forget <id>` - see `/memories`'});return;}
    adminFetch('/admin/memories/'+id,{method:'DELETE'})
      .then(()=>{c.msgs.push({role:'assistant',t:Date.now(),text:`Memory ${id} deleted.`});renderAll();})
      .catch(()=>toast('Delete failed','err'));
    return;
  }
  if(q==='/export'){
    const blob=new Blob([c.msgs.map(m=>`[${m.role}] ${m.text}`).join('\n\n---\n\n')],{type:'text/markdown'});
    const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='chat.md';a.click();
    return;
  }
  c.msgs.push({role:'assistant',t:Date.now(),text:"Unknown command. Try `/summary`, `/export`, or `/clear`."});
}
// --- Detached generation (refresh-resilient) --------------------------------
// The server keeps a per-conversation job alive after disconnect; on load
// we re-attach to a running job or pick up a reply that finished while away.
async function liveStatus(id){
  try{
    const r=await fetch(API_BASE+'/v1/conversations/'+id+'/live',{headers:apiHeaders()});
    return r.ok?await r.json():null;
  }catch(_){return null;}
}
async function checkLive(c){
  if(!c)return;
  const j=await liveStatus(c.id);
  if(!j)return;
  if(j.running){resumeLive(c);return;}
  if(j.interrupted){
    // A run was in flight when the server restarted - the in-memory job is
    // gone. Drop the dead typing placeholder and say so instead of going
    // silent.
    const last=c.msgs[c.msgs.length-1];
    if(last&&last.role==='assistant'&&!last.text)c.msgs.pop();
    const st=$('#chatStatus');if(st)st.textContent='previous run interrupted - send again to retry';
    toast('The previous run was interrupted (server restarted) - send again to retry.');
    renderAll();
    return;
  }
  if(j.done&&j.reply){
    // Reply finished while the page was away - merge it if not already here.
    const last=c.msgs[c.msgs.length-1];
    if(last&&last.role==='assistant'&&!last.text)c.msgs.pop();
    const cur=c.msgs[c.msgs.length-1];
    const same=cur&&cur.role==='assistant'&&cur.text&&
      (cur.text.slice(0,80)===j.reply.slice(0,80));
    if(!same){
      c.msgs.push({role:'assistant',text:j.reply,t:Date.now(),model:j.model||state.model.name});
      renderAll();
    }
    return;
  }
  // No live job and nothing to merge - a trailing empty assistant
  // placeholder is a fossil of an interrupted run; drop it.
  const tail=c.msgs[c.msgs.length-1];
  if(tail&&tail.role==='assistant'&&!tail.text){
    c.msgs.pop();renderAll();
  }
}
function resumeLive(c){
  if(state.streaming)return;
  const last=c.msgs[c.msgs.length-1];
  if(last&&last.role==='assistant'&&!last.text)c.msgs.pop();
  toast('Re-attaching to the reply in progress…');
  if(state.groupMode&&state.group&&state.group.agents.length){streamGroupReply(c,true);return;}
  streamAPIReply(c,true);
}
async function streamAPIReply(c,live,agentOverride){
  const _ag=agentOverride||state.agent;
  state.streaming=true;setSend(true);
  const inner=$('#chatInner');
  const scroller=$('#chatScroll');
  const trow=document.createElement('div');
  trow.className='msg-row row-ai';
  trow.innerHTML=`<div class="msg-av ai">${_ag?'🤖':'N'}</div><div class="msg-col"><div class="typing"><i></i><i></i><i></i></div><details class="act-steps" open><summary><span class="act-ico">⚡</span><span class="act-lbl">Agent activity</span></summary><div class="act-list"></div></details></div>`;
  inner.appendChild(trow);scrollBottom();
  const actList=trow.querySelector('.act-list'),actLbl=trow.querySelector('.act-lbl'),t0=Date.now();
  const actLog=window.Nova&&Nova.ActivityLog?Nova.ActivityLog.create(actList,{onModel:()=>{const mb=$('#modelSel');if(mb)mb.click();},onTick:s=>{if(s&&s.running)actLbl.textContent=`${s.running} · ${s.total} step${s.total!==1?'s':''}…`;}}):null;
  const acts=[];
  const stepCount=()=>actLog?actLog.count():acts.length;
  // Progressive findings/draft area (channel=finding|answer events).
  let liveRun=null,liveHost=null;
  const ensureLive=()=>{
    if(liveRun||!(window.NovaRender&&NovaRender.LiveRun))return liveRun;
    liveHost=document.createElement('div');liveHost.className='lr-host';
    const col=trow.querySelector('.msg-col');
    const bub=col&&col.querySelector('.bubble');
    if(bub)col.insertBefore(liveHost,bub);else col.appendChild(liveHost);
    liveRun=NovaRender.LiveRun.create(liveHost,{scroller});
    return liveRun;};
  const feedLive=ev=>{
    const ch=ev&&(ev.channel||(ev.event==='finding'||ev.event==='source_discovered'?'finding':
      (ev.event==='answer_delta'||ev.event==='answer_section'?'answer':'')));
    if(ch==='finding'||ch==='answer'){ensureLive();if(liveRun)liveRun.ingest(ev);return true;}
    return false;};
  const addAct=ev=>{recordServed(ev);
    if(feedLive(typeof ev==='string'?null:ev))return;
    if(actLog){actLog.ingest(typeof ev==='string'?{event:'note',text:ev}:ev);}
    else{const text=typeof ev==='string'?ev:(ev.text||ev.event);
      acts.push(text);
      const it=document.createElement('div');it.className='act-item';
      it.innerHTML=`<span class="act-dot"></span><span>${esc(text)}</span>`;
      actList.appendChild(it);}
    if(!actDone&&!actLog)actLbl.textContent=`${stepCount()} step${stepCount()!==1?'s':''}…`;
    scrollBottom();};
  let actDone=false;
  const closeAct=(ok)=>{
    if(actDone)return;actDone=true;
    if(actLog){actLog.ingest({id:'__write',kind:'write',status:ok===false?'failed':'done',title:'Writing the response'});actLog.finish(null,ok);}
    if(liveRun){try{liveRun.finish(ok===false?'failed':'done');}catch(_){}liveRun=null;}
    const secs=Math.round((Date.now()-t0)/1000);
    const dur=secs>=60?`${Math.floor(secs/60)}:${String(secs%60).padStart(2,'0')}`:`${secs}s`;
    actLbl.textContent=`${stepCount()} step${stepCount()!==1?'s':''} · ${dur}`;
  };
  addAct({kind:'wait',status:'running',title:'Routing request…'});
  const actTimer=setInterval(()=>{if(stepCount()===1)actLbl.textContent=`routing · ${Math.round((Date.now()-t0)/1000)}s`;},500);
  const ctrl=new AbortController();
  const ab={get stop(){return ctrl.signal.aborted},set stop(v){if(v)ctrl.abort()}};
  state.abort=ab;
  const finish=(msg,bubble)=>{
    // Use the render engine for the final structured render, keep html cached.
    if(window.NovaRender&&NovaRender.ResponseRenderer){
      NovaRender.ResponseRenderer.renderMessage(msg,bubble,{showActions:true});
      msg.html=bubble.innerHTML;
    }else{
      msg.html=md(msg.text);bubble.innerHTML=msg.html;
    }
    state.streaming=false;state.abort=null;setSend(false);
    renderSidebar($('#convSearch').value.toLowerCase());saveState();
  };
  const fail=(note)=>{
    trow.remove();
    const text=`_${note}_`;
    const msg={role:'assistant',text,html:md(text),t:Date.now(),model:state.model.name,agentName:_ag?.name,failed:true};
    c.msgs.push(msg);
    renderAll();
    state.streaming=false;state.abort=null;setSend(false);
  };
  const messages=c.msgs
    .filter(m=>m.role==='user'||m.role==='assistant')
    .map(m=>{
      if(m.role==='user'&&m.images&&m.images.length){
        return {role:'user',content:[
          {type:'text',text:m.text},
          ...m.images.map(url=>({type:'image_url',image_url:{url}})),
        ]};
      }
      return {role:m.role,content:m.text};
    });
  const isAgent=!!_ag;
  if(state.rpChar&&!isAgent)messages.unshift({role:'system',content:rpPersona(state.rpChar)});
  const url=isAgent?API_BASE+'/v1/agents/'+_ag.id+'/chat':API_BASE+'/v1/chat/completions';
  const lastContent=messages[messages.length-1].content;
  const payload=isAgent
    ?{message:lastContent,history:messages.slice(0,-1),stream:true,
      ...(state.model.id==='auto'?{}:{model:state.model.id})}
    :{model:state.model.id,messages,stream:true,builtin_tools:['*'],conversation_id:c.id,depth:state.depth};
  const doFetch=live
    ?()=>fetch(API_BASE+'/v1/conversations/'+c.id+'/live/stream',{headers:apiHeaders(),signal:ctrl.signal})
    :()=>fetch(url,{method:'POST',headers:apiHeaders(),signal:ctrl.signal,body:JSON.stringify(payload)});
  try{
    let resp=await doFetch();
    if(resp.status===401){
      const j=await resp.json().catch(()=>({}));
      if(window.NovaAuth)NovaAuth.on401(j);
    }
    if(!resp.ok||!resp.body){
      const errText=await resp.text().catch(()=>'');
      throw new Error(`HTTP ${resp.status} ${errText.slice(0,200)}`);
    }
    clearInterval(actTimer);
    const msg={role:'assistant',text:'',html:'',t:Date.now(),model:state.model.name,agentName:_ag?.name||(state.rpChar?state.rpChar.name:null)};
    c.msgs.push(msg);
    // Row is created lazily on the first token so the typing placeholder
    // is the ONLY avatar row while we wait for the provider.
    let row=null,bubble=null,sr=null;
    const reader=resp.body.getReader(),dec=new TextDecoder();
    let acc='',buf='',reasoning='',firstTok=false;
    while(true){
      const{done,value}=await reader.read();
      if(done)break;
      buf+=dec.decode(value,{stream:true});
      const parts=buf.split('\n\n');buf=parts.pop();
      for(const part of parts){
        const line=part.trim();
        if(!line.startsWith('data:'))continue;
        const data=line.slice(5).trim();
        if(data==='[DONE]')continue;
        try{
          const j=JSON.parse(data);
          if(j.nova){const ev=j.nova;
            if(ev.event==='replace_content'){acc=ev.content||'';msg.text=collapseRepeats(acc);
              if(sr)sr.setText(acc);else if(bubble){bubble.innerHTML=md(acc)+'<span class="cursor"></span>';scrollBottom();}
              continue;}
            // Terminal content frames (re-attached research/agent jobs carry
            // their answer here rather than as delta chunks).
            if(ev.event==='research_answer'||ev.event==='agent_message'){
              acc=ev.answer||ev.content||acc;msg.text=collapseRepeats(acc);
              if(sr)sr.setText(acc);else if(bubble){bubble.innerHTML=md(acc)+'<span class="cursor"></span>';scrollBottom();}
            }
            addAct(ev);continue;}
          if(j.error){acc+=`\n\n_${errText(j.error)}_`;continue;}
          if(j.model)msg.model=j.model;
          const delta=j.choices?.[0]?.delta||{};
          if(delta.reasoning||delta.reasoning_content)reasoning+=(delta.reasoning||delta.reasoning_content);
          if(delta.content)acc+=delta.content;
        }catch(_){}
      }
      if(!firstTok&&acc){firstTok=true;
        row=msgEl(msg);inner.appendChild(row);
        bubble=row.querySelector('.bubble');
        sr=(window.NovaRender&&NovaRender.StreamingRenderer)
          ?NovaRender.StreamingRenderer.create(bubble,scroller):null;
        const steps=trow.querySelector('.act-steps');
        if(stepCount()){
          if(actLog)actLog.ingest({id:'__write',kind:'write',status:'running',title:'Writing the response…'});
          steps.removeAttribute('open');
          steps.querySelectorAll('.act-item').forEach(i=>i.classList.add('done'));
          row.querySelector('.msg-col').prepend(steps);
        }
        trow.remove();}
      if(sr){sr.setText(acc);}else if(bubble){bubble.innerHTML=md(acc)+'<span class="cursor"></span>';scrollBottom();}
    }
    closeAct(!!acc.trim());
    msg.text=collapseRepeats(acc)||'_(empty response)_';
    msg.reasoning=reasoning||null;
    if(!row){row=msgEl(msg);inner.appendChild(row);bubble=row.querySelector('.bubble');
      // No answer text: keep the activity (what was tried) with the message.
      const steps=trow.querySelector('.act-steps');
      if(steps&&stepCount()){steps.removeAttribute('open');row.querySelector('.msg-col').prepend(steps);}
      trow.remove();}
    if(sr){sr.finish(msg.text);msg.html=bubble.innerHTML;}
    finish(msg,bubble);
    maybeAttachPerson(c,msg,bubble);
  }catch(e){
    clearInterval(actTimer);
    closeAct(false);
    if(ctrl.signal.aborted){
      if(!isAgent)fetch(API_BASE+'/v1/conversations/'+c.id+'/live',
        {method:'DELETE',headers:apiHeaders()}).catch(()=>{});
      fail('⏹ Stopped by user.');
    }
    else fail(`⚠ ${e.message}`);
  }
}
function editUserMessage(m){
  const c=state.current;
  const idx=c.msgs.indexOf(m);
  if(idx<0||state.streaming)return;
  const text=m.text;
  c.msgs.splice(idx); // rollback: drop this message and everything after
  $('#input').value=text;autogrow();ta.focus();
  renderAll();
  toast('Edit and resend - history rolled back');
}
function regenerate(m,row){
  if(state.streaming)return;
  const c=state.current;
  const idx=c.msgs.indexOf(m);
  if(idx>=0)c.msgs.splice(idx,1);
  row.remove();
  streamAPIReply(c);
}
function setSend(streaming){
  const b=$('#sendBtn');
  b.classList.toggle('stop',streaming);
  b.title=streaming?'Stop':'Send';
  b.innerHTML=streaming
    ?'<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>'
    :'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
}

// --- Slash menu --------------------------------------------------------------
const SLASH=[
  {cmd:'/summary',desc:'Summarize this conversation'},
  {cmd:'/export',desc:'Download the chat as Markdown'},
  {cmd:'/remember',desc:'Save a fact to long-term memory (e.g. /remember I prefer Python)'},
  {cmd:'/memories',desc:'List saved memories'},
  {cmd:'/forget',desc:'Delete a memory by id (e.g. /forget 3)'},
  {cmd:'/clear',desc:'Clear all messages'},
];
async function adminFetch(path,opts={}){
  // Admin ops ride on the user session (X-User-Token); a 401/403 means
  // the account lacks the admin role - never prompt for a second password.
  return fetch(API_BASE+path,{...opts,headers:apiHeaders(true)});
}
function renderSlash(q){
  const menu=$('#slashMenu');
  const opts=SLASH.filter(s=>s.cmd.startsWith(q));
  if(!q.startsWith('/')||!opts.length){menu.classList.remove('open');return;}
  menu.innerHTML=opts.map(o=>`<div class="slash-opt" data-c="${o.cmd}"><code>${o.cmd}</code><span>${o.desc}</span></div>`).join('');
  menu.classList.add('open');
  menu.querySelectorAll('.slash-opt').forEach(el=>el.onclick=()=>{
    $('#input').value=el.dataset.c;menu.classList.remove('open');send();
  });
}

// --- Model menu --------------------------------------------------------------
let modelQuery='';
let servedModel=''; // last provider+model that actually served a reply
function recordServed(ev){
  if(ev&&typeof ev==='object'&&ev.model&&ev.event==='usage'){
    servedModel=(ev.provider?ev.provider+'/':'')+ev.model;
    updateModelVia();
  }
}
function updateModelVia(){
  const el=$('#modelVia');if(!el||!state.model)return;
  const sel=state.model.id;
  const show=!!servedModel&&servedModel!==sel
    &&servedModel.split('/').pop()!==sel.split('/').pop();
  el.hidden=!show;
  if(show){
    el.textContent='→ '+servedModel.split('/').pop();
    el.title=sel.startsWith('auto')
      ?('auto routed to '+servedModel)
      :('Selected model unavailable - last reply served by '+servedModel);
  }
}
function renderModels(){
  const menu=$('#modelMenu');
  const q=modelQuery.trim().toLowerCase();
  const list=MODELS.filter(m=>!q||(m.name+' '+m.desc+' '+m.id).toLowerCase().includes(q));
  menu.innerHTML='<input class="mi-search" type="search" placeholder="Search '+MODELS.length+' models…" value="'+esc(modelQuery)+'">'
    +'<div class="mi-head">'+(q?list.length+' of '+MODELS.length:'Model')+'</div>'
    +(list.length?list.map(m=>`
    <div class="mi ${m===state.model?'sel':''}" data-id="${m.id}">
      <div class="mi-ic" style="background:${m.color}${m.text?`;color:${m.text}`:''}">${m.tag}</div>
      <div><b style="font-size:12.5px;display:block">${esc(m.name)}</b><span class="t-xs tx-3">${esc(m.desc)}</span></div>
      ${m===state.model?'<span style="margin-left:auto;color:var(--accent)">✓</span>':''}
    </div>`).join(''):'<div class="mi-empty">No models match “'+esc(modelQuery)+'”</div>');
  const search=menu.querySelector('.mi-search');
  search.addEventListener('input',()=>{modelQuery=search.value;renderModels();
    const s=menu.querySelector('.mi-search');s.focus();s.setSelectionRange(s.value.length,s.value.length);});
  menu.querySelectorAll('.mi').forEach(el=>el.onclick=e=>{
    e.stopPropagation();
    const m=MODELS.find(x=>x.id===el.dataset.id);
    if(m){state.model=m;$('#modelName').textContent=m.name;$('#modelIcon').style.background=m.color;updateModelVia();renderModels();saveState();}
    menu.classList.remove('open');
  });
}

// --- Agents ------------------------------------------------------------------
async function loadAgents(){
  try{
    const r=await fetch(API_BASE+'/v1/agents',{headers:apiHeaders()});
    if(!r.ok)return;
    const data=(await r.json()).data||[];
    state._agents=data;
    renderAgentMenu(data);
    if(pendingMode){
      const pm=pendingMode;pendingMode=null;
      if(pm.researchMode){
        state.researchMode=true;paintResearchBtn();
        $('#chatStatus').textContent=`research mode · depth ${state.depth} · multi-step, slower`;
      }else if(pm.groupMode&&pm.groupIds.length){
        state.groupMode=true;
        state.multiMode=pm.multiMode||'parallel';
        state.group={agents:pm.groupIds.map(id=>data.find(a=>a.id===id)).filter(Boolean)};
        if(state.group.agents.length)renderGroupBar();
        else{state.groupMode=false;state.group=null;}
      }else if(pm.agentId){
        const a=data.find(x=>x.id===pm.agentId);
        if(a)selectAgent(a);
      }
    }
    // ?agent=<name> deep link from the Agents directory
    if(!state.agent){
      const want=new URLSearchParams(location.search).get('agent');
      if(want){const a=data.find(x=>x.name.toLowerCase()===want.toLowerCase());
        if(a)selectAgent(a);}
    }
  }catch(_){}
}
function renderAgentMenu(agents){
  const list=$('#agentList');
  const gm=state.groupMode;
  if(!agents.length){list.innerHTML='<div style="padding:10px;color:var(--text-3);font-size:12.5px">No agents yet. Click ＋ to create one.</div>';return;}
  const head=gm?`<div class="mi-head">${state.multiMode!=='parallel'?'Pick agents - click order = speaking/stage order':'Pick the group agents - click to add/remove'}</div>`:'';
  list.innerHTML=head+agents.map(a=>{
    const inGroup=state.group&&state.group.agents.some(x=>x.id===a.id);
    return `<div class="mi agent-opt ${!gm&&state.agent&&state.agent.id===a.id?'sel':''}" data-id="${a.id}">
      <div class="mi-ic" style="background:var(--accent)">🤖</div>
      <div><b style="font-size:12.5px;display:block">${esc(a.name)}</b><span class="t-xs tx-3">${esc(a.description||a.model)}</span></div>
      ${gm?(inGroup?'<span style="margin-left:auto;color:var(--accent)">✓ in group</span>':''):(state.agent&&state.agent.id===a.id?'<span style="margin-left:auto;color:var(--accent)">✓</span>':'')}
    </div>`}).join('');
  list.querySelectorAll('.agent-opt').forEach(el=>el.onclick=()=>{
    const a=agents.find(x=>x.id==el.dataset.id);
    if(state.groupMode){toggleGroupAgent(a);renderAgentMenu(agents);renderGroupBar();}
    else{selectAgent(a);$('#agentMenu').style.display='none';renderAgentMenu(agents);}
  });
}

// --- Group chat -------------------------------------------------------------
const GCOLORS=['#8b5cf6','#0ea5e9','#10b981','#f59e0b','#ef4444','#ec4899','#14b8a6','#6366f1'];
function agentColor(name){
  if(name==='Orchestrator')return '#eab308';
  const i=(state.group?.agents||[]).findIndex(a=>a.name===name);
  return GCOLORS[(i>=0?i:0)%GCOLORS.length];
}
function toggleGroupAgent(a){
  if(!state.group)state.group={agents:[]};
  const i=state.group.agents.findIndex(x=>x.id===a.id);
  if(i>=0)state.group.agents.splice(i,1);else state.group.agents.push(a);
  saveState();
}
function renderGroupBar(){
  paintModeChips();
  const bar=$('#groupStage'),g=state.group;
  if(!state.groupMode||!g||!g.agents.length){bar.style.display='none';return;}
  bar.style.display='flex';
  bar.innerHTML='<span id="gNow" class="gnow"></span>'+
    `<details class="gdrop" id="gDrop"><summary>👥 ${g.agents.length} agent${g.agents.length>1?'s':''} ▾</summary>`+
    '<div class="glist">'+
    g.agents.map((a,i)=>`<span class="gagent" data-name="${esc(a.name)}" style="--gc:${GCOLORS[i%GCOLORS.length]}${state.multiMode!=='parallel'?';cursor:grab':''}">
      ${state.multiMode!=='parallel'?`<span class="gord">${i+1}</span>`:''}
      <span class="gav">${esc(a.name[0].toUpperCase())}</span><span class="gname">${esc(a.name)}</span>
      <button class="grm" title="Remove">✕</button></span>`).join('')+
    '</div></details>'+
    `<span class="gctl t-xs tx-3">
       <button class="ui-btn ui-btn-ghost t-xs" id="gExit">exit</button></span>`;
  bar.querySelectorAll('.grm').forEach(b=>b.onclick=e=>{
    e.stopPropagation();
    const nm=e.target.closest('.gagent').dataset.name;
    g.agents=g.agents.filter(a=>a.name!==nm);
    renderGroupBar();renderAgentMenu(state._agents||[]);
  });
  bar.querySelector('#gExit').onclick=()=>{exitGroupMode();};
  if(state.multiMode!=='parallel'){
    // Drag & drop reorder - array order IS the speaking/stage order.
    bar.querySelectorAll('.gagent').forEach(el=>{
      el.draggable=true;
      el.ondragstart=e=>{e.dataTransfer.setData('text/plain',el.dataset.name);el.classList.add('dragging');};
      el.ondragend=()=>el.classList.remove('dragging');
      el.ondragover=e=>{e.preventDefault();el.classList.add('dragover');};
      el.ondragleave=()=>el.classList.remove('dragover');
      el.ondrop=e=>{
        e.preventDefault();el.classList.remove('dragover');
        const nm=e.dataTransfer.getData('text/plain');
        const from=state.group.agents.findIndex(a=>a.name===nm);
        const to=state.group.agents.findIndex(a=>a.name===el.dataset.name);
        if(from>=0&&to>=0&&from!==to){
          const m=state.group.agents.splice(from,1)[0];
          state.group.agents.splice(to,0,m);
          renderGroupBar();saveState();
        }
      };
    });
  }
}
function exitGroupMode(){
  state.groupMode=false;state.group=null;state.multiMode='parallel';
  $('#groupStage').style.display='none';
  renderAgentMenu(state._agents||[]);
  selectAgent(null);
  saveState();
}
function setStageLive(name,done){
  const now=document.querySelector('#groupStage .gnow');
  document.querySelectorAll('#groupStage .gagent').forEach(el=>{
    const elName=el.dataset.name;
    el.classList.toggle('live',elName===name);
    if(done&&elName===name)el.classList.add('done');
    if(!done&&elName===name)el.classList.remove('done');
    if(now&&elName===name)now.innerHTML=name?`<span class="gagent live" style="--gc:${el.style.getPropertyValue('--gc')}"><span class="gav">${el.querySelector('.gav').textContent}</span><span class="gname">${esc(elName)}</span></span>`:'';
  });
  if(now&&!name)now.innerHTML='';
}
async function streamGroupReply(c,live){
  state.streaming=true;setSend(true);
  const inner=$('#chatInner'),scroller=$('#chatScroll');
  const messages=c.msgs
    .filter(m=>m.role==='user'||m.role==='assistant')
    .map(m=>({role:m.role,name:m.role==='user'?'You':(m.agentName||'iChat'),content:m.text}));
  const last=messages[messages.length-1];
  const payload={message:last.content,history:messages.slice(0,-1),
    agent_ids:state.group.agents.map(a=>a.id),conversation_id:c.id,
    mode:state.multiMode};
  const ctrl=new AbortController();
  state.abort={get stop(){return ctrl.signal.aborted},set stop(v){if(v)ctrl.abort()}};
  // per-speaker typing row + activity list
  let trow=null,acts=null,actLbl=null,actList=null,actLog=null;
  const stepCount=()=>actLog?actLog.count():(acts?acts.length:0);
  const endTurn=()=>{
    if(trow){const steps=trow.querySelector('.act-steps');
      if(actLog)actLog.finish();
      steps.removeAttribute('open');
      steps.querySelectorAll('.act-item').forEach(i=>i.classList.add('done'));
      actLbl.textContent=`⚡ ${stepCount()} step${stepCount()!==1?'s':''}`;
      trow.remove();/* keep it simple: drop typing row; the real bubble is appended */
    }
    trow=null;
  };
  const startTurn=name=>{
    endTurn();
    trow=document.createElement('div');trow.className='msg-row row-ai';
    trow.innerHTML=`<div class="msg-av ai" style="background:${agentColor(name)}">🤖</div><div class="msg-col"><div class="msg-meta"><b>${esc(name)}</b></div><div class="typing"><i></i><i></i><i></i></div><details class="act-steps" open><summary><span class="act-ico">⚡</span><span class="act-lbl">working…</span></summary><div class="act-list"></div></details></div>`;
    inner.appendChild(trow);scrollBottom();
    acts=[];actLbl=trow.querySelector('.act-lbl');actList=trow.querySelector('.act-list');
    actLog=window.Nova&&Nova.ActivityLog?Nova.ActivityLog.create(actList,{onModel:()=>{const mb=$('#modelSel');if(mb)mb.click();},onTick:s=>{if(s&&s.running)actLbl.textContent=`${s.running} · ${s.total} step${s.total!==1?'s':''}…`;}}):null;
    setStageLive(name,false);
  };
  const addAct=ev=>{recordServed(ev);if(!actList)return;
    if(actLog){actLog.ingest(typeof ev==='string'?{event:'note',text:ev}:ev);}
    else{const text=typeof ev==='string'?ev:(ev.text||ev.event);
      acts.push(text);
      const it=document.createElement('div');it.className='act-item';
      it.innerHTML=`<span class="act-dot"></span><span>${esc(text)}</span>`;
      actList.appendChild(it);}
    if(!actLog)actLbl.textContent=`${stepCount()} step${stepCount()!==1?'s':''}…`;
    scrollBottom();};
  const fail=note=>{
    if(trow)trow.remove();
    c.msgs.push({role:'assistant',text:`_${note}_`,t:Date.now(),failed:true});
    renderAll();state.streaming=false;state.abort=null;setSend(false);setStageLive(null);
  };
  try{
    const doFetch=live
      ?()=>fetch(API_BASE+'/v1/conversations/'+c.id+'/live/stream',{headers:apiHeaders(),signal:ctrl.signal})
      :()=>fetch(API_BASE+'/v1/groupchat/stream',{method:'POST',headers:apiHeaders(),signal:ctrl.signal,body:JSON.stringify(payload)});
    let resp=await doFetch();
    if(resp.status===401){const j=await resp.json().catch(()=>({}));
      if(window.NovaAuth)NovaAuth.on401(j);}
    if(!resp.ok||!resp.body){
      const et=await resp.text().catch(()=>'');throw new Error(`HTTP ${resp.status} ${et.slice(0,200)}`);}
    const reader=resp.body.getReader(),dec=new TextDecoder();
    let buf='';
    while(true){
      const{done,value}=await reader.read();
      if(done)break;
      buf+=dec.decode(value,{stream:true});
      const parts=buf.split('\n\n');buf=parts.pop();
      for(const part of parts){
        const line=part.trim();
        if(!line.startsWith('data:'))continue;
        const data=line.slice(5).trim();
        if(data==='[DONE]')continue;
        try{
          const j=JSON.parse(data);
          const ev=j.nova;if(!ev)continue;
          if(ev.event==='agent_start')startTurn(ev.agent);
          else if(ev.event==='agent_message'){
            setStageLive(ev.agent,true);
            const steps=trow?trow.querySelector('.act-steps'):null;
            if(actLog)actLog.finish();
            if(trow)trow.remove();
            const msg={role:'assistant',text:ev.content,t:Date.now(),agentName:ev.agent,model:'group'};
            c.msgs.push(msg);
            const row=msgEl(msg);
            if(steps&&stepCount())row.querySelector('.msg-col').prepend(steps);
            inner.appendChild(row);scrollBottom();
            trow=null;
          }
          else if(ev.event==='error'){addAct({event:'error',text:ev.text});}
          else addAct(ev);
        }catch(_){}
      }
    }
    endTurn();setStageLive(null);
    state.streaming=false;state.abort=null;setSend(false);
    renderSidebar($('#convSearch').value.toLowerCase());saveState();
  }catch(e){
    if(ctrl.signal.aborted){endTurn();setStageLive(null);fail('⏹ Stopped by user.');}
    else fail(`⚠ ${e.message}`);
  }
}

// --- Research mode ----------------------------------------------------------
// Full pipeline: route -> plan -> parallel researchers -> gap check ->
// verifier -> synthesizer. Stage events stream into the activity list; the
// terminal `research_answer` chunk carries the final markdown.
const MULTI_MODES={parallel:['👥','Group'],pipeline:['🔗','Pipeline'],debate:['⚔️','Debate'],roundtable:['🪑','Roundtable'],brainstorm:['💡','Brainstorm']};
function paintMulti(){
  const v=$('#multiVal');if(v)v.textContent=MULTI_MODES[state.multiMode][1].toLowerCase();
  document.querySelectorAll('#multiSub .multi-opt').forEach(o=>{
    const chk=o.querySelector('.dchk');if(chk)chk.textContent=o.dataset.m===state.multiMode?'✓':'';
    o.style.color=o.dataset.m===state.multiMode?'var(--accent)':'';
  });
}
const DEPTHS=['auto','quick','standard','deep'];
function setDepth(v){
  if(!DEPTHS.includes(v))v='auto';
  state.depth=v;paintDepth();paintResearchBtn();saveState();
  toast('Depth: '+v);
}
function cycleResearchDepth(){
  const i=DEPTHS.indexOf(state.depth);
  setDepth(DEPTHS[(i+1)%DEPTHS.length]);
}
function paintDepth(){
  const v=$('#pmDepthVal');if(v)v.textContent=state.depth;
  document.querySelectorAll('#depthSub .depth-opt').forEach(o=>{
    const chk=o.querySelector('.dchk');if(chk)chk.textContent=o.dataset.d===state.depth?'✓':'';
    o.style.color=o.dataset.d===state.depth?'var(--accent)':'';
  });
}
function paintResearchBtn(){
  const b=$('#researchBtn');if(!b)return;
  b.classList.toggle('on',!!state.researchMode);
  b.innerHTML='🔬<span class="tb-tx"> Deep research</span> <span style="opacity:.7;font-size:10px">'+esc(state.depth)+'</span>';
  paintDepth();
  paintModeChips();
}
function paintModeChips(){
  const host=$('#modeChips');if(!host)return;
  const chips=[];
  if(state.groupMode&&state.group&&state.group.agents.length)
    chips.push({ico:MULTI_MODES[state.multiMode][0],tx:MULTI_MODES[state.multiMode][1]+' · '+state.group.agents.length,off:exitGroupMode});
  else if(state.agent)
    chips.push({ico:'🤖',tx:state.agent.name,off:()=>selectAgent(null)});
  if(state.rpChar)
    chips.push({ico:'🎭',tx:state.rpChar.name,off:rpExit});
  if(state.researchMode)
    chips.push({ico:'🔬',tx:'Research · '+state.depth,off:toggleResearchMode});
  else if(state.depth!=='auto')
    chips.push({ico:'◷',tx:'Depth · '+state.depth,off:()=>setDepth('auto')});
  host.innerHTML='';
  chips.forEach(c=>{
    const el=document.createElement('span');el.className='mode-chip';
    el.innerHTML=`${c.ico} ${esc(c.tx)} <button class="mrm" title="Turn off" aria-label="Turn off">✕</button>`;
    el.querySelector('.mrm').onclick=e=>{e.stopPropagation();c.off();};
    host.appendChild(el);
  });
}
function toggleResearchMode(){
  state.researchMode=!state.researchMode;
  if(state.researchMode){exitGroupModeKeepAgent();selectAgent(null);}
  paintResearchBtn();
  $('#chatStatus').textContent=state.researchMode
    ?`research mode · depth ${state.depth} · multi-step, slower`
    :'connected · replies stream in real time';
  toast(state.researchMode?'Research mode on':'Research mode off');
  saveState();
}
function exitGroupModeKeepAgent(){state.groupMode=false;state.group=null;state.multiMode='parallel';$('#groupStage').style.display='none';}
async function streamResearchReply(c){
  state.streaming=true;setSend(true);
  const inner=$('#chatInner'),scroller=$('#chatScroll');
  const messages=c.msgs
    .filter(m=>m.role==='user'||m.role==='assistant')
    .map(m=>({role:m.role,name:m.role==='user'?'You':(m.agentName||'iChat'),content:m.text}));
  const last=messages[messages.length-1];
  const payload={message:last.content,history:messages.slice(0,-1),model:state.model.id,
    depth:state.depth==='auto'?null:state.depth,conversation_id:c.id,save:true};
  const ctrl=new AbortController();
  state.abort={get stop(){return ctrl.signal.aborted},set stop(v){if(v)ctrl.abort()}};
  let trow=null,acts=null,actLbl=null,actList=null,actLog=null,answer=null,meta=null;
  let liveRun=null,liveHost=null;
  const stepCount=()=>actLog?actLog.count():(acts?acts.length:0);
  const ensureLive=()=>{
    if(liveRun||!(window.NovaRender&&NovaRender.LiveRun))return liveRun;
    liveHost=document.createElement('div');liveHost.className='lr-host';
    const col=trow&&trow.querySelector('.msg-col');
    const bub=col&&col.querySelector('.bubble');
    if(bub)col.insertBefore(liveHost,bub);else if(col)col.appendChild(liveHost);
    liveRun=NovaRender.LiveRun.create(liveHost,{scroller});
    return liveRun;};
  const feedLive=ev=>{
    if(!ev)return false;
    const ch=ev.channel||(ev.event==='finding'||ev.event==='source_discovered'?'finding':
      (ev.event==='answer_delta'||ev.event==='answer_section'?'answer':''));
    if(ch==='finding'||ch==='answer'){ensureLive();if(liveRun)liveRun.ingest(ev);return true;}
    return false;};
  const endTurn=()=>{if(trow){const steps=trow.querySelector('.act-steps');
    if(steps){if(actLog)actLog.finish();
      steps.removeAttribute('open');steps.querySelectorAll('.act-item').forEach(i=>i.classList.add('done'));
      actLbl.textContent=`⚡ ${stepCount()} step${stepCount()!==1?'s':''}`;}
    trow.remove();}trow=null;};
  const startTurn=()=>{
    endTurn();
    trow=document.createElement('div');trow.className='msg-row row-ai';
    trow.innerHTML=`<div class="msg-av ai" style="background:var(--accent);color:var(--on-accent)">🔬</div><div class="msg-col"><div class="msg-meta"><b>Research</b></div>
      <details class="act-steps" open><summary class="act-lbl">planning…</summary><div class="act-list"></div></details>
      <div class="bubble typing"><span class="dots"><i></i><i></i><i></i></span></div></div>`;
    inner.appendChild(trow);scrollBottom();
    acts=[];actLbl=trow.querySelector('.act-lbl');actList=trow.querySelector('.act-list');
    actLog=window.Nova&&Nova.ActivityLog?Nova.ActivityLog.create(actList,{onModel:()=>{const mb=$('#modelSel');if(mb)mb.click();},onTick:s=>{if(s&&s.running)actLbl.textContent=`${s.running} · ${s.total} step${s.total!==1?'s':''}…`;}}):null;
    addAct({kind:'plan',status:'running',title:'Planning research…'});
  };
  const addAct=ev=>{recordServed(ev);if(!actList)return;
    if(feedLive(typeof ev==='string'?null:ev))return;
    if(actLog){actLog.ingest(typeof ev==='string'?{event:'note',text:ev}:ev);}
    else{const text=typeof ev==='string'?ev:(ev.text||ev.event);
      acts.push(text);
      const it=document.createElement('div');it.className='act-item';
      it.innerHTML=`<span class="act-dot"></span><span>${esc(text)}</span>`;
      actList.appendChild(it);}
    if(!actLog)actLbl.textContent=`${stepCount()} step${stepCount()!==1?'s':''}…`;
    scrollBottom();};
  const finish=(msg,bubble)=>{
    if(window.NovaRender&&NovaRender.ResponseRenderer){
      NovaRender.ResponseRenderer.renderMessage(msg,bubble,{showActions:true});
      msg.html=bubble.innerHTML;
    }else{msg.html=md(msg.text);bubble.innerHTML=msg.html;}
    state.streaming=false;state.abort=null;setSend(false);
    renderSidebar($('#convSearch').value.toLowerCase());saveState();
  };
  const fail=note=>{
    if(trow)trow.remove();
    c.msgs.push({role:'assistant',text:`_${note}_`,t:Date.now(),failed:true});
    renderAll();state.streaming=false;state.abort=null;setSend(false);
  };
  try{
    const doFetch=()=>fetch(API_BASE+'/v1/research/stream',{method:'POST',headers:apiHeaders(),signal:ctrl.signal,body:JSON.stringify(payload)});
    let resp=await doFetch();
    if(resp.status===401){const j=await resp.json().catch(()=>({}));
      if(window.NovaAuth)NovaAuth.on401(j);}
    if(!resp.ok||!resp.body){
      const et=await resp.text().catch(()=>'');throw new Error(`HTTP ${resp.status} ${et.slice(0,200)}`);}
    startTurn();
    const reader=resp.body.getReader(),dec=new TextDecoder();
    let buf='';
    while(true){
      const{done,value}=await reader.read();
      if(done)break;
      buf+=dec.decode(value,{stream:true});
      const parts=buf.split('\n\n');buf=parts.pop();
      for(const part of parts){
        const line=part.trim();
        if(!line.startsWith('data:'))continue;
        const data=line.slice(5).trim();
        if(data==='[DONE]')continue;
        try{
          const j=JSON.parse(data);
          const ev=j.nova;
          if(ev&&ev.event==='research_answer'){answer=ev.answer||answer;meta=ev;continue;}
          if(ev&&ev.event==='error'){addAct({event:'error',text:ev.text});continue;}
          if(ev)addAct(ev);
          // OpenAI delta chunks ACCUMULATE - the terminal answer is the
          // full concatenation, never just the last chunk.
          else if(j.choices&&j.choices[0]&&j.choices[0].delta&&j.choices[0].delta.content){answer=(answer||'')+j.choices[0].delta.content;}
        }catch(_){}
      }
    }
    if(!answer)throw new Error('research returned no answer');
    if(liveRun){try{liveRun.finish('done');}catch(_){}liveRun=null;}
    const steps=trow?trow.querySelector('.act-steps'):null;
    if(actLog)actLog.finish();
    if(steps){steps.removeAttribute('open');
      if(actLbl)actLbl.textContent=`⚡ ${stepCount()} step${stepCount()!==1?'s':''} - click to expand`;}
    if(trow)trow.remove();trow=null;
    const msg={role:'assistant',text:answer,t:Date.now(),model:'research',agentName:'Research'};
    if(meta){msg.research={depth:meta.depth,sources:meta.sources,findings:meta.findings,verified:meta.verified,seconds:meta.seconds,rounds:meta.rounds,run_id:meta.run_id};}
    c.msgs.push(msg);
    const row=msgEl(msg);
    if(steps&&stepCount())row.querySelector('.msg-col').prepend(steps);
    inner.appendChild(row);
    const bubble=row.querySelector('.bubble');
    finish(msg,bubble);
  }catch(e){
    if(ctrl.signal.aborted)fail('⏹ Stopped by user.');
    else fail(`⚠ ${e.message}`);
  }
}

window.selectAgent=function(a){
  if(!state.groupMode){state.group=null;$('#groupStage').style.display='none';}
  state.agent=a;
  if(a){
    $('#agentBtn').innerHTML='🤖<span class="tb-tx"> '+esc(a.name)+'</span>';
    $('#agentBtn').classList.add('on');
    $('#chatStatus').textContent=`Agent: ${a.name} · ${a.description||a.model}`;
    $('#agentEditBtn').style.display='inline-flex';
    $('#agentDelBtn').style.display='inline-flex';
    toast(`Agent: ${a.name}`);
  }else{
    $('#agentBtn').innerHTML='🤖<span class="tb-tx"> Agents</span>';
    $('#agentBtn').classList.remove('on');
    $('#chatStatus').textContent='connected · replies stream in real time';
    $('#agentEditBtn').style.display='none';
    $('#agentDelBtn').style.display='none';
  }
  paintModeChips();
  saveState();
};
$('#agentBtn').onclick=e=>{e.stopPropagation();
  $('#agentMenu').style.display=$('#agentMenu').style.display==='block'?'none':'block';};
$('#agentNoneBtn').onclick=()=>{
  exitGroupMode();
  $('#agentMenu').style.display='none';
  loadAgents();
  toast('Raw model mode');
};
$('#agentGroupBtn').onclick=()=>{
  state.groupMode=true;state.multiMode='parallel';
  if(!state.group)state.group={agents:[]};
  renderAgentMenu(state._agents||[]);
  renderGroupBar();
  toast('Group mode - click agents to add them');
};
// --- Roleplay --------------------------------------------------------------
const RP_CHARS_KEY='nova_rp_chars',RP_CHAR_KEY='nova_rp_char';
function rpChars(){try{return JSON.parse(localStorage.getItem(RP_CHARS_KEY)||'[]');}catch(_){return[];}}
function rpSaveLocal(cs){try{localStorage.setItem(RP_CHARS_KEY,JSON.stringify(cs));}catch(_){}}
function rpSaveChars(cs){rpSaveLocal(cs);rpPushServer();}
// --- Server persistence: characters live in the gateway DB, localStorage is cache ---
function rpToServer(cs){return (cs||[]).map(c=>({id:c.id||null,name:c.name,emoji:c.emoji||'',tagline:c.tagline||'',description:c.desc||'',personality:c.personality||'',style:c.style||'',greeting:c.greeting||''}));}
function rpFromServer(rows){return (rows||[]).map(r=>({id:r.id,name:r.name,emoji:r.emoji||'',tagline:r.tagline||'',desc:r.description||'',personality:r.personality||'',style:r.style||'',greeting:r.greeting||''}));}
let _rpSyncT=null;
function rpPushServer(){
  clearTimeout(_rpSyncT);
  _rpSyncT=setTimeout(async()=>{
    try{
      const r=await fetch(API_BASE+'/v1/characters',{method:'PUT',headers:apiHeaders(),body:JSON.stringify({characters:rpToServer(rpChars())})});
      if(!r.ok)return;
      const rows=await r.json();
      rpSaveLocal(rpFromServer(rows));
      if($('#rpMenu')&&$('#rpMenu').style.display!=='none')renderRpMenu();
    }catch(_){}
  },600);
}
async function rpServerSync(){
  try{
    const r=await fetch(API_BASE+'/v1/characters',{headers:apiHeaders()});
    if(!r.ok)return;
    const remote=rpFromServer(await r.json());
    const local=rpChars();
    if(remote.length||!local.length){rpSaveLocal(remote);}
    else{rpSaveChars(local);} // one-time migration of local-only characters
    if($('#rpMenu')&&$('#rpMenu').style.display!=='none')renderRpMenu();
  }catch(_){}
}
function rpPersona(ch){
  return `You are ${ch.name}${ch.tagline?' - '+ch.tagline:''}. ${ch.desc||''} `
    +`Personality: ${ch.personality||'warm, engaging'}. `
    +(ch.style?`Speaking style: ${ch.style}. `:'')
    +'Stay in character at all times: never mention being an AI or that this is roleplay, never break character. '
    +`Write ${ch.name}'s replies in first person, in ${ch.name}'s voice. Keep replies concise unless the scene calls for more. `
    +'If the user writes OOC ((...)), acknowledge briefly and continue the scene.';
}
function paintRpBtn(){const b=$('#rpBtn');if(!b)return;
  if(state.rpChar){b.innerHTML=`🎭<span class="tb-tx"> ${esc(state.rpChar.name)}</span>`;b.classList.add('on');}
  else{b.innerHTML='🎭<span class="tb-tx"> Roleplay</span>';b.classList.remove('on');}}
function renderRpMenu(){
  const list=$('#rpList');if(!list)return;list.innerHTML='';
  const cs=rpChars();
  if(!cs.length){const d=document.createElement('div');d.className='mi';d.style.color='var(--text-3)';d.textContent='No characters yet - create one';list.appendChild(d);}
  cs.forEach((ch,i)=>{
    const d=document.createElement('div');d.className='mi';
    d.style.display='flex';d.style.alignItems='center';d.style.gap='6px';
    d.innerHTML=`<span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${ch.emoji||'🎭'} ${esc(ch.name)}${ch.tagline?` <span style="opacity:.6">- ${esc(ch.tagline)}</span>`:''}</span>`
      +`<span class="rp-edit" data-i="${i}" title="Edit" style="opacity:.5;cursor:pointer">✏️</span>`
      +`<span class="rp-del" data-i="${i}" title="Delete" style="opacity:.5;cursor:pointer;color:var(--error)">🗑</span>`;
    d.querySelector('.rp-edit').onclick=e=>{e.stopPropagation();rpOpenModal(i);$('#rpMenu').style.display='none';};
    d.querySelector('.rp-del').onclick=e=>{e.stopPropagation();
      const cs2=rpChars();cs2.splice(i,1);rpSaveChars(cs2);
      if(state.rpChar&&state.rpChar.name===ch.name)rpExit();
      renderRpMenu();toast('Character deleted');};
    d.onclick=()=>{rpActivate(ch);$('#rpMenu').style.display='none';};
    list.appendChild(d);
  });
}
function rpActivate(ch){
  state.rpChar=ch;localStorage.setItem(RP_CHAR_KEY,JSON.stringify(ch));paintRpBtn();paintModeChips();
  $('#chatStatus').textContent=`roleplay · ${ch.name} · in character`;
  const c=state.current;
  if(c&&c.msgs.length===0&&ch.greeting){c.msgs.push({role:'assistant',text:ch.greeting,t:Date.now(),agentName:ch.name});renderAll();saveState();}
  toast(`Roleplay: ${ch.name}`);
}
function rpExit(){
  state.rpChar=null;try{localStorage.removeItem(RP_CHAR_KEY);}catch(_){}paintRpBtn();paintModeChips();
  $('#chatStatus').textContent='connected · replies stream in real time';toast('Roleplay off');
}
function rpOpenModal(i){
  const ch=(i==null||i<0)?null:rpChars()[i];
  $('#rpModalTitle').textContent=ch?'Edit character':'New character';
  $('#rpEmoji').value=ch?ch.emoji:'🎭';$('#rpName').value=ch?ch.name:'';
  $('#rpTagline').value=ch?ch.tagline:'';$('#rpDesc').value=ch?ch.desc:'';
  $('#rpPersonality').value=ch?ch.personality:'';$('#rpStyle').value=ch?ch.style:'';
  $('#rpGreeting').value=ch?ch.greeting:'';
  $('#rpModal').dataset.edit=String((i==null||i<0)?-1:i);
  $('#rpModal').style.display='flex';
}
$('#multiBtn').onclick=e=>{e.preventDefault();
  const s=$('#multiSub');if(s)s.style.display=s.style.display==='none'?'block':'none';};
document.querySelectorAll('#multiSub .multi-opt').forEach(o=>{
  o.onclick=e=>{e.preventDefault();
    state.multiMode=o.dataset.m;state.groupMode=true;
    if(!state.group)state.group={agents:[]};
    paintMulti();renderAgentMenu(state._agents||[]);
    $('#agentMenu').style.display='block';renderGroupBar();
    $('#multiSub').style.display='none';saveState();
    toast(MULTI_MODES[state.multiMode][1]+': pick agents - click order = order');
  };
});
$('#rpBtn').onclick=()=>{renderRpMenu();const m=$('#rpMenu');m.style.display=(m.style.display==='none')?'block':'none';};
$('#rpStarterBtn').onclick=async()=>{
  try{
    const r=await fetch(API_BASE+'/v1/characters/starter',{method:'POST',headers:apiHeaders()});
    if(!r.ok)throw new Error('HTTP '+r.status);
    rpSaveLocal(rpFromServer(await r.json()));
    renderRpMenu();toast('Starter characters added');
  }catch(_){toast('Could not load starter pack','err');}
};
$('#rpNewBtn').onclick=()=>{rpOpenModal(-1);$('#rpMenu').style.display='none';};
$('#rpNoneBtn').onclick=()=>{$('#rpMenu').style.display='none';if(state.rpChar)rpExit();};
$('#rpCancel').onclick=()=>{$('#rpModal').style.display='none';};
document.addEventListener('click',e=>{const m=$('#rpMenu');
  if(m&&m.style.display!=='none'&&!m.contains(e.target)&&e.target.id!=='rpBtn')m.style.display='none';});
$('#rpSave').onclick=()=>{
  const name=$('#rpName').value.trim();if(!name)return toast('Name required','err');
  const ch={name,emoji:$('#rpEmoji').value.trim()||'🎭',tagline:$('#rpTagline').value.trim(),
    desc:$('#rpDesc').value.trim(),personality:$('#rpPersonality').value.trim(),
    style:$('#rpStyle').value.trim(),greeting:$('#rpGreeting').value.trim()};
  const cs=rpChars();const i=parseInt($('#rpModal').dataset.edit,10);
  if(i>=0&&cs[i])cs[i]=ch;else cs.push(ch);
  rpSaveChars(cs);$('#rpModal').style.display='none';renderRpMenu();
  if(state.rpChar&&state.rpChar.name===ch.name){state.rpChar=ch;localStorage.setItem(RP_CHAR_KEY,JSON.stringify(ch));paintRpBtn();}
  toast((i>=0)?'Character updated':'Character saved - pick it from 🎭 Roleplay');
};
paintRpBtn();
rpServerSync();
$('#researchBtn').onclick=()=>{toggleResearchMode();};
$('#researchBtn').ondblclick=e=>{e.preventDefault();cycleResearchDepth();};
// "+" composer menu (Manus-style): all tools/modes in one popover.
$('#plusBtn').onclick=e=>{e.stopPropagation();
  const m=$('#plusMenu');m.style.display=m.style.display==='block'?'none':'block';};
$('#pmDepth').onclick=e=>{e.preventDefault();
  const s=$('#depthSub');if(s)s.style.display=s.style.display==='none'?'block':'none';};
document.querySelectorAll('#depthSub .depth-opt').forEach(o=>{
  o.onclick=e=>{e.preventDefault();setDepth(o.dataset.d);$('#depthSub').style.display='none';};
});
document.addEventListener('click',e=>{
  const m=$('#plusMenu');
  if(m&&m.style.display==='block'&&!e.target.closest('#plusMenu')&&!e.target.closest('#plusBtn'))
    m.style.display='none';
});
// Action items close the popover; toggle items (research/depth) stay open.
// Capture phase: agentBtn/rpBtn call stopPropagation in their own handlers.
$('#plusMenu').addEventListener('click',e=>{
  const mi=e.target.closest('.mi');
  if(mi&&mi.id!=='researchBtn'&&mi.id!=='pmDepth')
    $('#plusMenu').style.display='none';
},true);
paintModeChips();
paintDepth();
paintMulti();
paintResearchBtn();
$('#shareBtn').onclick=async()=>{
  const c=state.current;
  if(!c||!c.msgs.length)return toast('Nothing to share','err');
  const msgs=c.msgs
    .filter(m=>m.role==='user'||m.role==='assistant')
    .map(m=>({role:m.role,name:m.role==='user'?'You':(m.agentName||state.agent?.name||'iChat'),agentName:m.agentName||null,text:m.text}));
  try{
    const r=await fetch(API_BASE+'/v1/share',{method:'POST',headers:apiHeaders(),
      body:JSON.stringify({title:c.name,messages:msgs})});
    if(!r.ok)throw new Error('HTTP '+r.status);
    const d=await r.json();
    const url=location.origin+d.url;
    try{await navigator.clipboard.writeText(url);toast('Link copied - opening…');}
    catch(_){toast('Shared: '+url);}
    window.open(url,'_blank');
  }catch(e){toast('Share failed: '+e.message,'err');}
};
document.addEventListener('click',e=>{
  if(!e.target.closest('#agentMenu')&&!e.target.closest('#agentBtn'))
    $('#agentMenu').style.display='none';
});
document.addEventListener('click',e=>{
  const d=$('#gDrop');
  if(d&&d.open&&!e.target.closest('#gDrop'))d.open=false;
});
$('#agentDelBtn').onclick=async()=>{
  if(!state.agent||!confirm(`Delete agent "${state.agent.name}"?`))return;
  const r=await fetch(API_BASE+'/admin/agents/'+state.agent.id,{method:'DELETE',headers:apiHeaders(true)});
  if(r.ok||r.status===204){
    selectAgent(null);loadAgents();toast('Agent deleted');
  }else toast('Delete failed','err');
};

// --- @mentions: agents, skills and tools ------------------------------------
let _mentionDefs=null,_mentionPromise=null,_agentMap=new Map();
function loadMentions(){
  if(_mentionDefs)return Promise.resolve(_mentionDefs);
  if(_mentionPromise)return _mentionPromise;
  _mentionPromise=Promise.all([
    fetch(API_BASE+'/v1/agents',{headers:apiHeaders()}).then(r=>r.ok?r.json():[]).catch(()=>[]),
    v1Api('/v1/skills').then(d=>d.skills||d||[]).catch(()=>[]),
    adminFetch('/admin/tools').then(r=>r.ok?r.json():[]).catch(()=>[]),
  ]).then(([agents,skills,tools])=>{
    const agentList=Array.isArray(agents)?agents:(agents.data||agents.agents||[]);
    _agentMap=new Map(agentList.filter(a=>a.enabled!==false).map(a=>[a.name,a]));
    _mentionDefs=[
      ...agentList.filter(a=>a.enabled!==false)
        .map(a=>({name:a.name,kind:'agent',desc:a.description||'delegate this turn'})),
      ...(skills||[]).map(s=>({name:s.name,kind:'skill',desc:s.description||'skill'})),
      ...(tools||[]).map(t=>({name:t.name,kind:'tool',desc:t.description||'tool - runs inline'})),
    ];
    return _mentionDefs;
  });
  return _mentionPromise;
}
const _STOP=new Set('the a an and or of to in for on with is are was were be been do does did can could should would will shall may might must i you we they he she it this that these those my your our their me us him her them what which who how when where why not no yes so but if then than too very just about into over after before between under again more some any all each'.split(' '));
function _autoRoute(q){
  const words=(q.toLowerCase().match(/[a-z][a-z0-9]{2,}/g)||[])
    .filter(w=>!_STOP.has(w));
  if(words.length<2)return null;
  let best=null,bestScore=0,second=0;
  for(const a of _agentMap.values()){
    const name=(a.name||'').toLowerCase();
    const hay=(name+' '+(a.description||'')+' '
      +((a.config||{}).category||'')).toLowerCase();
    let s=0,nameHit=false;
    for(const w of words){
      if(name.includes(w)){s+=3;nameHit=true;}
      else if(hay.includes(w))s+=1;
    }
    if(!nameHit)continue;                 // require a name-token match
    if(s>bestScore){second=bestScore;bestScore=s;best=a;}
    else if(s>second)second=s;
  }
  return (best&&bestScore>=5&&bestScore>=second*1.4)?best:null;
}
async function renderMentions(){
  const upto=ta.value.slice(0,ta.selectionStart??ta.value.length);
  if(upto.startsWith('/'))return;   // slash command context wins
  const m=/@(?:(agent|skill|tool)s?:)?([\w-]*)$/.exec(upto);
  if(!m)return;                     // not inside an @token - leave menu alone
  const menu=$('#slashMenu');
  const defs=await loadMentions().catch(()=>[]);
  let kind=(m[1]||'').replace(/s$/,'');            // '' = any kind
  let q=m[2].toLowerCase();
  // Bare kind keyword counts too: @tool/@tools/@agent… lists that group.
  if(!kind&&/^(agents?|skills?|tools?)$/.test(q)){kind=q.replace(/s$/,'');q='';}
  const opts=defs.filter(d=>(!kind||d.kind===kind)
    &&d.name.toLowerCase().includes(q)).slice(0,10);
  if(!opts.length){menu.classList.remove('open');return;}
  menu.innerHTML=opts.map(o=>
    `<div class="mention-opt" data-n="${esc(o.name)}">`
    +`<span class="m-name">@${esc(o.name)}</span>`
    +`<span class="m-kind ${o.kind}">${o.kind}</span>`
    +`<span class="m-desc" title="${esc(o.desc||'')}">${esc(o.desc||'')}</span></div>`
  ).join('');
  menu.classList.add('open');
  menu.querySelectorAll('.mention-opt').forEach(el=>el.onclick=()=>{
    const rest=ta.value.slice(ta.selectionStart??ta.value.length);
    ta.value=upto.slice(0,upto.length-m[0].length)+'@'+el.dataset.n+' '+rest;
    menu.classList.remove('open');ta.focus();autogrow();
  });
}

// --- Input events ------------------------------------------------------------
const ta=$('#input');
function autogrow(){ta.style.height='44px';const h=Math.max(44,Math.min(ta.scrollHeight,180));ta.style.height=h+'px';ta.style.overflowY=ta.scrollHeight>180?'auto':'hidden';}
ta.addEventListener('input',()=>{autogrow();renderSlash(ta.value);renderMentions();});
ta.addEventListener('keydown',e=>{
  if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send();}
  if(e.key==='Escape')$('#slashMenu').classList.remove('open');
});
$('#sendBtn').onclick=()=>{if(state.streaming&&state.abort)state.abort.stop=true;else send();};
$('#newChat').onclick=()=>{const c=mkConv('New conversation');state.conversations.unshift(c);state.current=c;renderAll();ta.focus();};
$('#convSearch').addEventListener('input',e=>renderSidebar(e.target.value.toLowerCase()));
// Mobile-first sidebar: slide-in drawer with backdrop on small screens.
function openSidebar(){$('#sidebar').classList.add('open');$('#sidebar').classList.remove('hidden');$('#sbBackdrop').classList.add('show');}
function closeSidebar(){$('#sidebar').classList.remove('open');$('#sidebar').classList.add('hidden');$('#sbBackdrop').classList.remove('show');}
function toggleSidebar(){
  if($('#sidebar').classList.contains('open'))closeSidebar();
  else openSidebar();
}
$('#hideSidebar').onclick=closeSidebar;
$('#showSidebar').onclick=toggleSidebar;
$('#sbBackdrop').onclick=closeSidebar;
// On mobile, start with sidebar closed. On desktop, sidebar is always visible.
if(innerWidth<1024)$('#sidebar').classList.add('hidden');
// Close sidebar when selecting a conversation on mobile.
window.addEventListener('resize',()=>{
  if(innerWidth>=1024){$('#sbBackdrop').classList.remove('show');$('#sidebar').classList.remove('hidden');}
  else if(!$('#sidebar').classList.contains('open'))$('#sidebar').classList.add('hidden');
});
let lastModelFetch=0;
$('#modelSel').onclick=e=>{
  e.stopPropagation();
  const menu=$('#modelMenu');const opening=!menu.classList.contains('open');
  menu.classList.toggle('open');
  if(opening&&Date.now()-lastModelFetch>60000){lastModelFetch=Date.now();loadModels(true);}
};
document.addEventListener('click',e=>{
  if(!e.target.closest('.model-picker'))$('#modelMenu').classList.remove('open');
});
$('#attachBtn').onclick=()=>$('#fileInput').click();
$('#fileInput').addEventListener('change',e=>{
  for(const f of e.target.files){
    const chip=document.createElement('span');chip.className='ui-chip';chip.dataset.name=f.name;
    chip._file=f;
    const isImg=f.type.startsWith('image/');
    chip.innerHTML=`${isImg?'�':'�📎'} ${esc(f.name)}<button>✕</button>`;
    chip.querySelector('button').onclick=()=>{chip.remove();maybeSwitchVision();};
    $('#chipRow').appendChild(chip);
  }
  e.target.value='';maybeSwitchVision();ta.focus();
});

// --- Vision model auto-select -----------------------------------------------
const VISION_RE=/vision|vl-|vlm|gemma|pixtral|llava|llama-4|llama-4-scout|llama-4-maverick|gemini-|qwen.*vl|moondream/i;
const VISION_BAD_RE=/embed|whisper|tts|guard/i;
function imageFiles(){
  return [...$('#chipRow').children].map(c=>c._file).filter(f=>f&&f.type.startsWith('image/'));
}
function pickVisionModel(){
  return MODELS.find(m=>VISION_RE.test(m.id)&&!VISION_BAD_RE.test(m.id))||null;
}
function maybeSwitchVision(){
  const imgs=imageFiles();
  if(imgs.length){
    const vm=pickVisionModel();
    if(vm&&vm!==state.model){
      state.model=vm;$('#modelName').textContent=vm.name;$('#modelIcon').style.background=vm.color;updateModelVia();
      renderModels();saveState();
      toast(`Switched to ${vm.id} (vision)`);
    }else if(!vm){
      toast('No vision-capable model found in /v1/models - image may be ignored','err');
    }
  }
}
function fileToDataURL(f){
  return new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(r.result);r.onerror=rej;r.readAsDataURL(f);});
}
$('#micBtn').onclick=()=>{
  const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(!SR){toast('Voice input not supported','err');return;}
  const r=new SR();r.lang='en-US';
  $('#micBtn').style.color='var(--error)';
  r.onresult=e=>{ta.value+=e.results[0][0].transcript;autogrow();};
  r.onend=()=>$('#micBtn').style.color='';
  r.onerror=()=>{$('#micBtn').style.color='';toast('Mic error','err');};
  r.start();toast('Listening…');
};
document.addEventListener('click',e=>{
  if(e.target.classList.contains('copy-code')){
    navigator.clipboard.writeText(e.target.closest('.codeblock').querySelector('code').textContent);
    e.target.textContent='copied!';setTimeout(()=>e.target.textContent='copy',1200);
  }
  if(e.target.classList.contains('car-btn')){
    const car=e.target.closest('.rich-wrap').querySelector('.carousel');
    car.scrollBy({left:220*(+e.target.dataset.d),behavior:'smooth'});
  }
});


// --- Token budget meter ------------------------------------------------------
async function refreshTokenMeter(){
  const el=$('#tokenMeter');if(!el)return;
  if(!ADMIN_TOKEN){el.style.display='none';return;}
  try{
    const r=await fetch(API_BASE+'/admin/stats',{headers:apiHeaders(true)});
    if(!r.ok)return;
    const s=await r.json();
    const used=(s.tokens_in_24h||0)+(s.tokens_out_24h||0);
    const f=n=>n==null?'\u2014':n>=1e6?(n/1e6).toFixed(1)+'M':n>=1e3?(n/1e3).toFixed(1)+'k':''+n;
    el.textContent='tokens today: '+f(used)+(s.est_tokens_total?' \u00b7 ~'+f(s.est_tokens_total)+' est. free/day':'');
    el.style.display='block';
  }catch(e){}
}
setInterval(refreshTokenMeter,60000);

// Weak free-tier models sometimes degenerate and repeat one line dozens of
// times. Collapse runs of >=4 identical consecutive lines in the FINAL text
// (never inside a nova-response envelope, where lines are JSON structure).
function collapseRepeats(text){
  if(!text||text.includes('response_type'))return text;
  const lines=text.split('\n'),out=[];let i=0;
  while(i<lines.length){
    const ln=lines[i],key=ln.trim();
    const structural=key===''||key.startsWith('```')||key.startsWith('{')||key.startsWith('"')||key.startsWith('#')||key.startsWith('-');
    if(structural){out.push(ln);i++;continue;}
    let j=i;while(j<lines.length&&lines[j]===ln)j++;
    const n=j-i;
    if(n>=4){out.push(ln,' _(repeated '+n+' times)_');}
    else for(let k=i;k<j;k++)out.push(lines[k]);
    i=j;
  }
  return out.join('\n');
}
// --- Init --------------------------------------------------------------------
if(!loadState())seed();
AppNav.attach(document.getElementById('appNavBtn'),'chat');
/* Message entrances: appended rows (user msg, typing row, streamed reply)
   fade-rise once; streaming token edits inside a row never retrigger.
   Long history hydrations only animate the last few rows. */
if(window.NovaMotion)NovaMotion.watch($('#chatInner'),'.msg-row',
  {batch:true,max:8,y:12,dur:NovaMotion.D.fast,
   onEach:el=>NovaMotion.typing(el)});
renderModels();renderAll();loadModels();refreshTokenMeter();
// checkLive runs after loadAgents resolves: the restored agent/group mode
// decides which reader re-attaches to a running job.
loadAgents().finally(()=>checkLive(state.current));
fetchServerConversations().then(()=>renderAll());
window.refreshAgents=loadAgents;
})();
