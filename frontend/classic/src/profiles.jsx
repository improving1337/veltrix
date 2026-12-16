import {useCan} from './access'
import {useEffect,useMemo,useState} from 'react'
import {createPortal} from 'react-dom'
import {ArrowLeft, Camera, Pencil, Plus, RefreshCw, Shield, Trash2, Users} from 'lucide-react'
import {Badge} from '@dashral/ui/components/badge'
import {Button} from '@dashral/ui/components/button'
import {Card} from '@dashral/ui/components/card'
import {dataTableSelectColumn} from '@dashral/ui/components/data-table'
import SortableTable from './tables'
import {Dialog} from '@dashral/ui/components/dialog'
import {Input} from '@dashral/ui/components/input'
import {MetricCard} from '@dashral/ui/components/metric-card'
import {accountPath,api,del,flags,fullName,moscow,num,post,reissueAccountSession,timestamp,upload,useAction,useData,url} from './api'
import {RefreshAccounts,AccountAvatar,AccountState,Check,DownloadButton,Empty,FormActions,Loading,Picker,Problem,useConfirm} from './ui'
import {PageHeader} from './page-header'

const columns = [
  ['username','Юзернейм',a=>a.username?'@'+a.username:'—'],
  ['flag','Метка',a=>flags[a.flag]||flags.general],
  ['status','Статус',a=>a.frozen?'Заморожен':a.connected?'Подключён':a.available&&a.id?'Готов к работе':a.status==='онлайн'?'Соединение потеряно':a.status||'Отключён'],
  ['probe','Проверка сессии',a=>a.probe?.checked_at?`${a.probe.message} · ${moscow(a.probe.checked_at)}`:'Ожидает проверки'],
  ['phone','Телефон',a=>a.phone||'—'],
  ['birthday','День рождения',a=>a.profile_meta?.birthday||'—'],
  ['avatar_count','Аватарки',a=>a.profile_meta?.avatar_count??null],
  ['music_count','Музыка',a=>a.profile_meta?.music_count??null],
  ['gift_count','Число подарков',a=>a.profile_meta?.gift_count??null],
  ['session_count','Сессии',a=>a.security?.session_count??null],
  ['spam_status','Спамбан',a=>a.spam_status?.label||'Не проверен'],
  ['last_avatar','Смена аватарки',a=>moscow(a.profile_meta?.last_avatar_change,{dateStyle:'short'})],
]
function dateSort(column) {
  return (left,right)=>{
    const value = row=>{
      if(column==='last_avatar')return timestamp(row.original.profile_meta?.last_avatar_change)?.getTime() ?? 0
      const [day,month,year]=String(row.original.profile_meta?.birthday||'').split('.').map(Number)
      return day&&month?(year||0)*10000+month*100+day:0
    }
    return value(left)-value(right)
  }
}
const statuses=[['all','Все статусы'],['active','Активные'],['frozen','Замороженные'],['offline','Отключённые']]
const accountFlags=Object.entries(flags)
function useWide() {
  const [wide,setWide]=useState(()=>matchMedia('(min-width: 768px)').matches)
  useEffect(()=>{
    const media=matchMedia('(min-width: 768px)')
    const change=event=>setWide(event.matches)
    media.addEventListener('change',change)
    return ()=>media.removeEventListener('change',change)
  },[])
  return wide
}

function Bulk({table,reload,actionsHost}) {
  const can=useCan()
  const rows=table.getSelectedRowModel().flatRows.map(row=>row.original)
  const filtered=table.getFilteredRowModel().flatRows
  const selection=table.state.rowSelection
  const allVisible=filtered.length>0&&filtered.every(row=>selection[row.id])
  const exportRows=rows.length?rows:table.getSortedRowModel().flatRows.map(row=>row.original)
  const visible=new Set(table.getVisibleLeafColumns().map(column=>column.columnDef.meta?.key||column.id))
  const selectedCols=columns.filter(([id])=>visible.has(id))
  const [flag,setFlag]=useState('public')
  const [feedback,setFeedback]=useState('')
  const action=useAction()
  const confirm=useConfirm()
  function apply(operation) {
    const remove=operation==='delete'
    const title={delete:'Удалить аккаунты?',flag:'Изменить метку?',lastSeen:'Скрыть время захода?',bio:'Открыть био всем?'}[operation]
    const details={delete:'Файлы сессий будут удалены.',flag:'Метка · '+flags[flag],
      lastSeen:'Видимость времени захода будет установлена на «Никто».',bio:'Видимость био будет установлена на «Все».'}
    action.run(async()=>{
      if (!await confirm({title,text:`${details[operation]} Выбрано аккаунтов · ${rows.length}`,danger:remove})) return
      setFeedback('')
      const errors=[]
      let done=0
      for(const row of rows) {
        try {
          const path=accountPath(row.name)
          if(remove)await del(path)
          else if(operation==='flag')await post(path+'/flag',{flag})
          else {
            const result=operation==='lastSeen'?await post(path+'/last-seen',{hidden:true}):await post(path+'/open-bio')
            if(result.errors?.length)throw new Error(result.errors.join(', '))
          }
          done++
        }
        catch(error){errors.push(fullName(row)+' · '+error.message)}
      }
      if(remove||operation==='flag')table.resetRowSelection()
      await reload()
      setFeedback(`Выполнено ${done} из ${rows.length}`)
      if(errors.length)throw new Error(errors.join(' · '))
    })
  }
  const canEdit=can('accounts.edit')
  const canDelete=can('accounts.delete')
  return <>
    <div className="flex flex-wrap items-center justify-end gap-2">
      {(can('accounts.edit')||can('accounts.delete'))&&!!filtered.length&&
        <Button variant="outline" disabled={action.busy} onClick={()=>{
          if(allVisible)table.resetRowSelection()
          else table.setRowSelection(Object.fromEntries(filtered.map(row=>[row.id,true])))
        }}>{allVisible?'Снять выделение':'Выбрать все'}</Button>}
      <DownloadButton filename="veltrix-profiles.csv" rows={[
        ['Имя',...selectedCols.map(([,label])=>label)],
        ...exportRows.map(a=>[fullName(a),...selectedCols.map(([, ,read])=>read(a))]),
      ]}/>
    </div>
    {actionsHost&&createPortal(<>
      {!!rows.length&&(canEdit||canDelete)&&<div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-divider bg-muted/40 px-3 py-2">
        <span className="shrink-0 text-sm font-medium">{rows.length} выбрано</span>
        {canEdit&&<>
          <div className="flex items-center gap-2">
            <div className="w-32"><Picker size="sm" items={accountFlags} value={flag} onValueChange={setFlag} aria-label="Метка для выбранных"/></div>
            <Button size="sm" variant="outline" disabled={action.busy} onClick={()=>apply('flag')}>Назначить метку</Button>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" disabled={action.busy} onClick={()=>apply('lastSeen')}>Скрыть время захода</Button>
            <Button size="sm" variant="outline" disabled={action.busy} onClick={()=>apply('bio')}>Открыть био</Button>
          </div>
        </>}
        {canDelete&&<Button size="sm" className="sm:ms-auto" variant="outline" color="destructive"
          disabled={action.busy} onClick={()=>apply('delete')}><Trash2/>Удалить</Button>}
      </div>}
      <Problem message={action.error}/>
      {feedback&&<p className="mb-3 text-sm text-muted-foreground" role="status">{feedback}</p>}
    </>,actionsHost)}
  </>
}

export function FreezeReport({navigate,accounts,reload}) {
  const [selection,setSelection]=useState(null)
  const [editingSource,setEditingSource]=useState(null)
  const [newSource,setNewSource]=useState('')
  const action=useAction()
  const can=useCan()
  const canEdit=can('accounts.edit')
  const report=useData('/api/freeze-report',30000)
  const [byAction,setByAction]=useState(false)
  const sources=report.data?.sources||[]
  const hiddenSources=report.data?.hidden_sources||[]
  const actions=report.data?.actions||[]
  const total=actions.reduce((sum,row)=>sum+row.count,0)
  const percent=(count,base)=>base?(count/base).toLocaleString('ru-RU',{style:'percent',maximumFractionDigits:2}):'—'
  const selectedSource=sources.find(item=>item.source===selection?.source)
  const members=selectedSource?.members.filter(item=>selection.key==='total'||item[selection.key]!=null)||[]
  const profiles=new Map(accounts.map(account=>[account.name,account]))
  function countColumn(key,header) {
    return {accessorKey:key,header,cell:({row,getValue})=>
      <button type="button" className="cursor-pointer text-foreground hover:text-foreground"
        aria-label={header+' · '+row.original.source+' · '+getValue()}
        onClick={()=>setSelection({key,header,source:row.original.source})}>{getValue()}</button>}
  }
  function hideSource(source,hidden) {
    action.run(async()=>{
      await post('/api/freeze-report/source/hide',{source,hidden})
      await report.reload()
    })
  }
  const columns=byAction?[
    {accessorKey:'label',header:'Действие'},
    {accessorKey:'count',header:'Аккаунтов'},
    {id:'share',header:'Доля заморозок',accessorFn:row=>row.count/total,cell:({row})=>percent(row.original.count,total)},
  ]:[
    {accessorKey:'source',header:'Источник',cell:({row})=><div className="flex items-center gap-1">
      <span className="min-w-0 break-all">{row.original.source}</span>
      {canEdit&&<Button type="button" variant="ghost" color="neutral" size="icon-sm"
        aria-label={'Изменить источник '+row.original.source} title="Изменить источник"
        onClick={()=>{setEditingSource(row.original.source);setNewSource(row.original.source==='None'?'':row.original.source)}}>
        <Pencil className="size-3.5"/>
      </Button>}
    </div>},
    countColumn('total','Учтено'),
    countColumn('frozen','Заморожено'),
    countColumn('lost','Слетевшие сессии'),
    {accessorKey:'first_added',header:'Первый аккаунт добавлен',cell:({row})=>moscow(row.original.first_added)},
    {id:'rate',header:'Доля у источника',accessorFn:row=>row.frozen/row.total,cell:({row})=>percent(row.original.frozen,row.original.total)},
    ...(canEdit?[{id:'hide',header:'',enableSorting:false,cell:({row})=>
      <Button type="button" variant="ghost" color="neutral" size="icon-sm" disabled={action.busy}
        aria-label={'Скрыть источник '+row.original.source} title="Скрыть источник из таблицы"
        onClick={()=>hideSource(row.original.source,true)}><Trash2 className="size-4"/></Button> }]:[]),
  ]
  return <>
    <PageHeader title="Заморозки"/>
    {editingSource!==null&&<Dialog open title="Изменить источник"
      onOpenChange={open=>{if(!open&&!action.busy)setEditingSource(null)}}
      form={{onSubmit:event=>{
        event.preventDefault()
        action.run(async()=>{
          await post('/api/freeze-report/source/rename',{source:editingSource,new_source:newSource.trim()})
          setEditingSource(null)
          setSelection(null)
          await Promise.all([report.reload(),reload()])
        })
      }}}
      footer={<Button type="submit" disabled={action.busy||!newSource.trim()||newSource.trim()===editingSource}>Сохранить</Button>}>
      <Input label="Название источника" value={newSource} maxLength={160} required autoFocus
        onChange={event=>setNewSource(event.target.value)}/>
      <Problem message={action.error}/>
    </Dialog>}
    {selection&&<Dialog open size="lg" title={selection.header+' · '+members.length} description={selection.source}
      onOpenChange={open=>{if(!open)setSelection(null)}}>
      <div className="max-h-[60vh] divide-y divide-divider overflow-y-auto">
        {!members.length&&<Empty>Нет аккаунтов в этой группе.</Empty>}
        {members.map(item=>{
          const account=profiles.get(item.profile)
          const label=account?fullName(account):item.profile||item.name||item.identity
          return <button type="button" key={item.identity} disabled={!item.profile}
            className="flex w-full items-center justify-between gap-3 py-3 text-start enabled:cursor-pointer enabled:hover:text-primary-text disabled:opacity-60"
            onClick={()=>{reload();navigate('accounts',{account:item.profile})}}>
            <span className="min-w-0 break-all">{label}
              <small className="block text-muted-foreground">{account?.phone||item.identity}</small>
            </span>
            <span className="shrink-0 text-sm text-muted-foreground">
              {selection.key!=='total'&&<span className="block">{moscow(item[selection.key])} МСК</span>}
              {item.profile?'Открыть профиль':'Профиль недоступен'}
            </span>
          </button>
        })}
      </div>
    </Dialog>}
    <FormActions>
      <Button variant={byAction?'outline':'solid'} onClick={()=>setByAction(false)}>По источникам</Button>
      <Button variant={byAction?'solid':'outline'} onClick={()=>setByAction(true)}>Последнее действие перед заморозкой</Button>
    </FormActions>
    <Problem message={report.error||action.error}/>
    <Card title={byAction?`Заморожено аккаунтов · ${total}`:'Источники'} description={byAction?
      'Последнее успешное действие Telethon до начала заморозки или её обнаружения, если время начала неизвестно. Совпадение по времени не устанавливает причину.':
      'Учитываются первые обнаруженные заморозки и потери авторизации, включая удалённые профили. Нажмите на число, чтобы открыть список. None означает неизвестный источник.'}>
      {report.data?<SortableTable key={String(byAction)} columns={columns} data={byAction?actions:sources}
        pageSizes={byAction?undefined:[20,50,100]}
        getRowId={row=>row.label??row.source}/>:!report.error&&<Loading/>}
    </Card>
    {!byAction&&hiddenSources.length>0&&<Card title="Скрытые источники" description="Скрытие влияет только на таблицу источников. Данные аккаунтов сохраняются.">
      <div className="flex flex-wrap gap-2">{hiddenSources.map(source=>
        <Button key={source} type="button" variant="outline" disabled={action.busy}
          onClick={()=>hideSource(source,false)}>Вернуть: {source}</Button>)}</div>
    </Card>}
  </>
}

export function Profiles({parameters,navigate,settings,query}) {
  const can=useCan()
  const viewProfiles=can('accounts.view')
  const rows=query.data?.items||[]
  const [status,setStatus]=useState(parameters.filter||'all')
  const [tag,setTag]=useState('all')
  const [selected,setSelected]=useState(parameters.account||'')
  const [actionsHost,setActionsHost]=useState(null)
  const cleanup=useAction()
  const spamCheck=useAction()
  const [spamPending,setSpamPending]=useState('')
  const [spamResults,setSpamResults]=useState({})
  const canCheckSpam=can('accounts.edit')
  const confirm=useConfirm()
  const [cleanupResult,setCleanupResult]=useState('')
  const unauthorized=query.data?.unauthorized||[]
  const frozenNames=rows.filter(a=>a.frozen).map(a=>a.name)
  function removeAccounts(kind,names,title,text){
    cleanup.run(async()=>{
      if(!await confirm({title,text,danger:true,label:'Удалить'}))return
      const result=await post('/api/accounts/delete-'+kind,{confirmed:true,names})
      setCleanupResult(`Удалено ${result.removed.length} · пропущено ${result.skipped.length}`)
      if(result.errors.length)cleanup.setError(result.errors.map(item=>item.name+' · '+item.message).join(' · '))
      await query.reload()
    })
  }
  const [inventory,setInventory]=useState(false)
  const [mobile,setMobile]=useState(()=>localStorage.getItem('veltrix-accounts-column')||'username')
  const wide=useWide()
  const account=rows.find(a=>a.name===selected)
  const frozen=new Set(rows.filter(a=>a.frozen).map(a=>a.id||a.name))
  const active=new Set(rows.filter(a=>a.available&&a.id&&!frozen.has(a.id||a.name)).map(a=>a.id))
  const data=rows.filter(a=>(tag==='all'||(a.flag||'general')===tag)&&
    (status==='all'||status===(frozen.has(a.id||a.name)?'frozen':a.available&&a.id?'active':'offline')))
  const schema=useMemo(()=>{
    const optional=columns.filter(([id])=>wide||id===mobile)
    return [...(wide?[dataTableSelectColumn()]:[]),{
      id:'name',accessorFn:a=>fullName(a)+' '+(a.username||'')+' '+a.name,
      header:'Визуальное имя',enableHiding:false,
      cell:({row})=><button type="button" className="flex cursor-pointer items-center gap-2 text-start font-medium hover:text-primary-text" onClick={()=>setSelected(row.original.name)}>
        <AccountAvatar account={row.original}/>
        {fullName(row.original)}
      </button>,
    },...optional.map(([id,header,accessorFn])=>({
      id,header,accessorFn,
      ...(id==='birthday'||id==='last_avatar'?{sortingFn:dateSort(id)}:{}),
      cell:({row,getValue})=>id==='status'?<AccountState account={row.original}/>:id==='flag'?
        <Badge color={row.original.flag==='public'?'info':row.original.flag==='autopilot'?'primary':'neutral'} variant="soft">{getValue()}</Badge>:
        id==='spam_status'&&canCheckSpam&&row.original.available&&!row.original.frozen&&!row.original.spam_status&&!spamResults[row.original.name]?
          <button type="button" className="cursor-pointer text-start underline-offset-4 hover:underline focus-visible:underline"
            disabled={!!spamPending} aria-label={'Проверить спамбан · '+fullName(row.original)} onClick={()=>{
              const {name}=row.original
              setSpamPending(name)
              spamCheck.run(async()=>{
                try {
                  const result=await post(accountPath(name)+'/spam-status')
                  setSpamResults(previous=>({...previous,[name]:result.label}))
                  await query.reload()
                } finally {setSpamPending('')}
              })
            }}>{spamPending===row.original.name?'Проверка…':getValue()}</button>:
        ((id==='spam_status'&&!row.original.spam_status&&spamResults[row.original.name])||(getValue()??'—')),
    }))]
  },[wide,mobile,canCheckSpam,spamPending,spamResults,query.reload])
  if(inventory||!viewProfiles)return <SessionsInventory close={viewProfiles?()=>setInventory(false):null}/>
  if(account)return <Profile account={account} settings={settings} reload={query.reload} back={()=>parameters.account?navigate('accounts'):setSelected('')} deleted={()=>{setSelected('');query.reload()}}/>
  return <>
    <PageHeader title="Профили" description="Аккаунты Telegram, метки и настройки профилей.">
      {(can('accounts.sessions')||can('accounts.security'))&&<Button variant="outline" onClick={()=>setInventory(true)}><Shield/>Безопасность и 2FA</Button>}
      {(can('upload.phone')||can('upload.import'))&&<Button onClick={()=>navigate('upload')}><Plus/>Добавить</Button>}
    </PageHeader>
    <div className="grid gap-4 sm:grid-cols-3">
      <MetricCard label="Аккаунты" value={query.data?rows.length:null} icon={<Users/>}/>
      <MetricCard label="Активные" value={query.data?active.size:null} icon={<RefreshAccounts reload={query.reload}/>}/>
      <MetricCard label="Замороженные" value={query.data?frozen.size:null} icon={<Shield/>}/>
    </div>
    <Problem message={query.error||cleanup.error||spamCheck.error}/>
    {cleanupResult&&<p className="text-sm" role="status">{cleanupResult}</p>}
    {(query.data?.load_errors||[]).map(item=><Problem key={item.name} message={item.name+' · '+item.error}/>)}
    <Card title="Список аккаунтов" action={can('accounts.delete')&&(unauthorized.length>0||frozenNames.length>0)&&
      <div className="flex flex-wrap gap-2">
        {unauthorized.length>0&&<Button variant="outline" color="destructive" disabled={cleanup.busy} onClick={()=>removeAccounts(
          'unauthorized',unauthorized,`Удалить неавторизованные сессии (${unauthorized.length})?`,
          'Будут удалены локальные файлы аккаунтов, которым требуется повторный вход.'
        )}><Trash2/>Удалить неавторизованные ({unauthorized.length})</Button>}
        {frozenNames.length>0&&<Button variant="outline" color="destructive" disabled={cleanup.busy} onClick={()=>removeAccounts(
          'frozen',frozenNames,`Удалить замороженные аккаунты (${frozenNames.length})?`,
          'Замороженные аккаунты и их локальные файлы сессий будут удалены из панели.'
        )}><Trash2/>Удалить замороженные ({frozenNames.length})</Button>}
      </div>}>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <div className="min-w-32 flex-1 sm:w-40 sm:flex-none"><Picker size="sm" items={statuses} value={status} onValueChange={setStatus} aria-label="Статус"/></div>
        <div className="min-w-32 flex-1 sm:w-40 sm:flex-none"><Picker size="sm" items={[[ 'all','Все метки'],...accountFlags]} value={tag} onValueChange={setTag} aria-label="Метка"/></div>
        {!wide&&<div className="min-w-32 flex-1"><Picker size="sm" items={columns.map(([id,label])=>[id,label])} value={mobile} onValueChange={value=>{setMobile(value);localStorage.setItem('veltrix-accounts-column',value)}} aria-label="Второй столбец"/></div>}
      </div>
      <div ref={setActionsHost}/>
      {!query.data&&!query.error?<Loading/>:<SortableTable columns={schema} data={data} getRowId={a=>a.name} autoResetPage={false}
        searchPlaceholder="Поиск по аккаунтам…" emptyMessage="Аккаунты не найдены" toolbar={table=><Bulk table={table} reload={query.reload} actionsHost={actionsHost}/>}/>}
    </Card>
  </>
}

function Profile({account,settings,reload,back,deleted}) {
  const can=useCan()
  const editProfile=can('accounts.edit')
  const base=accountPath(account.name)
  const action=useAction()
  const confirm=useConfirm()
  const [view,setView]=useState('profile')
  const [feedback,setFeedback]=useState('')
  const details=useData(account.available?base+'/full':null)
  const [form,setForm]=useState({first_name:account.first_name||'',last_name:account.last_name||'',username:account.username||'',
    bio:account.profile_meta?.bio||'',birthday:account.profile_meta?.birthday||''})
  const [edited,setEdited]=useState({})
  const profile=details.data
  const fields=[['first_name','Имя'],['last_name','Фамилия'],['username','Юзернейм'],['bio','Био'],['birthday','Дата рождения']]
  const update=(key,value)=>{setForm(state=>({...state,[key]:value}));setEdited(state=>({...state,[key]:true}))}
  function apply(path,data,label) {
    action.run(async()=>{
      setFeedback('')
      const result=await post(path,data)
      const errors=result.errors||[]
      await Promise.all([details.reload(),reload()])
      if(errors.length)throw new Error(errors.join(' · '))
      setFeedback(label)
    })
  }
  const tabs=[['profile','Профиль'],['actions','Действия'],['activity','Активность'],['media','Аватарки и музыка'],['copy','Скопировать профиль'],['security','Сессии и 2FA']].filter(([id])=>id==='actions'?can('accounts.leave'):id==='copy'?editProfile:id==='security'?can('accounts.security'):true)
  return <>
    <PageHeader title={fullName(account)} description={`Телефон: ${account.phone||'—'} · ID: ${account.id||'—'}`}>
      <Button variant="outline" onClick={back}><ArrowLeft/>Профили</Button>
    </PageHeader>
    <Card>
      <div className="flex flex-wrap items-center gap-4">
        <AccountAvatar account={account} size="xl"/>
        <div className="grid flex-1 gap-1"><h2 className="font-semibold">{fullName(account)}</h2><p className="text-sm text-muted-foreground">{account.username?'@'+account.username:account.name}</p></div>
        <AccountState account={account}/>
        <Picker disabled={!editProfile} items={accountFlags} label="Метка" value={account.flag||'general'} onValueChange={flag=>apply(base+'/flag',{flag},'Метка сохранена')}/>
      </div>
      <dl className="mt-4 grid gap-2 text-sm sm:grid-cols-3">
        {[['Источник',account.import_source||'None'],['Дата добавления (МСК)',moscow(account.added_at)],
          ['Устройство',account.device],['Прокси Telegram',account.proxy],
          ['Проверка сессии',account.probe?.checked_at?`${account.probe.message} · ${moscow(account.probe.checked_at)}`:'Ожидает проверки']].map(([label,value])=>
          <div key={label} className="min-w-0"><dt className="text-muted-foreground">{label}</dt><dd className="break-words">{value||'—'}</dd></div>)}
      </dl>
    </Card>
    <FormActions>{tabs.map(([id,label])=><Button key={id} size="sm" variant={view===id?'solid':'outline'} onClick={()=>setView(id)} disabled={!account.available&&!['profile','activity','actions'].includes(id)}>{label}</Button>)}</FormActions>
    <Problem message={action.error||(view==='profile'&&details.error)}/>
    {feedback&&<p className="text-sm text-success-text" role="status">{feedback}</p>}
    {view==='profile'&&<>
      {editProfile&&<ProfileProxy base={base} current={account.proxy} reload={reload}/>}
      {account.available&&<section className="grid gap-4 xl:grid-cols-2">
        <Card title="Данные профиля">
          <form className="grid gap-3 sm:grid-cols-2" onSubmit={event=>{
            event.preventDefault()
            apply(base+'/profile',Object.fromEntries(fields.filter(([key])=>edited[key]).map(([key])=>[key,form[key]])),'Профиль сохранён')
          }}>
            {fields.map(([key,label])=><Input key={key} label={label} value={!edited[key]&&profile?.[key]!=null?profile[key]:form[key]}
              readOnly={!editProfile} onChange={event=>update(key,event.target.value)} maxLength={key==='bio'?70:undefined} placeholder={key==='birthday'?'ДД.ММ.ГГГГ':undefined}/>)}
            {editProfile&&<div className="sm:col-span-2"><Button type="submit" disabled={action.busy||!Object.keys(edited).length}>Сохранить</Button></div>}
          </form>
        </Card>
        {(editProfile||can('accounts.security'))&&<Card title="Язык сессии Telegram" description="Применяется при следующем подключении сессии Veltrix.">
          <SessionLanguage base={base} language={profile?.session_language} systemLanguage={profile?.session_system_language} reload={details.reload}/>
        </Card>}
        {editProfile&&<Card title="Приватность">
          <div className="grid gap-4 text-sm">
            <FormActions><Button variant="outline" disabled={action.busy} onClick={()=>apply(base+'/open',{},'Видимость обновлена')}>Открыть био, день рождения и аватарки всем</Button></FormActions>
            <Check checked={!!profile?.last_seen_hidden} disabled={!profile||action.busy} onChange={hidden=>apply(base+'/last-seen',{hidden},'Видимость обновлена')}>Скрыть время захода</Check>
            <div><Button variant="outline" disabled={action.busy} onClick={()=>apply(base+'/spam-status',{},'Статус обновлён')}>Проверить спамбан</Button>
              <span className="ms-2 text-muted-foreground">{account.spam_status?.label||'Не проверен'}</span></div>
          </div>
        </Card>}
      </section>}
      {can('accounts.delete')&&<Card title="Удаление аккаунта" description="Удаляет файлы аккаунта из панели."
        action={<Button variant="outline" color="destructive" disabled={action.busy} onClick={()=>action.run(async()=>{
          if(await confirm({title:'Удалить этот аккаунт?',text:fullName(account),danger:true,label:'Удалить'})){await del(base);deleted()}
        })}><Trash2/>Удалить</Button>}/>}
    </>}
    {view==='actions'&&can('accounts.leave')&&<ProfileActions base={base} disabled={!account.available||account.frozen}/>}
    {view==='activity'&&<ProfileActivity base={base}/>}
    {view==='media'&&<ProfileMedia base={base} reload={reload}/>}
    {view==='copy'&&editProfile&&<ProfileCopy base={base} settings={settings} reload={reload}/>}
    {view==='security'&&can('accounts.security')&&<Security account={account} reload={reload}/>}
  </>
}

function ProfileProxy({base,current,reload}) {
  const [value,setValue]=useState('')
  const [message,setMessage]=useState('')
  const action=useAction()
  return <Card title="Прокси Telegram" description="Новый адрес применяется ко всем подключениям аккаунта, включая перевыпуск и 2FA.">
    <form className="grid gap-3" onSubmit={event=>{
      event.preventDefault()
      action.run(async()=>{
        setMessage('')
        const result=await post(base+'/proxy',{proxy:value.trim()})
        setValue('')
        await reload()
        setMessage(result.connected?'Прокси сохранён, аккаунт переподключён.':
          'Прокси сохранён, но аккаунт пока не подключился. Проверьте адрес и доступность прокси.')
      })
    }}>
      <p className="break-all text-sm">Текущий: {current||'Не задан'}</p>
      <Input label="Новый прокси" value={value} maxLength={512} required autoComplete="off"
        placeholder="http://логин:пароль@хост:порт" onChange={event=>setValue(event.target.value)}/>
      <FormActions><Button type="submit" disabled={action.busy||!value.trim()}>Сохранить и переподключить</Button></FormActions>
      {action.busy&&<p role="status" className="text-sm text-muted-foreground">Проверяю новый прокси и переподключаю аккаунт…</p>}
      <Problem message={action.error}/>
      {message&&<p role="status" className="text-sm text-muted-foreground">{message}</p>}
    </form>
  </Card>
}

function SessionLanguage({base,language,systemLanguage,reload}) {
  const [value,setValue]=useState(null)
  const action=useAction()
  const [saved,setSaved]=useState(false)
  const code=value??language??''
  let current=language||'—'
  if(language){
    try {current=new Intl.DisplayNames(['ru'],{type:'language'}).of(language.replaceAll('_','-'))||language}
    catch {}
  }
  function save(language) {
    action.run(async()=>{
      await post(base+'/language',{language})
      setValue(null);setSaved(true);await reload()
    })
  }
  return <form className="grid gap-3" onSubmit={event=>{event.preventDefault();save(code)}}>
    <div className="grid gap-1 text-sm">
      <p>Язык сессии Veltrix · {current}{language&&' ('+language+')'}</p>
      <p className="text-muted-foreground">Код системного языка сессии · {systemLanguage||'—'}</p>
      <p className="text-muted-foreground">Veltrix отправляет код языка при подключении своей сессии.</p>
    </div>
    <Input label="Код языка сессии" value={code} onChange={event=>{setSaved(false);setValue(event.target.value.toLowerCase())}} placeholder="ru" required pattern="[a-z]{2,3}(-[a-z0-9]{2,8})*"/>
    <FormActions>
      <Button type="submit" disabled={!language||code===language||action.busy}>Сохранить</Button>
      <Button type="button" variant="outline" disabled={!language||language==='ru'||action.busy} onClick={()=>save('ru')}>Русский</Button>
    </FormActions>
    {saved&&<p className="text-sm text-success-text" role="status">Код сохранён для следующего подключения.</p>}
    <Problem message={action.error}/>
  </form>
}

const leaveOptions=[['groups','Выйти из всех групп'],['channels','Выйти из всех каналов'],['folders','Удалить все папки']]
function ProfileActions({base,disabled}) {
  const [scopes,setScopes]=useState([])
  const [minimum,setMinimum]=useState('3')
  const [maximum,setMaximum]=useState('6')
  const action=useAction()
  const confirm=useConfirm()
  const path=base+'/leave'
  const status=useData(path,2000)
  const job=status.data?.job
  function start(event) {
    event.preventDefault()
    action.run(async()=>{
      if(Number(minimum)>Number(maximum))throw new Error('Минимальная задержка должна быть меньше или равна максимальной')
      const choices=leaveOptions.filter(([id])=>scopes.includes(id)).map(([,label])=>label)
      if(!await confirm({title:'Запустить массовую отписку?',text:choices.join(' · '),danger:true,label:'Запустить'}))return
      await post(path,{confirmed:true,scopes,delay_min:Number(minimum),delay_max:Number(maximum)})
      await status.reload()
    })
  }
  return <Card title="Массовая отписка" description="Удаление папок сохраняет чаты. Выход из групп и каналов задаётся отдельно.">
    <form className="grid gap-3" onSubmit={start}>
      {leaveOptions.map(([id,label])=><Check key={id} checked={scopes.includes(id)} disabled={job?.running}
        onChange={checked=>setScopes(previous=>checked?[...previous,id]:previous.filter(value=>value!==id))}>{label}</Check>)}
      <div className="grid gap-3 sm:grid-cols-2">
        <Input label="Задержка от, с" type="number" min={0} max={300} required value={minimum} onChange={event=>setMinimum(event.target.value)} disabled={job?.running}/>
        <Input label="Задержка до, с" type="number" min={0} max={300} required value={maximum} onChange={event=>setMaximum(event.target.value)} disabled={job?.running}/>
      </div>
      <FormActions>
        <Button type="submit" color="destructive" disabled={disabled||job?.running||action.busy||!scopes.length}>Запустить</Button>
        {job?.running&&<Button type="button" variant="outline" disabled={action.busy} onClick={()=>action.run(async()=>{
          await post(path+'/stop');await status.reload()
        })}>Остановить</Button>}
      </FormActions>
      {job&&<p className="text-sm" role="status">{job.running?(job.total===null?'Получаем список…':'Выполняется'):job.stopped?'Остановлено':'Завершено'}
        {job.total!==null&&` · Выполнено ${job.done} из ${job.total}`}{job.current&&` · ${job.current}`}</p>}
      <Problem message={action.error||status.error}/>
      {!!job?.errors.length&&<ul className="max-h-40 overflow-auto text-sm text-destructive-text">{job.errors.map((error,i)=><li key={i}>{error}</li>)}</ul>}
    </form>
  </Card>
}

const activityMetrics=[['actions','Действий'],['requests','Запросов к Telegram'],['errors','Ошибок RPC'],['restrictions','Ограничений']]
function ProfileActivity({base}) {
  const [days,setDays]=useState(30)
  const metrics=useData(base+'/activity?days='+days,5000)
  const data=metrics.data
  const formatDay=value=>new Date(value+'T00:00:00Z').toLocaleDateString('ru-RU',{timeZone:'Europe/Moscow',dateStyle:'medium'})
  return <section className="grid gap-4">
    <FormActions>
      {[7,14,30,90].map(value=><Button key={value} size="sm" variant={days===value?'solid':'outline'} aria-pressed={days===value} onClick={()=>setDays(value)}>{value} дней</Button>)}
      {data&&<span className="text-sm text-muted-foreground">{formatDay(data.start)} — {formatDay(data.end)}</span>}
    </FormActions>
    <Problem message={metrics.error}/>
    {!data&&!metrics.error&&<Loading/>}
    {data&&<>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {activityMetrics.map(([key,label])=><Card key={key} title={label}><p className="text-2xl font-semibold">{(data.counts[key]||0).toLocaleString('ru-RU')}</p></Card>)}
      </div>
      <Card title="Предстоящие задачи">
        {data.tasks.length?<ul className="grid gap-2 text-sm">{data.tasks.map((task,i)=><li key={i}>
          {task.section?<a href={'#'+task.section} className="underline">{task.label}</a>:task.label}
        </li>)}</ul>:<Empty>У аккаунта нет запланированных задач.</Empty>}
      </Card>
    </>}
  </section>
}

function ProfileMedia({base,reload}) {
  const editable=useCan()('accounts.edit')
  const photos=useData(base+'/profile-photos')
  const action=useAction()
  const confirm=useConfirm()
  const [file,setFile]=useState(null)
  const [music,setMusic]=useState('')
  const [count,setCount]=useState(null)
  return <div className="grid gap-4 xl:grid-cols-2">
    <Card title="Аватарки" description={photos.data?.total!=null?`Всего: ${photos.data.total}`:undefined}>
      <div className="grid gap-3">
        {editable&&<Input type="file" label="Фото" accept="image/jpeg,image/png,image/webp" onChange={event=>setFile(event.target.files[0])}/>}
        <FormActions>{editable&&<Button disabled={!file||action.busy} onClick={()=>action.run(async()=>{await upload(base+'/avatar',file);setFile(null);await photos.reload();reload()})}><Camera/>Установить</Button>}
          <Button variant="outline" onClick={photos.reload}><RefreshCw/>Обновить</Button></FormActions>
        <Problem message={photos.error||action.error}/>
        {photos.data&&<div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
          {photos.data.photos.map(photo=><figure key={photo.id} className="overflow-hidden rounded-lg border border-divider">
            <img src={base+'/profile-photos/'+photo.id+'/image'} alt="Аватарка Telegram" className="aspect-square w-full object-cover" loading="lazy"/>
            <figcaption className="flex items-center justify-between gap-1 p-2 text-xs"><span>{moscow(photo.date,{dateStyle:'short'})}</span>
              {editable&&<Button size="icon-sm" variant="ghost" color="destructive" aria-label="Удалить фото" disabled={action.busy} onClick={()=>action.run(async()=>{
                if(await confirm({title:'Удалить аватарку из Telegram?',danger:true})){await del(base+'/profile-photos/'+photo.id);await photos.reload();reload()}
              })}><Trash2/></Button>}
            </figcaption>
          </figure>)}
        </div>}
      </div>
    </Card>
    <Card title="Музыка" description={count!=null?`Треков в профиле: ${count}`:undefined}>
      <div className="grid gap-3">
        {editable&&<Input value={music} onChange={event=>setMusic(event.target.value)} label="Ссылка на пост с аудио"/>}
        <FormActions>
          {editable&&<Button disabled={!music.trim()||action.busy} onClick={()=>action.run(async()=>{
            await post(base+'/music',{url:music.trim()});setMusic('');setCount((await api(base+'/music')).count);reload()
          })}>Добавить</Button>}
          <Button variant="outline" disabled={action.busy} onClick={()=>action.run(async()=>setCount((await api(base+'/music')).count))}>Обновить число треков</Button>
        </FormActions>
      </div>
    </Card>
  </div>
}

const copyFields={first_name:'Имя',last_name:'Фамилия',username:'Юзернейм',birthday:'День рождения',bio:'Био',avatars:'Аватарки',music:'Музыка'}
const prefsKey='veltrix-profile-copy-preferences'
function ProfileCopy({base,settings,reload}) {
  const path=base+'/profile-copy'
  const job=useData(path,20000)
  const [search,setSearch]=useState(null)
  const searchState=useData(search?path+'/search/'+url(search):path+'/search',search?1200:0)
  const [draft,setDraft]=useState(null)
  const [seenDraft,setSeenDraft]=useState(null)
  const [mode,setMode]=useState('group')
  const [source,setSource]=useState('')
  const [prefs,setPrefs]=useState(()=>{
    let previous={}
    try {previous=JSON.parse(localStorage.getItem(prefsKey)||'{}')} catch {}
    return {fields:[],avatar_min:3,avatar_max:5,delay_from_days:1,delay_to_days:2,...previous}
  })
  const action=useAction()
  function change(key,value) {
    setPrefs(previous=>{
      const next={...previous,[key]:value}
      localStorage.setItem(prefsKey,JSON.stringify(next))
      return next
    })
  }
  const state=searchState.data
  useEffect(()=>{
    if(state?.state==='ready'&&state.draft?.token!==seenDraft) {
      setSeenDraft(state.draft?.token)
      setDraft(state.draft)
      setSearch(null)
    } else if(state?.token&&!search&&['queued','searching','waiting'].includes(state.state)) {
      setSearch(state.token)
    } else if(state?.state==='error') {
      action.setError(state.error||'Поиск не выполнен')
      setSearch(null)
    }
  },[state,search,seenDraft])
  const group=settings?.profile_group||'https://t.me/minecraft_beseda764'
  const profileDraft=draft?path+'/'+draft.token:''
  const active=job.data&&['waiting','running'].includes(job.data.state)
  return <Card title="Скопировать профиль" description="В случайном поиске галочки задают обязательные свойства.">
    <form className="grid gap-4" onSubmit={event=>{
      event.preventDefault()
      action.run(async()=>{
        const result=await post(path+'/search',{
          group:source.trim()||(mode==='group'?group:''),mode,fields:mode==='group'?prefs.fields:[],
          avatar_min:mode==='group'?Number(prefs.avatar_min):1,avatar_max:mode==='group'?Number(prefs.avatar_max):1,
          workers:settings?.search_workers||5,delay_from_days:prefs.delay_from_days,delay_to_days:prefs.delay_to_days,
        })
        setSearch(result.token)
      })
    }}>
      <Picker label="Источник" items={[[ 'group','Случайный участник группы'],['profile','Профиль по ссылке']]} value={mode} onValueChange={setMode}/>
      <Input label={mode==='group'?'Группа Telegram':'Ссылка на профиль'} placeholder={mode==='group'?group:'https://t.me/username'} required={mode==='profile'} value={source} onChange={event=>setSource(event.target.value)}/>
      {mode==='group'&&<div className="grid grid-cols-2 gap-2 md:grid-cols-5">
        {Object.entries(copyFields).slice(2).map(([field,label])=><Check key={field} checked={prefs.fields.includes(field)}
          onChange={checked=>change('fields',checked?[...prefs.fields,field]:prefs.fields.filter(item=>item!==field))}>{label}</Check>)}
      </div>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {[['avatar_min','Аватарок от',1],['avatar_max','Аватарок до',1],['delay_from_days','Задержка от, дней',0],['delay_to_days','Задержка до, дней',0]]
          .filter(([key])=>mode==='group'||!key.startsWith('avatar'))
          .map(([key,label,min])=><Input key={key} label={label} type="number" min={min} step={min?'1':'any'} value={prefs[key]} onChange={event=>change(key,event.target.value)} required/>)}
      </div>
      <Problem message={action.error||searchState.error||job.error}/>
      {search&&<p className="text-sm text-muted-foreground">{state?.state==='waiting'?`Пауза Telegram: ${state.retry_in} сек.`:'Подбираю профиль…'} {state?.checked?`Проверено: ${state.checked}`:''}</p>}
      {job.data?.state&&<p className="text-sm text-muted-foreground">{active?'Перенос активен':'Перенос завершён'} · аватарки {job.data.uploaded}/{job.data.total}{job.data.due?' · следующий шаг '+moscow(job.data.due):''}</p>}
      {(job.data?.errors||[]).map(text=><Problem key={text} message={text}/>)}
      <FormActions>
        <Button type="submit" disabled={action.busy||!!search||active}>Предпросмотр</Button>
        {search&&<Button type="button" variant="outline" onClick={()=>action.run(async()=>{await del(path+'/search/'+url(search));setSearch(null)})}>Остановить поиск</Button>}
      </FormActions>
    </form>
    <Dialog open={!!draft} onOpenChange={open=>{if(!open&&draft&&!action.busy){del(profileDraft).catch(()=>{});setDraft(null)}}}
      title="Применить новый профиль?" description={draft?`Источник Telegram ID ${draft.source_id}`:undefined} size="xl"
      footer={<><Button variant="outline" disabled={action.busy} onClick={()=>{del(profileDraft).catch(()=>{});setDraft(null)}}>Нет</Button>
        <Button disabled={action.busy} onClick={()=>action.run(async()=>{await post(profileDraft);setDraft(null);job.reload();reload()})}>Да, применить</Button></>}>
      {draft&&<div className="grid gap-3">
        {Object.entries(draft.values||{}).map(([field,value])=><div key={field} className="flex justify-between gap-2 border-b border-divider pb-2 text-sm"><span>{copyFields[field]||field}</span><span>{String(value)}</span></div>)}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">{(draft.delays||[]).map((delay,i)=><figure key={i}><img className="aspect-square w-full rounded-lg object-cover" src={profileDraft+'/photos/'+i} alt={'Аватарка '+(i+1)}/><figcaption className="text-xs text-muted-foreground">Через {(delay/86400).toFixed(2)} дн.</figcaption></figure>)}</div>
        <Problem message={action.error}/>
      </div>}
    </Dialog>
  </Card>
}

function Security({account,reload}) {
  const inventory=useData('/api/2fa?name='+url(account.name),4000)
  const action=useAction()
  const confirm=useConfirm()
  const [sessions,setSessions]=useState([])
  const [password,setPassword]=useState('')
  const [reissuing,setReissuing]=useState(false)
  const item=inventory.data?.items?.find(item=>item.name===account.name)
  const active=inventory.data?.job?.running
  useEffect(()=>{
    if(reissuing&&inventory.data&&!active&&!item?.needs_password&&!item){
      setReissuing(false)
      reload()
    }
  },[reissuing,inventory.data,active,item,reload])
  return <Card title="Сессии и 2FA" description={`Последняя проверка: ${moscow(account.security?.sessions_checked_at)}`}>
    <div className="grid gap-4">
      <Input label="Пароль 2FA панели" type="password" value={item?.password||''} readOnly placeholder="Пароль не сохранён"/>
      <FormActions>
        <Button variant="outline" disabled={action.busy||active||!account.available||item?.needs_password} onClick={()=>action.run(async()=>{
          if(!await confirm({title:'Перевыпустить сессию?',text:'Панель проверит вход в новую сессию перед заменой текущей.'}))return
          await reissueAccountSession(account.name)
          setReissuing(true);await inventory.reload()
        })}>Перевыпустить сессию</Button>
        <Button variant="outline" disabled={action.busy} onClick={()=>action.run(async()=>{
          const result=await post('/api/2fa/check',{name:account.name})
          setSessions(result.authorizations||[]);reload()
        })}><RefreshCw/>Обновить сессии</Button>
        <Button variant="outline" color="destructive" disabled={action.busy} onClick={()=>action.run(async()=>{
          if(await confirm({title:'Отключить все другие сессии?',text:fullName(account),danger:true})){
            const result=await post('/api/2fa/reset-others',{name:account.name})
            setSessions(result.authorizations||[]);reload()
          }
        })}>Отключить все кроме своей</Button>
      </FormActions>
      {item?.status&&<p className="text-sm text-muted-foreground">{item.status}</p>}
      {item?.needs_password&&<div className="flex flex-wrap items-end gap-2">
        <Input label="Текущий пароль 2FA" type="password" value={password} onChange={event=>setPassword(event.target.value)}/>
        <Button disabled={action.busy||!password} onClick={()=>action.run(async()=>{
          await post('/api/2fa/password',{name:account.name,password});setPassword('');await inventory.reload();await reload()
        })}>Продолжить вход</Button>
      </div>}
      <Problem message={action.error||inventory.error}/>
      {sessions.map((session,index)=><div key={index} className="rounded-lg border border-divider p-3 text-sm">
        {session.current?'● Текущая':'○ Другая'} · {session.app||session.device||'Устройство'} · {moscow(session.created_at)}
      </div>)}
    </div>
  </Card>
}

const languagePresets=[['ru','ru · Русский'],['en','en · English'],['uk','uk · Українська'],['kk','kk · Қазақша'],
  ['de','de · Deutsch'],['es','es · Español'],['custom','Свой код']]
const languageNames=new Intl.DisplayNames('ru',{type:'language',fallback:'code'})
const languageColors={en:'#3b82f6',ru:'#22c55e',uk:'#f59e0b',kk:'#a855f7'}

function LanguageDistribution({accounts}) {
  if(!accounts)return null
  if(!accounts.length)return <p className="text-sm text-muted-foreground">Нет аккаунтов для распределения</p>
  const counts=new Map()
  for(const {language} of accounts)counts.set(language||'',(counts.get(language||'')||0)+1)
  let start=0,other=0
  const slices=[...counts].sort((a,b)=>b[1]-a[1]||a[0].localeCompare(b[0])).map(([code,count])=>{
    let label='Не определён'
    if(code){
      try {label=languageNames.of(code)} catch {label=code}
      label=label.charAt(0).toUpperCase()+label.slice(1)
    }
    const color=code?(languageColors[code]||`hsl(${(other++*137.5+12)%360} 70% 55%)`):'#64748b'
    const end=start+count/accounts.length*100
    const segment=`${color} ${start}% ${Math.min(100,end)}%`
    start=end
    return {code,label,count,color,segment}
  })
  return <section className="grid gap-3 rounded-lg border border-divider p-3" aria-label="Распределение настроенных языков сессий Veltrix">
    <div className="mx-auto grid size-32 place-items-center rounded-full"
      style={{background:`conic-gradient(${slices.map(slice=>slice.segment).join(', ')})`}}>
      <div className="grid size-24 place-content-center rounded-full bg-background text-center">
        <strong className="text-lg tabular-nums">{num(accounts.length)}</strong>
        <span className="text-xs text-muted-foreground">Аккаунтов</span>
      </div>
    </div>
    <ul className="flex flex-wrap justify-center gap-x-4 gap-y-1 text-sm">
      {slices.map(({code,label,count,color})=><li key={code} className="flex items-center gap-2">
        <span aria-hidden="true" className="size-2.5 rounded-full" style={{backgroundColor:color}}/>{label} · {num(count)}
      </li>)}
    </ul>
  </section>
}

function LanguageJob({open,close,reloadInventory,accounts}) {
  const path='/api/2fa/languages'
  const status=useData(path,2000)
  const [mode,setMode]=useState('single')
  const [preset,setPreset]=useState('ru')
  const [custom,setCustom]=useState('')
  const [rows,setRows]=useState([{id:0,language:'ru',percent:'100'}])
  const [low,setLow]=useState('3')
  const [high,setHigh]=useState('6')
  const [preview,setPreview]=useState(null)
  const action=useAction()
  const confirm=useConfirm()
  const job=status.data?.job
  const running=job?.running
  const payload={...(mode==='all-russian'?{all_russian:true}:
    {languages:mode==='single'?[{language:preset==='custom'?custom:preset,percent:100}]:rows.map(({language,percent})=>({language,percent}))}),
    delay_min:Number(low),delay_max:Number(high)}
  useEffect(()=>{
    if(job&&!running)reloadInventory()
  },[running,job?.done,reloadInventory])
  function refreshPlan(event){
    event.preventDefault()
    action.run(async()=>setPreview(await post(path+'/preview',payload)))
  }
  function start(){
    action.run(async()=>{
      if(!await confirm({title:'Сменить язык сессий?',text:`Будет изменено ${preview.change_count} из ${preview.total}. Настройки применятся при следующем подключении.`,label:'Сменить'}))return
      await post(path,{...payload,confirmed:true})
      setPreview(null)
      await status.reload()
    })
  }
  function edit(fn){setPreview(null);fn()}
  function editRow(id,key,value){
    edit(()=>setRows(previous=>previous.map(row=>row.id===id?{...row,[key]:value}:row)))
  }
  const summary=preview??job
  return <>
    {job&&<p className="text-sm text-muted-foreground" role="status">
      {running?'Смена языка выполняется':'Последняя смена языка'} · изменено {job.done} из {job.change_count}
      {job.current&&' · '+job.current}{job.skipped>0&&' · пропущено '+job.skipped}{job.errors.length>0&&' · ошибок '+job.errors.length}
    </p>}
    <Dialog open={open} onOpenChange={value=>{if(!value&&!action.busy)close()}} title="Сменить язык на"
      description="Диаграмма показывает настроенные коды языка сессий Veltrix. Новый код отправляется при следующем подключении сессии." size="lg" form={{onSubmit:refreshPlan}}
      footer={<>
        <Button type="submit" variant="outline" disabled={action.busy||running}>Предпросмотр</Button>
        <Button type="button" disabled={action.busy||running||!preview?.change_count} onClick={start}>Сменить язык</Button>
      </>}>
      <div className="grid gap-3">
        <LanguageDistribution accounts={accounts}/>
        <Picker label="Режим" items={[[ 'single','Один язык'],['percent','Распределение по процентам'],['all-russian','100% русский']]} value={mode}
          onValueChange={value=>edit(()=>setMode(value))} disabled={running}/>
        {mode==='single'?<div className="grid gap-3 sm:grid-cols-2">
          <Picker label="Язык" items={languagePresets} value={preset} onValueChange={value=>edit(()=>setPreset(value))} disabled={running}/>
          {preset==='custom'&&<Input label="Код языка" value={custom} placeholder="fr" required maxLength={32}
            onChange={event=>edit(()=>setCustom(event.target.value))} disabled={running}/>}
        </div>:mode==='percent'?<>
          {rows.map((row,index)=><div key={row.id} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-end gap-2">
            <Input label={'Язык '+(index+1)} value={row.language} placeholder="ru" required maxLength={32}
              onChange={event=>editRow(row.id,'language',event.target.value)} disabled={running}/>
            <Input label={'Доля '+(index+1)+', %'} value={row.percent} inputMode="decimal" required
              onChange={event=>editRow(row.id,'percent',event.target.value)} disabled={running}/>
            <Button type="button" variant="ghost" size="icon-sm" aria-label={'Удалить язык '+(index+1)} disabled={running||rows.length===1}
              onClick={()=>edit(()=>setRows(previous=>previous.filter(item=>item.id!==row.id)))}><Trash2/></Button>
          </div>)}
          <div><Button type="button" variant="outline" size="sm" disabled={running||rows.length>=30}
            onClick={()=>edit(()=>setRows(previous=>[...previous,{id:previous.at(-1).id+1,language:'',percent:''}]))}><Plus/>Новый язык</Button></div>
        </>:<p className="text-sm text-muted-foreground">У всех сессий Veltrix язык и системный код будут установлены на ru.</p>}
        <div className="grid grid-cols-2 gap-3">
          <Input label="Задержка от, с" type="number" min={0} max={300} step={1} value={low} required disabled={running}
            onChange={event=>edit(()=>setLow(event.target.value))}/>
          <Input label="Задержка до, с" type="number" min={0} max={300} step={1} value={high} required disabled={running}
            onChange={event=>edit(()=>setHigh(event.target.value))}/>
        </div>
        {summary&&<div className="grid gap-2 rounded-md border border-divider p-3 text-sm">
          <p>{summary.all_russian?'Уже ru по обоим кодам':'Сохранят язык'} {num(summary.kept)} из {num(summary.total)} · в плане {num(summary.change_count)} изменений</p>
          {summary.unavailable>0&&<p>Язык недоступен для {num(summary.unavailable)} сессий.</p>}
          <table className="text-left">
            <thead><tr><th scope="col">Язык</th><th scope="col">До запуска</th><th scope="col">Цель</th></tr></thead>
            <tbody>{summary.targets.map(target=><tr key={target.language}><td>{summary.all_russian?'ru / ru':target.language}</td><td>{target.current}</td><td>{target.count}</td></tr>)}</tbody>
          </table>
        </div>}
        {job?.errors.length>0&&<ul className="text-sm text-destructive-text">{job.errors.map(item=><li key={item.account}>{item.account} · {item.message}</li>)}</ul>}
        <Problem message={action.error||status.error}/>
      </div>
    </Dialog>
  </>
}

function SessionsInventory({close}) {
  const can=useCan()
  const manage=can('accounts.security')
  const data=useData('/api/2fa',12000)
  const [languages,setLanguages]=useState(false)
  const [pending,setPending]=useState(null)
  const [password,setPassword]=useState('')
  const action=useAction()
  const confirm=useConfirm()
  function reissue(name) {
    action.run(async()=>{
      if(!await confirm({title:name?'Создать независимую сессию?':'Перевыпустить внешние сессии?',text:name||'Панель применит процедуру ко всем подходящим аккаунтам.'}))return
      await post(name?'/api/2fa/reissue-one':'/api/2fa/reissue',name?{name}:{})
      await data.reload()
    })
  }
  const columns=[
    {accessorKey:'name',header:'Аккаунт'},
    {accessorKey:'phone',header:'Телефон'},
    {accessorKey:'language',header:'Язык сессии Veltrix',cell:({row,getValue})=><div className="grid gap-1">
      <span>{getValue()||'—'}</span>
      {row.original.system_language&&<span className="text-xs text-muted-foreground">Системный · {row.original.system_language}</span>}
    </div>},
    {id:'owned',header:'Происхождение',accessorFn:row=>row.owned?'Своя':'Внешняя'},
    {id:'password',header:'Пароль 2FA',cell:({row})=>row.original.password?<Input type="password" value={row.original.password} readOnly aria-label="Пароль 2FA"/>:'—'},
    {id:'received',header:'Получена (МСК)',accessorFn:row=>row.received_at,cell:({getValue})=>moscow(getValue())},
    {id:'created',header:'Авторизация (МСК)',accessorFn:row=>row.session_date,cell:({getValue})=>moscow(getValue())},
    {accessorKey:'status',header:'Статус'},
    {id:'command',header:'Действие',cell:({row})=>!manage?null:row.original.needs_password?
      <Button size="sm" variant="outline" disabled={action.busy} onClick={()=>setPending(row.original.name)}>Ввести пароль 2FA</Button>:
      <Button size="sm" variant="outline" disabled={row.original.owned||!row.original.working||action.busy||data.data?.job?.running} onClick={()=>reissue(row.original.name)}>Перевыпустить</Button>},
  ]
  return <>
    <PageHeader title="Безопасность и 2FA">{close&&<Button variant="outline" onClick={close}><ArrowLeft/>Профили</Button>}
      {manage&&<><Button variant="outline" onClick={()=>setLanguages(true)}>Сменить язык на</Button>
      <Button disabled={action.busy} onClick={()=>reissue()}>Перевыпустить внешние</Button></>}</PageHeader>
    {manage&&<LanguageJob open={languages} close={()=>setLanguages(false)} reloadInventory={data.reload} accounts={data.data?.items}/>}
    <Problem message={data.error||action.error}/>
    <Card title="Сессии" description={data.data?.job?.running?'Перевыпуск выполняется':undefined}>{data.data?<SortableTable columns={columns} data={data.data.items||[]} getRowId={row=>row.name}/>:!data.error&&<Loading/>}</Card>
    <Dialog open={!!pending} onOpenChange={open=>{if(!open&&!action.busy){setPending(null);setPassword('')}}}
      title="Пароль для перевыпуска" description={pending||undefined}
      form={{onSubmit:event=>{
        event.preventDefault()
        action.run(async()=>{
          await post('/api/2fa/password',{name:pending,password});setPending(null);setPassword('');await data.reload()
        })
      }}} footer={<Button type="submit" disabled={!password||action.busy}>Продолжить</Button>}>
      <div className="grid gap-3"><Input type="password" label="Текущий пароль 2FA" value={password} onChange={event=>setPassword(event.target.value)} required/><Problem message={action.error}/></div>
    </Dialog>
  </>
}
