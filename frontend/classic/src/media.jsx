import {useEffect,useState} from 'react'
import {Avatar} from '@dashral/ui/components/avatar'
import {signedFetch} from './signed'

function useMedia(path){
  const [media,setMedia]=useState(null)
  useEffect(()=>{
    if(!path)return
    const controller=new AbortController()
    let url
    signedFetch(path,{signal:controller.signal}).then(async response=>{
      if(!response.ok)return
      const blob=await response.blob()
      if(controller.signal.aborted||!/^image\/(jpeg|png|gif|webp|avif|bmp)$/i.test(blob.type))return
      url=URL.createObjectURL(blob)
      setMedia({path,url})
    }).catch(()=>{})
    return ()=>{controller.abort();if(url)URL.revokeObjectURL(url)}
  },[path])
  return media?.path===path?media?.url:undefined
}

export function PrivateAvatar({src,...props}){
  return <Avatar {...props} src={useMedia(src)}/>
}
export function PrivateImage({src,expand,...props}){
  const url=useMedia(src)
  const image=<img {...props} src={url}/>
  return expand&&url?<a href={url} target="_blank" rel="noreferrer">{image}</a>:image
}
export function Attachment({path,name,children}){
  const [error,setError]=useState(false)
  async function download(){
    try{
      const res=await signedFetch(path)
      if(!res.ok)throw Error()
      const a=document.createElement('a')
      a.href=URL.createObjectURL(await res.blob())
      a.download=name||'Файл'
      a.click()
      setTimeout(()=>URL.revokeObjectURL(a.href),60000)
      setError(false)
    }catch{setError(true)}
  }
  return <button className="flex items-center gap-2 underline" onClick={download}>{error?'Повторить загрузку':children}</button>
}
