// Monitoring follows the Classic template's KPI row and log panels.
import {useCan,useViewer} from './access'
import {useEffect,useRef,useState} from 'react'
import {Activity, Bot, CirclePlay, CircleStop, Plus, Settings2, Users} from 'lucide-react'
import {Badge} from '@dashral/ui/components/badge'
import {BarChart} from '@dashral/ui/components/bar-chart'
import {Button} from '@dashral/ui/components/button'
import {Card} from '@dashral/ui/components/card'
import SortableTable from './tables'
import {Dialog} from '@dashral/ui/components/dialog'
import {Input} from '@dashral/ui/components/input'
import {MetricCard} from '@dashral/ui/components/metric-card'
import {Progress} from '@dashral/ui/components/progress'
import {api,del,moscow,num,post,useAction,useData,url} from './api'
import {RefreshAccounts,Check,Empty,FormActions,Loading,Picker,Problem,TextArea,useConfirm} from './ui'
import {PageHeader} from './page-header'
import CommentAgents from './comment-agents'
import {actionTiming} from './autopilotTiming'

const actions=[['views','Просмотры'],['reactions','Реакции'],['reposts','Репосты'],['votes','Голоса']]
const postKinds={ad:'Реклама',giveaway:'Розыгрыш',poll:'Голосование реакциями',news:'Новость'}
const statuses={active:['Активен','success'],completed:['Завершён','neutral'],deleted:['Удалён','destructive']}
const targets={views:'view_target',reactions:'reaction_target',reposts:'repost_target'}
const progress=(post,key)=>{
  const execution=post['execution_'+key]
  const target=key==='votes'?post.poll?.target:post[targets[key]]
  return {done:0,pending:0,errors:0,...execution,target:execution?.target||target||0}
}
const emojis=['❤️','👍','👎','🔥','😭','🤬','😡','😍','💔','🤡','💩']
const name=channel=>channel.replace(/^https?:\/\/(?:t\.me|telegram\.me)\//,'@')
const activeBadge=active=><Badge color={active?'success':'neutral'} variant="soft">{active?'Работает':'Остановлен'}</Badge>

export function Autopilot() {
  const can=useCan(),viewer=useViewer()
  const monitor=useData(can('automatic.view')?'/api/automatic':null,5000)
  const reload=monitor.reload
  useEffect(()=>{
    let timer
    function publication(event){
      if(event.detail?.type==='publication'&&!timer){
        timer=setTimeout(()=>{timer=null;reload()},50)
      }
    }
    function resume(){if(!document.hidden)reload()}
    window.addEventListener('veltrix:event',publication)
    document.addEventListener('visibilitychange',resume)
    return ()=>{
      clearTimeout(timer)
      window.removeEventListener('veltrix:event',publication)
      document.removeEventListener('visibilitychange',resume)
    }
  },[reload])
  const [selected,setSelected]=useState('all')
  const [postDetail,setPostDetail]=useState(null)
  const [settings,setSettings]=useState(false)
  const [testing,setTesting]=useState(false)
  const [agents,setAgents]=useState(false)
  const canManageAgents=can('automatic.agents')&&(viewer.owner||viewer.all_channels)
  const [added,setAdded]=useState(false)
  const [link,setLink]=useState('')
  const action=useAction()
  const confirm=useConfirm()
  const channels=monitor.data?.channels||[]
  const channel=channels.find(item=>item.id===selected)
  const monitoring=channel?.monitoring??channel?.active
  const [commandLabel,setCommandLabel]=useState('')
  const channelPath=channel?'/api/automatic/channels/'+url(channel.id):null
  const posts=(channel?[channel]:channels).flatMap(item=>(item.posts||[]).map(post=>({...post,channel: item.channel,channelId:item.id,monitoring:item.monitoring??item.active})))
    .sort((left,right)=>Date.parse(right.post_date)-Date.parse(left.post_date))
  const detail=posts.find(post=>post.channelId===postDetail?.channelId&&post.post_id===postDetail?.post_id) || postDetail
  function command(cmd) {
    action.run(async()=>{
      if(cmd.startsWith('stop')&&!await confirm({title:channel?'Остановить мониторинг канала?':'Остановить мониторинг всех каналов?'}))return
      const controller=new AbortController()
      const timer=setTimeout(()=>controller.abort(),30000)
      setCommandLabel(cmd==='stop'?'Останавливаем…':'Запускаем…')
      try {
        const path=channel?channelPath+'/'+cmd:'/api/automatic/'+cmd+'-all'
        const result=await api(path,{method:'POST',data:{},signal:controller.signal})
        const failures=Object.values(result?.start_errors||{})
        if(failures.length)throw Error(failures.join(' · '))
      }catch(error){
        if(controller.signal.aborted)throw Error('Сервер не подтвердил команду за 30 секунд. Проверьте статус канала перед повторной попыткой.')
        throw error
      }finally{
        clearTimeout(timer)
        setCommandLabel('')
        void reload()
      }
    })
  }
  const columns=[
    {id:'post',header:'Публикация',accessorFn:item=>'#'+item.post_id+' · '+name(item.channel)+' '+(item.post_text||''),cell:({row})=>
      <button type="button" className="grid max-w-64 cursor-pointer gap-1 text-start hover:text-primary-text" onClick={()=>setPostDetail(row.original)}>
        <span className="font-medium">{name(row.original.channel)} · #{row.original.post_id}</span>
        {row.original.giveaway?.status==='expired'&&<Badge variant="soft" color="neutral">Розыгрыш завершён</Badge>}
        {row.original.post_text&&<span className="truncate text-xs text-muted-foreground">{row.original.post_text}</span>}
      </button>},
    {id:'date',header:'Дата (МСК)',accessorFn:item=>item.post_date,cell:({getValue})=>moscow(getValue())},
    {id:'mode',header:'График',accessorFn:item=>viewModeLabel(item.view_mode)},
    {id:'status',header:'Статус',accessorFn:item=>statuses[item.status]?.[0],cell:({row,getValue})=><Badge variant="soft" color={statuses[row.original.status]?.[1]}>{getValue()}</Badge>},
    ...actions.map(([key,label])=>({id:key,header:label,accessorFn:item=>progress(item,key).done,cell:({row})=>{
      const result=progress(row.original,key)
      return <span className="tabular-nums">{num(result.done)} / {num(result.target)}</span>
    }})),
  ]
  function removeChannel(){
    action.run(async()=>{
      if(!await confirm({title:'Удалить канал из Автопилота?',text:name(channel.channel),danger:true,label:'Удалить'}))return
      await del(channelPath);setSelected('all');setSettings(false);await monitor.reload()
    })
  }
  return <>
    <PageHeader title="Автопилот" description="Состояние мониторинга, выполнение плана и журнал публикаций.">
      {can('automatic.test')&&channels.length>0&&<Button variant="outline" onClick={()=>setTesting(true)}>Тест поста</Button>}
      {can('automatic.settings')&&channel&&<Button variant="outline" onClick={()=>setSettings(true)}><Settings2/>Настройки</Button>}
      {canManageAgents&&<Button variant="outline" onClick={()=>setAgents(true)}><Bot/>Агенты</Button>}
      {can('automatic.remove')&&!can('automatic.settings')&&channel&&<Button variant="outline" color="destructive" onClick={removeChannel}>Удалить канал</Button>}
      {can('automatic.control')&&(channel ? <>
        <Button variant="outline" disabled={action.busy} onClick={()=>command(monitoring?'stop':'start')}>
          {monitoring?<CircleStop/>:<CirclePlay/>}{commandLabel||(monitoring?'Остановить':'Запустить')}
        </Button>
        {channel.active&&!monitoring&&!commandLabel&&<Button variant="outline" disabled={action.busy} onClick={()=>command('stop')}>Выключить</Button>}
      </> :
        (viewer.owner||viewer.all_channels)&&channels.length>0&&<><Button variant="outline" disabled={action.busy} onClick={()=>command('start')}><CirclePlay/>Запустить все</Button>
          <Button variant="outline" disabled={action.busy} onClick={()=>command('stop')}><CircleStop/>Остановить все</Button></>)}
    </PageHeader>
    <FormActions>
      <Button size="sm" variant={selected==='all'?'solid':'outline'} onClick={()=>setSelected('all')}>Все каналы</Button>
      {channels.map(item=><Button key={item.id} size="sm" variant={selected===item.id?'solid':'outline'} onClick={()=>setSelected(item.id)}>{name(item.channel)}</Button>)}
      {can('automatic.add')&&<Button size="sm" variant="outline" onClick={()=>setAdded(true)}><Plus/>Новый канал</Button>}
    </FormActions>
    <Problem message={monitor.error||action.error||channel?.error}/>
    {can('automatic.view')&&(!monitor.data&&!monitor.error?<Loading/>:<>
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard label={channel?'Мониторинг':'Активные каналы'} value={channel?Number(monitoring):monitor.data?.active_channels??null}
          formatValue={channel?()=>monitoring?'Работает':'Остановлен':undefined} icon={<Bot/>}/>
        <MetricCard label="Активные посты" value={(channel||monitor.data)?.active_posts_count??null} icon={<Activity/>}/>
        <MetricCard label="Доступные аккаунты" value={(channel||monitor.data)?.connected_accounts??null} icon={<RefreshAccounts reload={monitor.reload}/>}/>
        <MetricCard label={channel?'Последние просмотры':'Каналы'} value={channel?channel.views??null:monitor.data?.channel_count??null} icon={<Activity/>}/>
      </div>
      {channel&&<Card title={name(channel.channel)} description={`Режим «${viewModeLabel(channel.view_mode)}»`} action={activeBadge(monitoring)}>
        <div className="flex flex-wrap gap-2">
          <Badge variant="soft" color={channel.execute_plan?'success':'neutral'}>{channel.execute_plan?'Автовыполнение':'Наблюдение'}</Badge>
          {channel.subscribers_only&&<Badge variant="soft" color="info">Только подписчики{channel.subscriber_count!=null?' · '+channel.subscriber_count:''}</Badge>}
          <span className="text-sm text-muted-foreground">Последняя проверка {moscow(channel.checked_at)}</span>
        </div>
        {can('automatic.settings')&&<ChannelSchedule key={channel.id} channel={channel} path={channelPath} refresh={monitor.reload}/>}
      </Card>}
      <Card title="Журнал публикаций" description="Откройте пост для просмотра графиков и списка действий.">
        <SortableTable columns={columns} data={posts} getRowId={row=>row.channelId+':'+row.post_id} autoResetPage={false} emptyMessage="Публикаций пока нет"/>
      </Card>
    </>)}
    <Dialog open={added&&can('automatic.add')} onOpenChange={setAdded} title="Добавить Telegram-канал"
      description="Автопилот начнёт отслеживать новые публикации после добавления."
      form={{onSubmit:event=>{
        event.preventDefault()
        action.run(async()=>{
          const result=await post('/api/automatic/channels',{channel:link.trim()})
          setSelected(result.channels?.at(-1)?.id||'all');setLink('');setAdded(false);await monitor.reload()
        })
      }}}
      footer={<Button type="submit" disabled={action.busy}><Plus/>Добавить</Button>}>
      <div className="grid gap-3"><Input label="Ссылка" placeholder="https://t.me/channel" value={link} onChange={event=>setLink(event.target.value)} required/><Problem message={action.error}/></div>
    </Dialog>
    {can('automatic.settings')&&settings&&channel&&<ChannelSettings channel={channel} path={channelPath} close={()=>setSettings(false)} refresh={monitor.reload}
      remove={can('automatic.remove')?removeChannel:null}/>}
    {can('automatic.view')&&detail&&channels.some(item=>item.id===detail.channelId)&&<PostDetail post={detail} serverNow={monitor.data?.server_now} offline={!!monitor.error} close={()=>setPostDetail(null)}/>}
    {can('automatic.test')&&testing&&channels.length>0&&<TestPost channels={channels} initialId={channel?.id} close={()=>setTesting(false)}/>}
    {canManageAgents&&agents&&<CommentAgents close={()=>setAgents(false)}/>}
  </>
}

const viewModes=[['legacy','Легаси'],['realistic','Реалистик'],['hybrid','Легаси + Реалистик']]
const viewModeLabel=mode=>viewModes.find(([id])=>id===mode)?.[1]||viewModes[0][1]

function editLegacyShare(values, index, value) {
  const chosen=Math.round(value*100)
  const others=values.map((value,i)=>i===index?0:Number(value))
  if(!others.some(Boolean))others.fill(1).fill(0,index,index+1)
  const sum=others.reduce((total,value)=>total+value,0)
  const exact=others.map(value=>value*(10000-chosen)/sum)
  const units=exact.map(Math.floor)
  const remainder=10000-chosen-units.reduce((total,value)=>total+value,0)
  const order=others.map((_,i)=>i).filter(i=>i!==index).sort((a,b)=>(exact[b]-units[b])-(exact[a]-units[a]))
  for(const i of order.slice(0,remainder))units[i]++
  units[index]=chosen
  return units.map(value=>value/100)
}

function ScheduleBars({values,realistic,onChange}) {
  const [selected,setSelected]=useState(0)
  const drag=useRef(null)
  const plot=useRef(null)
  const [activeScale,setActiveScale]=useState(null)
  const scale=activeScale??(realistic?100:Math.min(100,Math.max(20,Math.ceil(Math.max(...values)*1.25/10)*10)))
  const label=i=>realistic?String(i).padStart(2,'0')+':00 МСК':'Час '+(i+1)
  const measure=realistic?'Активность':'Доля'
  function change(index,value,base=values){
    value=Math.min(100,Math.max(0,Math.round(value*10)/10))
    if(realistic)onChange(base.map((current,i)=>i===index?value:current))
    else onChange(editLegacyShare(base,index,value))
  }
  function release(event){
    if(drag.current?.id!==event.pointerId)return
    drag.current=null
    setActiveScale(null)
  }
  return <div className="min-w-0">
    <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-sm font-medium">{realistic?'Прайм-тайм по МСК':'Доли по часам после публикации'}</h3>
      <p className="text-sm tabular-nums text-muted-foreground">{label(selected)} · {num(values[selected])}%</p>
    </div>
    <div className="overflow-x-auto pb-2">
      <div className="grid min-w-[38rem] grid-cols-[2.5rem_minmax(0,1fr)]">
        <div aria-hidden="true" className="flex h-52 flex-col justify-between pe-2 text-end text-xs text-muted-foreground">
          {[scale,scale/2,0].map(value=><span key={value}>{value}%</span>)}
        </div>
        <div>
          <div ref={plot} className="relative grid h-52 grid-cols-[repeat(24,minmax(0,1fr))] rounded-md border border-divider">
            <span aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-1/2 border-t border-dashed border-divider"/>
            {values.map((value,i)=><button key={i} type="button" role="slider" aria-label={measure+' · '+label(i)}
              aria-orientation="vertical" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Number(value)} aria-valuetext={num(value)+'%'}
              className="relative flex cursor-ns-resize touch-pan-x items-end justify-center rounded-sm hover:bg-muted/50 focus-visible:z-10 focus-visible:ring-2 focus-visible:ring-ring"
              onFocus={()=>setSelected(i)} onPointerEnter={()=>{if(!drag.current)setSelected(i)}} onPointerDown={event=>{
                if(event.button!==0||drag.current)return
                setSelected(i)
                event.currentTarget.setPointerCapture(event.pointerId)
                setActiveScale(scale)
                drag.current={id:event.pointerId,y:event.clientY,start:Number(value),values,scale,height:plot.current.clientHeight}
              }} onPointerMove={event=>{
                const motion=drag.current
                if(motion?.id!==event.pointerId||motion.y===event.clientY&&Number(value)===motion.start)return
                change(i,motion.start+(motion.y-event.clientY)*motion.scale/motion.height,motion.values)
              }} onLostPointerCapture={release} onKeyDown={event=>{
                const offsets={ArrowUp:1,ArrowRight:1,ArrowDown:-1,ArrowLeft:-1,PageUp:10,PageDown:-10}
                if(!(event.key in offsets)&&event.key!=='Home'&&event.key!=='End')return
                event.preventDefault()
                change(i,event.key==='Home'?0:event.key==='End'?100:Number(value)+offsets[event.key])
              }}>
              <span aria-hidden="true" className={`pointer-events-none w-3/4 rounded-t-sm ${selected===i?'bg-primary':'bg-primary/60'}`}
                style={{height:`max(3px, ${Math.min(100,value/scale*100)}%)`}}/>
            </button>)}
          </div>
          <div aria-hidden="true" className="mt-1 grid grid-cols-[repeat(24,minmax(0,1fr))] text-center text-xs text-muted-foreground">
            {values.map((_,i)=><span key={i}>{i%3===0?(realistic?String(i).padStart(2,'0'):i+1):''}</span>)}
          </div>
        </div>
      </div>
    </div>
    <p className="text-xs text-muted-foreground">Перетащите столбец вверх или вниз. {realistic?'Часы указаны по МСК.':'Остальные доли перераспределяются до суммы 100%.'}</p>
  </div>
}

function ChannelSchedule({channel,path,refresh}) {
  const [form,setForm]=useState(()=>{
    const minutes=Math.round((channel.morning_peak??8.5)*60)%1440
    return {view_mode:channel.view_mode||'legacy', view_day2_pct:channel.view_day2_pct??10,
      morning_peak:[Math.floor(minutes/60),minutes%60].map(value=>String(value).padStart(2,'0')).join(':'),
      opening:[channel.opening_views_pct??'',...(channel.next_hours_pct||[null,null]).map(value=>value??'')],
      hours:channel.hours, view_activity:channel.view_activity}
  })
  const [testAt,setTestAt]=useState(()=>new Date(Date.now()+3*3600000).toISOString().slice(0,16))
  const [preview,setPreview]=useState(null)
  const [saved,setSaved]=useState(false)
  const action=useAction()
  const realistic=form.view_mode==='realistic'
  const hybrid=form.view_mode==='hybrid'
  const hourField=realistic?'view_activity':'hours'
  const update=(key,value)=>{setForm(current=>({...current,[key]:value}));setPreview(null);setSaved(false)}
  const payload=()=>({...form,view_day2_pct:Number(form.view_day2_pct),
    opening_views_pct:form.opening[0]===''?null:Number(form.opening[0]),
    next_hours_pct:form.opening.slice(1).map(value=>value===''?null:Number(value)),
    morning_peak:form.morning_peak.split(':').reduce((total,value,index)=>total+Number(value)/60**index,0),
    hours:form.hours.map(Number),view_activity:form.view_activity.map(Number)})
  return <form className="mt-4 grid gap-4 border-t border-divider pt-4" onSubmit={event=>{
    event.preventDefault()
    action.run(async()=>{await post(path+'/schedule',payload());await refresh();setSaved(true)})
  }}>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      <Picker label="График" items={viewModes} value={form.view_mode} onValueChange={value=>update('view_mode',value)}/>
      {(realistic||hybrid)&&<Input label="Утренний пик (МСК)" type="time" value={form.morning_peak}
        onChange={event=>update('morning_peak',event.target.value)} required/>}
      {realistic&&
        <Input label="Доля второго дня, %" type="number" min={0} max={100} step={1} value={form.view_day2_pct}
          onChange={event=>update('view_day2_pct',event.target.value)} required/>}
    </div>
    {realistic&&<table className="w-full max-w-lg text-left text-sm">
      <caption className="mb-2 text-left text-muted-foreground">Доли от цели просмотров. Пустое поле — автоматически.</caption>
      <thead><tr><th scope="col">Час после публикации</th><th scope="col">Доля, %</th></tr></thead>
      <tbody>{form.opening.map((value,hour)=><tr key={hour} className="border-t border-divider">
        <th scope="row" className="py-2 font-normal">{hour+1}</th>
        <td className="w-32 py-2"><Input aria-label={'Доля за час '+(hour+1)} type="number" min={0} max={100} step={1}
          value={value} placeholder="Авто" onChange={event=>update('opening',form.opening.map((item,i)=>i===hour?event.target.value:item))}/></td>
      </tr>)}</tbody>
    </table>}
    <p className="text-sm text-muted-foreground">На первые 10 секунд после публикации запланировано 15% просмотров первого часа.</p>
    {hybrid?<p className="text-sm text-muted-foreground">На первый час приходится 36–38% просмотров днём и 30–32% глубокой ночью по МСК. Далее плавный спад с небольшим утренним подъёмом в пределах 48 часов.</p>:
      <ScheduleBars key={hourField} values={form[hourField]} realistic={realistic}
        onChange={values=>update(hourField,values)}/>}
    <FormActions>
      <Button type="submit" disabled={action.busy}>Сохранить расписание</Button>
      <Input type="datetime-local" label="Время тестовой публикации (МСК)" value={testAt} onChange={event=>{setTestAt(event.target.value);setPreview(null)}}/>
      <Button type="button" variant="outline" disabled={action.busy||!testAt} onClick={()=>action.run(async()=>{
        const now=new Date(testAt+'+03:00')
        if(!Number.isFinite(now.getTime()))throw new Error('Укажите дату публикации')
        setPreview(await post(path+'/preview-views',{...payload(),published:now.toISOString(),total:Number(channel.max_views)||100}))
      })}>Предпросмотр по МСК</Button>
    </FormActions>
    {saved&&<p className="text-sm text-success-text" role="status">Расписание сохранено.</p>}
    <Problem message={action.error}/>
    {preview?.counts?.length>0&&<section>
      <h3 className="mb-2 text-sm font-medium">План просмотров</h3>
      <Hourly data={preview.counts} title="План просмотров" published={preview.published}/>
    </section>}
  </form>
}

function ChannelSettings({channel,path,close,refresh,remove}) {
  const [form,setForm]=useState({
    max_reposts:channel.max_reposts??'',
    ...Object.fromEntries(Object.keys(channel.prompt_defaults||{}).map(key=>[key,channel[key]])),
    max_views:channel.max_views||0,max_reactions:channel.max_reactions||0,
    giveaway_entries:!!channel.giveaway_entries,execute_plan:!!channel.execute_plan,views_enabled:!!channel.views_enabled,subscribers_only:!!channel.subscribers_only,
    allowed_reactions:channel.allowed_reactions||['❤️'],reaction_prompt:channel.reaction_prompt||'',
    giveaway_limit:channel.giveaway_limit??0,
  })
  const [fullPrompt,setFullPrompt]=useState('')
  const [pollPrompt,setPollPrompt]=useState(false)
  const [roster,setRoster]=useState({count:channel.subscriber_count,checkedAt:channel.subscribers_checked_at})
  const viewLimit=form.subscribers_only ? roster.count : channel.connected_accounts
  const clampViews=value=>value!==''&&viewLimit!=null&&Number(value)>viewLimit?viewLimit:value
  const update=(key,value)=>{
    setFullPrompt('')
    setForm(state=>{
      const next={...state,[key]:value}
      if(key==='subscribers_only'&&value&&roster.count!=null)next.max_views=Math.min(Number(next.max_views),roster.count)
      return next
    })
  }
  const action=useAction()
  const payload=()=>({...form,max_views:Number(clampViews(form.max_views)),max_reactions:Number(form.max_reactions),
    max_reposts:form.max_reposts===''?null:Number(form.max_reposts),
    giveaway_limit:Number(form.giveaway_limit)})
  function refreshSubscribers(){
    action.run(async()=>{
      const result=await post(path+'/subscribers')
      const refreshed=result.channels.find(item=>item.id===channel.id)
      if(!refreshed)return
      setRoster({count:refreshed.subscriber_count,checkedAt:refreshed.subscribers_checked_at})
      if(refreshed.subscriber_count!=null)setForm(previous=>previous.subscribers_only?{
        ...previous,max_views:Math.min(Number(previous.max_views),refreshed.subscriber_count),
      }:previous)
      await refresh()
    })
  }
  return <Dialog open title="Настройки канала" description={name(channel.channel)} onOpenChange={open=>{if(!open&&!action.busy)close()}}
    size="xl" form={{onSubmit:event=>{event.preventDefault();action.run(async()=>{await post(path+'/config',payload());await refresh();close()})}}}
    footer={<>{remove&&<Button type="button" variant="ghost" color="destructive" disabled={action.busy} onClick={remove}>Удалить канал</Button>}<Button type="submit" disabled={action.busy}>Сохранить</Button></>}>
    <div className="grid gap-4">
      <div className="grid gap-3 sm:grid-cols-2">
        {[['max_views','Цель просмотров'],['max_reactions','Лимит реакций']].map(([key,label])=><Input key={key} label={label} type="number" min={0}
          max={key==='max_views'?undefined:channel.connected_accounts}
          description={key==='max_views'&&viewLimit!=null?'Максимум: '+viewLimit:undefined}
          value={form[key]} onChange={event=>update(key,key==='max_views'?clampViews(event.target.value):event.target.value)} required/>)}
        <Input label="Максимум репостов на пост" type="number" min={0} step={1} placeholder="Автоматически"
          value={form.max_reposts} onChange={event=>update('max_reposts',event.target.value)}
          description="Для новых постов. 0 отключает репосты. Пустое поле оставляет расчёт по плану."/>
      </div>
      <div className="flex flex-wrap gap-x-4">
        {[['views_enabled','Добавлять просмотры'],['execute_plan','Выполнять план'],['subscribers_only','Только подписчики'],['giveaway_entries','Участвовать в розыгрышах']].map(([key,label])=><Check key={key} checked={form[key]} disabled={action.busy} onChange={value=>{
          update(key,value)
          if(key==='subscribers_only'&&value&&roster.count==null)refreshSubscribers()
        }}>{label}</Check>)}
      </div>
      {form.giveaway_entries&&<Input label="Лимит аккаунтов на розыгрыш" type="number" min={0} step={1}
        value={form.giveaway_limit} onChange={event=>update('giveaway_limit',event.target.value)}
        description="0 — все доступные аккаунты с меткой «Публичный»." required/>}
      {form.subscribers_only&&<div className="grid gap-2 rounded-lg border border-divider p-3 text-sm">
        <p>{roster.count==null?'Список подписчиков ещё не проверен.':'Подтверждено подписчиков: '+roster.count}
          {roster.checkedAt&&<span className="ms-2 text-muted-foreground">{moscow(roster.checkedAt)} МСК</span>}</p>
        <div><Button type="button" variant="outline" size="sm" disabled={action.busy} onClick={refreshSubscribers}>Обновить список подписчиков</Button></div>
      </div>}
      <div className="grid gap-2">
        <strong className="text-sm">Разрешённые реакции</strong>
        <div className="flex flex-wrap gap-2">
          {[...new Set([...form.allowed_reactions,...emojis])].map(emoji=><Button key={emoji} type="button" size="sm" variant={form.allowed_reactions.includes(emoji)?'solid':'outline'} aria-pressed={form.allowed_reactions.includes(emoji)}
            onClick={()=>update('allowed_reactions',form.allowed_reactions.includes(emoji)?form.allowed_reactions.filter(item=>item!==emoji):[...form.allowed_reactions,emoji])}>{emoji}</Button>)}
        </div>
      </div>
      <div className="grid gap-2">
        <h3 className="text-sm font-semibold">Промпты DeepSeek</h3>
        <p className="text-sm text-muted-foreground">Изменения применятся к новым постам. Лимит и список разрешённых реакций подставляются автоматически.</p>
        {[
          ['reaction_prompt','Инструкция канала','Тематика канала и предпочтения аудитории'],
          ['emoji_prompt','Реакции','Правила выбора и распределения эмодзи'],
          ['repost_prompt','Репосты и реклама','Оценка важности публикации и типа поста'],
          ['poll_prompt','Опросы','Дополнительная инструкция для встроенных опросов'],
          ['system_prompt','Роль и формат ответа','Сохраните имена полей JSON для обработки ответа'],
        ].map(([key,label,hint])=><details key={key} className="rounded-lg border border-divider p-3">
          <summary className="cursor-pointer text-sm font-medium">{label}{form[key]!==channel[key]?' · изменено':''}</summary>
          <div className="mt-3 grid gap-2">
            <TextArea label={hint} rows={9} maxLength={6000} value={form[key]??''} onChange={event=>update(key,event.target.value)}/>
            <FormActions>
              <span className="text-xs text-muted-foreground">{form[key]?.length||0} / 6000</span>
              <Button type="button" size="sm" variant="ghost" disabled={form[key]===channel[key]} onClick={()=>update(key,channel[key])}>Отменить правки</Button>
              <Button type="button" size="sm" variant="outline" onClick={()=>update(key,channel.prompt_defaults[key])}>По умолчанию</Button>
            </FormActions>
          </div>
        </details>)}
        <Check checked={pollPrompt} onChange={value=>{setPollPrompt(value);setFullPrompt('')}}>Промпт для поста с опросом</Check>
        <div><Button type="button" variant="outline" size="sm" disabled={action.busy} onClick={()=>action.run(async()=>{
          if(fullPrompt){setFullPrompt('');return}
          setFullPrompt((await post(path+'/preview-reaction-prompt',{...payload(),poll:pollPrompt})).prompt)
        })}>{fullPrompt?'Скрыть полный промпт':'Показать полный промпт'}</Button></div>
        {fullPrompt&&<>
          <pre className="whitespace-pre-wrap break-words rounded-lg border border-divider bg-background p-3 text-sm">{fullPrompt}</pre>
          <p className="text-xs text-muted-foreground">Для конкретного поста подставляются его лимит и разрешённые реакции. Для встроенного опроса добавляется инструкция для голосования.</p>
        </>}
      </div>
      <Problem message={action.error}/>
    </div>
  </Dialog>
}

function Hourly({data,title,published,observed}) {
  const start=Date.parse(published)
  const rows=(data||[]).map((value,index)=>({
    label:Number.isFinite(start)?moscow((start+index*3600000)/1000,{day:'numeric',hour:'2-digit',minute:'2-digit'}):String(index),
    plan:value,
    actual:observed?.[index],
  }))
  return rows.length?<BarChart data={rows} index="label" height={230} aria-label={title} showLegend={!!observed}
    series={[{key:'plan',label:title,color:'var(--primary)'},...(observed?[{key:'actual',label:'Прирост по замерам Telegram',color:'var(--success)'}]:[])]}/>:<Empty>Данные графика пока недоступны.</Empty>
}
function ReactionExplanation({suggestion}) {
  if(!suggestion?.reactions?.length&&!suggestion?.reason)return null
  return <section className="grid gap-2 rounded-lg border border-divider p-3 text-sm">
    <h3 className="font-medium">Рекомендации по реакциям</h3>
    {suggestion.reason&&<p className="text-muted-foreground">{suggestion.reason}</p>}
    {suggestion.reactions?.length>0&&<ul className="grid gap-1">
      {suggestion.reactions.map(({emoji,count})=><li key={emoji}>
        <span className="font-medium">{emoji} · {num(count)}</span>
        {suggestion.reaction_reasons?.[emoji]&&<span className="ms-2 text-muted-foreground">{suggestion.reaction_reasons[emoji]}</span>}
      </li>)}
    </ul>}
  </section>
}

function TestPost({channels,initialId,close}) {
  const can=useCan()
  const [channel,setChannel]=useState(initialId||channels[0].id)
  const [link,setLink]=useState('')
  const [text,setText]=useState('')
  const [button,setButton]=useState('none')
  const [result,setResult]=useState(null)
  const [count,setCount]=useState('')
  const [job,setJob]=useState(null)
  const action=useAction()
  const confirm=useConfirm()
  const plan=result?.plan
  const canLaunch=plan?.launch_link&&Number.isInteger(Number(count))&&Number(count)>=1&&Number(count)<=plan.available
  const path='/api/automatic/channels/'+url(channel)+'/test-post'
  function edit(set,value){set(value);setResult(null);setJob(null)}
  function launch(){
    action.run(async()=>{
      if(!await confirm({title:'Запустить участие в розыгрыше?',text:`Аккаунтов с меткой «Публичный» — ${count}. Заказ появится в «Услугах».`,label:'Запустить'}))return
      const response=await post(path+'/start',{link:plan.launch_link,count:Number(count)})
      setJob(response.job)
    })
  }
  return <Dialog open size="xl" title="Тест поста" description="Предпросмотр анализа и действий по условиям розыгрыша."
    onOpenChange={open=>{if(!open)close()}} form={{onSubmit:event=>{
      event.preventDefault()
      action.run(async()=>{
        setResult(null);setJob(null)
        const inspected=await post(path,{link,text,button})
        setResult(inspected);setCount(String(inspected.plan?.accounts||''))
      })
    }}} footer={<>
      <Button type="submit" variant={plan?.launch_link?'outline':'solid'} disabled={action.busy||!(link.trim()||text.trim())}>Проверить пост</Button>
      {can('automatic.launch')&&plan?.launch_link&&<Button type="button" disabled={action.busy||!canLaunch||!!job} onClick={launch}>Запустить</Button>}
    </>}>
    <div className="grid gap-4">
      <Picker label="Настройки канала" items={channels.map(item=>[item.id,name(item.channel)])} value={channel} disabled={action.busy} onValueChange={value=>edit(setChannel,value)}/>
      <Input label="Ссылка на публикацию" placeholder="https://t.me/channel/123" value={link} disabled={action.busy} onChange={event=>edit(setLink,event.target.value)}/>
      {!link.trim()&&<>
        <TextArea label="Текст публикации" rows={5} value={text} disabled={action.busy} onChange={event=>edit(setText,event.target.value)}/>
        <Picker label="Кнопка под постом" items={[[ 'none','Без кнопки'],['link','Ссылка'],['action','Кнопка с действием']]} value={button} disabled={action.busy} onValueChange={value=>edit(setButton,value)}/>
      </>}
      <Problem message={action.error}/>
      {result&&<>
        <p className="text-sm font-medium">{postKinds[result.kind]||result.kind} · {result.analysis_source==='deepseek'?'DeepSeek':'Правила панели'}</p>
        {result.analysis_note&&<p className="text-sm text-muted-foreground">{result.analysis_note}</p>}
        {result.giveaway?.note&&<p className="text-sm text-muted-foreground">{result.giveaway.note}</p>}
        {result.plan&&<section className="grid gap-2 rounded-lg border border-divider p-3 text-sm">
          <h3 className="font-medium">{result.plan.service} · {num(result.plan.accounts)} аккаунтов «Публичный»</h3>
          <p className="text-muted-foreground">Расписание «Реалистик» до {moscow(result.plan.deadline)} МСК</p>
          {can('automatic.launch')&&plan.launch_link&&<Input label="Число аккаунтов" type="number" min={1} max={plan.available} step={1} value={count} disabled={action.busy||!!job||!plan.available}
            description={`Доступно с меткой «Публичный» — ${num(plan.available)}`} onChange={event=>setCount(event.target.value)}/>}
          {job&&<p role="status">Заказ {job.seq?'#'+job.seq:''} · {num(job.accounts)} аккаунтов. {can('orders.multi.view')&&<a className="underline" href={'#orders?job='+url('multi:'+job.id)}>Открыть в услугах</a>}</p>}
          <ol className="grid list-decimal gap-2 ps-5">{result.plan.steps.map((step,index)=><li key={index}>
            <p>{step.service} · {step.post||step.channel}</p>
            {step.subscribe.length>0&&<p>Подписаться на {step.subscribe.join(', ')}.</p>}
            <p>Посмотреть пост и нажать кнопку участия. Шанс ❤️ — 50%.</p>
            {step.skipped_conditions.length>0&&<p className="text-muted-foreground">Пропуск условий · {step.skipped_conditions.join(', ')}</p>}
          </li>)}</ol>
        </section>}
        <ReactionExplanation suggestion={result.suggestion}/>
      </>}
    </div>
  </Dialog>
}

function PostDetail({post,serverNow,offline,close}) {
  const can=useCan()
  const [metric,setMetric]=useState('views')
  const [now,setNow]=useState(()=>Date.parse(serverNow)||Date.now())
  useEffect(()=>{
    const start=performance.now()
    const server=Date.parse(serverNow)||Date.now()
    setNow(server)
    const timer=setInterval(()=>setNow(server+performance.now()-start),1000)
    return ()=>clearInterval(timer)
  },[serverNow])
  const stale=offline||now-Date.parse(serverNow)>15000
  const chart=metric==='views'?['model_view_hours','observed_view_hours','План просмотров']:['model_reaction_hours','observed_reaction_hours','План реакций']
  const observed=post[chart[1]]?.some(Number.isFinite)?post[chart[1]]:null
  const counter=metric==='views'?post.views:post.actual_reactions
  return <Dialog open onOpenChange={open=>{if(!open)close()}} size="xl" title={name(post.channel)+' · #'+post.post_id} description={moscow(post.post_date)+' МСК'}>
    <div className="grid gap-4">
      {post.status==='deleted'&&<div><Badge variant="soft" color="destructive">Удалён</Badge></div>}
      {post.button_kind==='ad'&&<p className="text-sm text-muted-foreground">Реклама · кнопка-ссылка</p>}
      {post.button_kind==='giveaway'&&!post.giveaway&&<p className="text-sm text-muted-foreground">Розыгрыш · кнопка с действием</p>}
      {post.giveaway&&<p className="text-sm text-muted-foreground">
        {post.giveaway.status==='expired'?'Розыгрыш завершён':
          post.giveaway.status==='queued'?'Розыгрыш · создан заказ «Уч» · аккаунтов: '+post.giveaway.account_count:
          post.giveaway.status==='pending'?'Розыгрыш · подготавливается заказ «Уч»':'Розыгрыш · '+post.giveaway.note}
        {post.giveaway.deadline&&' · итоги '+moscow(post.giveaway.deadline)+' МСК'}
        {can('orders.multi.view')&&post.giveaway.order_id&&<> · <a className="underline" href={'#orders?job='+url('multi:'+post.giveaway.order_id)}>Открыть в услугах</a></>}
        {!!post.giveaway.related_count&&' · связанных розыгрышей: '+post.giveaway.related_count}
        {post.giveaway.schedule_deadline&&' · участие до '+moscow(post.giveaway.schedule_deadline)+' МСК'}
      </p>}
      {post.post_text&&<p className="max-h-32 overflow-auto whitespace-pre-wrap text-sm">{post.post_text}</p>}
      <div className="grid gap-2 sm:grid-cols-2">
        {actions.map(([key,label])=>{
          const action=progress(post,key)
          const timing=stale?'Нет свежих данных · обновляем статус':actionTiming(post,key,action,now)
          return action?.target>0&&<div key={key} className="grid gap-2 rounded-lg border border-divider p-3 text-sm">
            <span className="flex justify-between gap-2">{label}<b>{action.done}/{action.target}</b></span>
            <Progress value={100*action.done/action.target} aria-label={label}/>
            <span className="text-xs text-muted-foreground">{timing} · ошибок: {action.errors}</span>
          </div>
        })}
      </div>
      <Picker items={actions.slice(0,2)} value={metric} onValueChange={setMetric} aria-label="График"/>
      <Hourly data={post[chart[0]]} observed={observed} title={chart[2]} published={post.post_date}/>
      <div className="grid gap-1 text-sm text-muted-foreground">
        <p>Счётчик Telegram · {counter==null?'—':num(counter)} · Замеров поста · {post.sample_count??0} · Проверено · {moscow(post.last_checked)} МСК</p>
        <p>{observed
          ? 'График показывает рост счётчика с первого замера. В списке указано выполнение плана.'
          : 'Пока нет двух сопоставимых замеров в пределах плана. В списке указано выполнение плана.'}</p>
      </div>
      {post.poll&&<Card title={post.poll.question} description={post.poll.open?'Опрос открыт':'Опрос закрыт'}>
        <ul className="grid gap-2 text-sm">{post.poll.options.map((option,index)=><li key={index} className="flex justify-between gap-2">{option.text}<b>{option.done}/{option.planned}</b></li>)}</ul>
      </Card>}
      <ReactionExplanation suggestion={post.suggestion}/>
      {post.suggestion?.message&&<p className="text-sm text-muted-foreground">{post.suggestion.message}</p>}
    </div>
  </Dialog>
}
