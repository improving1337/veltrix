import {useCan,useViewer} from './access'
import {useState} from 'react'
import {Save} from 'lucide-react'
import {Button} from '@dashral/ui/components/button'
import {Card} from '@dashral/ui/components/card'
import {Input} from '@dashral/ui/components/input'
import {post,useAction,useData} from './api'
import {Check,FormActions,Loading,Picker,Problem,useConfirm} from './ui'
import {PageHeader} from './page-header'
import {labels} from './shell'

export function Settings({settings,reload}) {
  const can=useCan(),viewer=useViewer()
  return <>
    <PageHeader title="Настройки" description="Навигация, параметры Автопилота и отправка почты."/>
    {(can('settings.view')||can('settings.edit'))&&(settings?<PanelSettings data={settings} reload={reload} editable={can('settings.edit')}/>:<Loading/>)}
    {viewer.owner&&<UpdateSettings/>}
    {can('settings.gmail')&&<GmailSettings/>}
  </>
}

function UpdateSettings() {
  const update=useData('/api/update',2500)
  const [repository,setRepository]=useState(null)
  const [token,setToken]=useState('')
  const [candidate,setCandidate]=useState(null)
  const [expected,setExpected]=useState(null)
  const action=useAction()
  const confirm=useConfirm()
  const data=update.data
  const source=repository??(data?.repository?'https://github.com/'+data.repository:'')
  const short=sha=>sha?.slice(0,7)||'неизвестна'
  const restarting=data?.phase==='restart'||(expected&&data?.target!==expected)
  const verified=data?.phase==='success'&&data?.current===data?.target
  return <Card title="Обновление Veltrix" description={data?`Текущая версия ${short(data.current)} · ${data.git?'Git-клон':'Установка из ZIP'}`:undefined}>
    <form className="grid gap-3" onSubmit={event=>{
      event.preventDefault()
      action.run(async()=>setCandidate(await post('/api/update/check',{repository:source,token})))
    }}>
      <Input label="Репозиторий GitHub" type="url" required value={source} onChange={event=>{setRepository(event.target.value);setCandidate(null)}}/>
      <Input label="Токен GitHub" type="password" autoComplete="off" value={token} onChange={event=>{setToken(event.target.value);setCandidate(null)}}
        description="Для приватного репозитория можно задать GITHUB_UPDATE_TOKEN в окружении. Токен из поля используется только для этой операции."/>
      {candidate&&<p className="text-sm">Ветка main · {short(candidate.target)}{!candidate.available&&' · уже установлена'}</p>}
      {restarting&&<p role="status" className="text-sm">Панель перезапускается и проверяет версию…</p>}
      {verified&&<p role="status" className="text-sm text-success-text">Запущен и проверен коммит {short(data.current)}.</p>}
      {data?.phase==='error'&&<Problem message={data.message}/>}
      <Problem message={action.error||(!restarting&&update.error)}/>
      <FormActions>
        <Button type="submit" variant="outline" disabled={!data||action.busy||restarting}>Проверить main</Button>
        <Button type="button" disabled={!candidate?.available||action.busy||restarting} onClick={()=>action.run(async()=>{
          if(!await confirm({title:'Установить обновление?',text:`Панель проверит коммит ${short(candidate.target)} и перезапустится.`,label:'Установить'}))return
          const result=await post('/api/update/install',{repository:source,token,commit:candidate.target})
          if(result.restarting){setExpected(result.target);setToken('');setCandidate(null)}
          await update.reload()
        })}>Установить обновление</Button>
      </FormActions>
    </form>
  </Card>
}

function PanelSettings({data,reload,editable}) {
  const [form,setForm]=useState({...data,periods:(data.history_periods_days||[1,7,14]).join('; ')})
  const [saved,setSaved]=useState(false)
  const action=useAction()
  const set=(key,value)=>{setSaved(false);setForm(current=>({...current,[key]:value}))}
  return <Card title="Панель и Автопилот">
    <form className="grid gap-4" onSubmit={event=>{
      event.preventDefault()
      action.run(async()=>{
        const {periods,...values}=form
        delete values.deploy_phone_prefix
        await post('/api/panel-settings',{...values,view_spread:Number(form.view_spread),reaction_spread:Number(form.reaction_spread),search_workers:Number(form.search_workers),
          history_periods_days:periods.trim().split(/[;\s]+/).filter(Boolean).map(value=>Number(value.replace(',','.')))})
        await reload();setSaved(true)
      })
    }}>
      <fieldset disabled={!editable} className="grid gap-4">
      <div><p className="mb-2 text-sm font-medium">Видимые вкладки</p>
        <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">{Object.entries(labels).filter(([key])=>!['overview','settings','users','cs3bet'].includes(key)).map(([key,label])=>
          <Check key={key} checked={!form.hidden_tabs.includes(key)} onChange={checked=>set('hidden_tabs',checked?form.hidden_tabs.filter(item=>item!==key):[...form.hidden_tabs,key])}>{label}</Check>)}
          <Check checked={form.cs3bet_enabled} onChange={value=>set('cs3bet_enabled',value)}>Включить CS3BET</Check>
        </div>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        {[['view_spread','Разброс просмотров (±%)',0,100],['reaction_spread','Разброс реакций ниже лимита (%)',0,100],['search_workers','Аккаунтов для поиска профилей',1],['profile_group','Группа для поиска профилей']].map(([key,label,min,max])=>
          <Input key={key} label={label} type={min==null?'text':'number'} min={min} max={max} value={form[key]} onChange={event=>set(key,event.target.value)} required={min!=null}/>)}
        <Input label="Периоды статистики в днях" description="Через точку с запятой. Например, 0,5; 1; 7; 30." value={form.periods} onChange={event=>set('periods',event.target.value)} required/>
      </div>
      <Check checked={form.inbox_enabled!==false} onChange={value=>set('inbox_enabled',value)}>Включить Inbox</Check>
      <Check disabled={form.inbox_enabled===false} checked={form.inbox_russian_only} onChange={value=>set('inbox_russian_only',value)}>Показывать диалоги с русскими словами в последнем сообщении и сообщения Telegram (777000)</Check>
      <Check checked={form.autopilot_for_new_accounts} onChange={value=>set('autopilot_for_new_accounts',value)}>Назначать «Автопилот» новым аккаунтам</Check>
      <Check checked={form.force_russian_sessions} onChange={value=>set('force_russian_sessions',value)}>Запускать все сессии Telegram с русским языком</Check>
      <Check checked={form.connect_on_demand!==false} onChange={value=>set('connect_on_demand',value)}>Подключать аккаунты по требованию</Check>
      <p>Выключите, чтобы аккаунты оставались подключёнными. Периодические выходы в сеть отключены в обоих режимах.</p>
      <p className="text-sm text-muted-foreground">При включении аккаунт подключается для действия и отключается после короткого простоя. Новые сообщения появятся при следующем подключении этого аккаунта.</p>
      <p className="text-sm text-muted-foreground">Проверка сессий распределена на сутки: панель последовательно подключает каждый аккаунт через его прокси, проверяет авторизацию и заморозку, выводит в сеть на 8 секунд и отключается. Интервал между проверками — примерно 86400 секунд / число аккаунтов, независимо от метки.</p>
      <p className="text-sm text-muted-foreground">Для уже загруженных аккаунтов настройка применяется после перезапуска панели.</p>
      <Problem message={action.error}/>
      {saved&&<p className="text-sm text-success-text" role="status">Настройки сохранены.</p>}
      {editable&&<div><Button type="submit" disabled={action.busy}><Save/>Сохранить</Button></div>}
      </fieldset>
    </form>
  </Card>
}

function GmailSettings() {
  const query=useData('/api/vpn/gmail-settings')
  return <Card title="Отправка через Gmail" description="Изменения применяются сразу.">
    <Problem message={query.error}/>
    {query.data?<GmailForm initial={query.data}/>:!query.error&&<Loading/>}
  </Card>
}
const gmailSecrets=[['client_id','OAuth Client ID'],['client_secret','OAuth Client Secret'],['refresh_token','OAuth Refresh Token']]
function GmailForm({initial}) {
  const [form,setForm]=useState({transport:initial.transport,email:initial.email,smtp_port:initial.smtp_port})
  const [configured,setConfigured]=useState(initial.configured||{})
  const [saved,setSaved]=useState(false)
  const action=useAction()
  const set=(key,value)=>{setSaved(false);setForm(current=>({...current,[key]:value}))}
  const keys=form.transport==='api'?gmailSecrets:[['app_password','Пароль приложения']]
  return <form className="mt-2 grid gap-4" onSubmit={event=>{
    event.preventDefault()
    action.run(async()=>{
      const result=await post('/api/vpn/gmail-settings',form)
      setConfigured(result.configured);setSaved(true)
      setForm({transport:result.transport,email:result.email,smtp_port:result.smtp_port})
    })
  }}>
    <div className="grid gap-3 sm:grid-cols-2">
      <Picker label="Отправка" items={[[ 'api','Gmail API'],['smtp','SMTP']]} value={form.transport} onValueChange={value=>set('transport',value)}/>
      <Input label="Адрес Gmail" type="email" value={form.email||''} onChange={event=>set('email',event.target.value)} required/>
      {form.transport==='smtp'&&<Picker label="SMTP-порт" items={[[465,'465'],[587,'587']]} value={form.smtp_port} onValueChange={value=>set('smtp_port',value)}/>}
    </div>
    <div className="grid gap-3 sm:grid-cols-2">
      {keys.map(([key,label])=><Input key={key} label={label} type="password" placeholder={configured[key]?'Сохранён':'Введите значение'} value={form[key]||''} onChange={event=>set(key,event.target.value)} autoComplete="off"/>)}
    </div>
    <Problem message={action.error}/>
    {saved&&<p className="text-sm text-success-text" role="status">Настройки Gmail сохранены.</p>}
    <div><Button type="submit" disabled={action.busy}><Save/>Сохранить Gmail</Button></div>
  </form>
}
