import {useEffect,useRef,useState} from 'react'
import {KeyRound,Send,ShieldCheck} from 'lucide-react'
import {Button} from '@dashral/ui/components/button'
import {Input} from '@dashral/ui/components/input'
import {post} from './api'
import {Logo} from './shell'

const closed={denied:'Вход отклонён',expired:'Время истекло',cancelled:'Заявка отменена',consumed:'Заявка уже использована'}
export function Login({enter}){
  const [name,setName]=useState('admin')
  const [ticket,setTicket]=useState(null)
  const [delivered,setDelivered]=useState(false)
  const [left,setLeft]=useState(300)
  const [digits,setDigits]=useState(Array(5).fill(''))
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const cells=useRef([])
  const queue=useRef(Promise.resolve())
  const active=useRef(null)
  async function start(telegram){
    if(busy)return
    const popup=telegram?window.open('about:blank','_blank'):null
    if(popup)popup.opener=null
    setBusy(true);setError('')
    try{
      const data=await post('/api/auth/start',{username:name})
      if(!data.id)throw Error(data.error)
      active.current=data.id
      setTicket(data);setDelivered(false);setLeft(data.left);setDigits(Array(5).fill(''))
      if(popup)popup.location.replace(data.link)
    }catch(e){popup?.close();setError(e.message)}
    finally{setBusy(false)}
  }
  function update(action,code){
    const id=ticket.id
    queue.current=queue.current.then(async()=>{
      if(active.current!==id)return
      try{
        const data=await post('/api/auth/'+action,{id,code})
        if(data.ok){active.current=null;enter();return}
        if(data.state in closed){
          active.current=null;setTicket(null);setError(data.error||closed[data.state]);return
        }
        if(data.delivered)setDelivered(true)
        if(data.left!=null)setLeft(data.left)
        if(data.error){
          setError(data.error);setDigits(Array(5).fill(''));cells.current[0]?.focus()
        }
      }catch(e){setError(e.message)}
    })
  }
  useEffect(()=>{
    if(!ticket)return
    let stopped=false
    const tick=setInterval(()=>setLeft(n=>Math.max(0,n-1)),1000)
    let timer
    function poll(){
      if(stopped)return
      update('poll')
      queue.current.finally(()=>{if(!stopped)timer=setTimeout(poll,1500)})
    }
    poll()
    return ()=>{stopped=true;clearTimeout(timer);clearInterval(tick)}
  },[ticket])
  function fill(i,value){
    const clean=value.replace(/\D/g,'').slice(0,5)
    if(clean.length===5)i=0
    const next=[...digits]
    next[i]=''
    for(let n=0;n<clean.length&&i+n<5;n++)next[i+n]=clean[n]
    setDigits(next);setError('')
    if(clean)cells.current[Math.min(i+clean.length,4)]?.focus()
    if(next.every(Boolean))update('verify',next.join(''))
  }
  return <main className="grid min-h-dvh place-items-center bg-background px-5 py-10" style={{backgroundImage:'radial-gradient(ellipse at 50% 0%, #508cff19, transparent 62%)'}}>
    <section className="w-full max-w-sm">
      <div className="mb-9 flex items-center justify-center gap-2 text-xl font-semibold"><Logo/>Veltrix</div>
      <div key={ticket?.id||'start'} className="animate-in fade-in slide-in-from-bottom-2 duration-300 grid gap-5 rounded-3xl border border-divider bg-background p-6 shadow-sm sm:p-8">
        <h1 className="text-xl font-semibold">{ticket?'Ожидание подтверждения':'Вход в панель'}</h1>
        {ticket?<>
          <p className="text-sm text-muted-foreground">{delivered?'Заявка отправлена в Telegram. Подтвердите вход в боте или введите полученный код.':'Ожидаем доставку. Если сообщения нет, откройте бота и нажмите «Запустить». Проверьте имя пользователя.'}</p>
          <div className="flex justify-between gap-2">{digits.map((v,i)=><input key={i} ref={el=>cells.current[i]=el}
            aria-label={'Цифра '+(i+1)} autoFocus={!i} autoComplete={i?'off':'one-time-code'} inputMode="numeric"
            className="h-14 min-w-0 flex-1 rounded-xl border border-divider bg-transparent text-center text-2xl tabular-nums transition focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
            value={v} onFocus={e=>e.target.select()} onPaste={e=>{e.preventDefault();fill(i,e.clipboardData.getData('text'))}}
            onKeyDown={e=>{if(e.key==='Backspace'&&!v&&i)cells.current[i-1].focus()}}
            onChange={e=>fill(i,e.target.value)}/>)}</div>
          <div className="flex justify-between text-xs tabular-nums text-muted-foreground"><span>Устройство {ticket.device}</span><span>Осталось {new Date(left*1000).toISOString().slice(14,19)}</span></div>
          <a className="text-center text-sm font-medium text-primary" href={ticket.link} target="_blank" rel="noreferrer">Открыть Telegram ↗</a>
          <Button variant="outline" onClick={()=>update('cancel')}>Отменить заявку</Button>
        </>:<form className="grid gap-3" onSubmit={e=>{e.preventDefault();start(false)}}>
          <Input label="Пользователь панели" autoComplete="username" required value={name} onChange={e=>setName(e.target.value)}/>
          <Button type="submit" disabled={busy}><KeyRound/>Войти по коду</Button>
          <Button type="button" disabled={busy} variant="outline" onClick={()=>start(true)}><Send/>Войти через Telegram</Button>
          <p className="text-sm text-muted-foreground">Администратор также может разрешить вход кнопкой в боте.</p>
        </form>}
        {error&&<p role="alert" className="text-sm text-red-500">{error}</p>}
      </div>
      <p className="mt-6 flex items-start justify-center gap-2 text-xs text-muted-foreground"><ShieldCheck size={16}/>Используйте только код Veltrix.<br/>Код входа в Telegram здесь не нужен.</p>
    </section>
  </main>
}
