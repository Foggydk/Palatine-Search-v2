(() => {
 const get=id=>document.getElementById(id);
 const dialog=get('credentials'), button=get('refresh'), status=get('feedback');
 const storageKey='palatine.refresh.'+document.body.dataset.repo;
 const forget=document.createElement('button');
 forget.id='forget';
 forget.textContent='Забыть токен';
 button.parentElement.append(forget);

 function savedToken(){
  try{return localStorage.getItem(storageKey) || ''}
  catch{return ''}
 }
 function removeToken(){
  try{localStorage.removeItem(storageKey);return true}
  catch{return false}
 }
 function syncButton(){forget.hidden=!savedToken()}
 syncButton();
 window.addEventListener('storage',syncButton);
 window.addEventListener('pageshow',syncButton);
 forget.onclick=()=>{
  status.textContent=removeToken() ? 'Токен удалён из этого браузера.' : 'Не удалось удалить токен. Очистите данные сайта в браузере.';
  syncButton();
 };
 get('cancel').onclick=()=>dialog.close();
 dialog.onclose=()=>dialog.querySelector('form').reset();
 button.onclick=()=>{
  const token=savedToken();
  if(token)refresh(token,false);
  else dialog.showModal();
 };
 dialog.querySelector('form').onsubmit=e=>{
  e.preventDefault();
  const token=get('key').value.trim(), remember=get('remember').checked;
  dialog.close();
  refresh(token,remember);
 };

 async function refresh(token,remember){
  button.disabled=true;
  let warning='';
  const say=text=>{status.textContent=warning+text};
  function checkAccess(response){
   if(response.status===401 || response.status===403 || response.status===404){
    if(savedToken()===token && !removeToken())warning='Очистите данные сайта в браузере. ';
    syncButton();
    throw Error('GitHub отклонил запрос (HTTP '+response.status+'). Проверьте токен и права Actions. Нажмите «Обновить данные» для повторного ввода.');
   }
  }
  try{
   say('Отправляем запрос в GitHub…');
   const base='https://api.github.com/repos/'+document.body.dataset.repo+'/actions';
   const headers={Authorization:'Bearer '+token,Accept:'application/vnd.github+json'};
   const requestId=crypto.randomUUID();
   const res=await fetch(base+'/workflows/refresh.yml/dispatches',{method:'POST',headers:{...headers,'Content-Type':'application/json'},body:JSON.stringify({ref:document.body.dataset.branch,inputs:{request_id:requestId}})});
   checkAccess(res);
   if(!res.ok)throw Error('Не удалось запустить обновление (HTTP '+res.status+').');
   if(remember){
    try{localStorage.setItem(storageKey,token)}
    catch{warning='Браузер не сохранил токен. При следующем запуске введите его заново. '}
    syncButton();
   }
   say('Запуск принят. Ожидаем сбор данных…');
   let runUrl='';
   for(let i=0;i<150;i++){
    await new Promise(resolve=>setTimeout(resolve,6000));
    const poll=await fetch(runUrl || base+'/workflows/refresh.yml/runs?event=workflow_dispatch&per_page=50',{headers,cache:'no-store'});
    checkAccess(poll);
    if(!poll.ok)throw Error('Не удалось проверить статус. Откройте Actions в GitHub.');
    const data=await poll.json();
    const run=runUrl ? data : data.workflow_runs.find(x=>x.display_title==='Обновление '+requestId);
    if(!run)continue;
    runUrl=base+'/runs/'+run.id;
    if(run.status==='completed'){
     if(run.conclusion!=='success')throw Error('Запуск завершился без публикации. Подробности в GitHub Actions.');
     location.reload();return;
    }
    say('GitHub проверяет источники и публикует отчёт…');
   }
   say('Проверка занимает больше времени. Статус доступен в GitHub Actions.');
  }catch(error){say(error.message)}finally{button.disabled=false}
 }
})();
