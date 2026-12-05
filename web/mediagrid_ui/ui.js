'use strict';

const $ = id => document.getElementById(id);
const apiRoot = new URL('mg/', document.baseURI);
const initial = new URLSearchParams(location.search);
const reviewMode = document.documentElement.dataset.mode === 'review';
let locale = initial.get('lang') || languagePreference() || document.documentElement.lang;
let config = null, selectedAgency = null, lookupGeneration = 0, materialGeneration = 0;
let renderedKey = '', polling = false, current = null;
let timer, searchTimer, agencyTimer;
let submitting = false;
let materialsScroll = 0, materialToFocus = null;
const csrfHeaders = {'Content-Type':'application/json'};

function languagePreference(value) {
  try {
    if(value) localStorage.setItem('mediagrid_locale',value);
    return localStorage.getItem('mediagrid_locale');
  } catch { return null; }
}

function node(tag, className, ...children) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  result.append(...children);
  return result;
}

function icon(name) {
  const ns='http://www.w3.org/2000/svg';
  const result=document.createElementNS(ns,'svg');
  result.classList.add('ico'); result.setAttribute('aria-hidden','true');
  const use=document.createElementNS(ns,'use'); use.setAttribute('href','#'+name); result.append(use);
  return result;
}

const t = key => config?.locales[locale]?.[key] || config?.locales.uz[key] || key;

function pathFor(run,version) {
  const p=new URL(document.baseURI);
  if(run) { p.searchParams.set('run',run); if(version) p.searchParams.set('version',version); }
  else p.searchParams.set('section','materials');
  return p;
}

async function request(path, options) {
  if(reviewMode) return window.mediaGridReview.request(path,options);
  const response=await fetch(new URL(path,apiRoot),{cache:'no-store',...options});
  if(!response.ok){
    const data=await response.json().catch(()=>({}));
    const code=typeof data.detail==='string'?data.detail:response.status===422?'invalid':'action_failed';
    if(code==='unauthenticated') loginScreen();
    throw new Error(code);
  }
  return response.json();
}

function showError(id,code){
  const error=$(id);
  error.textContent=config?.locales[locale]?.[code] || t('action_failed');
  error.hidden=false;
}

function localize() {
  document.documentElement.lang=locale;
  document.title=config.identity[locale];
  for (const name of document.querySelectorAll('[data-brand]')) name.textContent=config.identity[locale];
  const titleWords=config.identity[locale].split(' ');
  const firstLine=titleWords.splice(0,{uz:5,ru:3,en:4}[locale]).join(' ');
  $('masthead-name').replaceChildren(node('span','',firstLine+' '),node('strong','',titleWords.join(' ')));
  for (const elem of document.querySelectorAll('[data-i]')) elem.textContent=t(elem.dataset.i);
  for (const elem of document.querySelectorAll('[data-ph]')) elem.placeholder=t(elem.dataset.ph);
  for (const elem of document.querySelectorAll('[data-label]')) elem.setAttribute('aria-label',t(elem.dataset.label));
  for (const button of document.querySelectorAll('[data-locale]')) button.setAttribute('aria-pressed',String(button.dataset.locale===locale));
  $('locale').value=locale;
  $('nav-create').textContent=config.navigation.create[locale];
  $('nav-materials').textContent=config.navigation.materials[locale];
  $('materials-title').textContent=config.navigation.materials[locale];
  if(reviewMode){
    $('create-title').textContent=t('review_create_title');
    $('create').querySelector('button[type=submit] span').textContent=t('save_local_draft');
  }
  if(selectedAgency) $('agency').value=selectedAgency.names?.[locale] || selectedAgency.name;
}

function loginScreen() {
  clearTimeout(timer);
  $('application').hidden=true; $('boot').hidden=true; $('login-view').hidden=false;
  $('password').value='';
}

function openSurface() {
  $('login-view').hidden=true; $('boot').hidden=true; $('application').hidden=false;
  $('mock-wrap').hidden=!config.mock;
  $('review-notice').hidden=!reviewMode;
  if(reviewMode){
    $('signout').closest('.profile').hidden=true;
    $('manual').closest('label').hidden=true;
  }
  renderLocation();
}

function navigate(url, {replace=false, fromMaterials=false}={}) {
  if(String(url)===location.href) return;
  if(replace) history.replaceState(history.state,'',url);
  else history.pushState({fromMaterials},'',url);
  renderLocation(true);
}

function returnToMaterials() {
  if(current && history.state?.fromMaterials) history.back();
  else navigate(pathFor(null),{replace:!!current});
}

function renderLocation(focus=false) {
  if($('application').hidden) return;
  const params=new URLSearchParams(location.search);
  const id=params.get('run');
  const section=id || params.get('section')==='materials'?'materials':'create';
  const restoreList=!!current && section==='materials' && !id;
  current=id ? {id,version:params.get('version')} : null;
  renderedKey=''; clearTimeout(timer);
  $('create-view').hidden=section!=='create';
  $('materials-view').hidden=section!=='materials'||!!id;
  $('run-view').hidden=!id;
  for(const a of document.querySelectorAll('nav [data-section]')) {
    if(a.dataset.section===section) a.setAttribute('aria-current','page');
    else a.removeAttribute('aria-current');
  }
  if(focus && !restoreList){
    $(id?'run-view':section+'-view').focus({preventScroll:true});
    window.scrollTo(0,0);
  }
  if(id) { $('run-body').replaceChildren(); $('run-title').textContent=''; $('run-status').textContent=t('connecting'); loadRun(); }
  else if(section==='materials') loadMaterials(restoreList);
}

async function loadAgencies(){
  const seq=++lookupGeneration;
  try {
    const query=$('agency').value;
    const rows=await request('agencies?lang='+locale+'&demo='+$('mock').checked+'&q='+encodeURIComponent(query));
    if(seq!==lookupGeneration) return;
    $('agency-options').replaceChildren();
    for(const row of rows){
      const option=node('button','',row.name); option.type='button';
      const item=node('li','',option); item.setAttribute('role','option');
      item.setAttribute('aria-selected',String(row.id===selectedAgency?.id));
      option.addEventListener('click',()=>{selectedAgency=row; $('agency').value=row.name; closeAgencies();});
      option.addEventListener('keydown',event=>{
        const sibling=event.key==='ArrowDown'?item.nextElementSibling:event.key==='ArrowUp'?item.previousElementSibling:null;
        if(sibling){event.preventDefault();sibling.querySelector('button').focus();}
        if(event.key==='Escape'){closeAgencies();$('agency').focus();}
      });
      $('agency-options').append(item);
    }
    $('agency-options').hidden=!rows.length;
    $('agency').setAttribute('aria-expanded',String(rows.length>0));
  } catch(error){showError('create-error',error.message);}
}

function closeAgencies(){
  lookupGeneration++;
  $('agency-options').hidden=true; $('agency').setAttribute('aria-expanded','false');
}

function dateLabel(date) {
  return new Intl.DateTimeFormat({ru:'ru-RU',uz:'uz-Latn-UZ',en:'en-GB'}[locale],
    {year:'numeric',month:'2-digit',day:'2-digit',timeZone:'Asia/Tashkent'}).format(new Date(date));
}

async function loadMaterials(restoreList=false){
  const q=$('materials-search').value, generation=++materialGeneration;
  try {
    const rows=await request('materials?q='+encodeURIComponent(q));
    if(generation!==materialGeneration) return;
    const body=$('material-rows'); body.replaceChildren();
    for(const item of rows) {
      const status=node('span','status status-'+item.status,t(item.status));
      const title=node('a','',icon('video'),item.title); title.href=pathFor(item.id); title.dataset.materialId=item.id;
      const action=node('a','',icon('chevron')); action.href=title.href; action.setAttribute('aria-label',t('open'));
      body.append(node('tr','',node('td','',title),node('td','',dateLabel(item.date)),
        node('td','',status),node('td','',action)));
    }
    const empty=$('materials-empty'); empty.hidden=!!rows.length; empty.textContent=t(q?'no_matches':'empty');
    if(restoreList && !$('materials-view').hidden){
      const row=[...body.querySelectorAll('[data-material-id]')].find(link=>link.dataset.materialId===materialToFocus);
      (row||$('materials-view')).focus({preventScroll:true});
      window.scrollTo(0,materialsScroll);
    }
  } catch(error){
    const empty=$('materials-empty'); empty.hidden=false; empty.textContent=t(error.message);
  }
}

function actionButton(key, cls, callback, mark){
  const button=node('button',cls,t(key),...(mark?[icon(mark)]:[]));
  button.type='button'; button.onclick=()=>callback(button);
  return button;
}

async function modify(data, button) {
  const target=current;
  button.disabled=true;
  try {
    const result=await request('materials/'+encodeURIComponent(target.id)+'/actions',{
      method:'POST',headers:csrfHeaders,body:JSON.stringify(data)});
    if(current!==target) return;
    if(result.id!==target.id) return navigate(pathFor(result.id));
    renderedKey=''; await loadRun();
    return result;
  } catch(error) {
    if(current!==target) return;
    let alert=$('run-error');
    if(!alert){alert=node('p','error');alert.id='run-error';alert.setAttribute('role','alert');$('run-body').prepend(alert);}
    alert.textContent=config.locales[locale][error.message]||t('action_failed');
  } finally {button.disabled=false;}
}

function editor(data){
  const details=node('details','tech',node('summary','',t('script')));
  const rows=[];
  const versions=data.script.versions;
  const count=versions[0].scenes.length;
  for(let i=0;i<count;i++) {
    const group=node('div','scene-edit',node('h3','',t('scene')+' '+(i+1)));
    const values=[];
    for(const language of ['uz','ru']){
      const scene=versions.find(x=>x.language===language)?.scenes[i];
      const text=node('textarea',''); const label=node('input','');
      text.value=scene?.voiceover||''; label.value=scene?.on_screen_text||'';
      values.push(text,label);
      if(!scene) continue;
      text.setAttribute('aria-label',t(language)+' '+t('script'));
      label.setAttribute('aria-label',t('caption_'+language));
      group.append(node('label','',t(language)),text,node('label','',t('caption_'+language)),label);
    }
    rows.push(values);
    details.append(group);
  }
  const note=node('textarea',''); note.setAttribute('aria-label',t('note'));
  details.append(note,node('div','actions',
    actionButton('save_script','secondary',b=>modify({action:'edit',rows:rows.map((r,i)=>[i+1,...r.map(f=>f.value)])},b)),
    actionButton('rewrite','secondary',b=>modify({action:'rewrite',rows:[],note:note.value},b))));
  return details;
}

function runProgress(data) {
  const panel=node('section','white-panel');
  const header=node('div','progress-head',node('h2','',t('work')),
    node('span','',(data.stage+1)+' / 7 '+t('stage')));
  const progress=node('progress',''); progress.max=100; progress.value=data.progress??0;
  progress.setAttribute('aria-label',t('work'));
  const stages=node('ol','stages');
  for(let index=0;index<7;index++){
    const state=index<data.stage?'done':index===data.stage?'working':'waiting';
    const label=index===data.stage && ['review','blocked','error'].includes(data.state.status)?data.state.status:state;
    const step=node('li','step',state==='waiting'?node('span','waiting-dot','○'):icon(state==='done'?'check':'clock'),
      node('span','',t('step'+index)),node('span','stage-status',t(label)));
    step.dataset.state=state;
    stages.append(step);
  }
  panel.append(header,progress,stages);
  const {status}=data.state;
  if(status==='error' || status==='review'||status==='blocked'){
    const message=data.state.error_key||(status==='review'?'needs_script':status==='blocked'?'needs_visual':'action_failed');
    panel.append(node('p','notice',t(message)));
    if(data.script) panel.append(editor(data));
    const btn=status==='review'?'render':status==='blocked'?'remake':'retry';
    panel.append(node('div','actions',actionButton(btn,'primary',b=>modify({action:btn},b))));
  }
  if(data.report || data.state.issue) panel.append(node('details','tech',node('summary','',t('tech')),
    node('pre','',JSON.stringify(data.report||{issue:locale==='uz'?data.state.issue_uz:data.state.issue},null,2))));
  return panel;
}

function fileLink(path) {
  return new URL(path,apiRoot).href;
}

function runResult(data) {
  const container=node('div','');
  if(data.state.status==='draft'){
    const warning=data.artifacts.some(item=>item.media_hold)?' '+t('media_hold'):'';
    container.append(node('p','notice',t('draft_notice')+warning));
  }
  if(data.versions.length>1){
    const versions=node('select',''); versions.setAttribute('aria-label',t('version'));
    for(const item of data.versions){const option=node('option','',String(item));option.value=item;versions.append(option);}
    versions.value=data.version;
    versions.onchange=()=>navigate(pathFor(data.id,versions.value),{replace:true});
    container.append(node('label','version-picker',t('version'),versions));
  }
  const result=node('div','result-grid');
  for(const item of data.artifacts){
    const panel=node('article','result-item',node('h3','',t(item.language)));
    if(item.voice) panel.append(node('p','', [item.voice==='azure'?'Azure Speech':item.voice,item.voice_id].filter(Boolean).join(' · ')));
    const video=node('video',''); video.controls=true; video.playsInline=true; video.preload='metadata';
    if(item.files['cover.jpg']) video.poster=fileLink(item.files['cover.jpg']);
    if(item.files['video.mp4']) video.src=fileLink(item.files['video.mp4']);
    panel.append(video);
    const files=node('details','downloads',node('summary','',t('files')));
    for(const [name,path] of Object.entries(item.files)){
      const link=node('a','',name);link.href=fileLink(path)+'?download=true';link.download=name;files.append(link);
    }
    panel.append(files);
    panel.append(node('details','tech',node('summary','',t('evidence')),
      node('pre','',JSON.stringify({credits:item.credits,review:item.issues,organization:item.organization,
        voice_delivery:item.voice_delivery,
        coverage:item.coverage},null,2))));
    if(Object.keys(item.publication).length){
      const publication=node('details','tech',node('summary','',t('publication')));
      for(const [platform,copy] of Object.entries(item.publication)){
        publication.append(node('h4','',platform),node('pre','',[copy.title,copy.description,
          copy.hashtags.join(' ')].join('\n\n')));
      }
      panel.append(publication);
    }
    result.append(panel);
  }
  container.append(result);
  const revisions=node('details','tech',node('summary','',t('revise')));
  const note=node('textarea','');note.setAttribute('aria-label',t('note'));note.placeholder=t('note');
  const input=(type,key)=>{const i=node('input','');i.type=type;i.setAttribute('aria-label',t(key));return i;};
  const scene=input('number','scene');scene.min=1;scene.max=16;scene.value=1;
  const ru=input('text','caption_ru'), uz=input('text','caption_uz');
  revisions.append(note,node('div','options-grid',node('label','',t('scene'),scene),
    node('label','',t('caption_ru'),ru),node('label','',t('caption_uz'),uz)),
    node('div','actions',actionButton('revise','secondary',b=>modify({
      action:'revise',scene:Number(scene.value),note:note.value,label:ru.value,label_uz:uz.value},b)),
    actionButton('remake','secondary',b=>modify({action:'remake'},b))));
  const actions=node('div','actions');
  if(data.can_approve) actions.append(actionButton('approve','primary',async b=>{
    if(await modify({action:'approve',version:data.version},b)) downloadFirst(data);
  },'download-icon'));
  else actions.append(actionButton(data.state.status==='draft'?'download_draft':'download','primary',
    ()=>downloadFirst(data),'download-icon'));
  container.append(actions);
  if(!reviewMode) container.append(revisions);
  return container;
}

function localDraft(brief){
  const panel=node('div','white-panel',node('p','notice',t('local_draft_saved')));
  if(brief.facts) panel.append(node('h2','',t('facts')),node('p','brief-text',brief.facts));
  if(brief.source_url) panel.append(node('h2','',t('source_url')),node('p','brief-text',brief.source_url));
  if(brief.footage_urls?.length) panel.append(node('h2','',t('footage_urls')),node('p','brief-text',brief.footage_urls.join('\n')));
  panel.append(node('h2','',t('languages')),node('p','',brief.languages.map(lang=>t(lang)).join(', ')));
  return panel;
}

function downloadFirst(data) {
  const path=data.artifacts[0]?.files['video.mp4'];
  if(!path) return;
  const link=node('a','');link.href=fileLink(path)+'?download=true';
  link.download='video.mp4';
  document.body.append(link);link.click();link.remove();
}

async function loadRun(){
  if(!current || polling) { if(current)timer=setTimeout(loadRun,450); return; }
  const target=current;
  polling=true;
  try {
    const data=await request('materials/'+encodeURIComponent(target.id)+(target.version?'?version='+encodeURIComponent(target.version):''));
    if(current!==target) return;
    const key=JSON.stringify([data.id,data.state.status,data.progress,data.version,data.report?.script_digest,locale]);
    if(renderedKey!==key){
      $('run-title').textContent=data.artifacts.find(item=>item.language===locale)?.title || data.title;
      $('run-status').textContent=t(data.state.status)+' · '+dateLabel(data.date);
      const view=data.local_brief?localDraft(data.local_brief):data.artifacts.length?runResult(data):runProgress(data);
      $('run-body').replaceChildren(view); renderedKey=key;
    }
    if(['running','queued'].includes(data.state.status))timer=setTimeout(loadRun,1300);
  }catch(error){
    if(current!==target) return;
    $('run-body').replaceChildren(node('p','error',config.locales[locale][error.message]||t('action_failed')));
  }finally{polling=false;}
}

$('signin').addEventListener('submit',async event=>{
  event.preventDefault();
  const button=$('signin').querySelector('button[type=submit]');
  if(button.disabled)return;
  button.disabled=true;
  $('login-error').hidden=true;
  try {
    const response=await fetch(new URL('login',document.baseURI),{
      method:'POST',body:new FormData(event.currentTarget)});
    if(!response.ok)throw new Error(response.status===429?'login_limited':'login_invalid');
    $('password').value=''; $('password').type='password';
    config=await request('bootstrap'); localize(); openSurface();
  }catch(error){$('password').value='';showError('login-error',error.message);}
  finally{button.disabled=false;}
});
$('toggle-password').addEventListener('click',()=>{
  const input=$('password');input.type=input.type==='password'?'text':'password';
  const key=input.type==='password'?'password_show':'password_hide'; $('toggle-password').dataset.label=key;
  $('toggle-password').setAttribute('aria-label',t(key));
});
$('signout').addEventListener('click',async()=>{await request('logout',{method:'POST'});loginScreen();});
$('agency').addEventListener('focus',loadAgencies);
$('agency').addEventListener('input',()=>{selectedAgency=null; clearTimeout(agencyTimer);agencyTimer=setTimeout(loadAgencies,180);});
$('agency').addEventListener('keydown',event=>{
  if(event.key==='Escape')closeAgencies();
  if(event.key==='ArrowDown'){event.preventDefault();$('agency-options').querySelector('button')?.focus();}
});
document.addEventListener('click',event=>{
  if(!event.target.closest('.agency-picker'))closeAgencies();
  const language=event.target.closest('[data-locale]');
  if(language){locale=language.dataset.locale;languagePreference(locale);localize();}
  const link=event.target.closest('a');
  if(!link || event.defaultPrevented || event.button!==0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)return;
  const row=link.closest('#material-rows tr');
  if(row){
    event.preventDefault();
    materialsScroll=window.scrollY;
    materialToFocus=row.querySelector('[data-material-id]').dataset.materialId;
    navigate(link.href,{fromMaterials:true});
  }else if(link.dataset.section){
    event.preventDefault();
    if(link.dataset.section==='materials' && current) returnToMaterials();
    else navigate(link.href);
  }
});
$('locale').addEventListener('change',()=>{locale=$('locale').value;languagePreference(locale);
  localize();if(current){renderedKey='';loadRun();}else if(!$('materials-view').hidden)loadMaterials();});
$('materials-search').addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(loadMaterials,120);});
$('create').addEventListener('submit',async event=>{
  event.preventDefault();
  if(submitting)return;
  const button=$('create').querySelector('button[type=submit]');
  submitting=true;button.disabled=true;$('create-error').hidden=true;
  const languages=[...document.querySelectorAll('[name=language]:checked')].map(input=>input.value);
  try {
    if(!languages.length)throw new Error('invalid');
    const data=await request('materials',{method:'POST',headers:csrfHeaders,body:JSON.stringify({
      task:$('task').value,facts:$('facts').value,source_url:$('source-url').value,
      footage_urls:$('footage-urls').value.split(/\s+/).filter(Boolean).slice(0,8),
      agency_id:selectedAgency?.id??null,languages,voice:$('voice').value,
      duration:Number($('duration').value)||null,category:$('category').value||null,
      review:$('manual').checked,mock:$('mock').checked,
    })});
    navigate(pathFor(data.id));
  }catch(error){showError('create-error',error.message);}
  finally{submitting=false;button.disabled=false;}
});
if('scrollRestoration' in history) history.scrollRestoration='manual';
window.addEventListener('popstate',()=>renderLocation(true));
(async()=>{
  try{
    config=await request('bootstrap');
    if(!config.locales[locale])locale='uz';localize();
    if(config.signed)openSurface();else loginScreen();
  }catch{$('boot').textContent='Platformani oçib bölmadi.';}
})();
