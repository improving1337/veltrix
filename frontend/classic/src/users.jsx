import {useState} from 'react'
import {Dices, Plus, Trash2} from 'lucide-react'
import {Button} from '@dashral/ui/components/button'
import {Card} from '@dashral/ui/components/card'
import {Dialog} from '@dashral/ui/components/dialog'
import {Input} from '@dashral/ui/components/input'
import {del,patch,post,useAction,useData,url} from './api'
import {Check,Empty,FormActions,Loading,Problem,useConfirm} from './ui'
import {PageHeader} from './page-header'

function generatePassword(){
  const alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
  return [...crypto.getRandomValues(new Uint8Array(8))].map(value=>alphabet[value&63]).join('')
}

export function UsersPage(){
  const query=useData('/api/users')
  const [editing,setEditing]=useState(null)
  const action=useAction()
  const confirm=useConfirm()
  function remove(name){
    action.run(async()=>{
      if(!await confirm({title:`Удалить пользователя ${name}?`,text:'Его сеансы входа в Veltrix будут завершены.',danger:true,label:'Удалить'}))return
      await del('/api/users/'+url(name));await query.reload()
    })
  }
  return <>
    <PageHeader title="Пользователи" description="Доступ операторов к вкладкам, действиям и каналам Автопилота.">
      <Button disabled={!query.data} onClick={()=>setEditing({})}><Plus/>Создать пользователя</Button>
    </PageHeader>
    <Problem message={query.error||action.error}/>
    {!query.data&&!query.error&&<Loading/>}
    {query.data&&<Card title="Пользователи панели">
      <div className="grid">
        <div className="flex justify-between border-b border-divider py-3 text-sm"><b>admin</b><span>Владелец</span></div>
        {query.data.items.map(user=><div key={user.username} className="flex flex-wrap items-center justify-between gap-3 border-b border-divider py-3 text-sm last:border-0">
          <div><b>{user.username}</b><p className="text-muted-foreground">{user.tabs.length} вкладок · {user.permissions.length} прав</p></div>
          <FormActions>
            <Button size="sm" variant="outline" onClick={()=>setEditing(user)}>Редактировать права</Button>
            <Button size="icon-sm" variant="ghost" color="destructive" disabled={action.busy} aria-label={'Удалить '+user.username} onClick={()=>remove(user.username)}><Trash2/></Button>
          </FormActions>
        </div>)}
        {!query.data.items.length&&<Empty>Дополнительных пользователей пока нет.</Empty>}
      </div>
    </Card>}
    {editing&&<UserEditor initial={editing} groups={query.data.groups} channels={query.data.channels}
      close={()=>setEditing(null)} saved={async()=>{await query.reload();setEditing(null)}}/>}
  </>
}

function UserEditor({initial,groups,channels,close,saved}){
  const existing=!!initial.username
  const [username,setUsername]=useState(initial.username||'')
  const [password,setPassword]=useState('')
  const [showPassword,setShowPassword]=useState(false)
  const [tabs,setTabs]=useState(initial.tabs||[])
  const [rights,setRights]=useState(initial.permissions||[])
  const [allChannels,setAllChannels]=useState(initial.channels===null)
  const [selected,setSelected]=useState(initial.channels||[])
  const action=useAction()
  const toggle=(set,name,checked)=>set(values=>checked?[...values,name]:values.filter(value=>value!==name))
  return <Dialog open onOpenChange={open=>{if(!open&&!action.busy)close()}} size="xl"
    title={existing?'Права пользователя '+username:'Создать пользователя'}
    description="Чтобы оператор мог и видеть данные, и выполнять действия, выдайте оба права."
    form={{onSubmit:event=>{
      event.preventDefault()
      action.run(async()=>{
        const body={username,password,tabs,permissions:rights,channels:allChannels?null:selected}
        if(existing)await patch('/api/users/'+url(username),body)
        else await post('/api/users',body)
        await saved()
      })
    }}} footer={<Button type="submit" disabled={action.busy}>Сохранить</Button>}>
    <div className="grid gap-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <Input label="Username" value={username} disabled={existing||action.busy} required minLength={3} maxLength={32}
          autoComplete="off" onChange={event=>setUsername(event.target.value)}/>
        <div className="flex items-end gap-2">
          <Input className="flex-1" label={existing?'Новый пароль':'Password'} type={showPassword?'text':'password'} value={password}
            required={!existing} minLength={8} maxLength={256} placeholder={existing?'Пусто — сохранить текущий':undefined}
            autoComplete="new-password" onChange={event=>setPassword(event.target.value)}/>
          <Button type="button" variant="outline" size="icon" aria-label="Сгенерировать пароль из 8 символов"
            onClick={()=>{setPassword(generatePassword());setShowPassword(true)}}><Dices/></Button>
        </div>
      </div>
      {Object.entries(groups).map(([tab,[label,features]])=><fieldset key={tab} className="rounded-lg border border-divider p-3">
        <legend className="px-1 text-sm font-medium">{label}</legend>
        <Check checked={tabs.includes(tab)} onChange={checked=>toggle(setTabs,tab,checked)}>Показывать вкладку</Check>
        {tabs.includes(tab)&&<>
          <div className="grid gap-x-3 sm:grid-cols-2">{Object.entries(features).map(([suffix,title])=>{
            const right=tab+'.'+suffix
            return <Check key={right} checked={rights.includes(right)} onChange={checked=>toggle(setRights,right,checked)}>{title}</Check>
          })}</div>
          {tab==='automatic'&&<div className="mt-2 border-t border-divider pt-2">
            <Check checked={allChannels} onChange={setAllChannels}>Все каналы, включая новые</Check>
            {!allChannels&&channels.map(({id,link})=><Check key={id} checked={selected.includes(id)}
              onChange={checked=>toggle(setSelected,id,checked)}>{link}</Check>)}
          </div>}
        </>}
      </fieldset>)}
      <Problem message={action.error}/>
    </div>
  </Dialog>
}
