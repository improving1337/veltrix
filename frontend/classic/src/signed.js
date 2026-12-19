import {p256} from '@noble/curves/p256'
import {sha256} from '@noble/hashes/sha256'
import {bytesToHex,hexToBytes} from '@noble/hashes/utils'

const keyName='veltrix.device.p256'
const sessionName='veltrix.session'
const random=n=>crypto.getRandomValues(new Uint8Array(n))
let memoryKey, memorySession
function load(name){
  try{return localStorage.getItem(name)}catch{return name===keyName?memoryKey:memorySession}
}
function save(name,value){
  try{
    if(value)localStorage.setItem(name,value)
    else localStorage.removeItem(name)
  }catch{
    if(name===keyName)memoryKey=value
    else memorySession=value
  }
}
export const session=()=>load(sessionName)||''
export const setSession=value=>save(sessionName,value)

function deviceKey(){
  const stored=load(keyName)
  if(stored)return hexToBytes(stored)
  const secret=p256.utils.randomPrivateKey()
  save(keyName,bytesToHex(secret))
  return secret
}

export async function signedFetch(path,{method='GET',body,headers={},signal}={}){
  const url=new URL(path,location.origin)
  if(url.origin!==location.origin||!url.pathname.startsWith('/api/'))throw Error('Недопустимый адрес API')
  const secret=deviceKey()
  const key=bytesToHex(p256.getPublicKey(secret,false))
  const token=session()
  const nonce=Math.floor(Date.now()/1000)+'-'+bytesToHex(random(16))
  const request=new Request(url,{method,headers,body,signal,credentials:'omit',cache:'no-store',redirect:'error'})
  const bytes=new Uint8Array(await request.clone().arrayBuffer())
  const fields=['veltrix-v1',key,token,nonce,method,url.pathname+url.search,
    request.headers.get('Content-Type')||'',bytesToHex(sha256(bytes))]
  const hash=sha256(new TextEncoder().encode(fields.join('\n')))
  const signature=p256.sign(hash,secret,{prehash:false}).toCompactHex()
  request.headers.set('X-Veltrix-Key',key)
  request.headers.set('X-Veltrix-Session',token)
  request.headers.set('X-Veltrix-Nonce',nonce)
  request.headers.set('X-Veltrix-Signature',signature)
  const response=await fetch(request)
  if(response.status===401&&!url.pathname.startsWith('/api/auth/')&&session()===token){
    setSession('')
    location.replace('/login')
  }
  return response
}

// The panel's event endpoint emits one JSON data line per event.
export function subscribe(onOpen,onMessage){
  const controller=new AbortController()
  let timer
  async function connect(){
    try{
      const response=await signedFetch('/api/events',{signal:controller.signal})
      if(response.status===401||response.status===403)return
      if(!response.ok)throw Error('Ошибка подключения')
      onOpen()
      const reader=response.body.getReader()
      const decoder=new TextDecoder()
      let pending=''
      while(!controller.signal.aborted){
        const {done,value}=await reader.read()
        if(done)break
        const lines=(pending+decoder.decode(value,{stream:true})).split('\n')
        pending=lines.pop()
        for(const line of lines)if(line.startsWith('data:'))onMessage(line.slice(5))
      }
    }catch{/* Retry transient connection failures below. */}
    if(!controller.signal.aborted)timer=setTimeout(connect,3000)
  }
  connect()
  return ()=>{controller.abort();clearTimeout(timer)}
}
