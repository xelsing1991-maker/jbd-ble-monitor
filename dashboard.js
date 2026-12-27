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
let loads=[],chosenLoad=null,loadView="",frozen=null,lastStamp=null,chartPoint=null;
const bars=[];
function show(tab){
  page=tab;
  if(tab!=="overview")setBig(false);
  for(const button of document.querySelectorAll("[data-tab]")){
    $(button.dataset.tab).hidden=button.dataset.tab!==page;
    button.setAttribute("aria-pressed",button.dataset.tab===page);
  }
  if(tab==="archive")readHistory();
  if(tab==="loads")loadView="";
  render();
  window.scrollTo({top:0,behavior:"instant"});
}
for(const btn of document.querySelectorAll("[data-tab],[data-open]"))btn.onclick=()=>{
  if(btn.id==="recentLoad")chosenLoad=null;
  show(btn.dataset.tab||btn.dataset.open);
};
$("connection").onclick=()=>$("modal").showModal();
$("close").onclick=()=>$("modal").close();
function setBig(enabled){
  document.body.classList.toggle("big",enabled);
  $("bigView").setAttribute("aria-pressed",enabled);
  text("bigView",enabled?"Обычный вид":"Крупно");
}
$("bigView").onclick=()=>{
  setBig(!document.body.classList.contains("big"));
  show("overview");
};
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"&&!$("modal").open&&document.body.classList.contains("big"))setBig(false);
});
try{
  const saved=localStorage.getItem("jbd.target");
  if(["80","90","100"].includes(saved))$("target").value=saved;
  const reserve=localStorage.getItem("jbd.reserve");
  if(["10","20","30"].includes(reserve))$("reserve").value=reserve;
}catch{}
$("reserve").onchange=()=>{
  try{localStorage.setItem("jbd.reserve",$("reserve").value)}catch{}
  render();
};
$("target").onchange=()=>{
  try{localStorage.setItem("jbd.target",$("target").value)}catch{}
  render();
};
function selectGroup(i){
  setBig(false);
  selected=i;$("metric").value="cell";hover=null;
  if(page!=="overview")show("overview");else render();
  $("dynamics").scrollIntoView({block:"nearest"});
}
function renderBars(s,d,stats){
  const cells=s?.[2]??[],n=cells.length||13;
  if(selected>=n)selected=0;
  if(bars.length!==n){
    bars.length=0;$("bars").replaceChildren();
    $("bars").style.gridTemplateColumns="repeat("+n+",minmax(var(--barMin,34px),1fr))";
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
             node("span","Время баланса "+duration(d.balance_known===false?null:group?.balanced)));
  const note=d.balance_known===false?"В записи нет флагов балансировки":
    active.length?"Балансировка групп "+active.join(", "):"Балансировка выключена";
  focus.replaceChildren(row,node("small",note));
}
function renderReserve(s,d,stat){
  $("runTime").hidden=!s||!!snapshot||s[1][1]>-.1;
  if($("runTime").hidden)return;
  const [,,soc,mos,mask]=s[1],target=Number($("reserve").value),avg=stat.discharge_a;
  let result;
  if(mask||!(mos&2))result="Прогноз приостановлен по состоянию BMS";
  else if(soc<=target)result="Резерв уже достигнут";
  else if(!(d.capacity>0&&Number.isFinite(d.remaining)&&d.remaining>=0&&d.remaining<=d.capacity)||
          Math.abs(100*d.remaining/d.capacity-soc)>3)result="Нет согласованных данных об остатке";
  else if(!(avg>0))result="Нужно 20 с непрерывного разряда";
  else{
    const minutes=Math.max(1,Math.round((d.remaining-d.capacity*target/100)*60/avg));
    result=d.remaining<=d.capacity*target/100?"Остаток у границы резерва":
      "≈ "+(minutes>=60?Math.floor(minutes/60)+" ч ":"")+minutes%60+" мин";
  }
  text("remainingTime",result);
  text("rateNote",avg>0?"Если сохранится средний ток "+fmt(avg,2,"А")+" за последние "+(stat.discharge_window??60)+" с.":"Оценка не управляет разрядом.");
}
function renderCharge(s,d,stat){
  const c=state.charge, [v,a,soc,mos,mask]=s?.[1]??[];
  const target=Number($("target").value);
  let forecast="Прогноз появится при зарядке";
  if(!s)forecast="Нет текущего замера";
  else if(snapshot)forecast="В конце записи по BMS "+soc+"%";
  else if(mask||!(mos&1))forecast="Прогноз приостановлен. Проверь состояние BMS.";
  else if(soc===100&&a>0)forecast="BMS показывает 100%. Ток заряда ещё есть.";
  else if(soc>=target)forecast="По BMS достигнуто "+target+"%";
  else if(c?.status==="charging"){
    const min=c.eta?.[target];
    forecast=min?"До "+target+"% ≈ "+(min>=60?Math.floor(min/60)+" ч ":"")+min%60+" мин":
             c.average==null?"Собираю данные за 20 секунд…":"Данных для расчёта недостаточно";
  }else if(c?.status==="paused")forecast="Ток заряда на паузе";
  text("forecast",forecast);
  $("target").parentElement.hidden=!!snapshot;
  $("charge").nextElementSibling.hidden=!!snapshot;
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
    ["Пик разряда",fmt(Math.max(0,-ch.a?.low),2,"А")],["Пик мощности разряда",fmt(Math.max(0,-ch.w?.low),1,"Вт")],
    ["Время баланса",duration(d.balance_known===false?null:stat.balance_time)]
  ]);
}
function showNTC(id,s,stats){
  const temps=s?.[1][6]??[];
  const target=$(id);target.replaceChildren();
  if(!temps.length){target.append(node("p",s?"Нет каналов температуры":"Нет свежих данных","hint"));text("sensorNote","Нет показаний");return}
  temps.forEach((value,i)=>{
    if(id==="sensors"&&value==null)return;
    const channel=stats.sensors?.[i],row=node("div",null,"sensor");
    row.append(node("span","Датчик NTC "+(i+1)),node("strong",temp(value),i%2?"blue":"mint"),
       node("small","Мин. "+temp(channel?.low)+"   ·   Макс. "+temp(channel?.high)+"   ·   Старт "+temp(channel?.start)));
    target.append(row);
  });
  const good=temperatures(s);
  text("sensorNote","Есть показания "+good.length+" из "+temps.length+
    (good.length>1?" · Разница "+temp(Math.max(...good)-Math.min(...good)):""));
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
    const bal=bit(d.balance,i),known=d.balance_known!==false;
    a.push(rowOf([key,groupV(value),delta(value-mid),delta(value-group.start),groupV(group.total/group.seen),
      fixed(group.low/1000,3)+" / "+fixed(group.high/1000,3),node("span",!known?"—":bal?"Вкл.":"Выкл.",bal?"mint":""),
      duration(known?group.balanced:null),delta(s[5]?.[i]),mv(group.max_drop)]));
    if(s[6]?.includes(i+1))a.at(-1).className="amber";
    b.push(rowOf(["№"+(i+1),fmt(group.lowest*100/group.seen,1,"%"),fmt(group.highest*100/group.seen,1,"%"),
      delta(group.worst_delta),known?group.switches:null]));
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
  text("counterStamp",d.counters?"Счётчики BMS"+(d.counter_time?" на "+d.counter_time:""):"Счётчики BMS недоступны");
  $("protections").replaceChildren(...(state.protections??[]).flatMap((name,i)=>{
    if(i>12&&!bit(mask,i)&&!stat.trips?.[i])return [];
    const first=stat.board_first?.[i],now=d.counters?.[i];
    const diff=Number.isFinite(first)&&Number.isFinite(now)?now-first:null;
    const change=stat.board_decreased?.includes(String(i))?node("span","Снизился","amber"):
      node("span",signed(diff,0,""),diff>0?"amber":"");
    return [rowOf([name,node("span",!s?"—":bit(mask,i)?"Активна":"Не активна",bit(mask,i)?"red":""),
                   stat.trips?.[i],now,change])];
  }));
  const probe=r=>d.probe_status?.[r]??(r==="AA"&&d.counters?"Из записи":state.mirror?"Требуется прямой опрос":"—");
  facts("protocol",[
    ["Защиты",hex(mask)],["Маска MOS",hex(mos)],["Маска балансировки",hex(d.balance_known===false?null:d.balance)],
    ["Слово циклов",d.cycle_word?"0x"+d.cycle_word:"—"],["Шаг тока",d.scale?fmt(1/d.scale,2,"А"):"—"],
    ["Расширение 03 · HEX",d.extra_hex||"—"],["Модель · 05",probe("05")],["Счётчики · AA",probe("AA")],
    ["Производитель · A0",probe("A0")],["Источник",state.csv]
  ]);
}
async function readHistory(){
  const list=$("historyList"),button=$("reloadHistory");
  if(button.disabled)return;
  button.disabled=true;list.replaceChildren();
  text("archiveStatus","Читаю список записей…");
  try{
    const r=await fetch("/api/history",{cache:"no-store",signal:AbortSignal.timeout(6000)});
    if(!r.ok)throw Error();
    const files=await r.json();
    text("archiveStatus",files.length?"Записей в папке · "+files.length:"Записей пока нет. Они появятся после запуска мониторинга.");
    for(const {name,size} of files){
      const link=node("a"),day=name.slice(10,12)+"."+name.slice(8,10)+"."+name.slice(4,8);
      const clock=name.slice(13,15)+":"+name.slice(15,17)+":"+name.slice(17,19);
      link.href="/archive/"+encodeURIComponent(name);
      if(!snapshot?.library){link.target="_blank";link.rel="noopener"}
      const title=node("div");
      title.append(node("strong",day+"   "+clock),node("small",name));
      link.append(title);
      if(!snapshot&&name===state.csv&&state.running)link.append(node("small","Идёт запись","mint"));
      link.append(node("small",size>=1048576?fmt(size/1048576,2,"МБ"):fmt(size/1024,1,"КБ")),node("span","Открыть →","mint"));
      list.append(link);
    }
  }catch{
    text("archiveStatus","Не удалось получить список. Проверьте, запущен ли локальный сервер, и обновите список.");
  }finally{button.disabled=false}
}
$("reloadHistory").onclick=readHistory;
const timeOf=stamp=>stamp?stamp.slice(11,19)+(stamp[19]==="."?stamp.slice(19,23):".000"):"—";
const runStatus=run=>({idle:"Завершена",phone:"Пауза для телефона",gap:"Разрыв связи",stop:"Опрос остановлен",eof:"Конец записи"}[run.end]||
  (state.sample?"Под нагрузкой":"Нет свежих данных"));
function renderLoadBrief(){
  const run=loads.at(-1);
  $("recentLoad").hidden=!run;
  if(!run)return;
  const count=Object.keys(run.marks).length;
  text("loadLabel","Нагрузка №"+run.number+" · "+runStatus(run));
  text("loadBrief","Пик "+fmt(-run.peak.a,2,"А")+"   ·   Мин. "+fmt(run.minimum.v,2,"В")+
    (count?"   ·   Групп с отметками "+count:""));
  $("loadBrief").className=count?"amber":"";
}
function renderLoads(){
  const latest=loads.at(-1);
  $("loadEmpty").hidden=!!latest;
  $("loadPane").hidden=!latest;
  text("loadEmpty",snapshot?"В записи нет нагрузок от 3 А.":
    "Для расчёта просадки нужны хотя бы три замера в покое за пять секунд до старта.");
  text("loadCount",state.load_count>loads.length?"Последние "+loads.length+" из "+state.load_count:"Всего "+loads.length);
  if(!latest)return;
  let run=loads.find(r=>r.number===chosenLoad);
  if(!run){chosenLoad=null;run=latest}
  const pick=$("moment");
  if(pick.value==="flag"&&pick.dataset.run!==String(run.number))pick.value="peak";
  pick.options[3].hidden=pick.value!=="flag";
  pick.options[2].disabled=!run.deviation;
  if(!run.deviation&&pick.value==="deviation")pick.value="peak";
  const key=[latest.changed,chosenLoad,run.number,pick.value,pick.dataset.group,!!state.sample].join("/");
  if(key===loadView)return;
  loadView=key;
  $("followLoad").hidden=!!snapshot;
  $("followLoad").setAttribute("aria-pressed",chosenLoad===null);
  const list=$("loadList");
  for(const btn of [...list.children])if(+btn.value<loads[0].number)btn.remove();
  for(const item of loads){
    let b=$("run"+item.number);
    if(!b){
      b=node("button");b.id="run"+item.number;b.value=item.number;
      b.onclick=()=>{chosenLoad=+b.value;renderLoads()};
      list.prepend(b);
    }
    b.setAttribute("aria-pressed",item===run);
    if(b.dataset.changed===String(item.changed))continue;
    b.dataset.changed=item.changed;
    const flagged=Object.keys(item.marks).length||item.mask||item.mos_off;
    b.replaceChildren(node("strong","№"+item.number+"   "+timeOf(item.time).slice(0,8)),
      node("span",fmt(-item.peak.a,2,"А")),node("small",fmt(item.minimum.v,2,"В")+" мин."),
      node("small",flagged?"Есть отметки":fmt(item.last-item.start,1,"с"),flagged?"amber":""));
  }
  if(chosenLoad===null){list.scrollTop=0;list.scrollLeft=0}
  text("loadTitle","Нагрузка №"+run.number+" · "+runStatus(run));
  text("loadTime",timeOf(run.time)+" · "+fmt(run.last-run.start,2,"с")+" · замеров "+run.samples);
  facts("loadStats",[
    ["Пик разряда",fmt(-run.peak.a,2,"А")],["Мин. батареи",fmt(run.minimum.v,2,"В")],
    ["Просадка батареи",groupV(run.minimum.pack)],["Макс. разброс",mv(run.spread)]
  ]);
  const flags=[];
  if(run.mask)flags.push("Защиты за нагрузку · "+state.protections.filter((_,i)=>bit(run.mask,i)).join(", "));
  if(run.mos_off)flags.push("Разрядный MOSFET был выключен");
  const marks=Object.entries(run.marks);
  const box=$("loadFlags");
  box.hidden=!flags.length&&!marks.length;
  box.replaceChildren(...flags.map(f=>node("p",f)));
  if(marks.length){
    box.append(node("p","Повышенная просадка за нагрузку. Выберите группу, чтобы увидеть её наибольшее превышение медианы."));
    const links=node("div",null,"readout");
    for(const [group,mark] of marks){
      const b=node("button","№"+group+" · "+delta(mark.excess));
      b.title="Перейти к замеру "+timeOf(mark.point.time);
      b.setAttribute("aria-pressed",pick.value==="flag"&&pick.dataset.group===group);
      b.onclick=()=>{
        pick.dataset.group=group;pick.dataset.run=run.number;
        pick.options[3].textContent="Отклонение группы №"+group;
        pick.value="flag";renderLoads();
        $("loadFlags").querySelector('[aria-pressed="true"]')?.focus({preventScroll:true});
      };
      links.append(b);
    }
    box.append(links);
  }
  const p=pick.value==="flag"?run.marks[pick.dataset.group].point:run[pick.value];
  text("momentTime",timeOf(p.time));
  $("momentReadout").replaceChildren(...[
    signed(p.a,2,"А"),fmt(p.v,2,"В"),"Просадка батареи "+groupV(p.pack),
    "Защиты "+hex(p.mask),p.mos&2?"Разряд вкл.":"Разряд выкл."
  ].map(v=>node("span",v)));
  renderDrops(p,pick.value==="flag"?Number(pick.dataset.group):null);
}
function renderDrops(p,focus){
  const hasDrops=p.drops.length>0,values=hasDrops?p.drops:p.cells,mid=median(values);
  const top=Math.max(...values),bottom=Math.min(...values);
  const floor=hasDrops?Math.min(0,bottom):bottom-3,ceil=hasDrops?Math.max(1,top):top+3;
  const x=v=>100*(v-floor)/(ceil-floor);
  text("dropCaption",hasDrops?"Просадка по группам · медиана "+fmt(mid,Number.isInteger(mid)?0:1,"мВ"):
    "Нет базы покоя. Показаны напряжения групп на локальной шкале.");
  const chart=$("dropChart");
  chart.style.setProperty("--median",x(mid)+"%");
  const rows=values.map((value,i)=>{
    const flagged=p.flags.includes(i+1);
    const row=node("div",null,flagged?"flagged":"");
    if(focus===i+1)row.classList.add("focused");
    const track=node("div",null,"dropTrack"),bar=node("span");
    const start=hasDrops?x(0):0;
    bar.style.left=Math.min(x(value),start)+"%";
    bar.style.width=Math.abs(x(value)-start)+"%";
    track.append(bar);
    row.append(node("strong","№"+(i+1)+(flagged?" !":"")),track,node("span",hasDrops?mv(value):groupV(value)),
      node("span",delta(value-mid)));
    if(hasDrops)row.append(node("span",groupV(p.cells[i])));
    return row;
  });
  const head=node("div",null,"dropHead");
  for(const title of ["Гр.","",hasDrops?"Просадка":"Напряжение","К медиане"])head.append(node("span",title));
  if(hasDrops)head.append(node("span","Напряжение"));
  chart.classList.toggle("voltage",!hasDrops);
  chart.replaceChildren(head,...rows);
  text("loadNote",hasDrops?
    "Риска показывает медиану. Знак ! отмечает группы с просадкой от 50 мВ и превышением медианы от 40 мВ в этом замере. Это повод сравнить несколько стартов.":
    "Без базы покоя нельзя оценить просадку. Риска показывает медиану напряжений в выбранном замере.");
}
$("moment").onchange=renderLoads;
$("followLoad").onclick=()=>{chosenLoad=null;loadView="";renderLoads()};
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
  if(snapshot?.library)return;
  const s=state.sample, [v,a,soc,mos,mask,n,temps]=s?.[1]??[],d=state.details??{},dev=state.device??{},stat=state.stats??{};
  const maxTemp=Math.max(...temperatures(s));
  const live=!!s&&!snapshot;
  const phase=state.handoff;
  if(phase&&document.body.classList.contains("big"))setBig(false);
  $("bigView").disabled=!!phase;
  text("linkState",snapshot?"Запись":phase==="ready"?"Пауза для телефона":phase==="releasing"?"Отключение BLE":
    phase==="returning"?"Жду плату":live?"На связи":state.mirror?"Нет данных":state.running?"Поиск BMS":"Остановлено");
  $("linkState").className="pill "+(live?"mint":"");
  text("model",(d.name??dev.name??state.model??"JBD")+(n?" · "+n+"S":"")+(d.firmware?" · ПО "+d.firmware:""));
  text("nGroups",n??"");
  text("nLoads",state.load_count||"");
  text("updated",snapshot?"Конец записи "+(d.timestamp??"").slice(0,19).replace("T"," "):
    s?"Обновлено "+(d.timestamp??"").slice(11,19)+" · "+fmt(state.age,1,"с")+" назад":"Нет свежих данных");
  text("status",state.stopping?"Остановка…":state.status??"Связь с локальным сервером…");
  $("start").disabled=$("address").disabled=$("scan").disabled=!!state.running||!!state.scanning||pending;
  $("stop").disabled=!state.running||state.stopping||pending;
  $("phoneTab").classList.toggle("waiting",!!phase);
  renderDevices();
  $("connection").hidden=!!snapshot||!!state.mirror;
  $("csv").hidden=!!snapshot;
  $("csv").setAttribute("aria-disabled",String(!state.csv));
  if(state.csv&&!snapshot)$("csv").href="/history.csv";else $("csv").removeAttribute("href");
  const info=snapshot?"Архив · "+state.csv+" · "+(page==="loads"?"Показаны замеры выбранной нагрузки.":"В обзоре показан последний замер. Данные не обновляются."):
    phase==="ready"&&page!=="phone"?"Опрос приостановлен. Для возврата откройте вкладку «Белый слон» и нажмите «Вернуть на ПК».":
    phase&&page==="phone"?"":
    !s?$("status").textContent:state.mirror?
    "Показания из журнала работающего монитора. Чтобы передать Bluetooth телефону, закройте старый монитор и запустите обновлённый.":"";
  text("notice",info);$("notice").hidden=!info;
  const warnings=[];
  if(mask)warnings.push("Активная защита · "+(d.protection||hex(mask)));
  if(s&&!(mos&1))warnings.push("Зарядный MOSFET выключен");
  if(s&&!(mos&2))warnings.push("Разрядный MOSFET выключен");
  if(s&&n!==13)warnings.push("Ожидалось 13 групп, получено "+n);
  if(temps?.length&&!temperatures(s).length)warnings.push("Нет показаний температуры");
  else if(temps?.some((t,i)=>t==null&&stat.sensors?.[i]?.seen))warnings.push("Пропали показания датчика температуры");
  if(s?.[6]?.length)warnings.push("Повышенная просадка · группы "+s[6].join(", "));
  $("warning").hidden=!warnings.length||!!snapshot&&["loads","archive","journal","phone"].includes(page);
  text("warning",warnings.join(" · "));
  if(page==="archive")return;
  if(page==="phone")return renderPhone();
  if(page==="loads")return renderLoads();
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
  renderReserve(s,d,stat);renderLoadBrief();renderBars(s,d,stat);renderCharge(s,d,stat);showNTC("sensors",s,stat);draw();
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
function setFrozen(hold){
  frozen=hold?{points:points.slice(),trend:trend.slice(),stamp:lastStamp}:null;
  hover=null;
  draw();
}
$("freeze").onclick=()=>setFrozen(!frozen);
$("compareChart").onclick=()=>{
  if(!chartPoint)return;
  show("phone");
  $("comparePoint").value="chart";
  $("comparePoint").onchange();
};
function draw(){
  if(page!=="overview")return;
  const canvas=$("chart"),w=canvas.clientWidth,h=canvas.clientHeight,ratio=window.devicePixelRatio||1;
  if(w<80)return;
  if(canvas.width!==Math.round(w*ratio)||canvas.height!==Math.round(h*ratio)){
    canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);
  }
  const ctx=canvas.getContext("2d");ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
  const range=Number($("range").value);
  const recent=frozen?.points??points,latest=recent.findLast(p=>p!=null);
  const last=latest?.[0]??0;
  const data=(range>60?(frozen?.trend??trend):recent).filter(p=>!p||p[0]>=last-range);
  if(range>60&&latest&&data.at(-1)?.[0]!==last&&recent.at(-1))data.push(latest);
  $("freeze").hidden=!!snapshot;
  $("freeze").disabled=!latest;
  $("freeze").setAttribute("aria-pressed",!!frozen);
  text("freeze",frozen?"Продолжить":"Пауза");
  const lines=series(data),left=57,right=w-8,top=12,bottom=h-26;
  const xx=t=>right-(last-t)*(right-left)/range;
  const stamp=frozen?.stamp??lastStamp;
  const end=stamp?Date.parse(stamp.slice(0,11)+timeOf(stamp)+"Z"):NaN;
  const timestamp=t=>Number.isFinite(end)?new Date(end-Math.round(1000*(last-t))).toISOString().slice(0,23):null;
  const clock=t=>timestamp(t)?.slice(11,range<=60?23:19)??duration(t);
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
  text("scale",frozen?"График на паузе":range>60?"Шаг около 10 с":"По замерам");
  text("periodNote","");
  ctx.font="12px Segoe UI";ctx.fillStyle="#a5b8c8";
  $("chartTools").hidden=!Number.isFinite(lo);
  if(!Number.isFinite(lo)){canvas.onclick=canvas.onkeydown=null;ctx.fillText("Нет данных за период",20,h/2);return}
  function choose(p){
    const [t,[v,a],cells]=p;
    chartPoint={t,time:timestamp(t),v,a,cells};
    text("chartHint","Выбран замер "+timeOf(chartPoint.time)+" · "+fmt(v,2,"В")+" · "+signed(a,2,"А"));
    $("compareChart").hidden=false;
    draw();
  }
  canvas.onclick=e=>{
    const distance=p=>Math.abs(e.offsetX-xx(p[0]));
    choose(data.reduce((best,p)=>p&&distance(p)<distance(best)?p:best,nearest));
  };
  canvas.onkeydown=e=>{
    if(e.key==="Escape"){hover=null;draw();return}
    if(e.key==="Enter"){e.preventDefault();choose(nearest);return}
    if(e.key!=="ArrowLeft"&&e.key!=="ArrowRight")return;
    e.preventDefault();
    const times=data.filter(Boolean).map(p=>xx(p[0]));
    const pos=times.indexOf(xx(nearest[0]));
    hover=times[Math.max(0,Math.min(times.length-1,pos+(e.key==="ArrowLeft"?-1:1)))];
    draw();
  };
  if(hover!=null||frozen||snapshot)head.append(node("strong",clock(nearest[0])));
  lines.forEach(([name,unit,digits,get],i)=>{
    const label=node("span",name+" "+fmt(get(nearest),digits,unit));label.style.color=palette[i%palette.length];head.append(label);
  });
  const digits=lines[0][2],pad=Math.max(10**(-digits),(hi-lo)*.12);
  text("periodNote","Мин. "+fixed(lo,digits)+"   ·   Макс. "+fmt(hi,digits,lines[0][1]));
  lo-=pad;hi+=pad;
  const yy=v=>bottom-(v-lo)*(bottom-top)/(hi-lo);
  ctx.strokeStyle="#283947";ctx.lineWidth=1;
  for(let i=0;i<=4;i++){
    const y=top+(bottom-top)*i/4;
    ctx.fillText(fixed(hi-(hi-lo)*i/4,Math.min(3,digits+(hi-lo<4*10**(-digits)?1:0))),1,y+4);
    ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();
  }
  const divisions=w<470?2:4;
  for(let i=0;i<=divisions;i++){
    const x=left+(right-left)*i/divisions;
    ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();
    if(latest){
      const offset=range*(1-i/divisions);
      ctx.textAlign=i===0?"left":i===divisions?"right":"center";
      ctx.fillText(stamp?clock(last-offset).slice(0,8):"−"+duration(offset),x,h-6);
      ctx.textAlign="left";
    }
  }
  if(lo<0&&hi>0){
    ctx.strokeStyle="#7791a6";ctx.setLineDash([5,4]);
    ctx.beginPath();ctx.moveTo(left,yy(0));ctx.lineTo(right,yy(0));ctx.stroke();ctx.setLineDash([]);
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
  if(chartPoint){
    const pinned=data.find(p=>p?.[0]===chartPoint.t);
    if(pinned){
      ctx.fillStyle="#ffca7e";
      ctx.fillRect(xx(pinned[0])-1,top,2,bottom-top);
    }
  }
  if(hover!=null){
    const x=xx(nearest[0]);ctx.strokeStyle="#dce8f4";ctx.lineWidth=1;
    ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();
  }
}
$("chart").onpointermove=e=>{hover=e.offsetX;draw()};
$("chart").onpointerleave=()=>{hover=null;draw()};
$("range").onchange=$("metric").onchange=()=>{hover=null;draw()};
new ResizeObserver(draw).observe($("chart"));
async function control(action){
  if(pending||snapshot||state.mirror)return;
  pending=true;text("error","");text("phoneError","");render();
  if(action==="scan")text("scanNote","Ищу платы Bluetooth…");
  try{
    const r=await fetch("/api/"+action,{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({address:action==="start"?$("address").value:""}),signal:AbortSignal.timeout(action==="scan"?14000:6000)});
    const result=await r.json();
    if(!r.ok)throw Error(result.error);
    if(action==="scan"){state.nearby=result.boards;return}
    if(action==="phone")state.handoff="releasing";
    if(action==="resume")state.handoff="returning";
    if($("modal").open)$("modal").close();
    if(action==="start")resetSession();
  }catch(e){text($("modal").open?"error":"phoneError",e.name==="Error"?e.message:"Нет ответа локального сервера. Проверьте состояние подключения.")}
  finally{pending=false;render()}
}
$("scan").onclick=()=>control("scan");
$("controls").onsubmit=e=>{e.preventDefault();control("start")};
$("stop").onclick=()=>control("stop");
function resetSession(){
  clearComparison();
  chartPoint=null;$("compareChart").hidden=true;
  text("chartHint","Нажмите на график, чтобы выбрать замер для сверки с телефоном.");
  sequence=0;points=[];trend=[];loads=[];selected=0;chosenLoad=null;loadView="";
  $("loadList").replaceChildren();
  $("moment").value="peak";
  frozen=null;hover=null;lastStamp=null;state={};
}
function accept(next){
  if(next.sequence<sequence||(next.csv!==state.csv&&state.csv)){
    const reload=sequence>0;
    resetSession();
    if(reload){render();return}
  }
  for(const run of next.loads??[]){
    const i=loads.findIndex(item=>item.number===run.number);
    if(i<0)loads.push(run);else loads[i]=run;
  }
  loads=loads.slice(-50);
  if(next.details?.timestamp)lastStamp=next.details.timestamp;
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
    state={csv:state.csv,load_count:state.load_count,protections:state.protections,
      status:"Локальный сервер недоступен. Проверь запуск JBD.",running:false};
    render();
  }finally{window.setTimeout(refresh,document.hidden?2500:state.sample?.[7]>2?400:900)}
}
document.addEventListener("DOMContentLoaded",()=>{
if(snapshot?.library){
  document.body.classList.add("library");
  document.title="JBD · Архив";
  text("model","Локальный архив");
  text("archiveHint","Выберите запись. Для просмотра сохранённых данных Bluetooth не нужен.");
  if(snapshot.error){text("archiveError",snapshot.error);$("archiveError").hidden=false}
  show("archive");
}else if(snapshot){
  document.title="JBD · "+snapshot.csv;
  text("groupVoltage","Последнее, В");
  accept(snapshot);
}else{render();refresh()}
});
