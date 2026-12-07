/* Research Center - run deep research, stream stage events, browse history. */
(function(){
  const $=s=>document.querySelector(s);
  const MODEL_KEY='nova_research_model';
  let currentAnswer='';
  let currentMeta=null;
  let running=false;
  let actLog=null;
  let liveRun=null,liveHost=null,accAnswer='';
  let liveBook=null;   // Nova.TextbookLive workspace for the running research

  AdminShell.mount('research');
  window.addEventListener('admin-ready',init);
  if(ADMIN_TOKEN)init();

  function addStage(ev){
    // Progressive findings/draft channel → LiveRun (before the activity log).
    if(ev&&typeof ev==='object'){
      const ch=ev.channel||(ev.event==='finding'||ev.event==='source_discovered'?'finding':
        (ev.event==='answer_delta'||ev.event==='answer_section'?'answer':''));
      if(ch==='finding'||ch==='answer'){
        ensureLive();
        if(liveRun)liveRun.ingest(ev);
        return;
      }
    }
    if(liveBook)liveBook.activity(ev);
    if(actLog){actLog.ingest(typeof ev==='string'?{event:'note',text:ev}:ev);return;}
    const d=document.createElement('div');
    d.className='rs-stage';
    d.innerHTML=`<span class="dot"></span><span>${esc(typeof ev==='string'?ev:(ev.text||ev.event))}</span>`;
    $('#stages').appendChild(d);
    if(window.NovaMotion)NovaMotion.enter(d,{y:6,dur:.22});
  }

  function ensureLive(){
    if(liveRun||!(window.NovaRender&&NovaRender.LiveRun))return liveRun;
    liveHost=document.createElement('div');liveHost.className='lr-host';
    const stages=$('#stages');
    if(stages)stages.parentNode.insertBefore(liveHost,stages);
    else document.body.appendChild(liveHost);
    liveRun=NovaRender.LiveRun.create(liveHost,{scroller:window});
    return liveRun;
  }

  async function init(){
    restoreModel();loadModels();loadRuns();restoreRun();
    $('#model').addEventListener('change',()=>{
      try{localStorage.setItem(MODEL_KEY,$('#model').value);}catch(_){}
    });
    $('#runBtn').onclick=runResearch;
    paintNeural(false);
    $('#stopBtn').onclick=stopResearch;
    $('#q').addEventListener('keydown',e=>{if(e.key==='Enter')runResearch();});
    $('#exportBtn').onclick=exportMd;
    $('#printBtn').onclick=()=>window.print();
    $('#bookBtn').onclick=()=>{if(currentMeta&&currentMeta.run_id)location.href='/textbook/'+currentMeta.run_id;};
  }

  function restoreModel(){
    try{
      const sel=$('#model');
      const saved=localStorage.getItem(MODEL_KEY);
      if(saved&&!Array.from(sel.options).some(o=>o.value===saved))sel.add(new Option(saved,saved));
      if(saved)sel.value=saved;
    }catch(_){}
  }

  async function loadModels(){
    try{
      const d=await v1Api('/v1/models?usable=1');
      const sel=$('#model');
      const known=new Set(Array.from(sel.options).map(o=>o.value));
      (d.data||[]).forEach(m=>{
        if(known.has(m.id))return;
        known.add(m.id);
        const o=document.createElement('option');
        o.value=m.id;o.textContent=m.id;
        sel.appendChild(o);
      });
    }catch(_){}
  }

  async function loadRuns(){
    try{
      const rows=await v1Api('/v1/research/runs?limit=10');
      const host=$('#runs');host.innerHTML='';
      if(!rows.length){host.innerHTML='<div class="tx-3 t-sm" style="padding:14px">No research yet.</div>';return;}
      rows.forEach(r=>{
        const el=document.createElement('div');
        el.className='rs-run';
        el.innerHTML=`<div class="q">${esc(r.question)}</div>
          <div class="m"><span>${r.depth||'std'}</span><span>${r.sources} src</span>
          <span>${(r.created_at||'').slice(0,10)}</span></div>`;
        el.onclick=()=>openRun(r.id,el);
        host.appendChild(el);
      });
      if(window.NovaMotion)NovaMotion.stagger(host.children,{x:-8,y:0,dur:.25,stagger:.04});
    }catch(e){$('#runs').innerHTML='<div class="tx-3 t-sm" style="padding:14px">'+esc(e.message)+'</div>';}
  }

  async function openRun(id,el){
    document.querySelectorAll('.rs-run.active').forEach(x=>x.classList.remove('active'));
    if(el)el.classList.add('active');
    const bh=$('#bookHost');if(bh)bh.hidden=true;
    try{
      const r=await v1Api('/v1/research/runs/'+id);
      renderAnswer(r.answer||'',{
        ...(r.meta||{}),
        question:r.question,run_id:r.id,created_at:r.created_at,
        sources:(r.meta&&r.meta.sources!=null)?r.meta.sources:(r.sources||[]).length,
        findings:(r.meta&&r.meta.findings!=null)?r.meta.findings:(r.findings||[]).length,
      });
    }catch(e){toast(e.message,'err');}
  }

  function rxRow(k,v){
    if(v==null||v==='')return '';
    return `<div class="rx-row"><span class="rx-k">${k}</span><span class="rx-v" title="${esc(String(v))}">${esc(String(v))}</span></div>`;
  }

  function renderRx(meta){
    if(!meta)return '';
    const q=meta.quality||{};
    const dur=meta.seconds!=null?meta.seconds+'s':null;
    const findings=meta.findings!=null
      ?(meta.verified!=null?`${meta.verified}/${meta.findings} verified`:String(meta.findings)):null;
    const date=(meta.created_at||'').slice(0,10)||new Date().toISOString().slice(0,10);
    const cites=q.citations!=null
      ?`${q.citations} checked${q.dead_urls&&q.dead_urls.length?` · ${q.dead_urls.length} dead`:''}`:null;
    const assurance=String(meta.depth||'').toLowerCase()==='quick'
      ?'Quick research · links gathered; claims not independently verified'
      :(meta.quality?'Full research · claims reviewed; citations and links checked'
        :'Research report · verification details unavailable');
    const rows=[
      rxRow('Date',date),rxRow('Depth',meta.depth),
      rxRow('Model',meta.model),rxRow('Sources',meta.sources),
      rxRow('Findings',findings),rxRow('Rounds',meta.rounds),
      rxRow('Duration',dur),rxRow('Citations',cites),
    ].join('');
    if(!rows&&!meta.question)return '';
    return `<div class="rx-pad">
      <div class="rx-head"><span class="rx-sigil">℞</span>
        <div><div class="rx-title">Research Report</div>
          <div class="rx-topic">${esc(meta.question||'Untitled query')}</div></div>
        ${meta.run_id?`<div class="rx-no">№<b>${esc(String(meta.run_id))}</b></div>`:''}
      </div>
      ${rows?`<div class="rx-body">${rows}</div>`:''}
      <div class="rx-foot"><span>${esc(assurance)}</span><span>iChat Research Center</span></div>
    </div>`;
  }

  function renderAnswer(text,meta){
    currentAnswer=text;
    if(meta!==undefined)currentMeta=meta;
    $('#rxpad').innerHTML=renderRx(currentMeta);
    const host=$('#report');host.innerHTML='';
    const RR=(window.NovaRender||{}).ResponseRenderer||window.Nova&&Nova.ResponseRenderer;
    if(RR&&RR.renderMessage){
      try{
        RR.renderMessage({role:'assistant',text:text},host,{showActions:false});
        // Guard: if the renderer produced nothing visible, fall through
        // to the <pre> fallback rather than showing a blank report.
        if(host.textContent.trim()||host.querySelector('canvas,img,svg,video,audio')){
          $('#exportBtn').disabled=false;$('#printBtn').disabled=false;
          $('#bookBtn').disabled=!(currentMeta&&currentMeta.run_id);
          if(window.NovaMotion)NovaMotion.stagger(host.children,
            {y:14,dur:.4,stagger:.05});
          return;
        }
      }catch(_){}
    }
    host.innerHTML='<pre style="white-space:pre-wrap">'+esc(text)+'</pre>';
    $('#exportBtn').disabled=!text;
    $('#printBtn').disabled=!text;
    $('#bookBtn').disabled=!(text&&currentMeta&&currentMeta.run_id);
  }

  function exportMd(){
    if(!currentAnswer)return;
    const blob=new Blob([currentAnswer],{type:'text/markdown'});
    const a=document.createElement('a');
    a.href=URL.createObjectURL(blob);
    a.download='research-report.md';
    a.click();URL.revokeObjectURL(a.href);
  }

  let runId='';
  let stopCtl=null;

  const RUN_KEY='research_active';
  const saveRun=()=>sessionStorage.setItem(RUN_KEY,JSON.stringify({runId,q:$('#q').value.trim()}));
  const clearRun=()=>sessionStorage.removeItem(RUN_KEY);

  /* Ambient backdrop - GSAP-drifting nodes; runs faster while a run is live. */
  let neuralTl=null;
  function paintNeural(live){
    const backdrop=$('#backdrop');if(backdrop)backdrop.classList.toggle('is-live',live);
    const nodes=document.querySelectorAll('#backdrop .rs-neural i');
    if(!window.gsap||!nodes.length)return;
    if(matchMedia('(prefers-reduced-motion: reduce)').matches){
      gsap.set(nodes,{clearProps:'transform,opacity'});return;}
    if(!neuralTl){
      const spots=[[12,22],[66,12],[86,44],[28,68],[52,38]];
      nodes.forEach((n,i)=>gsap.set(n,
        {left:spots[i%spots.length][0]+'%',top:spots[i%spots.length][1]+'%'}));
      neuralTl=gsap.timeline({repeat:-1,yoyo:true}).to(nodes,
        {x:42,y:-30,scale:1.7,opacity:.35,duration:4,stagger:.5,ease:'sine.inOut'});
    }
    neuralTl.timeScale(live?3:1);
  }

  function beginRunUI(progressText){
    running=true;paintNeural(true);
    $('#runBtn').disabled=true;
    $('#runBtn').textContent=progressText||'Researching…';
    $('#stopBtn').style.display='';$('#stopBtn').disabled=false;
    $('#stages').innerHTML='';$('#rxpad').innerHTML='';
    if(liveHost&&liveHost.parentNode)liveHost.parentNode.removeChild(liveHost);
    liveHost=null;liveRun=null;accAnswer='';
    const bh=$('#bookHost');
    if(liveBook){try{liveBook.destroy();}catch(_){}liveBook=null;}
    if(bh){bh.hidden=false;bh.innerHTML='';
      if(window.Nova&&Nova.TextbookLive)
        liveBook=Nova.TextbookLive.create(bh,{title:$('#q').value.trim()});}
    $('#report').innerHTML='';
    actLog=window.Nova&&Nova.ActivityLog?Nova.ActivityLog.create($('#stages'),{
      onModel:()=>{const s=$('#model');if(!s)return;s.focus();
        if(s.showPicker){try{s.showPicker()}catch(_){s.click()}}else s.click();}
    }):null;
    currentAnswer='';currentMeta=null;$('#exportBtn').disabled=true;$('#printBtn').disabled=true;$('#bookBtn').disabled=true;
  }

  function endRunUI(){
    if(liveRun){try{liveRun.finish('done');}catch(_){}liveRun=null;}
    if(liveBook){
      // finish only on a real completion - aborts/errors show "stopped".
      try{
        if(currentMeta&&(currentMeta.run_id||currentMeta.event==='research_done'))
          liveBook.finish(currentMeta);
        else liveBook.fail('run ended before completion');
      }catch(_){}
    }
    if(actLog)actLog.finish();
    running=false;paintNeural(false);
    $('#runBtn').disabled=false;$('#runBtn').textContent='Run research';
    $('#stopBtn').style.display='none';
    clearRun();
  }

  async function consumeStream(resp){
    const reader=resp.body.getReader();const dec=new TextDecoder();
    let buf='';
    while(true){
      const{done,value}=await reader.read();
      if(done)break;
      buf+=dec.decode(value,{stream:true});
      let idx;
      while((idx=buf.indexOf('\n\n'))>=0){
        const frame=buf.slice(0,idx);buf=buf.slice(idx+2);
        for(const line of frame.split('\n')){
          if(!line.startsWith('data:'))continue;
          const data=line.slice(5).trim();
          if(data==='[DONE]')continue;
          try{
            const ev=JSON.parse(data);
            if(ev.nova){
              const e=ev.nova;
              // Live textbook workspace events - handled before the
              // activity-log path so they never render twice.
              if(e.event==='document_plan'){
                if(liveBook)liveBook.plan(e.sections||[]);
                continue;
              }
              if(e.event==='answer_section'&&liveBook){
                liveBook.section(e.index,e.title,e.text);
                continue;
              }
              if(e.event==='research_done'){
                currentMeta={...e,question:$('#q').value.trim(),model:$('#model').value,
                  created_at:new Date().toISOString()};
                continue;
              }
              if(e.event==='research_answer')continue;
              // The run's closing meta frame carries run_id with no `event`
              // key - capture it so the textbook/PDF actions light up.
              if(e.run_id&&e.event===undefined){
                currentMeta={...(currentMeta||{}),...e,
                  question:$('#q').value.trim(),model:$('#model').value,
                  run_id:e.run_id,created_at:new Date().toISOString()};
                $('#rxpad').innerHTML=renderRx(currentMeta);
                $('#bookBtn').disabled=false;
                continue;
              }
              addStage(e);
            }else if(ev.choices&&ev.choices[0]&&ev.choices[0].delta&&ev.choices[0].delta.content){
              // OpenAI chunks ACCUMULATE - final answer is the full text.
              accAnswer=(accAnswer||'')+ev.choices[0].delta.content;
              renderAnswer(accAnswer);
              loadRuns();
            }
          }catch(_){}
        }
      }
    }
  }

  // Refresh-safe resume: the detached job keeps running server-side; we
  // re-attach to its buffered stream and restore the live UI.
  async function restoreRun(){
    let saved=null;
    try{saved=JSON.parse(sessionStorage.getItem(RUN_KEY)||'null');}catch(_){}
    if(!saved||!saved.runId)return;
    try{
      const st=await v1Api('/v1/research/live/'+encodeURIComponent(saved.runId));
      if(!st.running){clearRun();return;}
      runId=saved.runId;
      $('#q').value=saved.q||'';
      stopCtl=new AbortController();
      beginRunUI('Resuming…');
      try{
        const resp=await fetch(API_BASE+'/v1/research/live/'+encodeURIComponent(runId)+'/stream',
          {headers:apiHeaders(false),signal:stopCtl.signal});
        if(!resp.ok)throw new Error('resume failed: '+resp.status);
        await consumeStream(resp);
      }catch(e){
        if(e.name!=='AbortError'){if(actLog)actLog.fail(e.message);else addStage('Error: '+e.message);}
      }finally{endRunUI();}
    }catch(_){clearRun();}
  }

  async function stopResearch(){
    const btn=$('#stopBtn');btn.disabled=true;
    try{
      await fetch(API_BASE+'/v1/research/stop',{method:'POST',headers:apiHeaders(false),
        body:JSON.stringify({conversation_id:runId})});
    }catch(_){}
    if(stopCtl){try{stopCtl.abort();}catch(_){}}
  }

  async function runResearch(){
    const q=$('#q').value.trim();
    if(!q||running)return;
    runId='research-'+Date.now()+'-'+Math.random().toString(36).slice(2,8);
    stopCtl=new AbortController();
    beginRunUI();
    saveRun();
    try{
      const modeHints={academic:' Focus on academic and peer-reviewed sources - prefer papers, journals, and .edu domains.',
        technical:' Focus on official documentation, GitHub repositories, and technical specifications.',
        market:' Focus on market data, competitor analysis, pricing, and industry news.'};
      const msg=q+(modeHints[$('#mode').value]||'');
      const resp=await fetch(API_BASE+'/v1/research/stream',{
        method:'POST',headers:apiHeaders(false),signal:stopCtl.signal,
        body:JSON.stringify({message:msg,model:$('#model').value,depth:$('#depth').value||null,save:true,conversation_id:runId})
      });
      if(!resp.ok)throw new Error('research failed: '+resp.status);
      await consumeStream(resp);
    }catch(e){
      if(e.name==='AbortError'){
        addStage('Research stopped by user.');
      }else{
        if(actLog)actLog.fail(e.message);else addStage('Error: '+e.message);
        toast(e.message,'err');
      }
    }finally{endRunUI();}
  }
})();
