import {useCan,useViewer} from './access'
import {useEffect,useEffectEvent,useState} from 'react'
import {FileUp, Phone, Plus, Shield} from 'lucide-react'
import {Button} from '@dashral/ui/components/button'
import {Card} from '@dashral/ui/components/card'
import {Dialog} from '@dashral/ui/components/dialog'
import {Input} from '@dashral/ui/components/input'
import SortableTable from './tables'
import {api,durationClock,num,post,upload,useAction,useData,url} from './api'
import {Check,FormActions,Picker,Problem,TextArea,useConfirm} from './ui'
import {PageHeader} from './page-header'

function useProxyCheck(proxy) {
  const value=proxy.trim()
  const [checked,setChecked]=useState({value:'',state:'empty',message:''})
  useEffect(()=>{
    if(!value) return
    let active=true
    setChecked({value,state:'checking',message:'Проверяю подключение через прокси…'})
    const timer=setTimeout(async()=>{
      try {
        const result=await post('/api/proxy/check',{proxy:value})
        if(active)setChecked({value,state:result.works?'ok':'failed',message:result.message})
      } catch(error) {
        if(active)setChecked({value,state:'failed',message:error.message})
      }
    },400)
    return ()=>{active=false;clearTimeout(timer)}
  },[value])
  return value?checked.value===value?checked:{value,state:'checking',message:'Проверяю подключение через прокси…'}
    :{value:'',state:'empty',message:''}
}

function ProxyStatus({check}) {
  if(check.state==='empty')return null
  return <p role="status" className={'text-sm '+(check.state==='failed'?'text-destructive-text':'text-muted-foreground')}>
    {check.state==='ok'?'✓ ':''}{check.message}
  </p>
}

export function Deploy({settings,reloadSettings,reloadAccounts}) {
  const can=useCan()
  const phoneAllowed=can('upload.phone')
  const [phone,setPhone]=useState('')
  const [source,setSource]=useState('')
  const [proxy,setProxy]=useState('')
  const proxyCheck=useProxyCheck(proxy)
  const [step,setStep]=useState('phone')
  const [token,setToken]=useState('')
  const [code,setCode]=useState('')
  const [password,setPassword]=useState('')
  const [message,setMessage]=useState('')
  const action=useAction()
  const security=useData(can('upload.settings')?'/api/security':null,15000)
  const confirm=useConfirm()
  function reset() {setPhone('');setStep('phone');setToken('');setCode('');setPassword('')}
  function submitLogin(pasted) {
    if(step==='phone'&&proxyCheck.state!=='ok'){
      setMessage('Дождитесь проверки рабочего прокси.')
      return
    }
    action.run(async()=>{
      setMessage('')
      if(step==='phone'){
        const response=await post('/api/deploy/phone',{phone:pasted??phone,source,proxy:proxy.trim()})
        setToken(response.token);setStep('code');setMessage('Код запрошен. Проверьте Telegram или SMS.')
        return
      }
      let response
      try {
        response=await post('/api/deploy/verify',step==='code'?{token,code:pasted??code}:{token,password})
      } finally {
        if(pasted!=null)setCode('')
        setPassword('')
      }
      if(response.stage==='password'){setStep('password');setMessage('Введите текущий пароль 2FA.');return}
      reset();setMessage(response.connected?'Аккаунт добавлен и подключён.':'Аккаунт добавлен. Статус подключения доступен в профилях.');await reloadAccounts()
    })
  }

  const handlePaste=useEffectEvent(event=>{
    if(!phoneAllowed||event.defaultPrevented||action.busy||step==='password')return
    const target=event.target
    if(target instanceof HTMLElement&&target.closest('input, textarea, select, [contenteditable]')&&
      !(target instanceof HTMLInputElement&&target.name===step))return
    const text=event.clipboardData?.getData('text/plain').trim()||''
    const normalized=step==='phone'?text.replace(/[\s()]/g,''):text
    const prefix=step==='phone'&&/^[0-9]+$/.test(normalized)?settings?.deploy_phone_prefix:''
    const value=(prefix||'')+normalized
    const valid=step==='phone'?/^\+?[1-9][0-9]{6,14}$/.test(value):/^[0-9]{5}$/.test(value)
    if(!valid&&!prefix)return
    event.preventDefault()
    if(step==='phone')setPhone(value)
    else setCode(value)
    if(valid&&(step!=='phone'||proxyCheck.state==='ok'))submitLogin(value)
  })
  useEffect(()=>{
    const onPaste=event=>handlePaste(event)
    document.addEventListener('paste',onPaste)
    return ()=>document.removeEventListener('paste',onPaste)
  },[])

  return <div className="grid gap-4">
    <PageHeader title="Deploy" description="Подключение аккаунтов Telegram."/>
    <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      {phoneAllowed&&      <Card title={<span className="flex items-center gap-2"><Phone className="size-4"/>Вход по номеру</span>} description="Вставьте номер или пятизначный код через Ctrl+V, чтобы сразу отправить его.">
        <form className="grid gap-4" onSubmit={event=>{event.preventDefault();submitLogin()}}>
          <Input label="Телефон" type="tel" name="phone" autoComplete="tel" placeholder="+79991234567" value={phone} onChange={event=>setPhone(event.target.value.replace(/[\s()]/g,''))} required disabled={step!=='phone'}/>
          {step==='phone'&&<Input label="Источник (необязательно)" value={source} maxLength={160} onChange={event=>setSource(event.target.value)}/>}
          {step==='phone'&&<Input label="Прокси Telegram" value={proxy} maxLength={512} required
            placeholder="http://логин:пароль@хост:порт" autoComplete="off"
            onChange={event=>setProxy(event.target.value)}/>}
          {step==='phone'&&<ProxyStatus check={proxyCheck}/>}
          {step==='code'&&<Input label="Код из Telegram" name="code" value={code} onChange={event=>setCode(event.target.value)} autoComplete="one-time-code" inputMode="numeric" required autoFocus/>}
          {step==='password'&&<Input label="Пароль 2FA" value={password} onChange={event=>setPassword(event.target.value)} type="password" autoComplete="current-password" required autoFocus/>}
          <FormActions>
            <Button type="submit" disabled={action.busy||(step==='phone'&&proxyCheck.state!=='ok')}>{step==='phone'?'Получить код':step==='code'?'Подтвердить код':'Войти с 2FA'}</Button>
            {step!=='phone'&&<Button type="button" variant="outline" disabled={action.busy} onClick={()=>action.run(async()=>{await post('/api/deploy/cancel',{token});reset();setMessage('Вход отменён')})}>Отменить</Button>}
          </FormActions>
          <Problem message={action.error}/>
          {message&&<p className="text-sm text-muted-foreground" role="status">{message}</p>}
        </form>
      </Card>}
      {can('upload.settings')&&      <Card title={<span className="flex items-center gap-2"><Shield className="size-4"/>Настройки подключения</span>}>
        <div className="grid gap-3">
          <Check checked={!!settings?.autopilot_for_new_accounts} disabled={!settings||action.busy} onChange={value=>action.run(async()=>{
            await post('/api/panel-settings',{autopilot_for_new_accounts:value});await reloadSettings()
          })}>Ставить метку «Автопилот» новым аккаунтам</Check>
          <Check checked={!!security.data?.enabled} disabled={!security.data||action.busy} onChange={enabled=>action.run(async()=>{
            if(enabled&&!await confirm({title:'Включить автоматическую защиту?',text:'Для поддерживаемых аккаунтов панель настраивает 2FA и пытается оставить только собственную сессию.'}))return
            await post('/api/security',{enabled});await security.reload()
          })}>Автоматическая защита аккаунтов</Check>
          <Problem message={security.error}/>
        </div>
      </Card>}
    </div>
    {can('upload.settings')&&settings&&<DeployPhonePrefix key={settings.deploy_phone_prefix} current={settings.deploy_phone_prefix||''} reload={reloadSettings}/>}
    {can('upload.import')&&<DeployImport reloadAccounts={reloadAccounts}/>}
  </div>
}

function DeployPhonePrefix({current,reload}) {
  const [prefix,setPrefix]=useState(current)
  const action=useAction()
  return <Card title={<span className="flex items-center gap-2"><Plus className="size-4"/>Префикс номера</span>}
    description="Добавляется при вставке номера через Ctrl+V. Номера с «+» вставляются как есть.">
    <form className="grid gap-3" onSubmit={event=>{
      event.preventDefault()
      action.run(async()=>{
        const result=await post('/api/panel-settings',{deploy_phone_prefix:prefix.trim()})
        setPrefix(result.deploy_phone_prefix)
        await reload()
      })
    }}>
      <div className="flex flex-wrap items-end gap-3">
        <Input label="Добавления в начало" name="phone-prefix" type="tel" autoComplete="off"
          pattern="[+]?[0-9]{0,14}" maxLength={15} value={prefix} placeholder="+7" onChange={event=>setPrefix(event.target.value)}/>
        <Button type="submit" disabled={action.busy||prefix===current}>Сохранить префикс</Button>
      </div>
      <Problem message={action.error}/>
    </form>
  </Card>
}

const importResultColumns=[
  {accessorKey:'phone',header:'Аккаунт',enableHiding:false,enableSorting:false},
  {accessorKey:'session',header:'Новая сессия',enableHiding:false,enableSorting:false,
    cell:({row})=><div className="min-w-40">
      <span role="status">{row.original.session}
        {row.original.sessionElapsed!=null&&' · '+row.original.sessionElapsed.toLocaleString('ru-RU')+' сек'}
        {row.original.sessionElapsed==null&&row.original.sessionTotal!=null&&
          ' · всего '+row.original.sessionTotal.toLocaleString('ru-RU')+' сек'}
      </span>
      {row.original.sessionSteps?.length>1&&<details className="mt-1 text-xs text-muted-foreground">
        <summary className="cursor-pointer">Пройденные этапы</summary>
        <ol className="mt-1 list-decimal space-y-0.5 pl-4">
          {row.original.sessionSteps.map((step,index)=><li key={index}>{step}
            {row.original.sessionStepSeconds?.[index]!=null&&
              ' · '+row.original.sessionStepSeconds[index].toLocaleString('ru-RU')+' сек'}
          </li>)}
        </ol>
      </details>}
    </div>},
  {accessorKey:'otherSessions',header:'Другие сессии',enableHiding:false,enableSorting:false},
  {accessorKey:'protection',header:'Защита',enableHiding:false,enableSorting:false},
  {accessorKey:'password',header:'Пароль 2FA',enableHiding:false,enableSorting:false},
]

function DeployImport({reloadAccounts}) {
  const viewer=useViewer()
  const zipAllowed=viewer?.owner&&viewer?.username==='admin'
  const [files,setFiles]=useState([])
  const [importOptions,setImportOptions]=useState(null)
  const [device,setDevice]=useState(null)
  const [source,setSource]=useState('')
  const [proxy,setProxy]=useState('')
  const proxyCheck=useProxyCheck(proxy)
  const [parallel,setParallel]=useState('2')
  const [uploadErrors,setUploadErrors]=useState([])
  const [importRows,setImportRows]=useState([])
  const [connectionProgress,setConnectionProgress]=useState(null)
  const connectionRate=connectionProgress?60*connectionProgress.checked/Math.max(1,connectionProgress.elapsed):0
  const [resultJobId,setResultJobId]=useState(null)
  const [resultJob,setResultJob]=useState(null)
  const [links,setLinks]=useState('')
  const [message,setMessage]=useState('')
  const job=useData('/api/upload/job',3000)
  const progress=useData(zipAllowed?'/api/2fa/reissue-imported':null,1000)
  const importJob=progress.data?.job
  useEffect(()=>{
    if(resultJobId&&importJob?.id===resultJobId) setResultJob(importJob)
  },[resultJobId,importJob])
  const resultRows=importRows.map(row=>{
    const result=resultJob?.results?.[row.account]
    if(!result) return row
    const active=resultJob.running&&resultJob.current===row.account
    const finished=result.processed||!resultJob.running
    return {...row,
      phone:result.phone?'+'+result.phone.replace(/^\+/,''):row.phone,
      session:resultJob.reissue
        ? result.stage||(
          result.new_session?'Новая сессия создана':finished?'Ошибка':active?'В работе':'В очереди')
        : '—',
      sessionSteps:resultJob.reissue?result.steps||[]:[],
      sessionStepSeconds:resultJob.reissue?result.step_seconds||[]:[],
      sessionElapsed:resultJob.reissue?result.stage_elapsed:null,
      sessionTotal:resultJob.reissue?result.total_elapsed:null,
      otherSessions:resultJob.close_others
        ? result.other_sessions_error
            ? result.other_sessions_closed?'Ошибка · завершено: '+result.other_sessions_closed:'Ошибка'
          : result.other_sessions_checked
            ? result.other_sessions_closed?'Завершено: '+result.other_sessions_closed:'Нет'
            : finished?'Не выполнено':active?'В работе':'В очереди'
        : '—',
      protection:resultJob.protect_new
        ? result.protected?'Да':result.protection_error?'Ошибка':finished?'Не выполнена':active?'В работе':'В очереди'
        : '—',
      password:result.has_password?'Есть':finished||!resultJob.enable_2fa?'Нет':active?'В работе':'В очереди',
    }
  })
  const action=useAction()
  const state=job.data?.job
  const running=state?.status==='running'
  const columns=[{accessorKey:'url',header:'Ссылка'},{accessorKey:'state',header:'Статус'},{accessorKey:'note',header:'Результат'}]
  function updateImportRow(id,changes) {
    setImportRows(rows=>rows.map(row=>row.id===id?{...row,...changes}:row))
  }
  function importFiles(options={}) {
    return action.run(async()=>{
      const batch=files.length>1||files.some(file=>/\.zip$/i.test(file.name))
      setMessage('')
      setUploadErrors([])
      setConnectionProgress(null)
      setResultJobId(null)
      setResultJob(null)
      setImportRows(files.map((file,id)=>({id,phone:file.name,session:'В очереди',otherSessions:'—',protection:'—',password:'—'})))
      const reissue=!!(zipAllowed&&options.reissue)
      const enable2fa=!!(zipAllowed&&options.enable2fa)
      const protectNew=!!(reissue&&options.protectNew)
      const closeOthers=!!(reissue&&options.closeOthers)
      const params=new URLSearchParams({source:source.trim()})
      if(zipAllowed){
        params.set('manual_security','1')
        params.set('background_connect','1')
        params.set('parallel',parallel)
      }
      const uploadPath='/api/deploy/session?'+params
      const imported=[]
      const failures=[]
      for (const [id,file] of files.entries()) {
        updateImportRow(id,{session:'Загружается'})
        try {
          const result=await upload(uploadPath,file,{device,proxy:proxy.trim()})
          const savedStatus=result.connection_id?'Сохранена, ждёт проверки':'Загружена'
          const firstImported=imported.length
          if (result.items) {
            const archiveRows=result.items.map((item,index)=>{
              const rowId=`${id}:${index}`
              if (item.error) failures.push(`${file.name} / ${item.filename} — ${item.error}`)
              else imported.push({account:item.account,id:rowId})
              return {id:rowId,phone:item.filename,account:item.account,
                session:item.error?'Ошибка':savedStatus,otherSessions:'—',protection:'—',password:'—'}
            })
            setImportRows(rows=>rows.flatMap(row=>row.id===id?archiveRows:[row]))
          } else {
            imported.push({...result,id})
            updateImportRow(id,{account:result.account,session:savedStatus})
          }
          if (result.connection_id) {
            setConnectionProgress({running:true,total:result.added,checked:0,connected:0,elapsed:0})
            try {
              const path='/api/deploy/session/progress/'+url(result.connection_id)
              let connection=await api(path)
              setConnectionProgress(connection)
              while (connection.running) {
                await new Promise(resolve=>setTimeout(resolve,1000))
                connection=await api(path)
                setConnectionProgress(connection)
              }
              if (connection.error) throw new Error(connection.error)
              for (const item of imported.slice(firstImported))
                updateImportRow(item.id,{session:'Сохранена, проверена'})
            } catch (error) {
              setConnectionProgress(null)
              failures.push(`${file.name} — сессии сохранены. ${error.message}`)
            }
          }
        } catch (error) {
          updateImportRow(id,{session:'Ошибка'})
          failures.push(`${file.name} — ${error.message}`)
        }
      }
      setFiles([])
      setDevice(null)
      if (!imported.length) {setUploadErrors(failures);return}
      const accounts=await reloadAccounts()
      const accountDetails=new Map(accounts?.items?.map(account=>[account.name,account]))
      for (const item of imported) {
        const {account,id}=item
        const details=accountDetails.get(account)
        const phone=details?.phone
        const number=phone?'+'+phone.replace(/^\+/,''):null
        item.connected=details?.available??Boolean(item.connected)
        updateImportRow(id,{phone:number||account,session:item.connected?'Готова к работе':'Не подключена'})
        if (!item.connected&&details?.last_error)
          failures.push((number||account)+' — '+details.last_error)
      }
      setUploadErrors(failures)
      setMessage(batch?'Загружено аккаунтов: '+imported.length+'. Готово к работе: '+imported.filter(item=>item.connected).length+'.':
        imported[0].connected?'Сессия добавлена и готова к работе.':'Сессия сохранена, но недоступна. Проверьте прокси и статус в профиле.')
      if (!reissue&&!enable2fa) return
      const result=await post('/api/2fa/reissue-imported',{
        names:imported.map(({account})=>account),
        reissue,
        enable_2fa:enable2fa,
        protect_new:protectNew,
        close_others:closeOthers,
      })
      if (result.skipped.length) {
        setUploadErrors([...failures,`Действие недоступно для аккаунтов: ${result.skipped.join(', ')}.`])
      }
      setResultJobId(result.id)
      await progress.reload()
    })
  }
  return <Card title="Дополнительные способы импорта">
    <div className="grid gap-3">
      <Input label="Источник (необязательно)" value={source} maxLength={160} disabled={action.busy||running} onChange={event=>setSource(event.target.value)}/>
      <Input label="Прокси Telegram" value={proxy} maxLength={512} required
        placeholder="http://логин:пароль@хост:порт" autoComplete="off"
        disabled={action.busy||running} onChange={event=>setProxy(event.target.value)}/>
      <ProxyStatus check={proxyCheck}/>
      <details className="rounded-lg border border-divider p-3">
        <summary className="cursor-pointer text-sm font-medium">{zipAllowed?'Файл Telethon .session или ZIP':'Файл Telethon .session'}</summary>
        {zipAllowed&&<p className="mt-2 text-sm text-muted-foreground">Можно выбрать один или несколько ZIP. Панель импортирует файлы .session и прочитает сведения об устройстве из одноимённых JSON в тех же папках.</p>}
        <div className="mt-3 flex flex-wrap items-end gap-3">
          {zipAllowed&&<Picker label="Подключений одновременно в одном ZIP" value={parallel}
            items={['2','3','4','5'].map(value=>[value,value])} disabled={action.busy} onValueChange={setParallel}/>}
          <Input label={zipAllowed?'Файл сессии или ZIP':'Файл сессии'} type="file" accept={zipAllowed?'.session,.zip':'.session'}
            multiple={zipAllowed} disabled={action.busy} onChange={event=>{
            const selected=Array.from(event.currentTarget.files)
            event.currentTarget.value=''
            const allowed=(selected.length===1&&selected[0].name.endsWith('.session'))||
              (zipAllowed&&selected.every(file=>/\.zip$/i.test(file.name)))
            action.setError(allowed?'':'Выберите один файл .session или только ZIP-архивы.')
            setFiles(allowed?selected:[])
            setDevice(null)
          }}/>
          {files.length===1&&files[0].name.endsWith('.session')&&
            <Input key={files[0].name} label="Парный JSON (необязательно)" type="file" accept=".json" disabled={action.busy} onChange={event=>{
              const file=event.currentTarget.files[0]
              const allowed=!file||file.name===files[0].name.replace(/\.session$/,'.json')
              if(!allowed) event.currentTarget.value=''
              action.setError(allowed?'':'Имя JSON должно совпадать с именем файла .session.')
              setDevice(allowed?file:null)
            }}/>}
          <Button disabled={!files.length||proxyCheck.state!=='ok'||action.busy} onClick={()=>zipAllowed
            ? setImportOptions({reissue:false,enable2fa:false,protectNew:false,closeOthers:false})
            : importFiles()}><FileUp/>Импортировать</Button>
        </div>
        {files.length>0&&<p className="mt-2 break-all text-sm text-muted-foreground">{files.map(file=>file.name).join(', ')}</p>}
      </details>
      <details className="rounded-lg border border-divider p-3">
        <summary className="cursor-pointer text-sm font-medium">Архивы по ссылкам</summary>
        <div className="mt-3 grid gap-3">
          <TextArea label="Ссылки, по одной на строку" rows={4} value={links} onChange={event=>setLinks(event.target.value)} placeholder="https://drive.google.com/file/d/.../view"/>
          <FormActions>
            <Button disabled={!links.trim()||proxyCheck.state!=='ok'||running||action.busy} onClick={()=>action.run(async()=>{await post('/api/upload/start',{links,source,proxy:proxy.trim()});await job.reload()})}>Скачать и добавить</Button>
            {running&&<Button variant="outline" color="destructive" disabled={action.busy} onClick={()=>action.run(async()=>{await post('/api/upload/stop');await job.reload()})}>Остановить</Button>}
          </FormActions>
          {state?.items?.length>0&&<SortableTable columns={columns} data={state.items} getRowId={row=>row.url}/>}
        </div>
      </details>
      <Problem message={action.error}/>
      {connectionProgress&&!connectionProgress.error&&<p role="timer" className="text-sm text-muted-foreground tabular-nums">
        Проверено {connectionProgress.checked} из {connectionProgress.total} · онлайн {connectionProgress.connected}
        {' '}· Подключение {durationClock(connectionProgress.elapsed)} · Осталось {' '}
        {connectionProgress.running?(connectionRate>0?durationClock(60*Math.max(0,connectionProgress.total-connectionProgress.checked)/connectionRate):'--:--:--'):'00:00:00'}
        {' '}({num(connectionRate)} акк./мин)
      </p>}
      {uploadErrors.map((error,index)=><Problem key={index} message={error}/>)}
      {message&&<p className="text-sm text-muted-foreground">{message}</p>}
      {importJob&&<p role="status" className="text-sm text-muted-foreground">
        {importJob.running
          ? `Аккаунтов в очереди ${importJob.reissue?'на перевыпуск':'на включение 2FA'}: ${importJob.remaining}. ${importJob.activity}`
          : `Обработка завершена. Ошибок: ${importJob.errors}. ${importJob.needs_password?'Для продолжения перевыпуска введите текущий пароль 2FA в профиле.':''}`}
      </p>}
      {resultRows.length>0&&<SortableTable key={resultRows.length} columns={importResultColumns} data={resultRows}
        getRowId={row=>String(row.id)} pageSizes={[resultRows.length]} footer={false}/>}
    </div>
    <Dialog open={!!importOptions} onOpenChange={open=>{if(!open)setImportOptions(null)}}
      title="Действия после импорта"
      description={files.length>1||files.some(file=>/\.zip$/i.test(file.name))
        ? 'Выбранные действия выполнятся для всех успешно импортированных аккаунтов.'
        : 'Выбранные действия выполнятся после успешного импорта сессии.'}
      footer={<>
        <Button type="button" variant="outline" onClick={()=>setImportOptions(null)}>Отмена</Button>
        <Button type="button" disabled={proxyCheck.state!=='ok'} onClick={()=>{const options=importOptions;setImportOptions(null);importFiles(options)}}>Начать импорт</Button>
      </>}>
      <div className="grid gap-2">
        <div className="rounded-lg border border-divider px-3 py-2">
          <Check checked={!!importOptions?.reissue} onChange={reissue=>setImportOptions(options=>({
            ...options,reissue,protectNew:reissue&&options.protectNew,closeOthers:reissue&&options.closeOthers}))}>
            <span className="grid gap-1"><span className="font-medium">Перевыпустить сессии</span>
              <span className="text-muted-foreground">Создать новые независимые сессии после импорта.</span></span>
          </Check>
        </div>
        <div className="rounded-lg border border-divider px-3 py-2">
          <Check checked={!!importOptions?.enable2fa} onChange={enable2fa=>setImportOptions(options=>({...options,enable2fa}))}>
            <span className="grid gap-1"><span className="font-medium">Включить 2FA</span>
              <span className="text-muted-foreground">Созданные пароли сохранятся в профилях. Существующие пароли сохранятся.</span></span>
          </Check>
        </div>
        <div className={importOptions?.reissue
          ? 'rounded-lg border border-divider px-3 py-2'
          : 'rounded-lg border border-divider px-3 py-2 opacity-60'}>
          <Check checked={!!importOptions?.protectNew} disabled={!importOptions?.reissue}
            onChange={protectNew=>setImportOptions(options=>({...options,protectNew}))}>
            <span className="grid gap-1"><span className="font-medium">Защитить новую сессию</span>
              <span className="text-muted-foreground">После проверки новой сессии завершить исходную импортированную сессию.</span></span>
          </Check>
        </div>
        <div className={importOptions?.reissue
          ? 'rounded-lg border border-divider px-3 py-2'
          : 'rounded-lg border border-divider px-3 py-2 opacity-60'}>
          <Check checked={!!importOptions?.closeOthers} disabled={!importOptions?.reissue}
            onChange={closeOthers=>setImportOptions(options=>({...options,closeOthers}))}>
            <span className="grid gap-1"><span className="font-medium">Завершить другие сессии перед перевыпуском</span>
              <span className="text-muted-foreground">Сохранить текущие сессии панели и завершить остальные авторизации Telegram до создания новой.</span></span>
          </Check>
        </div>
      </div>
    </Dialog>
  </Card>
}
