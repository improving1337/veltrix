import {useState} from 'react'
import {ShieldCheck} from 'lucide-react'
import {Button} from '@dashral/ui/components/button'
import {Dialog} from '@dashral/ui/components/dialog'
import {useData,post,useAction} from './api'
import {Problem,useConfirm} from './ui'

const date=value=>new Date(value*1000).toLocaleString('ru-RU')
export function Devices(){
  const [open,setOpen]=useState(false)
  const {data,error,reload}=useData(open?'/api/devices':null,15000)
  const action=useAction()
  const confirm=useConfirm()
  async function revoke(id,current){
    if(!await confirm({title:id==='others'?'Завершить все остальные сеансы?':'Завершить сеанс?'}))return
    action.run(async()=>{
      await post('/api/devices',{id})
      if(current)location.replace('/login')
      else await reload()
    })
  }
  return <>
    <Button variant="ghost" size="icon-sm" aria-label="Безопасность" title="Безопасность" onClick={()=>setOpen(true)}><ShieldCheck/></Button>
    <Dialog open={open} onOpenChange={setOpen} title="Безопасность" description="Активные устройства">
      <div className="grid gap-4">
        <Problem message={error||action.error}/>
        {data?.items.map(r=><article key={r.id} className="grid gap-2 rounded-xl border border-divider p-4 text-sm">
          <strong>{r.agent}{r.current?' · Это устройство':''}</strong>
          <div className="break-all text-muted-foreground">{r.ip} · {r.location}</div>
          <div>Вход · {date(r.started)}<br/>Активность · {date(r.seen)}<br/>Подтвердил · Telegram ID {r.actor}</div>
          <Button variant="outline" disabled={action.busy} onClick={()=>revoke(r.id,r.current)}>Завершить сеанс</Button>
        </article>)}
        {data?.items.length>1&&<Button disabled={action.busy} onClick={()=>revoke('others')}>Завершить все остальные сеансы</Button>}
      </div>
    </Dialog>
  </>
}
