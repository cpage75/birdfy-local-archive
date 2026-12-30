const ARCHIVE_ENTITY = "sensor.birdfy_local_monthly_recap";
const PHOTO_ROOT = "media-source://media_source/local/birdfy_archive";
const VIDEO_ROOT = "media-source://media_source/local/birdfy_archive_videos";

const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, char =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
const number = value => Number(value || 0).toLocaleString();
const gb = bytes => (Number(bytes || 0) / 1073741824).toFixed(2) + " GB";
const dateLabel = date => new Date(date + "T12:00:00").toLocaleDateString(undefined, {month:"short",day:"numeric",year:"numeric"});
function archiveEntity(hass) {
  return Object.keys(hass?.states || {}).find(id => hass.states[id].attributes?.current_month && hass.states[id].attributes?.archive_location) || ARCHIVE_ENTITY;
}
function photoEntity(hass) {
  return Object.keys(hass?.states || {}).find(id => /^image\..+_last_visit_photo$/.test(id)) || "";
}
// "Species to show": the first so many (0: all), and a button to show the rest or fewer.
function limitList(items, rows, expanded) {
  const shown = Math.max(0, Math.floor(Number(rows) || 0));
  if (!shown || items.length <= shown) return {shown: items, more: ""};
  return {
    shown: expanded ? items : items.slice(0, shown),
    more: '<button class="more" type="button" aria-expanded="' + (expanded ? "true" : "false") + '">' +
      (expanded ? "Show fewer" : "Show all " + number(items.length)) + "</button>",
  };
}
const hourLabel = hour => new Date(2000, 0, 1, hour).toLocaleTimeString(undefined, {hour: "numeric"});
function node(tag, className, content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (content !== undefined) element.textContent = content;
  return element;
}
const baseStyle = [
  ":host{display:block;color:var(--primary-text-color);font:inherit} [hidden]{display:none!important}",
  "ha-card{overflow:hidden;box-sizing:border-box;padding:18px;background:var(--ha-card-background,var(--card-background-color));}",
  "h2{font-size:21px;font-weight:650;margin:0;line-height:1.25} h3{font-size:15px;margin:0 0 10px;font-weight:600}",
  ".muted{color:var(--secondary-text-color);font-size:13px;line-height:1.45}",
  ".header{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}",
  "button,select,input{font:inherit;color:var(--primary-text-color);background:var(--secondary-background-color,var(--card-background-color));border:1px solid var(--divider-color);border-radius:10px;padding:9px 12px;box-sizing:border-box}",
  "button,select{cursor:pointer}button:disabled{opacity:.4;cursor:default}button:focus-visible,select:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}",
  "button:hover:not(:disabled){border-color:var(--primary-color)} ha-icon{--mdc-icon-size:20px}",
  ".empty{padding:24px 8px;text-align:center;color:var(--secondary-text-color)}",
  "button.more{font-size:13px;color:var(--primary-color);background:none;border:0;border-radius:4px;padding:8px 0 0;justify-self:start;text-align:left}",
].join("\n");

class BirdfyArchiveRecap extends HTMLElement {
  static getConfigElement() { const editor=document.createElement("birdfy-archive-card-editor");editor.kind="recap";return editor; }
  static getStubConfig(hass) { return {entity:archiveEntity(hass),title:"Bird visits",period:"current_month",stats_layout:"2x2",rows:0,show_today:true,show_hours:true,show_species:true,show_new_species:true}; }
  constructor(){super();this.attachShadow({mode:"open"});}
  setConfig(config){this.config={...BirdfyArchiveRecap.getStubConfig(this._hass),...config};this.period=this.config.period;this.camera=this.config.camera||"";this._expanded=false;this._lastState=null;this.render();}
  set hass(hass){this._hass=hass;const state=hass.states[this.config?.entity];if(state!==this._lastState){this._lastState=state;this.render();}}
  getCardSize(){return 6;}
  getGridOptions(){return {columns:this.config?.stats_layout==="4x1"?"full":12,rows:"auto",min_columns:4};}
  render(){
    if(!this.config)return;
    const attrs=this._hass?.states[this.config.entity]?.attributes;
    const cloudPeriod=this.period==="cloud_species";
    const cameraList=Object.entries(attrs?.cameras||{}).sort((a,b)=>String(a[1].name).localeCompare(String(b[1].name)));
    // Per-camera statistics exist only when the account has more than one camera.
    const cameraData=this.camera&&attrs?.cameras?.[this.camera]?.current_month?attrs.cameras[this.camera]:null;
    const source=cameraData||attrs;
    const columns=cloudPeriod?1:({"1x4":1,"2x2":2,"4x1":4}[this.config.stats_layout]||2);
    const current=source?.[this.period] || source?.monthly_history?.[this.period] || source?.current_month;
    const today=source?.today;
    const species=Object.entries(current?.species || {}).sort((a,b)=>b[1]-a[1]);
    const max=species[0]?.[1] || 1;
    const longDay=day=>new Date(day+"T12:00:00").toLocaleDateString(undefined,{weekday:"long",month:"long",day:"numeric"});
    const shortDay=day=>new Date(day+"T12:00:00").toLocaleDateString(undefined,{month:"short",day:"numeric"});
    const dayPeriod=this.period==="today"||this.period==="yesterday";
    const month=cloudPeriod?"Birdfy account species":this.period==="all_time"?"All archived visits":
      dayPeriod&&current?.month?.length===10?(this.period==="today"?"Today · ":"Yesterday · ")+longDay(current.month):
      this.period==="this_week"&&current?.start?"This week · "+shortDay(current.start)+(current.end&&current.end!==current.start?" – "+shortDay(current.end):""):
      current?.month ? new Date(current.month.slice(0,7)+"-01T12:00:00").toLocaleDateString(undefined,{month:"long",year:"numeric"}) : "";
    // Species never seen before this period began, in saved visits or the Birdfy account.
    const showNew=this.config.show_new_species!==false;
    const fresh=showNew&&!cloudPeriod&&this.period!=="all_time"?(current?.new_species||[]):[];
    const freshSet=new Set(fresh);
    const todayNew=showNew?(today?.new_species||[]).length:0;
    const subtitle=month+(cameraData&&!cloudPeriod?" · "+cameraData.name:"");
    const cameraPicker=cameraList.length>1&&!cloudPeriod?'<select class="camera" aria-label="Camera"><option value="">All cameras</option>'+cameraList.map(([id,camera])=>'<option value="'+escapeHtml(id)+'">'+escapeHtml(camera.name)+'</option>').join("")+'</select>':"";
    const metric=(icon,value,label)=>'<div class="metric"><ha-icon icon="'+icon+'"></ha-icon><strong>'+number(value)+'</strong><span>'+label+'</span></div>';
    // "Species to show": the first so many (0: all), and a link to show the rest or fewer.
    const limit=items=>limitList(items,this.config.rows,this._expanded);
    const cloudLimited=limit((attrs?.cloud_species||[]).slice().sort((a,b)=>String(a.species).localeCompare(String(b.species))));
    const speciesLimited=limit(species);
    const cloudList=cloudLimited.shown.map(item=>{const date=item.first_seen?new Date(Number(item.first_seen)||item.first_seen).toLocaleDateString(undefined,{month:"short",day:"numeric",year:"numeric"}):"";return '<div class="cloud-row"><strong>'+escapeHtml(item.species)+'</strong><span class="muted">'+escapeHtml(date)+'</span></div>';}).join("");
    // Visits by local hour, with the busiest hour named.
    const hours=Array.isArray(current?.hours)&&current.hours.length===24?current.hours.map(value=>Math.max(0,Number(value)||0)):null;
    const hourTop=hours?Math.max(...hours):0;
    const hoursChart=this.config.show_hours!==false&&!cloudPeriod&&hourTop>0?'<div class="hours"><div class="hours-head"><h3>Time of day</h3><span class="muted">Busiest around '+escapeHtml(hourLabel(hours.indexOf(Math.max(...hours))))+'</span></div><div class="hour-bars">'+
      hours.map((count,hour)=>'<div class="'+(count?"":"zero")+'" style="height:'+(count?Math.max(4,count/hourTop*100):2)+'%" title="'+escapeHtml(hourLabel(hour)+": "+number(count))+'"></div>').join("")+
      '</div><div class="hour-labels">'+[0,6,12,18].map(hour=>'<span>'+escapeHtml(hourLabel(hour))+'</span>').join("")+'</div></div>':"";
    const bars=speciesLimited.shown.map(([name,count])=>'<div class="species-row"><div class="species-label"><span>'+escapeHtml(name)+(freshSet.has(name)?'<span class="chip">New</span>':'')+'</span><strong>'+number(count)+'</strong></div><div class="track"><div class="fill" style="width:'+Math.max(2,count/max*100)+'%"></div></div></div>').join("");
    this.shadowRoot.innerHTML='<style>'+baseStyle+
      '.hours{margin-top:16px}.hours-head{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}.hours-head h3{margin:0}.hour-bars{display:grid;grid-template-columns:repeat(24,minmax(0,1fr));gap:2px;align-items:end;height:56px;margin-top:8px}.hour-bars div{background:var(--primary-color);border-radius:2px 2px 0 0;min-height:1px}.hour-bars div.zero{background:var(--divider-color)}.hour-labels{display:grid;grid-template-columns:repeat(4,1fr);margin-top:4px;font-size:11px;color:var(--secondary-text-color)}'+
      '.metrics{display:grid;grid-template-columns:repeat('+columns+',minmax(0,1fr));gap:8px}.metric{display:grid;min-width:0;overflow-wrap:anywhere;gap:6px;padding:10px 8px;border:1px solid var(--divider-color);border-radius:13px;background:color-mix(in srgb,var(--primary-color) 7%,transparent)}.metric ha-icon{color:var(--primary-color)}.metric strong{font-size:30px;font-weight:680;line-height:1}.metric span{font-size:12px;color:var(--secondary-text-color)}.cloud-row{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 0;border-bottom:1px solid var(--divider-color);font-size:14px}.species{margin-top:18px;display:grid;gap:9px}.species-label{display:flex;justify-content:space-between;gap:12px;font-size:13px}.track{height:7px;background:var(--divider-color);border-radius:10px;overflow:hidden}.fill{height:100%;background:linear-gradient(90deg,var(--primary-color),#78b9a0);border-radius:10px}.today{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:14px 0 0;padding:10px 12px;border-radius:10px;background:var(--secondary-background-color);font-size:13px}.footer{display:flex;gap:10px;justify-content:space-between;flex-wrap:wrap;margin-top:16px}.status{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--secondary-text-color)}.dot{width:8px;height:8px;border-radius:50%;background:var(--success-color,#69b48b)}.dot.off{background:var(--warning-color,#e5b564)}.pickers{display:flex;gap:8px;flex-wrap:wrap}.new{display:flex;gap:10px;align-items:center;margin:14px 0 0;padding:10px 12px;border-radius:10px;font-size:13px;background:color-mix(in srgb,#f4b740 14%,transparent);border:1px solid color-mix(in srgb,#f4b740 45%,transparent)}.new ha-icon{color:#f4b740;flex:none}.new div{display:grid;gap:2px}.chip{display:inline-block;margin-left:7px;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:650;line-height:1.5;background:#f4b740;color:#1b1b1b;vertical-align:1px}.new-count{color:#f4b740}</style>'+
      '<ha-card><div class="header"><div><h2>'+escapeHtml(this.config.title || "Bird visits")+'</h2><div class="muted">'+escapeHtml(subtitle)+'</div></div><div class="pickers">'+cameraPicker+'<select class="period" aria-label="Recap period"><option value="today">Today</option><option value="yesterday">Yesterday</option><option value="this_week">This week</option><option value="current_month">This month</option><option value="previous_month">Last month</option><option value="all_time">All archived history</option><option value="cloud_species">Birdfy species collection</option></select></div></div>'+
      (cloudPeriod?'<div class="metrics">'+metric("mdi:feather",attrs?.cloud_species_count,"Species recorded")+'</div><div class="species"><h3>Species first seen</h3>'+(cloudList?cloudList+cloudLimited.more:'<div class="muted">Waiting for Birdfy species history.</div>')+'</div>':current? '<div class="metrics">'+metric("mdi:bird",current.visits,"Visits")+metric("mdi:feather",current.species_count,"Species")+metric("mdi:calendar-check",current.days_with_visits,"Active days")+metric("mdi:image-multiple",current.photos_saved,"Photos")+'</div>'+
      (fresh.length?'<div class="new"><ha-icon icon="mdi:star-shooting"></ha-icon><div><strong>'+(fresh.length===1?"New species":fresh.length+" new species")+'</strong><span>'+escapeHtml(fresh.join(", "))+'</span></div></div>':'')+
      (this.config.show_today!==false && today && this.period!=="today"?'<div class="today"><ha-icon icon="mdi:calendar-today"></ha-icon><strong>Today</strong> · '+number(today.visits)+' visits · '+number(today.species_count)+' species'+(todayNew?' · <strong class="new-count">'+number(todayNew)+' new</strong>':'')+'</div>':'')+
      hoursChart+
      (this.config.show_species!==false?'<div class="species"><h3>Species breakdown</h3>'+(bars?bars+speciesLimited.more:'<div class="muted">No identified species in this period.</div>')+'</div>':'')+
      '<div class="footer"><span class="muted">'+(source.earliest_saved_visit?"History since "+escapeHtml(dateLabel(source.earliest_saved_visit)):"Waiting for visits")+(attrs.cloud_species_count!=null?" · Birdfy account: "+number(attrs.cloud_species_count)+" species":"")+'</span><span class="status"><i class="dot '+(attrs.source_connected?"":"off")+'"></i>'+ (attrs.source_connected?"Connected":"Waiting for Birdfy")+'</span></div>':'<div class="empty">Waiting for the bird archive.</div>')+'</ha-card>';
    const select=this.shadowRoot.querySelector("select.period");
    for(const monthKey of Object.keys(source?.monthly_history||{}).sort().reverse()){
      const option=node("option",null,new Date(monthKey+"-01T12:00:00").toLocaleDateString(undefined,{month:"long",year:"numeric"}));option.value=monthKey;select.append(option);
    }
    select.value=this.period;
    select.onchange=()=>{this.period=select.value;this._expanded=false;this.render();};
    const more=this.shadowRoot.querySelector("button.more");
    if(more)more.onclick=()=>{this._expanded=!this._expanded;this.render();this.shadowRoot.querySelector("button.more")?.focus();};
    const camera=this.shadowRoot.querySelector("select.camera");
    if(camera){camera.value=cameraData?this.camera:"";camera.onchange=()=>{this.camera=camera.value;this._expanded=false;this.render();};}
  }
}

class BirdfyArchiveMediaCard extends HTMLElement {
  static getConfigElement(){const editor=document.createElement("birdfy-archive-card-editor");editor.kind="gallery";return editor;}
  static getStubConfig(hass){return {entity:archiveEntity(hass),title:"Bird gallery",media_type:"both",video_playback:"buffered",rows_per_page:2,thumbnail_size:"medium",show_species_filter:true,show_motion:true,show_animals:true,show_storage:true,collection_only:false};}
  constructor(){
    super();
    this.attachShadow({mode:"open"});
    this.items=[];
    this.total=0;
    this.page=0;
    this.columns=3;
    this.generation=0;
    this.filters={camera:"",month:"",date:"",species:"",collection:""};
    this.videoVolume=1;
    this.videoMuted=false;
    this.viewerRequest=null;
  }
  setConfig(config){
    this.closeViewer();
    this.config={...BirdfyArchiveMediaCard.getStubConfig(this._hass),...config};
    this.rows=Math.max(1,Math.min(8,Number(config.rows_per_page)||Math.round((Number(config.page_size)||12)/6)||2));
    this.mode=this.config.media_type==="video"?"video":"photo";
    this.filters={...this.filters,camera:this.config.camera||"",collection:this.config.collection_only?"only":""};
    this.pageSize=this.columns*this.rows;
    this.page=0;
    this.generation++;
    this.lastState=null;
    this.attrs=this._hass?.states[this.config.entity]?.attributes||{};
    this.loaded=false;
    this.observer?.disconnect();
    this.build();
    this.observeGrid();
    if(this._hass)this.refresh();
  }
  connectedCallback(){if(this.q(".grid"))this.observeGrid();}
  disconnectedCallback(){this.observer?.disconnect();this.generation++;this.closeViewer();}
  set hass(hass){
    this._hass=hass;
    if(!this.config)return;
    const state=hass.states[this.config.entity];
    if(state===this.lastState)return;
    const before=this.lastState?.attributes;
    this.lastState=state;
    this.attrs=state?.attributes||{};
    this.updateTotals();
    if(!this.loaded||before?.[this.mode+"_media_source"]!==this.attrs[this.mode+"_media_source"]||
       before?.[this.mode+"_storage_available"]!==this.attrs[this.mode+"_storage_available"]||
       before?.["collection_"+this.mode+"s"]!==this.attrs["collection_"+this.mode+"s"]){
      this.loaded=true;
      // Don't change the list under an open viewer: refresh when it closes.
      if(this.q("dialog")?.open)this.stale=true;else this.refresh();
    }
  }
  getCardSize(){return 7;}
  getGridOptions(){return {columns:"full",rows:"auto",min_columns:6};}
  q(selector){return this.shadowRoot.querySelector(selector);}
  observeGrid(){
    this.observer?.disconnect();
    this.observer=new ResizeObserver(entries=>{
      const width=entries[0]?.contentRect.width||0;
      if(!width)return;
      const minimum={small:128,medium:180,large:240}[this.config.thumbnail_size]||180;
      const columns=Math.max(1,Math.min(20,Math.floor((width+12)/(minimum+12))));
      this.q(".grid").style.setProperty("--columns",columns);
      if(columns===this.columns)return;
      const first=this.page*this.pageSize;
      this.columns=columns;this.pageSize=columns*this.rows;
      this.page=Math.floor(first/this.pageSize);
      if(this._hass)this.refresh();
    });
    this.observer.observe(this.q(".grid"));
  }
  build(){
    this.shadowRoot.innerHTML='<style>'+baseStyle+
      '.header{margin-bottom:12px}.tabs{display:flex;gap:6px;padding:4px;border-radius:12px;background:var(--secondary-background-color);border:1px solid var(--divider-color)}.tabs button{border:0;padding:8px 14px;background:transparent;font-weight:600}.tabs button[aria-selected="true"]{background:var(--primary-color);color:var(--text-primary-color,#fff)}.toolbar{display:flex;align-items:flex-end;gap:10px;flex-wrap:wrap;margin:14px 0}.field{display:grid;gap:4px;font-size:12px;color:var(--secondary-text-color)}.field select{min-height:40px;max-width:100%}.refresh{display:flex;gap:6px;align-items:center;min-height:40px}.totals,.status{font-size:13px;color:var(--secondary-text-color);margin-top:4px}.status{margin:10px 0}.grid{display:grid;grid-template-columns:repeat(var(--columns,3),minmax(0,1fr));gap:12px}.tile{border-radius:13px;text-align:left;padding:0;min-width:0;overflow:hidden;background:var(--card-background-color);display:flex;flex-direction:column;height:100%;border:1px solid var(--divider-color)}.thumb{position:relative;width:100%;aspect-ratio:16/10;background:var(--secondary-background-color);display:grid;place-items:center;overflow:hidden}.thumb img{width:100%;height:100%;object-fit:cover;position:absolute;inset:0}.play{position:absolute;z-index:1;display:grid;place-items:center;border-radius:50%;width:42px;height:42px;background:rgba(12,22,29,.72);color:white;border:1px solid #ffffff70}.play ha-icon{--mdc-icon-size:26px}.caption{padding:10px 11px;display:grid;gap:4px;flex:1}.caption strong{font-size:13px;line-height:1.3;overflow-wrap:anywhere}.caption span{font-size:12px;color:var(--secondary-text-color)}.pager{display:flex;justify-content:center;align-items:center;gap:12px;margin-top:16px;font-size:13px}.pager button{display:flex;align-items:center;gap:3px}.storage{margin-top:14px;text-align:right;color:var(--secondary-text-color);font-size:12px}dialog{border:1px solid var(--divider-color);border-radius:16px;padding:12px;background:var(--card-background-color);color:var(--primary-text-color);max-width:96vw;max-height:94vh;box-sizing:border-box;position:fixed;margin:auto;overflow:visible;overflow-y:auto}dialog::backdrop{background:#000d}.viewer-media img,.viewer-media video{display:block;max-width:92vw;max-height:78vh;object-fit:contain;margin:auto;border-radius:6px}.viewer{display:grid;grid-template-columns:44px minmax(0,1fr) 44px;align-items:center;gap:8px;margin-top:10px}.viewer button{padding:8px;display:grid;place-items:center}.loading{display:grid;place-items:center;width:min(640px,88vw);aspect-ratio:16/9;margin:auto;color:var(--secondary-text-color);font-size:14px}.detail{text-align:center;font-size:14px;line-height:1.4;overflow-wrap:anywhere}.close{position:absolute;right:20px;top:20px;z-index:2;color:#fff;background:#111c;border-color:#ffffff55;display:grid;place-items:center;padding:8px;box-shadow:0 2px 10px #0005}.collection-toggle{display:flex;gap:6px;align-items:center;min-height:40px}.collection-toggle[aria-pressed="true"]{background:var(--primary-color);color:var(--text-primary-color,#fff);border-color:var(--primary-color)}.star{position:absolute;z-index:1;top:8px;left:8px;display:grid;place-items:center;border-radius:50%;width:28px;height:28px;background:rgba(12,22,29,.72);color:#ffd54f}.star ha-icon{--mdc-icon-size:18px}.collect-bar{display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:8px;margin-top:8px}.collect{display:flex;gap:6px;align-items:center}.confirm{display:grid;gap:8px;justify-items:center;text-align:center;max-width:560px;font-size:14px}.confirm div{display:flex;gap:8px}.confirm-yes{color:var(--error-color,#db4437)}.collect-status{font-size:13px;color:var(--secondary-text-color)}</style>'+
      '<ha-card><div class="header"><div><h2 class="title"></h2><div class="totals"></div></div><div class="tabs" role="tablist"><button class="photos" role="tab">Photos</button><button class="videos" role="tab">Videos</button></div></div><div class="toolbar"><label class="field camera-filter" hidden>Camera<select class="camera" aria-label="Filter by camera"></select></label><label class="field">Month<select class="month" aria-label="Filter by month"></select></label><label class="field">Date<select class="date" aria-label="Filter by date"></select></label><label class="field species-filter">Species<select class="species" aria-label="Filter by species"></select></label><button class="collection-toggle" aria-pressed="false"><ha-icon icon="mdi:star-outline"></ha-icon>Collection</button><button class="refresh" aria-label="Refresh gallery"><ha-icon icon="mdi:refresh"></ha-icon>Refresh</button></div><div class="status" role="status"></div><div class="grid"></div><div class="pager"><button class="prev"><ha-icon icon="mdi:chevron-left"></ha-icon>Previous</button><span class="page"></span><button class="next">Next<ha-icon icon="mdi:chevron-right"></ha-icon></button></div><div class="storage"></div><dialog aria-label="Bird media viewer"><button class="close" aria-label="Close viewer"><ha-icon icon="mdi:close"></ha-icon></button><div class="viewer-media"></div><div class="viewer"><button class="older" aria-label="Previous item"><ha-icon icon="mdi:chevron-left"></ha-icon></button><span class="detail"></span><button class="newer" aria-label="Next item"><ha-icon icon="mdi:chevron-right"></ha-icon></button></div><div class="collect-bar"><button class="collect"></button><div class="confirm" hidden><span class="confirm-text"></span><div><button class="confirm-yes">Remove and delete</button><button class="confirm-no">Keep in Collection</button></div></div><span class="collect-status" role="status"></span></div></dialog></ha-card>';
    this.q(".title").textContent=this.config.title||"Bird gallery";
    this.q(".tabs").hidden=this.config.media_type!=="both";
    this.q(".species-filter").hidden=this.config.show_species_filter===false;
    this.q(".storage").hidden=this.config.show_storage===false;
    this.q(".photos").onclick=()=>this.switchMode("photo");
    this.q(".videos").onclick=()=>this.switchMode("video");
    this.q(".camera").onchange=()=>{this.filters.camera=this.q(".camera").value;this.page=0;this.refresh();};
    this.q(".month").onchange=()=>{this.filters.month=this.q(".month").value;this.filters.date="";this.page=0;this.refresh();};
    this.q(".date").onchange=()=>{this.filters.date=this.q(".date").value;this.page=0;this.refresh();};
    this.q(".species").onchange=()=>{this.filters.species=this.q(".species").value;this.page=0;this.refresh();};
    this.q(".refresh").onclick=()=>this.refresh();
    this.q(".collection-toggle").hidden=!!this.config.collection_only;
    this.q(".collection-toggle").onclick=()=>{this.filters.collection=this.filters.collection?"":"only";this.page=0;this.refresh();};
    this.q(".confirm-no").onclick=()=>{this.q(".confirm").hidden=true;const button=this.q(".collect");button.hidden=false;button.disabled=false;};
    this.q(".prev").onclick=()=>{this.page--;this.refresh();};
    this.q(".next").onclick=()=>{this.page++;this.refresh();};
    this.q(".older").onclick=()=>this.open(this.active-1);
    this.q(".newer").onclick=()=>this.open(this.active+1);
    const dialog=this.q("dialog");
    this.q(".close").onclick=()=>this.closeViewer();
    dialog.addEventListener("click",event=>{if(event.target===dialog)this.closeViewer();});
    dialog.addEventListener("cancel",event=>{event.preventDefault();this.closeViewer();});
    this.fillOptions(".month",[],"All months","","month");
    this.fillOptions(".date",[],"All dates","","date");
    this.fillOptions(".species",[],"All species","","species");
  }
  updateTotals(){
    const attrs=this.attrs||{};
    if(!this.q(".totals"))return;
    this.q(".totals").textContent=this.config.collection_only
      ?number(attrs.collection_photos)+(attrs.collection_photos===1?" photo · ":" photos · ")+number(attrs.collection_videos)+(attrs.collection_videos===1?" video":" videos")+" in your Collection"
      :number((attrs.photos_on_disk??attrs.total_photos)+(attrs.collection_photos||0))+" photos · "+number((attrs.video_count||0)+(attrs.collection_videos||0))+" videos";
    this.q(".storage").textContent="Stored media: "+gb(attrs.photo_bytes)+" photos · "+gb(attrs.video_bytes)+" videos"+(attrs.collection_bytes?" · Collection: "+gb(attrs.collection_bytes):"")+((attrs.pending_photo_visits||attrs.pending_video_visits)?" · Import queue: "+number(attrs.pending_photo_visits)+" photo visits, "+number(attrs.pending_video_visits)+" video visits":"");
    this.q(".photos").setAttribute("aria-selected",String(this.mode==="photo"));
    this.q(".videos").setAttribute("aria-selected",String(this.mode==="video"));
  }
  fillOptions(target,values,label,selected,kind){
    const select=this.q(target);select.replaceChildren();
    const all=node("option",null,label);all.value="";select.append(all);
    if(selected&&!values.includes(selected))values=[selected,...values];
    for(const value of values){
      let label=value;
      if(kind==="month")label=new Date(value+"-01T12:00:00").toLocaleDateString(undefined,{month:"long",year:"numeric"});
      if(kind==="date")label=dateLabel(value);
      const option=node("option",null,label);option.value=value;select.append(option);
    }
    select.value=selected;
  }
  switchMode(mode){if(this.mode===mode)return;this.mode=mode;this.page=0;this.refresh();}
  async resolve(id){return (await this._hass.callWS({type:"media_source/resolve_media",media_content_id:id})).url;}
  async refresh(){
    if(!this._hass||!this.config)return false;
    this.stale=false;
    const generation=++this.generation;
    this.updateTotals();
    this.q(".status").textContent="Loading gallery…";
    try{
      const toggle=this.q(".collection-toggle");toggle.setAttribute("aria-pressed",String(!!this.filters.collection));
      toggle.querySelector("ha-icon").setAttribute("icon",this.filters.collection?"mdi:star":"mdi:star-outline");
      const result=await this._hass.callWS({type:"birdfy_archive/media_index",kind:this.mode,...this.filters,motion:this.config.show_motion!==false,animals:this.config.show_animals!==false,offset:this.page*this.pageSize,limit:this.pageSize});
      if(generation!==this.generation)return false;
      this.total=result.total;
      const lastPage=Math.max(0,Math.ceil(this.total/this.pageSize)-1);
      if(this.page>lastPage){this.page=lastPage;return this.refresh();}
      this.items=result.items;
      this.fillOptions(".month",result.months,"All months",this.filters.month,"month");
      this.fillOptions(".date",result.dates,"All dates",this.filters.date,"date");
      this.fillOptions(".species",result.species,"All species",this.filters.species,"species");
      this.cameras=result.cameras||[];
      const cameraSelect=this.q(".camera"),all=node("option",null,"All cameras");all.value="";cameraSelect.replaceChildren(all);
      for(const camera of this.cameras){const option=node("option",null,camera.name);option.value=camera.id;cameraSelect.append(option);}
      cameraSelect.value=this.cameras.some(camera=>camera.id===this.filters.camera)?this.filters.camera:"";
      this.q(".camera-filter").hidden=this.cameras.length<2&&!this.filters.camera;
      const start=this.page*this.pageSize;
      this.q(".status").textContent=this.total?"Showing "+number(start+1)+"–"+number(start+this.items.length)+" of "+number(this.total)+" "+(this.mode==="video"?"videos":"photos"):(this.filters.collection&&!this.filters.month&&!this.filters.date&&!this.filters.species&&!this.filters.camera?"No "+(this.mode==="video"?"videos":"photos")+" in your Collection yet. Open one and select Save to Collection.":"No matching "+(this.mode==="video"?"videos":"photos")+".");
      this.render();
      return true;
    }catch(error){
      if(generation===this.generation){
        this.items=[];this.total=0;this.render();
        this.q(".status").textContent="Archive storage unavailable or no media found. Refresh to try again.";
      }
      return false;
    }
  }
  render(){
    const grid=this.q(".grid");grid.replaceChildren();
    const start=this.page*this.pageSize,mode=this.mode;
    this.items.forEach((item,index)=>{
      const button=node("button","tile");button.title=item.species+" · "+item.date+" "+item.time;
      const thumb=node("div","thumb"),image=node("img");image.alt=item.species;image.loading="lazy";
      if(mode==="video"){
        const play=node("span","play"),icon=node("ha-icon");icon.setAttribute("icon","mdi:play");play.append(icon);thumb.append(play);
        if(item.poster_media_content_id)this.resolve(item.poster_media_content_id).then(url=>{if(thumb.isConnected){image.src=url;thumb.prepend(image);}}).catch(()=>{});
      }else{
        thumb.append(image);
        this.resolve(item.media_content_id).then(url=>{if(image.isConnected)image.src=url;}).catch(()=>{image.alt="Photo unavailable";});
      }
      if(item.collected){const star=node("span","star"),icon=node("ha-icon");icon.setAttribute("icon","mdi:star");star.title="In your Collection";star.append(icon);thumb.append(star);}
      const caption=node("div","caption");caption.append(node("strong",null,item.species),node("span",null,(this.filters.date?"":dateLabel(item.date)+" · ")+item.time+((this.cameras?.length>1&&!this.filters.camera&&item.camera)?" · "+item.camera:"")));
      button.append(thumb,caption);button.onclick=()=>this.open(start+index);grid.append(button);
    });
    const pages=Math.max(1,Math.ceil(this.total/this.pageSize));
    this.q(".page").textContent=(this.page+1)+" of "+pages;
    this.q(".prev").disabled=this.page===0;this.q(".next").disabled=this.page+1>=pages;
  }
  stopViewerRequest(){
    const request=this.viewerRequest;
    this.viewerRequest=null;
    const video=this.q(".viewer-media video");
    if(video){
      this.videoVolume=video.volume;
      this.videoMuted=video.muted;
      video.pause();
      video.removeAttribute("src");
      video.load();
    }
    if(request){
      request.abort.abort();
      if(request.url)URL.revokeObjectURL(request.url);
    }
    this.q(".viewer-media")?.replaceChildren();
  }
  closeViewer(){
    this.stopViewerRequest();
    const dialog=this.q("dialog");
    if(dialog?.open)dialog.close();
    this.viewSerial=(this.viewSerial||0)+1;
    if(this.stale&&this.isConnected){this.stale=false;this.refresh();}
  }
  async loadVideo(url,load,progress){
    const response=await fetch(url,{signal:load.abort.signal});
    if(!response.ok||!response.body)throw new Error("HTTP "+response.status);
    const size=Number(response.headers.get("content-length"))||0,reader=response.body.getReader(),parts=[];let received=0;
    const maxBytes=128*1024*1024;
    try{
      if(size>maxBytes)throw new Error("Video exceeds buffered playback limit. Select Streaming in card settings.");
      for(;;){
        const {done,value}=await reader.read();if(done)break;
        received+=value.length;
        if(received>maxBytes)throw new Error("Video exceeds buffered playback limit. Select Streaming in card settings.");
        parts.push(value);
        progress(size?Math.min(99,Math.round(received*100/size))+"%":(received/1048576).toFixed(1)+" MB");
      }
      if(load.abort.signal.aborted)throw new DOMException("Video request cancelled","AbortError");
      load.url=URL.createObjectURL(new Blob(parts,{type:response.headers.get("content-type")||"video/mp4"}));
      return load.url;
    }finally{
      await reader.cancel().catch(()=>{});
      reader.releaseLock();
    }
  }
  showCollect(item,status=""){
    const button=this.q(".collect");
    button.hidden=false;button.disabled=false;this.q(".confirm").hidden=true;
    button.replaceChildren();
    const icon=node("ha-icon");icon.setAttribute("icon",item.collected?"mdi:star-off-outline":"mdi:star-outline");
    button.append(icon,document.createTextNode(item.collected?"Remove from Collection":"Save to Collection"));
    button.onclick=()=>this.collect(item,false);
    this.q(".confirm-yes").onclick=null;
    this.q(".collect-status").textContent=status;
  }
  async collect(item,confirm){
    const button=this.q(".collect"),status=this.q(".collect-status"),mode=this.mode,save=!item.collected;
    const view=this.viewSerial;
    // Only act on the viewer if it still shows this same file.
    const still=()=>this.viewSerial===view&&this.q("dialog")?.open&&this.items[this.active-this.page*this.pageSize]===item;
    button.disabled=true;this.q(".confirm").hidden=true;status.textContent=save?"Saving…":"Removing…";
    try{
      const result=await this._hass.callWS({type:"birdfy_archive/collection",kind:mode,media_content_id:item.media_content_id,save,confirm});
      if(!still()){
        if(result.deleted||(this.filters.collection&&!result.collected&&!result.confirm)){if(this.q("dialog")?.open)this.stale=true;else this.refresh();}
        else if(!result.confirm&&this.items.includes(item)){item.collected=result.collected;if(result.media_content_id)item.media_content_id=result.media_content_id;this.render();}
        return;
      }
      if(result.confirm){
        this.q(".confirm-yes").onclick=()=>{if(still())this.collect(item,true);};
        const noun=mode==="video"?"video":"photo";
        this.q(".confirm-text").textContent=(result.confirm==="age"
          ?"This "+noun+" is older than your "+result.days+" day limit, so it will be permanently deleted."
          :"Your "+noun+"s are over their "+Number(result.limit_gib).toLocaleString()+" GB limit and this is one of the oldest, so it will be permanently deleted.")+" Remove it from the Collection?";
        button.hidden=true;this.q(".confirm").hidden=false;status.textContent="";
        return;
      }
      if(result.deleted||(this.filters.collection&&!result.collected)){
        this.stale=true;this.closeViewer();
        return;
      }
      item.collected=result.collected;item.media_content_id=result.media_content_id;
      this.showCollect(item,result.collected?"Saved to your Collection.":result.pending_clock?"Removed from your Collection. It will be deleted once the time has been checked against Birdfy.":"Removed from your Collection.");
      this.render();
    }catch(error){
      if(!still())return;
      button.hidden=false;button.disabled=false;
      status.textContent={storage_unavailable:"The archive storage is unavailable. Nothing changed.",unauthorized:"Only an administrator can delete saved media. Nothing changed.",already_exists:"A file with that name is already there. Nothing changed.",move_in_progress:"Saved files are being moved to a new location. Try again when it’s done.",not_found:"That file is no longer there."}[error?.code]||"That didn't work. Nothing changed.";
    }
  }
  async open(index){
    if(index<0||index>=this.total)return;
    this.stopViewerRequest();
    const request={abort:new AbortController(),url:""};
    this.viewerRequest=request;
    const current=()=>this.viewerRequest===request&&!request.abort.signal.aborted;
    const targetPage=Math.floor(index/this.pageSize);
    if(targetPage!==this.page){
      this.page=targetPage;
      if(!await this.refresh()||!current())return;
    }
    const item=this.items[index-this.page*this.pageSize];if(!item)return;
    this.active=index;
    this.viewSerial=(this.viewSerial||0)+1;
    const dialog=this.q("dialog"),container=this.q(".viewer-media"),mode=this.mode;
    const media=node(mode==="video"?"video":"img"),loading=mode==="video"?node("p","loading","Loading video…"):null;
    container.replaceChildren(...(loading?[loading]:[media]));
    if(mode==="video"){media.controls=true;media.playsInline=true;media.preload="auto";media.muted=this.videoMuted;media.volume=this.videoVolume;}
    else media.alt=item.species;
    this.q(".detail").textContent=item.species+" · "+dateLabel(item.date)+" · "+item.time+" · "+(index+1)+" / "+this.total;
    this.q(".older").disabled=index===0;this.q(".newer").disabled=index===this.total-1;
    this.showCollect(item);
    if(!dialog.open)dialog.showModal();
    try{
      const url=await this.resolve(item.media_content_id);
      if(!current()||!dialog.open)return;
      if(mode!=="video"){media.src=url;return;}
      const source=this.config.video_playback==="streaming"?url:await this.loadVideo(url,request,text=>{if(current())loading.textContent="Loading video… "+text;});
      if(!current()||!dialog.open)return;
      media.src=source;container.replaceChildren(media);
      try{await media.play();}
      catch(error){if(current()&&error.name==="NotAllowedError"&&!media.muted){media.muted=true;await media.play().catch(()=>{});}}
    }catch(error){if(current()&&dialog.open){this.stopViewerRequest();container.replaceChildren(node("p","empty",error.message?.startsWith("Video exceeds")?error.message:"Media could not be opened. Close the viewer and try again."));}}
  }
}

class BirdfyLatestVisitor extends HTMLElement {
  static getConfigElement(){const editor=document.createElement("birdfy-archive-card-editor");editor.kind="latest";return editor;}
  static getStubConfig(hass){return {entity:photoEntity(hass),title:"Latest visitor",show_battery:true,image_size:"medium"};}
  constructor(){super();this.attachShadow({mode:"open"});}
  setConfig(config){this.config={...BirdfyLatestVisitor.getStubConfig(this._hass),...config};this.key="";this.render();}
  set hass(hass){this._hass=hass;this.render();}
  getCardSize(){return ({small:3,medium:4,large:6}[this.config?.image_size]||4);}
  getGridOptions(){return {columns:"full",rows:"auto",min_columns:6};}
  render(){
    if(!this.config||!this._hass||this.shadowRoot.querySelector("dialog")?.open)return;
    const id=this.config.entity||photoEntity(this._hass),state=this._hass.states[id];
    const prefix=id.replace(/^image\./,"").replace(/_last_visit_photo$/,"");
    const visitor=this._hass.states["sensor."+prefix+"_last_visitor"]?.state;
    const battery=this._hass.states["sensor."+prefix+"_battery"]?.state;
    const charging=this._hass.states["binary_sensor."+prefix+"_charging"]?.state==="on";
    const picture=state?.attributes?.entity_picture;
    const name=visitor&&!["unknown","unavailable","bird"].includes(visitor)?visitor:(state?.attributes?.species_en||"Species not identified");
    const when=state?.state&&!["unknown","unavailable"].includes(state.state)?new Date(state.state).toLocaleString(undefined,{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"}):"";
    const key=JSON.stringify([picture,name,when,battery,charging,this.config]);if(key===this.key)return;this.key=key;
    const width="100%";
    const maxWidth={small:"240px",medium:"340px",large:"none"}[this.config.image_size]||"340px";
    this.shadowRoot.innerHTML='<style>'+baseStyle+
      ':host{max-width:'+maxWidth+';width:100%;justify-self:start} .image-button{display:block;position:relative;width:'+width+';max-width:'+maxWidth+';margin:0 auto;padding:0;border:0;overflow:hidden;border-radius:12px;background:var(--secondary-background-color)}.image{width:100%;aspect-ratio:16/10;object-fit:cover;display:block;border-radius:12px}.expand{position:absolute;bottom:10px;right:10px;background:#111b;color:white;border-radius:8px;padding:7px;display:grid;place-items:center}.name{font-size:19px;font-weight:650;margin-top:12px}.battery{display:flex;align-items:center;gap:6px;margin-top:10px;font-size:13px;color:var(--secondary-text-color)}.battery ha-icon{color:var(--success-color,#68af88)}dialog{border:1px solid var(--divider-color);border-radius:16px;padding:12px;background:var(--card-background-color);color:var(--primary-text-color);max-width:96vw;max-height:94vh;box-sizing:border-box;overflow:visible;position:fixed;margin:auto}dialog::backdrop{background:#000d}.full-image{display:block;max-width:92vw;max-height:80vh;object-fit:contain;border-radius:6px}.detail{text-align:center;padding:10px 4px 0;font-size:14px}.close{position:absolute;right:20px;top:20px;color:#fff;background:#111c;border-color:#ffffff55;display:grid;place-items:center;padding:8px}</style>'+
      '<ha-card><div class="header"><h2>'+escapeHtml(this.config.title||"Latest visitor")+'</h2></div>'+
      (picture?'<button class="image-button" aria-label="Open full-size latest visitor photo"><img class="image" alt="Latest feeder visitor"><span class="expand"><ha-icon icon="mdi:fullscreen"></ha-icon></span></button>':'<div class="empty">Waiting for a feeder photo.</div>')+
      '<div class="name">'+escapeHtml(name)+'</div><div class="muted">'+escapeHtml(when)+'</div>'+
      (this.config.show_battery!==false&&battery&&!["unknown","unavailable"].includes(battery)?'<div class="battery"><ha-icon icon="'+(charging?"mdi:battery-charging":"mdi:battery")+'"></ha-icon>Battery '+escapeHtml(battery)+'%'+(charging?" · Charging":"")+'</div>':'')+
      '<dialog aria-label="Full-size latest visitor"><button class="close" aria-label="Close photo"><ha-icon icon="mdi:close"></ha-icon></button><img class="full-image" alt="Latest feeder visitor"><div class="detail">'+escapeHtml(name)+(when?" · "+escapeHtml(when):"")+'</div></dialog></ha-card>';
    if(picture){
      const q=s=>this.shadowRoot.querySelector(s);
      q(".image").src=picture;
      const dialog=q("dialog");
      q(".image-button").onclick=()=>{q(".full-image").src=picture;dialog.showModal();};
      q(".close").onclick=()=>dialog.close();
      dialog.addEventListener("click",event=>{if(event.target===dialog)dialog.close();});
      dialog.addEventListener("close",()=>{q(".full-image").removeAttribute("src");this.render();});
    }
  }
}

const LIFE_SORTS=[["newest","Newest species"],["first","In order seen"],["recent","Recently seen"],["count","Most visits"],["name","Name"]];

class BirdfyArchiveLifeList extends HTMLElement {
  static getConfigElement(){const editor=document.createElement("birdfy-archive-card-editor");editor.kind="life";return editor;}
  static getStubConfig(hass){return {entity:archiveEntity(hass),title:"Species life list",sort:"newest",rows:0,show_dates:true};}
  constructor(){super();this.attachShadow({mode:"open"});this._serial=0;}
  setConfig(config){
    const previous=this.config;
    this.config={...BirdfyArchiveLifeList.getStubConfig(this._hass),...config};
    this.sort=LIFE_SORTS.some(([value])=>value===this.config.sort)?this.config.sort:"newest";
    this._expanded=false;
    if(!previous||previous.entity!==this.config.entity||(previous.camera||"")!==(this.config.camera||"")){
      // Another archive or camera: forget the list shown, and ask again.
      this.camera=this.config.camera||"";this._result=null;this._error=false;this._key=null;this._retryAt=0;
    }
    this.render();this.fetch();
  }
  set hass(hass){
    this._hass=hass;
    const attrs=hass.states[this.config?.entity]?.attributes;
    const cameras=JSON.stringify(attrs?.cameras&&Object.entries(attrs.cameras).map(([id,camera])=>[id,camera.name]));
    if(cameras!==this._cameras){this._cameras=cameras;this.render();}
    this.fetch();
  }
  // The camera to show: the one picked, if it's still there and there's more than one.
  effectiveCamera(){
    const cameras=this._hass?.states[this.config.entity]?.attributes?.cameras;
    if(!cameras)return this.camera;
    return Object.keys(cameras).length>1&&cameras[this.camera]?this.camera:"";
  }
  getCardSize(){return 6;}
  getGridOptions(){return {columns:12,rows:"auto",min_columns:4};}
  // Asks again only when the camera or the archive's figures change.
  fetch(){
    if(!this._hass||!this.config)return;
    const attrs=this._hass.states[this.config.entity]?.attributes;
    const camera=this.effectiveCamera();
    // A later identification changes the species counts, not the number of visits.
    const key=JSON.stringify([camera,attrs?.total_visits,attrs?.all_time?.species,attrs?.source_connected]);
    if(key===this._key||(this._retryAt&&Date.now()<this._retryAt&&key===this._failedKey))return;
    this._key=key;
    const serial=++this._serial;
    this._hass.callWS({type:"birdfy_archive/life_list",camera}).then(result=>{
      if(serial!==this._serial)return;this._result=result;this._error=false;this._retryAt=0;this.render();
    },()=>{
      if(serial!==this._serial)return;
      // Try again on a later update, at most every 30 seconds.
      this._error=true;this._result=null;this._key=null;this._failedKey=key;this._retryAt=Date.now()+30000;this.render();
    });
  }
  render(){
    if(!this.config)return;
    const attrs=this._hass?.states[this.config.entity]?.attributes;
    const cameraList=Object.entries(attrs?.cameras||{}).sort((a,b)=>String(a[1].name).localeCompare(String(b[1].name)));
    const shownCamera=this.effectiveCamera();
    const cameraName=shownCamera&&cameraList.length>1?attrs.cameras[shownCamera]?.name:"";
    const entries=(this._result?.species||[]).map((entry,index)=>({...entry,number:index+1,last:Date.parse(entry.last_seen)}));
    const order={newest:(a,b)=>b.number-a.number,first:(a,b)=>a.number-b.number,recent:(a,b)=>b.last-a.last||a.number-b.number,
      count:(a,b)=>b.visits-a.visits||a.number-b.number,name:(a,b)=>String(a.species).localeCompare(String(b.species))}[this.sort];
    entries.sort(order);
    const limited=limitList(entries,this.config.rows,this._expanded);
    const numbered=this.sort==="first";
    const day=iso=>new Date(iso).toLocaleDateString(undefined,{year:"numeric",month:"short",day:"numeric"});
    const rows=limited.shown.map(entry=>'<div class="row">'+(numbered?'<span class="number">'+number(entry.number)+'</span>':'')+
      '<div class="main"><div class="name">'+escapeHtml(entry.species)+'</div>'+
      (this.config.show_dates!==false?'<div class="muted">First seen '+escapeHtml(day(entry.first_seen))+' · Last seen '+escapeHtml(day(entry.last_seen))+'</div>':'')+
      '</div><span class="visits">'+(entry.visits===1?"1 visit":number(entry.visits)+" visits")+'</span></div>').join("");
    const count=entries.length;
    const subtitle=this._result?(count===1?"1 species":number(count)+" species")+(cameraName?" · "+cameraName:""):"";
    const cameraPicker=cameraList.length>1?'<select class="camera" aria-label="Camera"><option value="">All cameras</option>'+cameraList.map(([id,camera])=>'<option value="'+escapeHtml(id)+'">'+escapeHtml(camera.name)+'</option>').join("")+'</select>':"";
    const body=this._result?(rows?'<div class="list">'+rows+'</div>'+limited.more:'<div class="empty">No species recorded yet.</div>')+
      (this._result.earliest_saved_visit?'<div class="footer muted">History since '+escapeHtml(dateLabel(this._result.earliest_saved_visit))+'</div>':''):
      '<div class="empty">'+(this._error?"Couldn’t load the life list.":"Loading…")+'</div>';
    this.shadowRoot.innerHTML='<style>'+baseStyle+
      '.pickers{display:flex;gap:8px;flex-wrap:wrap}.row{display:flex;align-items:center;gap:12px;padding:9px 0;border-bottom:1px solid var(--divider-color)}.row:last-child{border-bottom:0}.row .muted{font-size:12px}'+
      '.number{flex:none;min-width:28px;height:28px;padding:0 4px;box-sizing:border-box;border-radius:14px;display:grid;place-items:center;font-size:12px;font-weight:600;color:var(--primary-color);background:color-mix(in srgb,var(--primary-color) 12%,transparent)}'+
      '.main{flex:1;min-width:0}.name{font-size:14px;font-weight:500;overflow-wrap:anywhere}.visits{flex:none;font-size:13px;color:var(--secondary-text-color)}.footer{margin-top:12px}</style>'+
      '<ha-card><div class="header"><div><h2>'+escapeHtml(this.config.title||"Species life list")+'</h2><div class="muted">'+escapeHtml(subtitle)+'</div></div><div class="pickers">'+cameraPicker+
      '<select class="sort" aria-label="Sort">'+LIFE_SORTS.map(([value,label])=>'<option value="'+value+'">'+label+'</option>').join("")+'</select></div></div>'+body+'</ha-card>';
    const sort=this.shadowRoot.querySelector("select.sort");
    sort.value=this.sort;
    sort.onchange=()=>{this.sort=sort.value;this._expanded=false;this.render();};
    const camera=this.shadowRoot.querySelector("select.camera");
    if(camera){camera.value=shownCamera;camera.onchange=()=>{this.camera=camera.value;this._expanded=false;this._result=null;this._error=false;this._retryAt=0;this.fetch();this.render();};}
    const more=this.shadowRoot.querySelector("button.more");
    if(more)more.onclick=()=>{this._expanded=!this._expanded;this.render();this.shadowRoot.querySelector("button.more")?.focus();};
  }
}

class BirdfyArchiveCardEditor extends HTMLElement {
  constructor(){super();this.attachShadow({mode:"open"});}
  setConfig(config){this.config={...config};this.render();}
  set hass(hass){const first=!this._hass;this._hass=hass;if(first||!this.shadowRoot.querySelector("form"))this.render();}
  render(){
    if(!this.config)return;
    const type=this.kind||"gallery";
    const isLatest=type==="latest";
    const defaults=isLatest?BirdfyLatestVisitor.getStubConfig(this._hass):type==="recap"?BirdfyArchiveRecap.getStubConfig(this._hass):type==="life"?BirdfyArchiveLifeList.getStubConfig(this._hass):BirdfyArchiveMediaCard.getStubConfig(this._hass);
    const values={...defaults,...this.config};
    if(type==="gallery"&&this.config.rows_per_page===undefined)values.rows_per_page=Math.max(1,Math.min(8,Math.round((Number(this.config.page_size)||12)/6)));
    const choices=Object.keys(this._hass?.states||{}).filter(id=>isLatest?id.startsWith("image."):!!this._hass.states[id].attributes?.current_month);
    if(values.entity&&!choices.includes(values.entity))choices.unshift(values.entity);
    const options=choices.map(id=>'<option value="'+escapeHtml(id)+'">'+escapeHtml(this._hass?.states[id]?.attributes?.friendly_name||id)+'</option>').join("");
    const select=(name,label,options)=>'<label>'+label+'<select name="'+name+'">'+options.map(([value,text])=>'<option value="'+value+'">'+text+'</option>').join("")+'</select></label>';
    const cameraChoices=Object.entries(this._hass?.states[values.entity]?.attributes?.cameras||{}).sort((a,b)=>String(a[1].name).localeCompare(String(b[1].name))).map(([id,camera])=>[escapeHtml(id),escapeHtml(camera.name)]);
    const cameraField=!isLatest&&cameraChoices.length>1?select("camera","Camera",[["","All cameras"],...cameraChoices]):"";
    const checkbox=(name,label)=>'<label class="check"><input type="checkbox" name="'+name+'">'+label+'</label>';
    this.shadowRoot.innerHTML='<style>:host{display:block}form{display:grid;gap:14px;padding:8px 0}label{display:grid;gap:6px;font-size:14px;color:var(--primary-text-color)}input,select{font:inherit;color:var(--primary-text-color);background:var(--secondary-background-color);border:1px solid var(--divider-color);border-radius:8px;padding:10px;box-sizing:border-box;width:100%}.check{display:flex;align-items:center;gap:10px}.check input{width:20px;height:20px;accent-color:var(--primary-color)}.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;align-items:start}.pair label{min-width:0}.hint{font-size:12px;color:var(--secondary-text-color)}</style><form><label>Card title<input name="title" type="text"></label><label>'+ (isLatest?"Feeder photo":"Archive")+'<select name="entity">'+options+'</select></label>'+
      cameraField+(isLatest?select("image_size","Card size",[["small","Small"],["medium","Medium"],["large","Large"]])+checkbox("show_battery","Show feeder battery"):type==="recap"?'<div class="pair">'+select("stats_layout","Statistics layout",[["1x4","1 column × 4 rows"],["2x2","2 columns × 2 rows"],["4x1","4 columns × 1 row"]])+'<label>Species to show<input name="rows" type="number" min="0" max="100" step="1" inputmode="numeric"><span class="hint">0 shows all</span></label></div>'+select("period","Default recap period",[["today","Today"],["yesterday","Yesterday"],["this_week","This week"],["current_month","This month"],["previous_month","Last month"],["all_time","All archived history"],["cloud_species","Birdfy species collection"]])+checkbox("show_today","Show today’s visits")+checkbox("show_hours","Show visits by time of day")+checkbox("show_species","Show species chart")+checkbox("show_new_species","Highlight new species"):type==="life"?
      '<div class="pair">'+select("sort","Sort order",LIFE_SORTS)+'<label>Species to show<input name="rows" type="number" min="0" max="100" step="1" inputmode="numeric"><span class="hint">0 shows all</span></label></div>'+checkbox("show_dates","Show first and last sightings"):
      select("media_type","Show",[["both","Photos and videos"],["photo","Photos only"],["video","Videos only"]])+select("video_playback","Video playback",[["buffered","Download fully before playing (recommended for slow connections)"],["streaming","Streaming (start playing immediately)"]])+select("thumbnail_size","Thumbnail size",[["small","Small"],["medium","Medium"],["large","Large"]])+select("rows_per_page","Rows per page",[[1,"1 row"],[2,"2 rows"],[3,"3 rows"],[4,"4 rows"],[6,"6 rows"],[8,"8 rows"]])+checkbox("collection_only","Show only my Collection")+checkbox("show_species_filter","Show species filter")+checkbox("show_motion","Show motion events")+checkbox("show_animals","Show animal visits")+checkbox("show_storage","Show storage usage"))+'</form>';
    for(const input of this.shadowRoot.querySelectorAll("input,select")){
      if(input.type==="checkbox")input.checked=input.name==="collection_only"?values[input.name]===true:values[input.name]!==false;
      else input.value=String(values[input.name]??"");
      input.onchange=()=>{
        const value=input.type==="checkbox"?input.checked:input.name==="rows_per_page"?Number(input.value):
          input.name==="rows"?Math.max(0,Math.min(100,Math.floor(Number(input.value)||0))):input.value;
        if(input.name==="rows")input.value=String(value);
        this.config={...this.config,[input.name]:value};
        this.dispatchEvent(new CustomEvent("config-changed",{detail:{config:this.config},bubbles:true,composed:true}));
      };
    }
  }
}

const cards=[
  ["birdfy-archive-recap",BirdfyArchiveRecap,"Birdfy Monthly Recap","Visit totals, today’s activity and an interactive species breakdown."],
  ["birdfy-archive-life-list",BirdfyArchiveLifeList,"Birdfy Life List","Every species seen, with its visits and first and last sighting."],
  ["birdfy-archive-media-card",BirdfyArchiveMediaCard,"Birdfy Media Gallery","Browse archived photos and videos by date and species."],
  ["birdfy-archive-latest",BirdfyLatestVisitor,"Birdfy Latest Visitor","Latest feeder photo, species, visit time and battery."],
];
window.customCards=window.customCards||[];
for(const [tag,component,name,description] of cards){
  if(!customElements.get(tag))customElements.define(tag,component);
  if(!window.customCards.some(card=>card.type===tag))window.customCards.push({type:tag,name,description,preview:true});
}
if(!customElements.get("birdfy-archive-card-editor"))customElements.define("birdfy-archive-card-editor",BirdfyArchiveCardEditor);
if(!customElements.get("birdfy-archive-gallery")){
  class LegacyGallery extends BirdfyArchiveMediaCard {
    setConfig(config){super.setConfig({media_type:"photo",...config});}
  }
  customElements.define("birdfy-archive-gallery",LegacyGallery);
}

