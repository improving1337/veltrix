import {session,subscribe} from './signed'
import '@fontsource/inter/cyrillic-400.css'
import '@fontsource/inter/cyrillic-500.css'
import '@fontsource/inter/cyrillic-600.css'
import '@fontsource/inter/latin-400.css'
import '@fontsource/inter/latin-500.css'
import '@fontsource/inter/latin-600.css'
import './classic.css'

import {lazy,Suspense,useEffect,useState} from 'react'
import {createRoot} from 'react-dom/client'
import {LocaleProvider} from '@dashral/ui/lib/locale'
import {post,useAction,useData} from './api'
import {Button} from '@dashral/ui/components/button'
import {Dialog} from '@dashral/ui/components/dialog'
import {Input} from '@dashral/ui/components/input'
import {ConfirmProvider,Empty,Loading,Problem} from './ui'
import {labels,Shell} from './shell'
import {AccessContext} from './access'
import {Login} from './login'
import {Overview} from './overview'

const FreezeReport=lazy(()=>import('./profiles').then(module=>({default:module.FreezeReport})))
const Profiles=lazy(()=>import('./profiles').then(module=>({default:module.Profiles})))
const Orders=lazy(()=>import('./orders').then(module=>({default:module.Orders})))
const Inbox=lazy(()=>import('./inbox').then(module=>({default:module.Inbox})))
const Autopilot=lazy(()=>import('./autopilot').then(module=>({default:module.Autopilot})))
const Scenarios=lazy(()=>import('./scenarios').then(module=>({default:module.Scenarios})))
const Deploy=lazy(()=>import('./deploy').then(module=>({default:module.Deploy})))
const Settings=lazy(()=>import('./settings').then(module=>({default:module.Settings})))
const Tools=lazy(()=>import('./vpn').then(module=>({default:module.Tools})))
const UsersPage=lazy(()=>import('./users').then(module=>({default:module.UsersPage})))
const Cs3bet=lazy(()=>import('./cs3bet').then(module=>({default:module.Cs3bet})))

const translations={
  close:'Закрыть',cancel:'Отмена',continue:'Продолжить',done:'Готово',remove:'Удалить',selected:'Выбрано',
  loading:'Загрузка…',noResults:'Ничего не найдено',noMatches:'Нет совпадений',noData:'Нет данных',
  search:'Поиск',searchTable:'Поиск по таблице',filters:'Фильтры',columns:'Столбцы',export:'Экспорт',
  selectAllRows:'Выбрать все строки',selectRow:'Выбрать строку',rowsPerPage:'Строк на странице',
  previousPage:'Предыдущая страница',nextPage:'Следующая страница',firstPage:'Первая страница',lastPage:'Последняя страница',
  pageOf:'Страница {page} из {total}',
}

function route() {
  const [section,query]=location.hash.slice(1).split('?')
  return {page:Object.hasOwn(labels,section)?section:'overview',parameters:Object.fromEntries(new URLSearchParams(query))}
}
function App() {
  const [{page,parameters},setRoute]=useState(route)
  const [deployVisited,setDeployVisited]=useState(false)
  const viewer=useData('/api/me',8000)
  const who=viewer.data
  const hasTab=id=>!!(who?.owner||who?.tabs?.includes(id))
  const can=right=>!!(who?.owner||hasTab(right.split('.')[0])&&who?.permissions?.includes(right))
  const needsAccounts=!!who&&(can('accounts.view')||who.permissions.some(right=>
    can(right)&&(/^(cs3bet|messages|scenarios)\./.test(right)||['vpn.miniapp','vpn.transfer'].includes(right))))
  const preferences=useData((can('settings.view')||can('settings.edit'))?'/api/panel-settings':null,15000)
  const accounts=useData(needsAccounts?'/api/accounts':null,30000)
  const settings=preferences.data||who?.navigation
  const inboxEnabled=settings?.inbox_enabled!==false
  const inbox=useData(inboxEnabled&&can('messages.view')?'/api/inbox':null,45000)
  const reloadInbox=inbox.reload
  const reloadPreferences=preferences.reload
  const hasStream=can('messages.view')||can('automatic.view')
  useEffect(()=>{
    const listener=()=>setRoute(route())
    window.addEventListener('hashchange',listener)
    window.addEventListener('popstate',listener)
    return ()=>{window.removeEventListener('hashchange',listener);window.removeEventListener('popstate',listener)}
  },[])
  useEffect(()=>{
    if(!hasStream)return
    let timer
    const close=subscribe(reloadInbox,raw=>{
      let data
      try{data=JSON.parse(raw)}catch{return}
      if(!data||typeof data!=='object')return
      window.dispatchEvent(new CustomEvent('veltrix:event',{detail:data}))
      if(data.type==='settings'){reloadPreferences();viewer.reload()}
      if(data.card||data.type==='read'||data.type==='settings'){clearTimeout(timer);timer=setTimeout(reloadInbox,350)}
    })
    return ()=>{clearTimeout(timer);close()}
  },[hasStream,reloadInbox,reloadPreferences,viewer.reload])
  function navigate(id,params={}) {
    if(!Object.hasOwn(labels,id))return
    const query=new URLSearchParams(Object.entries(params).filter(([,value])=>value!=null)).toString()
    const hash=id==='overview'?'':'#'+id+(query?'?'+query:'')
    if(location.hash!==hash)history.pushState(null,'',location.pathname+hash)
    setRoute({page:id,parameters:params})
    window.scrollTo({top:0,behavior:'instant'})
  }
  const available=Object.keys(labels).filter(id=>(id==='freezes'?can('accounts.view'):hasTab(id))&&
    !(id==='messages'&&!inboxEnabled)&&!(id==='users'&&!who?.owner)&&!(id==='cs3bet'&&settings?.cs3bet_enabled!==true)&&
    (['users','settings','overview','cs3bet'].includes(id)||!settings?.hidden_tabs?.includes(id)))
  const profileLink=page==='accounts'&&parameters.account&&can('accounts.view')
  const current=profileLink||available.includes(page)?page:available[0]
  useEffect(()=>{if(current==='upload')setDeployVisited(true)},[current])
  useEffect(()=>{document.title=current?labels[current]+' — Veltrix':'Veltrix'},[current])
  const readable={
    freezes:can('accounts.view'),overview:can('overview.view'),accounts:can('accounts.view')||can('accounts.sessions')||can('accounts.security'),
    upload:['phone','import','settings'].some(right=>can('upload.'+right)),messages:can('messages.view'),
    automatic:can('automatic.view')||can('automatic.add')||can('automatic.agents')&&who.all_channels,cs3bet:['view','bet','bulk','promo','pickem','miniapp','rewards'].some(right=>can('cs3bet.'+right)),scenarios:can('scenarios.view'),
    vpn:['issue','history','settings','miniapp','transfer'].some(right=>can('vpn.'+right)),
    orders:who?.owner||who?.permissions.some(right=>right.startsWith('orders.')&&can(right)),
    settings:can('settings.view')||can('settings.edit')||can('settings.gmail'),users:who?.owner,
  }
  const items=accounts.data?.items||[]
  const screens={
    overview:<Overview navigate={navigate}/>,
    freezes:<FreezeReport navigate={navigate} accounts={items} reload={accounts.reload}/>,
    accounts:<Profiles key={JSON.stringify(parameters)} navigate={navigate} parameters={parameters} settings={settings} query={accounts}/>,
    messages:<Inbox accounts={items} inbox={inbox} russianOnly={!!settings?.inbox_russian_only}/>,
    orders:<Orders key={parameters.job||''} initialSelection={parameters.job}/>,
    automatic:<Autopilot/>,
    cs3bet:settings?.cs3bet_enabled===true?<Cs3bet accounts={items}/>:<Overview navigate={navigate}/>,
    scenarios:<Scenarios key={JSON.stringify(parameters)} parameters={parameters}/>,
    vpn:<Tools accounts={items} reloadAccounts={accounts.reload}/>,
    settings:<Settings settings={preferences.data} reload={preferences.reload}/>,
    users:<UsersPage/>,
  }
  if(!who)return viewer.error?<Problem message={viewer.error}/>:<Loading/>
  return <AccessContext.Provider value={who}>
    <Shell page={current} navigate={navigate} unread={inboxEnabled?inbox.data?.unread||0:0} available={available} username={who.username}>
      <Suspense fallback={<Loading/>}>
        {current==='upload'&&readable.upload?null:current&&readable[current]?screens[current]:<Empty>В этом разделе нет доступных действий.</Empty>}
      </Suspense>
      <Suspense fallback={current==='upload'?<Loading/>:null}>
        {(deployVisited||current==='upload')&&readable.upload&&<div hidden={current!=='upload'}>
          <Deploy settings={settings} reloadSettings={preferences.reload} reloadAccounts={accounts.reload}/>
        </div>}
      </Suspense>
      {can('accounts.edit')&&<AccountNotices query={accounts}/>}
    </Shell>
  </AccessContext.Provider>
}

function AccountNotices({query}) {
  const notices=query.data?.notices||[]
  const [dismissed,setDismissed]=useState([])
  const [dismissedProxy,setDismissedProxy]=useState([])
  const [newProxies,setNewProxies]=useState({})
  const [workingGroup,setWorkingGroup]=useState(null)
  const action=useAction()
  const pending=notices.filter(item=>!dismissed.includes(item.id))
  const sessions=[...new Set(pending.filter(item=>item.kind==='session').map(item=>item.account))]
  const frozen=[...new Set(pending.filter(item=>item.kind==='frozen').map(item=>item.account))]
  const proxyNotices=[...new Set(pending.filter(item=>item.kind==='proxy').map(item=>item.account))]
  const groups=new Map()
  for(const account of query.data?.items||[]){
    if(account.error_kind!=='proxy'||!account.proxy_group||dismissedProxy.includes(account.proxy_group))continue
    const group=groups.get(account.proxy_group)||{key:account.proxy_group,label:account.proxy,names:[]}
    group.names.push(account.name)
    groups.set(account.proxy_group,group)
  }
  const failedProxies=[...groups.values()]
  return <Dialog open={!!pending.length||failedProxies.length>0} showCloseButton={false} onOpenChange={()=>{}} title="Изменения в аккаунтах"
    footer={<Button disabled={action.busy} onClick={()=>action.run(async()=>{
      const ids=pending.map(item=>item.id)
      if(ids.length)await post('/api/account-notices/ack',{ids})
      setDismissed(previous=>[...previous,...ids])
      setDismissedProxy(previous=>[...previous,...failedProxies.map(group=>group.key)])
      await query.reload()
    })}>{failedProxies.length?'Позже':'Понятно'}</Button>}>
    {sessions.length>0&&<div><p className="font-medium">Пропали сессии аккаунтов — {sessions.length}</p><p className="break-words text-sm text-muted-foreground">{sessions.join(', ')}</p></div>}
    {frozen.length>0&&<div className="mt-2"><p className="font-medium">Заморозились аккаунты — {frozen.length}</p><p className="break-words text-sm text-muted-foreground">{frozen.join(', ')}</p></div>}
    {proxyNotices.length>0&&failedProxies.length===0&&<div className="mt-2">
      <p className="font-medium">Прокси был недоступен — {proxyNotices.length}</p>
      <p className="break-words text-sm text-muted-foreground">{proxyNotices.join(', ')}</p>
    </div>}
    {failedProxies.map(group=><form key={group.key} className="mt-3 grid gap-2 rounded-lg border border-divider p-3"
      onSubmit={event=>{
        event.preventDefault()
        setWorkingGroup(group.key)
        action.run(async()=>{
          try{
            await post('/api/proxy/replace-failed',{names:group.names,proxy:(newProxies[group.key]||'').trim()})
            await query.reload()
          }finally{setWorkingGroup(null)}
        })
      }}>
      <p className="font-medium">Прокси недоступен: {group.label}</p>
      <p className="break-words text-sm text-muted-foreground">
        Аккаунты временно отключены ({group.names.length}): {group.names.join(', ')}
      </p>
      <Input label="Новый прокси" value={newProxies[group.key]||''} required
        placeholder="http://логин:пароль@хост:порт" autoComplete="off"
        onChange={event=>setNewProxies(previous=>({...previous,[group.key]:event.target.value}))}/>
      <Button type="submit" disabled={action.busy||!newProxies[group.key]?.trim()}>
        {workingGroup===group.key?'Проверяю прокси и подключаю…':'Проверить и заменить'}
      </Button>
    </form>)}
    <Problem message={action.error}/>
  </Dialog>
}

function Entry(){
  const [login,setLogin]=useState(location.pathname==='/login'||!session())
  return login?<Login enter={()=>{history.replaceState(null,'','/');setLogin(false)}}/>:<App/>
}

createRoot(document.getElementById('root')).render(
  <LocaleProvider locale="ru-RU" messages={translations}>
    <ConfirmProvider><Entry/></ConfirmProvider>
  </LocaleProvider>,
)
