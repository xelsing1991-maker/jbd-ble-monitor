"use strict";

// The phone talks to the BMS independently. Only the local monitor is controlled here.
let deviceKey="",importTicket=0;
function renderDevices(){
  const devices=state.nearby??[],busy=$("scan").disabled;
  const key=JSON.stringify([busy,devices]);
  if(key!==deviceKey){
    deviceKey=key;
    $("nearby").replaceChildren(...devices.map(d=>{
      const b=node("button");b.type="button";b.disabled=busy;
      b.append(node("strong",d.name||"JBD"),node("small",fmt(d.rssi,0,"дБм")),node("small",d.address));
      b.onclick=()=>{$("address").value=d.address;$("start").focus()};
      return b;
    }));
  }
  text("scanNote",state.scanning?"Ищу платы Bluetooth…":state.running?
    "Для выбора другой платы сначала остановите опрос.":"Нажмите на плату или введите адрес из XiaoXiang."+
    (state.nearby&&!devices.length?" При последнем поиске платы не обнаружены.":""));
}

function referencePoints(){
  const choices={};
  if(state.before)choices.before=["До паузы",state.before];
  if(state.after)choices.after=["После паузы",state.after];
  if(chartPoint)choices.chart=["С графика · "+timeOf(chartPoint.time),chartPoint];
  if(state.sample&&state.handoff!=="releasing"){
    const [,[v,a,soc],cells]=state.sample;
    choices.current=[snapshot?"Конец записи":"Текущий",{
      v,a,soc,cells,time:state.details?.timestamp,address:state.details?.address
    }];
  }
  const run=loads.find(r=>r.number===chosenLoad)??loads.at(-1);
  if(run){
    const pick=$("moment");
    const p=pick.value==="flag"&&pick.dataset.run===String(run.number)?
      run.marks[pick.dataset.group]?.point:run[pick.value];
    if(p)choices.load=["Нагрузка №"+run.number+" · "+pick.selectedOptions[0].textContent,p];
  }
  return choices;
}

function renderPhone(){
  const phase=state.handoff,controlButton=$("handoffButton");
  $("handoff").hidden=!!snapshot||!!state.mirror;
  text("phoneDevice",state.details?.address??state.before?.address??state.device?.address??"");
  text("handoffNote",phase==="ready"?"Опрос на ПК приостановлен. Подключитесь в XiaoXiang. Для возврата отключите плату в приложении и нажмите «Вернуть на ПК».":
    phase==="releasing"?"Завершаю чтение и освобождаю Bluetooth…":
    phase==="returning"?"Жду ту же плату. Если телефон подключается автоматически, закройте XiaoXiang.":
    state.sample?"Сначала освободите Bluetooth на ПК. Дождитесь сообщения о готовности и откройте «Белый слон».":
    "Для передачи соединения нужен свежий замер. Если плата уже занята телефоном, остановите поиск через «Подключение».");
  text("handoffButton",phase==="ready"?"Вернуть на ПК":"Освободить для телефона");
  controlButton.disabled=pending||!state.running||state.stopping||
    (phase==="ready"?false:!!phase||!state.sample);
  const refs=referencePoints(),keys=Object.keys(refs),sel=$("comparePoint");
  $("comparePause").hidden=!(state.before&&state.after);
  if(sel.dataset.keys!==keys.join(",")){
    const old=sel.value;
    sel.replaceChildren(...keys.map(k=>new Option(refs[k][0],k)));
    if(refs[old])sel.value=old;
    else if(!phase&&!refs.before&&refs.current)sel.value="current";
    if(old!==sel.value)$("comparison").hidden=true;
    sel.dataset.keys=keys.join(",");
  }
  for(const opt of sel.options){
    if(opt.textContent!==refs[opt.value][0])opt.textContent=refs[opt.value][0];
  }
  const point=refs[sel.value]?.[1],n=point?.cells.length??0;
  $("phoneReview").hidden=!n;
  $("needReference").hidden=!!n;
  $("screenFile").disabled=$("manual").disabled=$("fillPhone").disabled=!n;
  $("chooseLabel").setAttribute("aria-disabled",!n);
  if(!n)return;
  if($("phoneCells").childElementCount!==n){
    clearComparison();
    $("phoneCells").replaceChildren(...point.cells.map((_,i)=>{
      const label=node("label","№"+(i+1)),input=node("input");
      input.inputMode="decimal";input.maxLength=8;input.placeholder="—";
      input.oninput=()=>{input.removeAttribute("aria-invalid");editPhone()};
      label.append(input);
      return label;
    }));
  }
  text("compareHint","ПК · "+timeOf(point.time)+" · "+fmt(point.v,2,"В")+" · "+signed(point.a,2,"А")+
    (sel.value==="current"&&!snapshot?" · Зафиксируется при нажатии «Сравнить».":""));
}
$("handoffButton").onclick=()=>control(state.handoff==="ready"?"resume":"phone");
$("comparePoint").onchange=()=>{$("comparison").hidden=true;renderPhone()};

function editPhone(){
  importTicket++;
  $("comparison").hidden=true;
  text("screenStatus","");text("screenError","");
}
$("voltText").oninput=editPhone;
function clearComparison(){
  importTicket++;
  if($("screenImage").src)URL.revokeObjectURL($("screenImage").src);
  $("screenImage").removeAttribute("src");
  $("screenImage").classList.remove("zoom");
  $("screenFile").value=$("voltText").value="";
  $("comparison").hidden=$("manualBox").hidden=$("screenPreview").hidden=true;
  for(const input of $("phoneCells").querySelectorAll("input")){
    input.value="";input.removeAttribute("aria-invalid");
  }
  $("compareRows").replaceChildren();
  text("screenStatus","");text("screenError","");
}
$("clearPhone").onclick=clearComparison;
$("screenImage").onclick=()=>$("screenImage").classList.toggle("zoom");
$("manual").onclick=()=>{
  $("manualBox").hidden=!$("manualBox").hidden;
  if(!$("manualBox").hidden)$("voltText").focus();
};

function cellValue(raw){
  const s=raw.trim().replace(/\s*(?:[мm]?[вvb])$/iu,"").replace(",",".");
  if(/^[1-9]\d{3}$/.test(s))return Number(s);
  if(/^\d\.\d{1,3}$/.test(s)&&Number(s)>0)return Math.round(Number(s)*1000);
  return null;
}
function fillInputs(values,note){
  const inputs=[...$("phoneCells").querySelectorAll("input")];
  const count=values.filter(Number.isFinite).length;
  $("comparison").hidden=true;
  inputs.forEach((field,i)=>{
    field.value=values[i]??"";
    field.setAttribute("aria-invalid",!field.value);
  });
  text("screenStatus","Заполнено "+count+" из "+inputs.length+". "+note);
  text("screenError",count===inputs.length?"":"Проверьте номера и дополните пустые поля.");
}
function fillText(){
  const n=$("phoneCells").childElementCount;
  const raw=$("voltText").value.trim();
  const numbered=[...raw.matchAll(/(?:^|[\s;|])(?:№|#)?\s*(\d{1,2})\s*(?:[:)=]|\s)\s*(\d[.,]\d{1,3}|[1-9]\d{3})(?!\d)/g)];
  const plain=[...raw.matchAll(/(?<![\d.,+-])(?:\d[.,]\d{1,3}|[1-9]\d{3})(?!\d)/g)];
  const values=Array(n).fill(null);
  if(numbered.length&&numbered.length===plain.length){
    for(const [,index,value] of numbered){
      const i=Number(index)-1;
      if(i<0||i>=n||values[i]!=null){
        text("screenError","Номера групп повторяются или выходят за пределы сборки.");return;
      }
      values[i]=cellValue(value);
    }
    fillInputs(values,"По указанным номерам.");
  }else if(numbered.length){
    text("screenError","Укажите номер для каждой группы или вставьте только напряжения по порядку.");
  }else if(plain.length===n){
    fillInputs(plain.map(m=>cellValue(m[0])),"По порядку в тексте. Проверьте нумерацию.");
  }else{
    text("screenError","Найдено напряжений "+plain.length+", нужно "+n+". Уберите лишние числа или введите значения прямо в поля.");
  }
}
$("fillPhone").onclick=()=>{editPhone();fillText()};

async function importScreen(file){
  if(!file||$("screenFile").disabled)return;
  if(!["image/png","image/jpeg"].includes(file.type)||file.size>8*1024*1024){
    text("screenError","Выберите файл PNG или JPEG размером до 8 МБ.");return;
  }
  clearComparison();
  const ticket=importTicket;
  $("screenImage").src=URL.createObjectURL(file);
  $("screenPreview").hidden=false;
  text("screenStatus","Распознаю снимок в Windows…");
  try{
    const n=$("phoneCells").childElementCount;
    const r=await fetch("/api/screen?groups="+n,{method:"POST",body:file,signal:AbortSignal.timeout(26000)});
    const data=await r.json();
    if(ticket!==importTicket)return;
    if(!r.ok)throw Error(data.error);
    $("voltText").value=data.text;
    fillInputs(data.cells,data.note);
    if(data.error){text("screenError",data.error);$("manualBox").hidden=false}
  }catch(e){
    if(ticket!==importTicket)return;
    text("screenStatus","");
    text("screenError",e.name==="Error"?e.message:"Не удалось распознать снимок. Введите значения вручную.");
  }
}
$("screenFile").onchange=e=>importScreen(e.target.files[0]);
document.addEventListener("paste",e=>{
  if(page!=="phone")return;
  const file=e.clipboardData?.files[0];
  if(file?.type.startsWith("image/")){e.preventDefault();importScreen(file)}
});

function compareReadings(left,right,first,second){
  if(!left||!right||left.cells.length!==right.cells.length||
     (right.address&&left.address&&left.address!==right.address)){
    text("screenError","Для сверки нужны замеры одной батареи с одинаковым числом групп.");return;
  }
  const diff=right.cells.map((mv,i)=>mv-left.cells[i]),mid=median(diff);
  const largest=Math.max(...diff.map(Math.abs));
  const extreme=diff.map((v,i)=>Math.abs(v)===largest?"№"+(i+1):null).filter(Boolean);
  const spread=a=>mv(Math.max(...a)-Math.min(...a));
  text("screenError","");
  text("refTitle",first);text("otherTitle",second);
  text("compareTime",second+" − "+first+" · "+timeOf(left.time)+" · "+signed(left.a,2,"А")+
    (right.time?" → "+timeOf(right.time)+" · "+signed(right.a,2,"А"):" на ПК"));
  facts("compareStats",[
    ["Разброс · "+first,spread(left.cells)],["Разброс · "+second,spread(right.cells)],
    ["Медиана разниц",delta(mid)],["Наибольшая разница",mv(largest),largest?"blue":""],
    ["Группы с макс. разницей",largest?extreme.join(", "):"Нет различий"]
  ]);
  $("compareRows").replaceChildren(...diff.map((change,i)=>{
    const row=rowOf(["№"+(i+1),groupV(left.cells[i]),groupV(right.cells[i]),delta(change),delta(change-mid)]);
    if(largest&&Math.abs(change)===largest)row.className="blue";
    return row;
  }));
  $("comparison").hidden=false;
  $("comparison").scrollIntoView({block:"start"});
}
$("comparePause").onclick=()=>compareReadings(state.before,state.after,"До паузы","После паузы");
$("compareScreen").onclick=()=>{
  const ref=referencePoints()[$("comparePoint").value];
  const inputs=[...$("phoneCells").querySelectorAll("input")];
  const cells=inputs.map(field=>cellValue(field.value));
  inputs.forEach((field,i)=>field.setAttribute("aria-invalid",cells[i]==null));
  if(cells.includes(null)){
    text("screenError","Заполните все группы. Например, 3820 мВ или 3,820 В.");
    inputs[cells.indexOf(null)].focus();return;
  }
  if(ref)compareReadings(ref[1],{cells},"ПК","Телефон");
};
