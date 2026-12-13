"use strict";
const $=id=>document.getElementById(id);
const text=(id,value)=>{const el=$(id);if(el.textContent!==String(value))el.textContent=value};
const fixed=(n,d=0)=>Number.isFinite(n)?n.toFixed(d).replace(".",","):"—";
const fmt=(n,d,unit)=>Number.isFinite(n)?fixed(n,d)+(unit?" "+unit:""):"—";
const signed=(n,d,unit)=>(n>0?"+":"")+fmt(n,d,unit);
const mv=n=>fmt(n,0,"мВ");
const groupV=n=>Number.isFinite(n)?fmt(n/1000,3,"В"):"—";
const delta=n=>signed(n,Number.isInteger(n)?0:1,"мВ");
const temp=n=>fmt(n,1,"°C");
const pad=n=>String(n).padStart(2,"0");
const duration=n=>Number.isFinite(n)?[Math.floor(n/3600),Math.floor(n/60)%60,Math.floor(n)%60].map(pad).join(":"):"—";
const hex=n=>Number.isFinite(n)?"0x"+n.toString(16).toUpperCase().padStart(4,"0"):"—";
const median=values=>{const a=[...values].sort((a,b)=>a-b),mid=a.length>>1;return a.length%2?a[mid]:(a[mid-1]+a[mid])/2};
const node=(tag,value,cls)=>{const e=document.createElement(tag);if(value!=null)e.textContent=value;if(cls)e.className=cls;return e};
const facts=(id,items)=>$(id).replaceChildren(...items.map(([name,value,cls])=>{
  const e=node("div");e.append(node("small",name),node("strong",value??"—",cls));return e;
}));
const bit=(n,i)=>Boolean((n>>>i)&1);
const temperatures=s=>(s?.[1][6]??[]).filter(Number.isFinite);
const snapshot=JSON.parse($("snapshot").textContent);
let state={},points=[],trend=[],sequence=0,selected=0,page="overview",pending=false,lastEvents="",hover=null;
const bars=[];
function show(tab){
  page=tab;
  for(const button of document.querySelectorAll("[data-tab]")){
    $(button.dataset.tab).hidden=button.dataset.tab!==page;
    button.setAttribute("aria-pressed",button.dataset.tab===page);
  }
  render();
  window.scrollTo({top:0,behavior:"instant"});
}
for(const btn of document.querySelectorAll("[data-tab],[data-open]"))btn.onclick=()=>show(btn.dataset.tab||btn.dataset.open);
$("connection").onclick=()=>$("modal").showModal();
$("close").onclick=()=>$("modal").close();
try{
  const saved=localStorage.getItem("jbd.target");
  if(["80","90","100"].includes(saved))$("target").value=saved;
}catch{}
$("target").onchange=()=>{
  try{localStorage.setItem("jbd.target",$("target").value)}catch{}
  render();
};
function selectGroup(i){
  selected=i;$("metric").value="cell";hover=null;
  if(page!=="overview")show("overview");else render();
}
function renderBars(s,d,stats){
  const cells=s?.[2]??[],n=cells.length||13;
  if(selected>=n)selected=0;
  if(bars.length!==n){
    bars.length=0;$("bars").replaceChildren();
    $("bars").style.gridTemplateColumns="repeat("+n+",minmax("+(n>14?"38px":"18px")+",1fr))";
    for(let i=0;i<n;i++){
      const b=node("button",null,"col"),v=node("b"),track=node("span",null,"track"),fill=node("span",null,"fill");
      b.onclick=()=>selectGroup(i);
      track.append(fill);b.append(v,track,node("span",pad(i+1),"num"));
      $("bars").append(b);bars.push({b,v,fill});
    }
  }
  const low=Math.min(...cells),high=Math.max(...cells),mid=median(cells),padMv=Math.max(3,Math.ceil((high-low)*.22));
  const active=[];
  bars.forEach(({b,v,fill},i)=>{
    const value=cells[i],bal=bit(d.balance,i);
    if(bal)active.push(i+1);
    b.disabled=!s;
    b.className="col"+(s&&low!==high&&value===low?" lo":s&&low!==high&&value===high?" hi":"")+(bal?" bal":"");
    b.setAttribute("aria-pressed",String(i===selected&&!!s));
    b.title="Группа №"+(i+1)+" · "+groupV(value)+(bal?" · балансировка":"");
    b.setAttribute("aria-label",b.title);
    v.textContent=value??"—";
    fill.style.height=s?100*(value-low+padMv)/(high-low+2*padMv)+"%":"0";
  });
  text("spread","Разброс "+mv(s?.[3]));
  text("median","Медиана "+fmt(mid,Number.isInteger(mid)?0:1,"мВ"));
  const focus=$("groupFocus");
  if(!s){focus.textContent="Ожидаю показания групп";return}
  const group=stats.groups?.[selected];
  const row=node("div",null,"readout");
  row.append(node("strong","№"+(selected+1)+" · "+groupV(cells[selected])),
             node("span",delta(cells[selected]-mid)+" к медиане"),
             node("span","Время баланса "+duration(group?.balanced)));
  const note=active.length?"Сейчас балансируются группы "+active.join(", "):"Сейчас балансировка выключена";
  focus.replaceChildren(row,node("small",note));
}
function renderCharge(s,d,stat){
  const c=state.charge, [v,a,soc,mos,mask]=s?.[1]??[];
  const target=Number($("target").value);
  let forecast="Прогноз появится при зарядке";
  if(!s)forecast="Нет текущего замера";
  else if(mask||!(mos&1))forecast="Прогноз приостановлен. Проверь состояние BMS.";
  else if(soc===100&&a>0)forecast="BMS показывает 100%. Ток заряда ещё есть.";
  else if(soc>=target)forecast="По BMS достигнуто "+target+"%";
  else if(c?.status==="charging"){
    const min=c.eta?.[target];
    forecast=min?"До "+target+"% ≈ "+(min>=60?Math.floor(min/60)+" ч ":"")+min%60+" мин":
             c.average==null?"Собираю данные за 20 секунд…":"Данных для расчёта недостаточно";
  }else if(c?.status==="paused")forecast="Ток заряда на паузе";
  text("forecast",forecast);
  facts("charge",[
    [c?.status==="ended"?"Прошлый заряд":"Время заряда",duration(c?.seconds)],
    ["Принято заряда",fmt(c?.ah,3,"А·ч")],["Энергия на входе",fmt(c?.wh,2,"Вт·ч")],
    ["Средний ток до 60 с",fmt(s?c?.average:null,2,"А")],
    ["Пиковый ток",fmt(c?.peak_a,2,"А")],["Пиковая мощность",fmt(c?.peak_w,1,"Вт")],
    ["В начале сеанса",fmt(c?.start_soc,0,"%")],["Пик разброса",mv(c?.max_spread)]
  ]);
  const ch=stat.channels??{};
  text("elapsed",duration(stat.seconds)+" · замеров "+(stat.samples??0)+" · пропусков "+(stat.gaps??0));
  facts("totals",[
    ["Вошло",fmt(stat.wh_in,2,"Вт·ч")],["Отдано",fmt(stat.wh_out,2,"Вт·ч")],
    ["Вошло / отдано, А·ч",fixed(stat.ah_in,3)+" / "+fixed(stat.ah_out,3)],
    ["Мин. батареи",fmt(ch.v?.low,2,"В")],["Макс. батареи",fmt(ch.v?.high,2,"В")],
    ["Пик разряда",fmt(Math.max(0,-ch.a?.low),2,"А")],["Время баланса",duration(stat.balance_time)]
  ]);
}
function showNTC(id,s,stats){
  const temps=s?.[1][6]??[];
  const target=$(id);target.replaceChildren();
  if(!temps.length){target.append(node("p",s?"Нет каналов температуры":"Нет свежих данных","hint"));text("sensorNote","Нет показаний");return}
  temps.forEach((value,i)=>{
    const channel=stats.sensors?.[i],row=node("div",null,"sensor");
    row.append(node("span","Датчик NTC "+(i+1)),node("strong",temp(value),i%2?"blue":"mint"),
       node("small","Мин. "+temp(channel?.low)+"   ·   Макс. "+temp(channel?.high)+"   ·   Старт "+temp(channel?.start)));
    target.append(row);
  });
  const good=temperatures(s);
  text("sensorNote",good.length>1?"Разница датчиков "+temp(Math.max(...good)-Math.min(...good)):"Доступно датчиков "+good.length);
}
function rowOf(values){
  const row=node("tr");
  for(const value of values){
    const td=node("td");
    if(value instanceof Node)td.append(value);else td.textContent=value??"—";
    row.append(td);
  }
  return row;
}
function renderGroups(s,d,stat){
  const cells=s?.[2]??[],mid=median(cells),total=cells.reduce((a,b)=>a+b,0);
  facts("packSummary",[
    ["Минимум",groupV(Math.min(...cells))],["Максимум",groupV(Math.max(...cells))],
    ["Среднее",groupV(total/cells.length)],["Медиана",groupV(mid)],
    ["Сумма групп",s?groupV(total):"—"],["Сумма − батарея",s?delta(total-Math.round(s[1][0]*1000)):"—"]
  ]);
  const a=[],b=[];
  cells.forEach((value,i)=>{
    const group=stat.groups?.[i]??{};
    const key=node("button","№"+(i+1));key.onclick=()=>selectGroup(i);
    const bal=bit(d.balance,i);
    a.push(rowOf([key,groupV(value),delta(value-mid),delta(value-group.start),
      fixed(group.low/1000,3)+" / "+fixed(group.high/1000,3),node("span",bal?"Вкл.":"Выкл.",bal?"mint":""),
      duration(group.balanced),delta(s[5]?.[i]),mv(group.max_drop)]));
    if(s[6]?.includes(i+1))a.at(-1).className="amber";
    b.push(rowOf(["№"+(i+1),fmt(group.lowest*100/group.seen,1,"%"),fmt(group.highest*100/group.seen,1,"%"),
      delta(group.worst_delta),group.switches]));
  });
  const focused=[...$("allGroups").querySelectorAll?.("button")??[]].indexOf(document.activeElement);
  $("allGroups").replaceChildren(...a);$("ranking").replaceChildren(...b);
  if(focused>=0)$("allGroups").querySelectorAll("button")[focused]?.focus({preventScroll:true});
}
function renderBoard(s,d,stat,dev){
  const [v,a,soc,mos,mask,count,temps]=s?.[1]??[];
  const ratio=d.capacity>0&&Number.isFinite(d.remaining)?d.remaining/d.capacity*100:null;
  facts("boardInfo",[
    ["Имя BLE",d.name??dev.name],["Версия платы · 05",d.hardware],["Производитель · A0",d.manufacturer],
    ["Дата из BMS",d.production],["Версия ПО",d.firmware],["Счётчик циклов",d.cycles],
    ["Ёмкость по BMS",fmt(d.capacity,2,"А·ч")],["Остаток",fmt(d.remaining,2,"А·ч")],
    ["Остаток / ёмкость",fmt(ratio,2,"%")],["SOC платы",fmt(soc,0,"%")],
    ["Группы",count],["Каналы NTC",temps?.length],["Адрес BLE",d.address??dev.address],
    ["Сигнал при поиске",fmt(dev.rssi,0,"дБм")],["Опрос",fmt(s?.[7],2,"Гц")],
    ["Задержка 03 → 04",fmt(s?.[8],0,"мс")],["MOS заряда",s?(mos&1?"Включён":"Выключен"):"—"],
    ["MOS разряда",s?(mos&2?"Включён":"Выключен"):"—"]
  ]);
  showNTC("ntcs",s,stat);
  text("counterStamp",d.counters?"Счётчики BMS на "+d.counter_time:"Счётчики BMS недоступны");
  $("protections").replaceChildren(...(state.protections??[]).flatMap((name,i)=>{
    if(i>12&&!bit(mask,i)&&!stat.trips?.[i])return [];
    return [rowOf([name,node("span",!s?"—":bit(mask,i)?"Активна":"Не активна",bit(mask,i)?"red":""),
                   stat.trips?.[i],d.counters?.[i]])];
  }));
  const probe=r=>d.probe_status?.[r]??(state.mirror?"Требуется прямой опрос":"—");
  facts("protocol",[
    ["Защиты",hex(mask)],["Маска MOS",hex(mos)],["Маска балансировки",hex(d.balance)],
    ["Слово циклов",d.cycle_word?"0x"+d.cycle_word:"—"],["Шаг тока",d.scale?fmt(1/d.scale,2,"А"):"—"],
    ["Расширение 03 · HEX",d.extra_hex||"—"],["Модель · 05",probe("05")],["Счётчики · AA",probe("AA")],
    ["Производитель · A0",probe("A0")],["Источник",state.csv]
  ]);
}
function journal(){
  const kind=$("filter").value;
  const regex={important:/^(?!.*балансиров)/i,safety:/защит|mosfet|напряжение группы/i,
               load:/нагруз|просад|проверить групп/i,charge:/заряд|балансиров/i}[kind];
  const lines=[...(state.events??[])].reverse().filter(e=>!regex||regex.test(e));
  const signature=JSON.stringify(lines);
  if(lastEvents===signature)return;
  lastEvents=signature;
  $("events").replaceChildren(...(lines.length?lines:["Событий пока нет"]).map(e=>node("li",e,/защит|проверить групп/i.test(e)?"amber":"")));
}
$("filter").onchange=journal;
function render(){
  const s=state.sample, [v,a,soc,mos,mask,n,temps]=s?.[1]??[],d=state.details??{},dev=state.device??{},stat=state.stats??{};
  const maxTemp=Math.max(...temperatures(s));
  const live=!!s&&!snapshot;
  text("linkState",snapshot?"Запись":live?"На связи":state.mirror?"Нет данных":state.running?"Поиск BMS":"Остановлено");
  $("linkState").className="pill "+(live?"mint":"");
  text("model",(d.name??dev.name??state.model??"JBD")+(n?" · "+n+"S":"")+(d.firmware?" · ПО "+d.firmware:""));
  text("nGroups",n??"");
  text("updated",snapshot?"Замер "+(d.timestamp??"").slice(0,19).replace("T"," "):
    s?"Обновлено "+(d.timestamp??"").slice(11,19)+" · "+fmt(state.age,1,"с")+" назад":"Нет свежих данных");
  text("status",state.stopping?"Остановка…":state.status??"Связь с локальным сервером…");
  $("start").disabled=$("address").disabled=!!state.running||pending;
  $("stop").disabled=!state.running||state.stopping||pending;
  $("connection").hidden=!!snapshot||!!state.mirror;
  $("csv").hidden=!!snapshot;
  $("csv").setAttribute("aria-disabled",String(!state.csv));
  if(state.csv&&!snapshot)$("csv").href="/history.csv";else $("csv").removeAttribute("href");
  const info=snapshot?"Архивный снимок сеанса. Данные не обновляются.":!s?$("status").textContent:state.mirror?
    "Показания из работающего монитора. Расширенные регистры доступны после перезапуска основного приложения.":"";
  text("notice",info);$("notice").hidden=!info;
  const warnings=[];
  if(mask)warnings.push("Активная защита · "+(d.protection||hex(mask)));
  if(s&&!(mos&1))warnings.push("Зарядный MOSFET выключен");
  if(s&&!(mos&2))warnings.push("Разрядный MOSFET выключен");
  if(s&&n!==13)warnings.push("Ожидалось 13 групп, получено "+n);
  if(temps?.some(t=>t==null))warnings.push("Есть датчики без показаний");
  if(s?.[6]?.length)warnings.push("Повышенная просадка · группы "+s[6].join(", "));
  $("warning").hidden=!warnings.length;text("warning",warnings.join(" · "));
  if(page==="groups")return renderGroups(s,d,stat);
  if(page==="board")return renderBoard(s,d,stat,dev);
  if(page==="journal")return journal();
  text("soc",s?soc+"%":"—");
  $("ring").setAttribute("stroke-dasharray",(soc??0)+" 100");
  const flowing=s&&(a>=.1||(a>0&&state.charge?.status==="charging"));
  text("mode",!s?"Ожидание данных":flowing?"Идёт зарядка":a<=-.1?"Разряд":state.charge?.status==="paused"?"Пауза зарядки":"Ток близок к нулю");
  $("mos").replaceChildren(...(s?[node("span","Заряд "+(mos&1?"вкл.":"выкл."),mos&1?"":"off"),
    node("span","Разряд "+(mos&2?"вкл.":"выкл."),mos&2?"":"off"),
    node("span",mask?"Есть защита":"Нет активных защит",mask?"off":"")]:[]));
  facts("metrics",[["Напряжение",fmt(v,2,"В")],["Ток",signed(a,2,"А"),a>0?"mint":a<0?"blue":""],
    ["Мощность",signed(v*a,1,"Вт")],["Остаток",fmt(d.remaining,2,"А·ч")],["Макс. температура",temp(maxTemp)]]);
  renderBars(s,d,stat);renderCharge(s,d,stat);showNTC("sensors",s,stat);draw();
}
const palette=["#6ee7c0","#77b7ff","#ffca7e","#df9bf4","#ff917e","#f8badd"];
function series(data){
  const k=$("metric").value;
  const list={
    v:["Батарея","В",2,p=>p[1][0]],amps:["Ток","А",2,p=>p[1][1]],
    power:["Мощность","Вт",1,p=>p[1][0]*p[1][1]],soc:["Заряд","%",0,p=>p[1][2]],
    spread:["Разброс","мВ",0,p=>p[3]],cell:["Группа №"+(selected+1),"В",3,p=>p[2][selected]/1000],
    drop:["Просадка №"+(selected+1),"мВ",0,p=>p[5][selected]]
  };
  if(k==="bounds")return [["Мин.","В",3,p=>Math.min(...p[2])/1000],["Макс.","В",3,p=>Math.max(...p[2])/1000]];
  if(k==="temp"){
    const n=data.reduce((max,p)=>Math.max(max,p?.[1][6].length??0),0);
    return Array.from({length:n},(_,i)=>["NTC "+(i+1),"°C",1,p=>p[1][6][i]]);
  }
  return [list[k]];
}
function draw(){
  if(page!=="overview")return;
  const canvas=$("chart"),w=canvas.clientWidth,h=canvas.clientHeight,ratio=window.devicePixelRatio||1;
  if(w<80)return;
  if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){
    canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);
  }
  const ctx=canvas.getContext("2d");ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
  const range=Number($("range").value);
  const last=points.findLast(p=>p!=null)?.[0]??0;
  const data=(range>60?trend:points).filter(p=>!p||p[0]>=last-range);
  if(range>60&&state.sample&&data.at(-1)?.[0]!==state.sample[0])data.push(state.sample);
  const lines=series(data),left=57,right=w-8,top=12,bottom=h-16;
  const xx=t=>right-(last-t)*(right-left)/range;
  let lo=Infinity,hi=-Infinity,nearest=null,dist=Infinity;
  for(const p of data){
    if(!p)continue;
    const dx=Math.abs((hover??right)-xx(p[0]));
    if(dx<dist){dist=dx;nearest=p}
    for(const [,,,get] of lines){
      const v=get(p);
      if(Number.isFinite(v)){lo=Math.min(lo,v);hi=Math.max(hi,v)}
    }
  }
  const head=$("traceValues");head.replaceChildren();
  text("scale","−"+$("range").selectedOptions[0].textContent);
  text("periodNote",range>60?"Шаг около 10 с":"По замерам");
  ctx.font="12px Segoe UI";ctx.fillStyle="#a5b8c8";
  if(!Number.isFinite(lo)){ctx.fillText("Нет данных за период",20,h/2);return}
  lines.forEach(([name,unit,digits,get],i)=>{
    const label=node("span",name+" "+fmt(get(nearest),digits,unit));label.style.color=palette[i%palette.length];head.append(label);
  });
  const digits=lines[0][2],pad=Math.max(10**(-digits),(hi-lo)*.12);
  lo-=pad;hi+=pad;
  const yy=v=>bottom-(v-lo)*(bottom-top)/(hi-lo);
  ctx.strokeStyle="#283947";ctx.lineWidth=1;
  for(let i=0;i<=4;i++){
    const y=top+(bottom-top)*i/4;
    ctx.fillText(fixed(hi-(hi-lo)*i/4,Math.min(3,digits+(hi-lo<4*10**(-digits)?1:0))),1,y+4);
    ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();
  }
  for(let i=0;i<=4;i++){
    const x=left+(right-left)*i/4;
    ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();
  }
  lines.forEach(([,,,get],i)=>{
    const color=palette[i%palette.length];
    ctx.strokeStyle=ctx.fillStyle=color;ctx.lineWidth=1.8;ctx.lineJoin="round";
    let segment=[];
    function trace(){
      if(!segment.length)return;
      ctx.beginPath();ctx.moveTo(...segment[0]);
      for(let j=1;j<segment.length;j++)ctx.lineTo(...segment[j]);
      ctx.stroke();
      if(segment.length===1)ctx.fillRect(segment[0][0]-2,segment[0][1]-2,4,4);
      if(lines.length===1){
        const gradient=ctx.createLinearGradient(0,top,0,bottom);
        gradient.addColorStop(0,color+"40");gradient.addColorStop(1,color+"02");
        ctx.lineTo(segment.at(-1)[0],bottom);ctx.lineTo(segment[0][0],bottom);ctx.closePath();
        ctx.fillStyle=gradient;ctx.fill();ctx.fillStyle=color;
      }
      segment=[];
    }
    for(const p of data){
      const v=p?get(p):null;
      if(!Number.isFinite(v)){trace();continue}
      segment.push([xx(p[0]),yy(v)]);
    }
    trace();
    if(Number.isFinite(get(nearest))){
      ctx.beginPath();ctx.arc(xx(nearest[0]),yy(get(nearest)),3.3,0,2*Math.PI);ctx.fill();
    }
  });
  if(hover!=null){
    const x=xx(nearest[0]);ctx.strokeStyle="#dce8f4";ctx.lineWidth=1;
    ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();
    text("periodNote","До последнего замера "+duration(last-nearest[0]));
  }
}
$("chart").onpointermove=e=>{hover=e.offsetX;draw()};
$("chart").onpointerleave=()=>{hover=null;draw()};
$("range").onchange=$("metric").onchange=()=>{hover=null;draw()};
new ResizeObserver(draw).observe($("chart"));
async function control(action){
  if(pending||snapshot||state.mirror)return;
  pending=true;text("error","");render();
  try{
    const r=await fetch("/api/"+action,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({address:action==="start"?$("address").value:""}),signal:AbortSignal.timeout(6000)});
    if(!r.ok)throw Error((await r.json()).error);
    $("modal").close();
    if(action==="start"){points=[];trend=[];sequence=0;selected=0}
  }catch(e){text("error",e.message)}
  finally{pending=false}
}
$("controls").onsubmit=e=>{e.preventDefault();control("start")};
$("stop").onclick=()=>control("stop");
function accept(next){
  if(next.sequence<sequence){sequence=0;points=[];trend=[];state={};render();return}
  if(next.csv!==state.csv&&state.csv){points=[];trend=[];selected=0}
  if(next.points.length&&next.points[0][0]>sequence+1)points=[];
  for(const [,p] of next.trend??[])trend.push(p);
  trend=trend.slice(-4321);
  for(const [id,p] of next.points){points.push(p);sequence=id}
  points=points.slice(-2400);
  state=next;render();
}
async function refresh(){
  try{
    const r=await fetch("/api/state?after="+sequence,{cache:"no-store",signal:AbortSignal.timeout(4500)});
    if(!r.ok)throw Error("HTTP "+r.status);
    accept(await r.json());
  }catch(e){
    console.error(e);
    state={status:"Локальный сервер недоступен. Проверь запуск JBD.",running:false};
    render();
  }finally{window.setTimeout(refresh,document.hidden?2500:state.sample?.[7]>2?400:900)}
}
if(snapshot)accept(snapshot);else{render();refresh()}
