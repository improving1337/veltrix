import {useState} from 'react'
import {Plus, Sparkles, Trash2, X} from 'lucide-react'
import {Button} from '@dashral/ui/components/button'
import {Dialog} from '@dashral/ui/components/dialog'
import {Input} from '@dashral/ui/components/input'
import {api,del,moscow,post,useAction,useData,url} from './api'
import {AccountPicker,Check,Empty,FormActions,Loading,Picker,Problem,TextArea,useConfirm} from './ui'

const path='/api/automatic/agents'
const channelName=link=>link.replace(/^https:\/\/t\.me\//,'')
const newAgent=()=>({account:'',channels:[],probability:50,enabled:true,style:'',delay_min:0,delay_max:0})

function parseChannels(input) {
  return input.trim().split(/[\s,;]+/).filter(Boolean).map(value=>{
    const name=value.replace(/^(?:(?:https?:\/\/)?(?:t\.me|telegram\.me)\/|@)/i,'').replace(/\/$/,'')
    if(!/^[a-z][a-z0-9_]{3,31}$/i.test(name))throw new Error('Укажите публичный канал · '+value)
    return 'https://t.me/'+name.toLowerCase()
  })
}

export default function CommentAgents({close}) {
  const data=useData(path)
  const action=useAction()
  const confirm=useConfirm()
  const [form,setForm]=useState(null)
  const [channelInput,setChannelInput]=useState('')
  const [examples,setExamples]=useState(null)
  const [testAgent,setTestAgent]=useState('')
  const [testLink,setTestLink]=useState('')
  const [result,setResult]=useState(null)
  const agents=data.data?.agents||[]
  const accounts=(data.data?.accounts||[]).filter(account=>account.name===form?.account||
    !agents.some(agent=>agent.telegram_id===account.id&&agent.id!==form?.id))
  const update=(field,value)=>setForm(previous=>({...previous,[field]:value}))
  function edit(agent) {
    action.setError('')
    setChannelInput('')
    setExamples(null)
    setForm({...newAgent(),...agent})
  }
  function applyChannels(value) {
    try {
      const channels=parseChannels(value)
      setForm(previous=>({...previous,channels:[...new Set([...previous.channels,...channels])]}))
      setChannelInput('')
      action.setError('')
    } catch(error) {
      setChannelInput(value)
      action.setError(error.message)
    }
  }
  function save() {
    action.run(async()=>{
      const channels=[...new Set([...form.channels,...parseChannels(channelInput)])]
      if(!form.account||!form.style.trim()||!channels.length||form.probability===''){
        throw new Error('Укажите аккаунт, вероятность, канал и стиль')
      }
      const delay_min=Number(form.delay_min),delay_max=Number(form.delay_max)
      if(form.delay_min===''||form.delay_max===''||!Number.isInteger(delay_min)||!Number.isInteger(delay_max)||
        delay_min<0||delay_min>delay_max||delay_max>2147483647)throw new Error('Проверьте диапазон задержки в целых секундах')
      const payload={...form,channels,probability:Number(form.probability),delay_min,delay_max}
      if(form.id)await api(path+'/'+url(form.id),{method:'PUT',data:payload})
      else await post(path,payload)
      setForm(null)
      await data.reload()
    })
  }
  function remove(agent) {
    action.run(async()=>{
      if(!await confirm({title:'Удалить агента?',text:agent.label,danger:true,label:'Удалить'}))return
      await del(path+'/'+url(agent.id))
      if(testAgent===agent.id)setTestAgent('')
      await data.reload()
    })
  }
  function buildStyle(){
    action.run(async()=>{
      const input=examples.map(value=>value.trim()).filter(Boolean)
      const built=await post(path+'/style',{examples:input})
      update('style',built.style)
      setExamples(null)
    })
  }
  function test(){
    action.run(async()=>{
      const agent=agents.find(item=>item.id===testAgent)
      if(!agent||!testLink.trim())return
      if(!await confirm({title:'Опубликовать тестовый комментарий?',text:agent.label+' · '+testLink.trim(),label:'Опубликовать'}))return
      setResult(null)
      const response=await post(path+'/test',{agent:agent.id,link:testLink.trim()})
      setResult(response.text)
      await data.reload()
    })
  }
  return <Dialog open onOpenChange={open=>{if(!open&&!action.busy)close()}} size="lg" title={form?(form.id?'Настроить агента':'Новый агент'):'Агенты'}
    description={form?undefined:'Агенты комментируют новые посты в каналах с запущенным мониторингом.'}
    footer={form?<><Button variant="outline" disabled={action.busy} onClick={()=>{action.setError('');setForm(null)}}>Назад</Button>
      <Button disabled={action.busy} onClick={save}>Сохранить</Button></>:null}>
    {form?<div className="grid gap-3">
      <AccountPicker label="Аккаунт агента" items={accounts} value={form.account} onChange={value=>update('account',value)}/>
      {form.account&&!accounts.some(account=>account.name===form.account)&&
        <p className="text-sm text-muted-foreground">{form.label} сейчас недоступен. Можно изменить настройки или выбрать другой аккаунт.</p>}
      {!accounts.length&&!form.account&&<p className="text-sm text-muted-foreground">Проверьте спамбан аккаунта во вкладке «Профили». Здесь доступны подключённые аккаунты со статусом «Отсутствует».</p>}
      <div className="grid gap-3 sm:grid-cols-3">
        <Input label="Вероятность, %" type="number" min={0} max={100} step="any"
          value={form.probability} onChange={event=>update('probability',event.target.value)}/>
        <Input label="Задержка от, с" type="number" min={0} step={1}
          value={form.delay_min} onChange={event=>update('delay_min',event.target.value)}/>
        <Input label="Задержка до, с" type="number" min={0} step={1}
          value={form.delay_max} onChange={event=>update('delay_max',event.target.value)}/>
      </div>
      <Check checked={form.enabled} onChange={value=>update('enabled',value)}>Агент включён</Check>
      <div className="grid gap-2">
        <Input label="Каналы" placeholder="cs2lab" value={channelInput}
          onChange={event=>{const value=event.target.value;if(/[\s,;]$/.test(value))applyChannels(value);else setChannelInput(value)}}
          onKeyDown={event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault();applyChannels(channelInput)}}}
          onBlur={()=>{if(channelInput.trim())applyChannels(channelInput)}}/>
        {!!form.channels.length&&<div className="flex flex-wrap gap-2">
          {form.channels.map(link=><span key={link} className="inline-flex items-center gap-1 rounded-full border border-divider px-2.5 py-1 text-sm">
            {channelName(link)}<button type="button" className="cursor-pointer rounded-full p-0.5 hover:text-destructive-text"
              onClick={()=>update('channels',form.channels.filter(item=>item!==link))} aria-label={'Убрать '+channelName(link)}><X size={14}/></button>
          </span>)}
        </div>}
      </div>
      <div className="grid gap-2">
        <FormActions><Button variant="outline" size="sm" disabled={action.busy} onClick={()=>setExamples(examples?null:[''])}><Sparkles/>AI · построить стиль</Button></FormActions>
        <TextArea label="Стиль комментирования" rows={4} maxLength={4000} value={form.style}
          onChange={event=>update('style',event.target.value)}/>
      </div>
      {examples&&<div className="grid gap-2 rounded-lg border border-divider p-3">
        {examples.map((value,index)=><Input key={index} label={'Пример '+(index+1)} value={value} maxLength={500}
          onChange={event=>{
            const text=event.target.value
            setExamples(previous=>{
              const next=previous.map((example,i)=>i===index?text:example)
              if(index===next.length-1&&text.trim()&&next.length<15)next.push('')
              return next
            })
          }}/>)}
        <FormActions><Button variant="outline" disabled={action.busy||!examples.some(value=>value.trim())}
          onClick={buildStyle}>Построить стиль</Button></FormActions>
      </div>}
    </div>:<div className="grid gap-3">
      <FormActions><Button variant="outline" disabled={!data.data||action.busy} onClick={()=>edit()}><Plus/>Создать агента</Button></FormActions>
      {!data.data&&!data.error?<Loading/>:data.data&&!agents.length?<Empty>Агентов пока нет</Empty>:agents.map(agent=>
        <div key={agent.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-divider p-3">
          <div className="grid min-w-0 gap-1 text-sm">
            <strong>{agent.label} · {agent.enabled?`${agent.probability}%`:'Выключен'}</strong>
            {agent.delay_max>0&&<span className="text-xs text-muted-foreground">Задержка {agent.delay_min}–{agent.delay_max} с</span>}
            <span className="break-words text-muted-foreground">{agent.channels.map(channelName).join(', ')}</span>
            {agent.last&&<span className={'break-words '+(agent.last.error?'text-destructive-text':'text-muted-foreground')}>
              {moscow(agent.last.at)} · {agent.last.error||agent.last.text}
            </span>}
          </div>
          <FormActions><Button variant="outline" size="sm" disabled={action.busy} onClick={()=>edit(agent)}>Настроить</Button>
            <Button variant="ghost" size="icon-sm" color="destructive" disabled={action.busy} onClick={()=>remove(agent)} aria-label={'Удалить '+agent.label}><Trash2/></Button></FormActions>
        </div>)}
      {!!agents.length&&<div className="grid gap-3 rounded-lg border border-divider p-3">
        <Picker label="Агент для теста" placeholder="Выберите агента" value={testAgent} onValueChange={setTestAgent}
          items={agents.map(agent=>[agent.id,agent.label])}/>
        <Input label="Ссылка на пост" placeholder="https://t.me/cs2lab/123" value={testLink} onChange={event=>setTestLink(event.target.value)}/>
        <FormActions><Button disabled={action.busy||!testAgent||!testLink.trim()} onClick={test}>Отправить тестовый комментарий</Button></FormActions>
        {result&&<p className="rounded-md border border-divider p-2 text-sm" role="status">Опубликовано · {result}</p>}
      </div>}
    </div>}
    <Problem message={action.error||data.error}/>
  </Dialog>
}
