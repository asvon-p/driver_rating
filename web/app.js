const $ = (s, base = document) => base.querySelector(s);
const html = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const root = $("#workspace"), api = "/api/image-comparisons", roles = ["A","B"];
const names = ["일반 운전","오른손 문자 입력","오른손 통화","왼손 문자 입력","왼손 통화","라디오 조작","음료 마시기","뒤로 팔 뻗기","머리 손질·화장","동승자와 대화"];
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
let generation = 0, draft = [], draftTitle = "", current = null, selected = 0, heatUrls = [], historyOffset = 0;
let draftScope = "", draftDriver = "", batchId = "", driverFilter = "", listView = "showcase";
function modelName(value) { return String(value ?? "").replace(/\bR10KF\b/gi, "ResNet"); }
function notice(msg = "") { $("#message").textContent = msg; $("#message").hidden = !msg; }
function badge(g) { return g ? `<span class="badge ${g==="안전 운전"?"safe":g==="일반 운전"?"mid":"risk"}">${html(g)}</span>` : ""; }
function fmt(n) { return n == null ? "—" : n.toFixed(1); }
function points(n,r) {
  if(n == null) return "—";
  for (const v of [r.safe,r.ordinary]) if(n < v && Number(n.toFixed(1)) >= v) return `${v}점 미만`;
  return `${fmt(n)}점`;
}
function options(values, active) { return values.map(([v,t])=>`<option value="${html(v)}" ${String(v)===String(active)?"selected":""}>${html(t)}</option>`).join(""); }
function clearHeat() { heatUrls.forEach(URL.revokeObjectURL); heatUrls=[]; }
function clearDraft() { draft.forEach(p=>URL.revokeObjectURL(p.url)); draft=[]; draftTitle=""; draftDriver=""; batchId=crypto.randomUUID(); }
async function request(path, config={}) {
  const res=await fetch(path,{cache:"no-store",...config});
  if(!res.ok){
    const data=await res.json().catch(()=>({}));
    throw Error(typeof data.detail==="string"?data.detail:`요청 실패 (${res.status})`);
  }
  return res;
}
const json = async (path,config) => (await request(path,config)).json();
window.addEventListener("hashchange",route);
async function route(){
  const token=++generation; clearHeat(); current=null; notice();
  const key=location.hash.slice(1)||"showcase";
  const activeNav = key === "history" ? "showcase" : (["new","showcase"].includes(key) ? key : listView);
  document.querySelectorAll("nav a").forEach(a=>{if(a.hash==="#"+activeNav)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current");});
  try{
    if(key==="new") return renderUpload(token);
    const append = /^append\/([a-f0-9-]{36})$/i.exec(key);
    if(append){
      const target=await json(`${api}/${append[1]}`);
      if(token!==generation)return;
      if(!target.can_manage || target.state!=="completed")throw Error("사진을 추가할 수 있는 완료된 묶음을 선택하세요.");
      return renderUpload(token,target);
    }
    root.textContent="결과를 불러오는 중…";
    if(key==="history" || key==="showcase") return await history(token);
    if(!/^case\/[a-f0-9-]{36}$/i.test(key)) { location.hash="showcase";return; }
    const id=key.slice(5); selected=0;
    while(token===generation){
      const data=await json(`${api}/${id}`);
      if(token!==generation)return;
      if(data.state==="completed"){current=data; renderCase();return;}
      if(data.state==="failed"){
        root.innerHTML=`<div class="panel"><h2>${html(data.title)}</h2><p>${html(data.error||"분석 실패")}</p>${data.can_manage?'<button id="reanalyze">현재 모델로 전체 재분석</button>':""}${testLog(data)}<p><a href="#history">저장된 결과 열기</a></p></div>`;
        const retry = $("#reanalyze");
        if (retry) retry.onclick=()=>reanalyzeBundle(data,retry);
        return;
      }
      root.innerHTML=`<div class="panel"><h2>${html(data.title)}</h2><p>사진 묶음을 분석하고 있습니다. ${data.processed} / ${data.photo_count}장</p><progress max="${data.photo_count}" value="${data.processed}"></progress>${testLog(data)}<p><a href="#history">저장된 결과 열기</a></p></div>`;
      await wait(750);
    }
  }catch(e){if(token===generation){root.textContent="";notice(e.message);}}
}
function renderUpload(token, target=null){
  const scope=target?.id || "new";
  if(scope!==draftScope){clearDraft();draftScope=scope;}
  const previous=target?.photo_count || 0;
  root.innerHTML=`<div class="top"><div><h1>${target?"사진 추가":"새 사진 묶음 분석"}</h1><p class="muted">${target?html(target.title)+" · 기존 "+previous+"장 다음으로 이어집니다.":"운전자 기록은 사진 한 장으로 시작하고, 다음 관찰을 같은 묶음에 추가할 수 있습니다."}</p></div>
  <a class="button" href="${target?"#case/"+target.id:"#history"}">${target?"묶음으로 돌아가기":"저장된 결과 열기"}</a></div>
  <div class="panel upload"><label>운전자 이름 또는 별칭<input id="driverName" maxlength="80" placeholder="예: 운전자 김01" value="${html(target?.driver_name || draftDriver)}" ${target?.driver_name?"readonly":""}></label>
  ${target?"":`<label>묶음 제목<input id="title" maxlength="120" placeholder="예: 11월 운전 관찰" value="${html(draftTitle)}"></label>`}
  <label>JPG · PNG 사진 선택<input id="files" type="file" multiple accept="image/jpeg,image/png"></label><small>한 번에 최대 24장 · 사진당 10 MiB, 전체 전송 48 MiB · 오래된 사진부터 정렬하세요.</small>
  <p class="muted">등록한 사진과 분석 결과는 모든 방문자가 확인하고 함께 관리할 수 있습니다.</p>
  <div id="ordered"></div><p id="modelNote" class="muted" hidden></p><div class="top"><span id="health" class="muted">모델 상태 확인 중…</span><button class="primary" id="submit" disabled>${target?"사진 추가하고 EMA 갱신":"분석 실행"}</button></div></div>`;
  if($("#title"))$("#title").oninput=e=>draftTitle=e.target.value;
  $("#driverName").oninput=e=>{draftDriver=e.target.value; batchId=crypto.randomUUID();};
  let ready=false, busy=false;
  function sync(){ $("#submit").disabled=!ready || busy || !draft.length; }
  function entries(){
    $("#ordered").innerHTML=draft.map((p,i)=>`<div class="entry" data-key="${p.id}"><img src="${p.url}" alt=""><div><strong>${previous+i+1}. ${html(p.file.name)}</strong>
    <div class="fields"><label>카메라 시점<select data-field="view">${options(["미지정","기존 옆 시점","측면","정면"].map(x=>[x,x]),p.view)}</select></label>
    <label>검수 정답<select data-field="truth">${options([["","미확정"],...names.map((n,i)=>[i,`c${i} · ${n}`])],p.truth??"")}</select></label></div>
    <details><summary>사진 출처</summary><input data-field="source" maxlength="500" aria-label="사진 출처" value="${html(p.source)}"></details></div>
    <div class="order"><button data-action="up" ${i===0?"disabled":""} aria-label="위로 이동">↑</button> <button data-action="down" ${i===draft.length-1?"disabled":""} aria-label="아래로 이동">↓</button> <button data-action="remove">제거</button></div></div>`).join("");
    sync();
  }
  $("#ordered").oninput=e=>{const field=e.target.dataset.field;if(!field || busy)return;batchId=crypto.randomUUID();const p=draft.find(x=>x.id===e.target.closest(".entry").dataset.key);p[field]=field==="truth"?(e.target.value===""?null:Number(e.target.value)):e.target.value;};
  $("#ordered").onclick=e=>{const action=e.target.dataset.action;if(!action || busy)return;
    batchId=crypto.randomUUID();
    const i=draft.findIndex(p=>p.id===e.target.closest(".entry").dataset.key);const [p]=draft.splice(i,1);
    if(action==="remove")URL.revokeObjectURL(p.url);else draft.splice(action==="up"?i-1:i+1,0,p);entries();};
  $("#files").onchange=e=>{
    if(busy)return;
    const list=[...e.target.files]; e.target.value=""; batchId=crypto.randomUUID();
    if(draft.length+list.length>24 || list.some(f=>f.size>10*1024*1024) || [...draft.map(p=>p.file),...list].reduce((s,f)=>s+f.size,0)>=48*1024*1024){notice("사진 수 또는 업로드 용량이 한도를 초과합니다.");return;}
    for(const file of list)draft.push({id:crypto.randomUUID(),file,url:URL.createObjectURL(file),view:"미지정",truth:null,source:""});
    notice();entries();
  };
  $("#submit").onclick=async()=>{
    if(busy)return;busy=true;sync();notice("사진을 전송하고 있습니다.");
    const form=new FormData();
    form.set("driver_name",(target?.driver_name || draftDriver).trim());
    if(target){
      form.set("base_count",String(previous));
      form.set("batch_id",batchId);
    }else form.set("title",draftTitle.trim() || (draftDriver.trim()?draftDriver.trim()+" 운전 기록":"사진 묶음"));
    form.set("order",JSON.stringify(draft.map(p=>({id:p.id,name:p.file.name,view:p.view,truth:p.truth,source:p.source}))));
    draft.forEach(p=>form.append("files",p.file,p.id));
    try{const data=await json(target?`${api}/${target.id}/photos`:api,{method:"POST",body:form});if(token===generation){clearDraft();location.hash="case/"+data.id;}}
    catch(e){if(token===generation){notice(e.message);busy=false;sync();}}
  };
  entries();
  (async()=>{while(token===generation){try{const s=await json("/api/admin/status");if(token!==generation)return;
    ready=s.state==="ready" && Object.values(s.model||{}).some(m=>m.version);
    if(target && ready && roles.some(r=>target.models[r].version && !s.model[r].version)){
      ready=false; $("#modelNote").hidden=false;$("#modelNote").textContent="기존 두 모델이 준비되면 추가할 수 있습니다.";
    }else if(target && ready && roles.some(r=>target.models[r].version!==s.model[r].version)){
      $("#modelNote").hidden=false;$("#modelNote").textContent="모델이 바뀌었습니다. 기존 사진과 추가 사진을 현재 모델로 계산해 별도 공유 묶음에 저장합니다.";
    }
    $("#health").textContent=s.model?roles.map(r=>`${r} · ${modelName(s.model[r].name)}${s.model[r].error?" (준비 중)":""}`).join("  /  "):(s.message||"모델 준비 중");sync();
    if(ready)return;}catch(e){if(token===generation)notice(e.message);}await wait(2200);}})();
}
function imgPath(d,p){return `${api}/${d.id}/photos/${p.id}`;}
function stateLabel(s){return ({completed:"완료",queued:"대기",running:"분석 중",failed:"실패"})[s]||s;}
async function deleteBundle(d){
  const driver=d.driver_name?d.driver_name+" · ":"";
  const title=`‘${driver}${d.title}’`;
  const question = `${title} 묶음을 영구 삭제할까요? 사진 ${d.photo_count}장과 점수, Grad-CAM이 함께 삭제되며 모든 방문자의 목록에서 사라집니다.`;
  if(!confirm(question))return;
  try{
    await json(`${api}/${d.id}`,{method:"DELETE"});
    historyOffset=0;
    if(["#history","#showcase",""].includes(location.hash))await route();else location.hash=listView;
  }catch(e){notice(e.message);}
}
async function history(token){
  listView="showcase";
  const query=new URLSearchParams({offset:String(historyOffset),driver:driverFilter});
  let rows=await json(`${api}?${query}`);if(token!==generation)return;
  root.innerHTML=`<div class="top"><div><h1>공통 결과</h1><p class="muted">공동 테스트 공간입니다. 모든 방문자가 사진 추가·재판정·삭제를 함께 사용할 수 있습니다.</p></div><a class="button primary" href="#new">새 묶음 분석</a></div>
  <section class="panel"><form id="findDriver" class="row"><label>운전자 찾기<input id="driverQuery" type="search" maxlength="80" value="${html(driverFilter)}" placeholder="이름 또는 별칭"></label><button>검색</button>${driverFilter?'<button type="button" id="resetDriver">전체 보기</button>':""}</form>
  <div id="historyRows"></div>
  <div class="actions"><button id="prev">이전</button><button id="next">다음</button></div>
  <small id="historySync" class="muted">새 분석 결과를 자동으로 갱신합니다.</small></section>`;
  function renderRows(){
    $("#historyRows").innerHTML=rows.map(d=>`<div class="history-row"><a class="history" href="#case/${d.id}"><img alt="" loading="lazy" src="${imgPath(d,{id:d.cover})}?thumb=true"><div><strong>${d.showcase?"★ ":""}${html(d.title)}</strong><br><small>${html(d.driver_name||"운전자 미지정")} · ${d.photo_count}장 · ${stateLabel(d.state)}</small></div><span class="end">${d.summary&&d.state==="completed"?roles.map(r=>`${r} ${badge(d.summary.models[r].grade)||"보류"}`).join("　"):""}</span></a>
    ${d.can_manage?`<div class="row">${d.state==="completed"?`<a class="button" href="#append/${d.id}">사진 추가</a>`:""}<button class="danger" data-delete="${d.id}">삭제</button></div>`:""}</div>`).join("")||"<p>조건에 맞는 사진 묶음이 없습니다.</p>";
    root.querySelectorAll("[data-delete]").forEach(b=>b.onclick=()=>deleteBundle(rows.find(d=>d.id===b.dataset.delete)));
    $("#prev").disabled=historyOffset===0;
    $("#next").disabled=rows.length<25;
  }
  renderRows();
  $("#findDriver").onsubmit=e=>{e.preventDefault();driverFilter=$("#driverQuery").value.trim();historyOffset=0;route();};
  if($("#resetDriver"))$("#resetDriver").onclick=()=>{driverFilter="";historyOffset=0;route();};
  $("#prev").onclick=()=>{historyOffset=Math.max(0,historyOffset-25);route();};$("#next").onclick=()=>{historyOffset+=25;route();};
  while(token===generation){
    await wait(5000);if(token!==generation)return;
    if(document.hidden)continue;
    try{
      const updated=await json(`${api}?${query}`);if(token!==generation)return;
      if(JSON.stringify(updated)!==JSON.stringify(rows)){rows=updated;renderRows();}
      $("#historySync").textContent="새 분석 결과를 자동으로 갱신합니다.";
    }catch(e){
      if(token!==generation)return;
      $("#historySync").textContent="목록을 갱신하지 못했습니다. 연결되면 다시 확인합니다.";
    }
  }
}

function observationChange(s) {
  if (s.valid < 2) return s.valid ? "유효 사진 2장부터 비교할 수 있습니다." : "비교할 유효 사진이 없습니다.";
  if (s.change === 0) return "0점 · 변화 없음";
  const magnitude = Math.abs(s.change);
  return `${magnitude < 0.05 ? "0.1점 미만" : fmt(magnitude) + "점"} ${s.change > 0 ? "상승" : "하락"}`;
}

function summaryCard(d,r){
  const s=d.summary.models[r], m=d.models[r], label=s.valid>=2?"최종 EMA":s.valid===1?"사진 점수":"점수 보류";
  const holds = new Map();
  for (const photo of d.photos) {
    const result = photo.results[r];
    if (result.score != null) continue;
    const reason = result.reason || "저장된 사유 없음";
    holds.set(reason, (holds.get(reason) || 0) + 1);
  }
  const holdReasons = [...holds].map(([reason,count]) => `${html(reason)} ${count}장`).join(" · ");
  const repeat=Object.entries(s.actions).filter(([,ids])=>ids.length>=2).map(([n,ids])=>`${html(d.rules.classes[n])} ${ids.length}회 (${ids.join(", ")}번)`);
  const last=s.last?d.photos[s.last-1].results[r]:null;
  return `<article class="model ${r==="B"?"b":""}"><h2>${r} · ${html(modelName(m.name))}</h2>
  <div>${label} <span class="number">${points(s.ema,d.rules)}</span> ${badge(s.grade)}</div>
  <p class="score-change">첫 관찰 대비 <strong>${observationChange(s)}</strong></p>
  <details class="observation-details"><summary aria-label="모델 ${r} 추가 정보">추가 정보</summary>
  <p>판정 사진 ${s.valid}/${s.total}장 (${fmt(100*s.valid/s.total)}%) · 마지막 유효 사진 ${last ? s.last+"번" : "없음"}</p>
  ${holdReasons ? `<p class="muted">보류 사유 · ${holdReasons}</p>` : ""}
  <p>반복 자세 · ${repeat.join(" / ") || "반복 관찰 없음"}<br>가장 최근 관찰 · ${last ? `${html(d.rules.classes[last.label])} (${s.last}번)` : "없음"}</p>
  </details></article>`;
}
async function rescoreBundle(d, button) {
  const limits = d.current_thresholds;
  if (!window.confirm(`「${d.title}」의 사진 ${d.photo_count}장 모두를 재판정할까요?\nA·B의 사진 점수, 등급과 EMA를 다시 계산합니다.\n현재 기준은 안전 ${limits.safe}점 이상, 일반 ${limits.ordinary}점 이상 ${limits.safe}점 미만, 위험 ${limits.ordinary}점 미만입니다.`)) return;
  button.disabled = true;
  try {
    const result = await json(`${api}/${d.id}/rescore?photo_count=${d.photo_count}`, {method:"POST"});
    if (current !== d) return;
    const updated = await json(`${api}/${d.id}`);
    if (current !== d) return;
    if (updated.state !== "completed") return route();
    current = updated;
    renderCase(selected);
    if (result.changed) $(".test-log").open = true;
    notice(result.changed ? `사진 ${updated.photo_count}장의 A·B 점수와 EMA를 현재 기준으로 재판정했습니다.` : "이미 현재 기준으로 판정된 묶음입니다.");
  } catch (error) {
    if (current === d) notice(error.message);
  } finally {
    button.disabled = false;
  }
}

async function reanalyzeBundle(d, button) {
  if (!window.confirm(`「${d.title}」의 사진 ${d.photo_count}장을 현재 A·B 모델로 다시 분석할까요?\n이 묶음의 자세 예측, 점수와 EMA를 새 결과로 갱신하며, Grad-CAM은 새 예측으로 다시 생성합니다.`)) return;
  const token = generation;
  button.dataset.requestId ||= crypto.randomUUID();
  button.disabled = true;
  try {
    const query = new URLSearchParams({request_id:button.dataset.requestId,photo_count:String(d.photo_count)});
    await json(`${api}/${d.id}/reanalyze?${query}`, {method:"POST"});
    if (token === generation) await route();
  } catch (error) {
    if (token === generation) notice(error.message);
  } finally {
    button.disabled = false;
  }
}

function ruleChanges(before, after) {
  const changes = [];
  for (const [key, label] of [["safe","안전 운전 하한"],["ordinary","일반 운전 하한"],["alpha","EMA α"]]) {
    if (before[key] !== after[key]) changes.push(`${label} ${before[key]} → ${after[key]}`);
  }
  after.risks.forEach((risk, index) => {
    if (before.risks?.[index] !== risk) changes.push(`c${index} ${after.classes[index]} 위험도 ${before.risks?.[index] ?? "미기록"} → ${risk}`);
  });
  after.classes.forEach((name, index) => {
    if (before.classes?.[index] !== name) changes.push(`c${index} 자세명 ${before.classes?.[index] ?? "미기록"} → ${name}`);
  });
  if (before.version !== after.version) changes.push("점수 계산 방식 변경");
  return changes;
}

function criteria(rules) {
  return `안전 운전 ${html(rules.safe)}점 이상 · 일반 운전 ${html(rules.ordinary)}점 이상 ${html(rules.safe)}점 미만 · 위험 운전 ${html(rules.ordinary)}점 미만`;
}

function testLog(d) {
  const labels = {submitted:"분석 요청", photos_added:"사진 추가 요청", completed:"분석 완료",
    reanalysis_requested:"전체 재분석 요청", rescored:"기준 변경 재판정 완료", failed:"분석 실패", legacy_created:"기존 묶음 생성", legacy_photos_added:"기존 마지막 사진 추가"};
  const events = d.events || [];
  const rows = events.map(event => {
    const info = event.details, parts = [];
    if (info.added_count != null) parts.push(`사진 ${info.added_count}장 추가`);
    if (info.photo_count != null) parts.push(`전체 ${info.photo_count}장`);
    if (event.kind === "rescored" || event.kind === "reanalysis_requested") parts.push(...ruleChanges(info.previous_rules, info.rules));
    if (event.kind === "reanalysis_requested") {
      const changed = roles.filter(role=>info.previous_versions[role] !== info.versions[role]);
      parts.push(changed.length ? `모델 ${changed.join("·")} 교체 반영 · A·B 전체 추론` : "현재 A·B 모델로 전체 추론");
    }
    const time = new Date(event.occurred_at).toLocaleString("ko-KR", {
      timeZone:"Asia/Seoul", year:"numeric", month:"2-digit", day:"2-digit",
      hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false
    });
    return `<tr><td><time datetime="${html(event.occurred_at)}">${html(time)}</time></td>
      <td>${html(labels[event.kind] || event.kind)}</td><td>${parts.map(html).join("<br>") || "—"}</td></tr>`;
  }).join("");
  return `<details class="test-log"><summary>테스트 로그 보기</summary><p class="muted">한국시간 · 최신 기록부터 표시합니다.</p>
    ${events.some(event=>event.kind.startsWith("legacy_")) ? '<p class="muted">기존 기록의 생성·마지막 추가 시각입니다. 로그 기능 추가 전 분석 완료·재판정 시각은 저장된 기록이 없습니다.</p>' : ""}
    ${rows ? `<div class="scroll"><table><thead><tr><th>시각</th><th>작업</th><th>내용</th></tr></thead><tbody>${rows}</tbody></table></div>` : "<p>기록된 작업이 없습니다.</p>"}</details>`;
}

function renderCase(photoIndex){
  const d=current,s=d.summary,policy=d.rules;clearHeat();
  root.innerHTML=`<div class="top"><div><h1>${html(d.title)}</h1><p class="muted">${html(d.driver_name||"동일 운전자 가정")} · 관찰 순서 · ${d.photo_count}장</p></div><div class="row">${d.can_manage?`<a class="button primary" href="#append/${d.id}">사진 추가</a><button id="reanalyze">현재 모델로 전체 재분석</button>`:""}<a href="#${listView}" class="button">목록으로</a></div></div>
  <div class="criteria"><strong>판정 기준 · 이 결과에 적용</strong><p>${criteria(policy)}</p></div>
  ${d.rules_changed ? `<div class="policy-update"><p><strong>변경된 판정 기준</strong></p><p>${criteria(d.current_rules)}</p>
    <ul>${ruleChanges(policy,d.current_rules).map(change=>`<li>${html(change)}</li>`).join("")}</ul>
    ${d.can_manage ? '<button id="rescore">이 묶음 전체 재판정</button>' : "<p>결과를 다시 열어 관리 기능을 확인하세요."}</div>` : ""}
  ${testLog(d)}
  <div class="stack"><div class="grid2">${roles.map(r=>summaryCard(d,r)).join("")}</div>
  <section class="panel"><div class="top"><h2>EMA 흐름</h2><span><b style="color:#167c6b">● 모델 A</b>　<b style="color:#a15c19">◆ 모델 B</b></span></div>
  <canvas class="chart" aria-label="사진 순서별 모델 A와 B의 EMA. 아래 계산 표와 사진 선택으로 같은 데이터를 확인할 수 있습니다."></canvas>
  <p>공통 사진 기준 B − A <b>${s.common.delta==null?"비교할 사진 부족":fmt(s.common.delta)+"점"}</b></p>
  <details><summary>EMA 계산 보기</summary><p>공통 판정 사진 ${s.common.count}장 · α = ${policy.alpha}. 유효 사진마다 이전 관찰 가중치를 ${(1-policy.alpha).toFixed(2)}배로 줄이고 가중치 합으로 나눕니다. 빈칸은 보류된 관찰입니다.</p>
  <div class="scroll"><table><thead><tr><th>순번</th><th>A 사진 / EMA</th><th>A 비중</th><th>B 사진 / EMA</th><th>B 비중</th></tr></thead><tbody>${d.photos.map((p,i)=>`<tr><td>${i+1}</td>${roles.map(r=>`<td>${p.results[r].score??"—"} / ${points(s.models[r].trace[i],policy)}</td><td>${s.models[r].weights[i]==null?"—":fmt(100*s.models[r].weights[i])+"%"}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details></section>
  <section class="panel"><h2>사진별 판단</h2><div class="thumbs">${d.photos.map((p,i)=>`<button data-select="${i}" aria-label="${i+1}번 사진 선택"><img alt="" loading="lazy" src="${imgPath(d,p)}?thumb=true">${i+1}번</button>`).join("")}</div><div id="photoDetail"></div></section>
  <section id="evidence" class="panel" aria-labelledby="evidenceTitle"></section>
  <div class="actions"><button id="pin" ${d.can_manage?"":"hidden"}>${d.showcase?"상단 고정 해제":"상단에 고정"}</button><button id="prep">선택 사진의 양쪽 Grad-CAM 저장</button><button id="delete" ${d.can_manage?"":"hidden"}>묶음 삭제</button></div></div>`;
  $(".thumbs").onclick=e=>{const t=e.target.closest("[data-select]");if(t)selectPhoto(Number(t.dataset.select));};
  $("#pin").onclick=async e=>{try{const v=await json(`${api}/${d.id}/pin?pinned=${!d.showcase}`,{method:"PUT"});d.pinned=v.pinned;d.showcase=v.showcase;e.target.textContent=d.showcase?"상단 고정 해제":"상단에 고정";notice(d.showcase?"상단에 고정했습니다. 모든 방문자의 첫 화면에 표시됩니다.":"상단 고정을 해제했습니다. 결과는 계속 공유됩니다.");}catch(ex){notice(ex.message);}};
  const reanalyze = $("#reanalyze");
  if (reanalyze) reanalyze.onclick=()=>reanalyzeBundle(d,reanalyze);
  const rescore = $("#rescore");
  if (rescore) rescore.onclick=()=>rescoreBundle(d,rescore);
  $("#delete").onclick=()=>deleteBundle(d);
  $("#prep").onclick=()=>roles.forEach(r=>{const b=$("#cam"+r);if(!b.disabled && !b.dataset.loaded)b.click();});
  selectPhoto(photoIndex ?? (d.driver_name || d.last_added ? d.photos.length-1 : 0));
}
function probabilityText(probability) {
  return probability == null ? "—" : `${(100 * probability).toFixed(2)}%`;
}

function confidenceDetails(d, photo) {
  const summaries = roles.map(role => {
    const result = photo.results[role];
    if (!result.probabilities) return `<p>모델 ${role} · 저장된 예측 확률 없음</p>`;
    const top = result.probabilities.map((prob,label) => ({prob,label})).sort((a,b) => b.prob - a.prob).slice(0,2);
    const candidates = top.map(({prob,label},i) => `${i+1}순위 ${html(d.rules.classes[label])} ${probabilityText(prob)}`);
    return `<p><b>모델 ${role}</b> · ${candidates.join(" / ")}</p>`;
  }).join("");
  const rows = d.rules.classes.map((name,label) => `<tr><th scope="row">c${label} · ${html(name)}</th>
    ${roles.map(role => `<td>${probabilityText(photo.results[role].probabilities?.[label])}</td>`).join("")}</tr>`).join("");
  return `<details class="evidence-details"><summary>신뢰도 보기</summary>
    <p>각 모델이 10가지 자세에 부여한 예측 확률입니다. 사진 점수는 1순위 자세의 위험도로 계산합니다.</p>
    ${summaries}<div class="scroll"><table><thead><tr><th>자세</th><th>모델 A</th><th>모델 B</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

function inputPreviews(d, photo) {
  const groups = new Map(), messages = [];
  for (const role of roles) {
    const spec = d.models[role].input_spec;
    if (photo.results[role].label == null || !spec) {
      messages.push(`<p>모델 ${role} · ${photo.results[role].label == null ? "이 사진의 자세 예측 없음" : "당시 입력 설정을 확인할 수 없음"}</p>`);
      continue;
    }
    const key = `${spec.size}/${spec.zoom}`;
    if (!groups.has(key)) groups.set(key,{...spec, roles:[]});
    groups.get(key).roles.push(role);
  }
  const previews = [...groups.values()].map(group => {
    const {size, zoom} = group, path = `${imgPath(d,photo)}/input/${group.roles[0]}`;
    const figure = (view, caption) => `<figure><figcaption>${caption}</figcaption>
      <img data-src="${path}/${view}" width="${size}" height="${size}" alt="${caption}"></figure>`;
    const full = figure("full",`전체 입력 · ${size}×${size}`);
    const cropped = zoom === size ? "" : figure("zoom",`확대 입력 · ${zoom}×${zoom}에서 중앙 ${size}×${size}`);
    return `<h3>모델 ${group.roles.join("·")}</h3>${cropped ? "" : "<p>이 모델은 전체 사진만 사용했습니다.</p>"}
      <div class="grid2 input-views">${full}${cropped}</div>`;
  }).join("");
  return `<details class="evidence-details" id="inputPreview"><summary>모델 입력 이미지 보기 · 전체 / 확대</summary>
    ${previews}${messages.join("")}</details>`;
}

function modelEvidence(d, photo, index, role) {
  const rules = d.rules, result = photo.results[role], summary = d.summary.models[role];
  const accepted = result.score != null;
  const reason = accepted
    ? `${html(rules.classes[result.label])}의 위험도 ${result.risk} → 100 − ${result.risk} = <b>${result.score}점</b> ${badge(result.grade)}`
    : `<b>판정 보류</b> · ${html(result.reason || "저장된 사유 없음")}`;
  const weight = summary.weights[index];
  return `<article class="model ${role === "B" ? "b" : ""}"><h3>모델 ${role} · ${html(modelName(d.models[role].name))}</h3>
    <p>${reason}</p>
    <p>${accepted ? `이 사진까지 EMA ${points(summary.trace[index],rules)} · 최종 EMA에서 이 사진의 비중 ${fmt(100 * weight)}%` : "이 사진은 EMA 계산에서 제외됩니다."}</p>
    <button id="cam${role}" ${result.label == null ? "disabled" : ""}>Grad-CAM 보기</button><div id="overlay${role}" role="status"></div></article>`;
}

function evidencePanel(d, photo, index) {
  const rules = d.rules;
  const rows = rules.classes.map((name, label) => `<tr><th scope="row">c${label} · ${html(name)}</th>
    <td>${rules.risks[label]}</td><td>${100 - rules.risks[label]}점</td></tr>`).join("");
  const truth = photo.metadata.truth;
  const errors = truth == null ? "" : roles.map(role => {
    const score = photo.results[role].score;
    return `${role} ${score == null ? "보류" : Math.abs(100 - rules.risks[truth] - score) + "점"}`;
  }).join(" · ");
  return `<h2 id="evidenceTitle">판단 근거 · ${index + 1}번 사진</h2>
    <div class="grid2">${roles.map(role => modelEvidence(d,photo,index,role)).join("")}</div>
    <details class="evidence-details"><summary>점수 계산 보기</summary>
    <p>사진 점수 = 100 − 1순위 자세의 위험도</p>
    <p>적용된 등급 경계 · 안전 ${rules.safe}점 이상, 일반 ${rules.ordinary}점 이상 ${rules.safe}점 미만, 위험 ${rules.ordinary}점 미만</p>
    ${errors ? `<p>정답 기준 점수와의 절대오차 · ${errors}</p>` : ""}
    <div class="scroll"><table><thead><tr><th>자세</th><th>위험도</th><th>사진 점수</th></tr></thead><tbody>${rows}</tbody></table></div></details>
    ${confidenceDetails(d,photo)}
    <small>Grad-CAM에서 따뜻하게 표시된 곳은 1순위 자세의 예측 확률에 기여한 영역입니다.</small>`;
}

function selectPhoto(i){
  const d=current;if(!d)return;selected=i; clearHeat();const p=d.photos[i];
  document.querySelectorAll("[data-select]").forEach((button,j)=>{
    button.classList.toggle("active",i===j);
    button.setAttribute("aria-pressed",String(i===j));
  });
  $("#photoDetail").innerHTML=`<h3>${i+1}번 · ${html(p.name)}</h3>
  <img class="photo" src="${imgPath(d,p)}" alt="${i+1}번 분석 원본">${inputPreviews(d,p)}`;
  const preview=$("#inputPreview");
  preview.ontoggle=()=>{
    if (!preview.open) return;
    for (const img of preview.querySelectorAll("img[data-src]")) {
      img.onerror=()=>{img.replaceWith(document.createTextNode("입력 이미지를 불러올 수 없습니다."));};
      img.src=img.dataset.src;
      delete img.dataset.src;
    }
  };
  $("#evidence").innerHTML=evidencePanel(d,p,i);
  roles.forEach(r=>$("#cam"+r).onclick=()=>showCam(d,p,r));drawChart();
}
async function showCam(d,p,r){
  const btn=$("#cam"+r),box=$("#overlay"+r);if(btn.dataset.loaded){box.hidden=!box.hidden;btn.textContent=box.hidden?"Grad-CAM 보기":"Grad-CAM 닫기";return;}
  btn.disabled=true;box.textContent="히트맵을 준비하고 있습니다…";
  const path=`${imgPath(d,p)}/cam/${r}`;
  try{let res=await request(path,{method:"POST"});
    while(res.status===202){if(!box.isConnected)return;await wait(650);res=await request(path);}
    if(!box.isConnected)return;
    const url=URL.createObjectURL(await res.blob());heatUrls.push(url);
    box.innerHTML=`<img class="cam-img" alt="모델 ${r}의 Grad-CAM" src="${url}"><small>모델 ${r} · c${p.results[r].label} · ${html(d.rules.cam_method)} · 따뜻한 영역이 예측에 기여했습니다.</small>`;
    btn.dataset.loaded="1";btn.textContent="Grad-CAM 닫기";
  }catch(e){box.textContent=e.message;}finally{btn.disabled=false;}
}
function drawChart(){
  const el=$(".chart");if(!el||!current)return;const data=current, n=data.photos.length, w=el.clientWidth,h=el.clientHeight;
  const ratio=window.devicePixelRatio||1;el.width=w*ratio;el.height=h*ratio;const ctx=el.getContext("2d");ctx.scale(ratio,ratio);
  const left=36,right=w-18,top=12,base=h-26;const x=i=>n===1?(left+right)/2:left+(right-left)*i/(n-1),y=v=>base-(base-top)*v/100;
  ctx.font="12px sans-serif";ctx.lineWidth=1;
  for(const v of [0,data.rules.ordinary,data.rules.safe,100]){ctx.strokeStyle="#cbd8d1";ctx.fillStyle="#43544e";ctx.fillText(v,2,y(v)+4);ctx.beginPath();ctx.moveTo(left,y(v));ctx.lineTo(right,y(v));ctx.stroke();}
  ctx.strokeStyle="#9aaea4";ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(x(selected),top);ctx.lineTo(x(selected),base);ctx.stroke();ctx.setLineDash([]);
  data.photos.forEach((p,i)=>{if(n<=15||i%Math.max(2,Math.ceil(n/12))===0||i===n-1)ctx.fillText(i+1,x(i)-4,base+18);});
  roles.forEach(r=>{const t=data.summary.models[r].trace,color=r==="A"?"#167c6b":"#a15c19"; ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=2;let last=false;
    ctx.beginPath();t.forEach((v,i)=>{if(v==null){last=false;return;}if(last)ctx.lineTo(x(i),y(v));else ctx.moveTo(x(i),y(v));last=true;});ctx.stroke();
    t.forEach((v,i)=>{if(v==null){ctx.fillText("×",x(i)-3,base-(r==="A"?2:13));return;}ctx.beginPath();if(r==="A"){ctx.arc(x(i),y(v),4,0,Math.PI*2);ctx.fill();}else{const a=x(i),b=y(v);ctx.moveTo(a,b-6);ctx.lineTo(a+6,b);ctx.lineTo(a,b+6);ctx.lineTo(a-6,b);ctx.closePath();ctx.stroke();}});});
  el.onclick=e=>selectPhoto(n===1?0:Math.max(0,Math.min(n-1,Math.round((e.offsetX-left)*(n-1)/(right-left)))));
}
window.addEventListener("resize",drawChart);
route();
