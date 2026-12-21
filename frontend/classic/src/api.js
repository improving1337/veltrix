import {signedFetch,setSession} from './signed'
import {useCallback, useEffect, useRef, useState} from 'react'

export async function api(path, {method = 'GET', data, body, signal} = {}) {
  const headers = {'X-Panel': '1'}
  if (data !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(data)
  }
  const response = await signedFetch(path, {method, headers, body, signal})
  const text = await response.text()
  let result
  try { result = JSON.parse(text) } catch { result = null }
  if (!response.ok) throw new Error(result?.error || result?.message || text || response.statusText)
  if(result?.signed_out)setSession('')
  return result
}

export const post = (path, data = {}) => api(path, {method:'POST', data})
export const reissueAccountSession = name => post('/api/2fa/reissue-one', {name, confirmed_reissue:true})
export const del = path => api(path, {method:'DELETE'})
export const patch = (path, data) => api(path, {method:'PATCH', data})
export function upload(path, file, fields = {}, field = 'file') {
  const body = new FormData()
  body.append(field, file)
  for (const [key,value] of Object.entries(fields)) if (value != null) body.append(key, value)
  return api(path, {method:'POST', body})
}

export function useData(path, interval = 0) {
  const [snapshot, setSnapshot] = useState({path, data:null, error:''})
  const pending = useRef(null)
  const reload = useCallback(async () => {
    if (!path) return
    const controller = new AbortController()
    pending.current = controller
    const timeout = setTimeout(() => controller.abort(), 60000)
    try {
      const data = await api(path, {signal:controller.signal})
      if (pending.current === controller) setSnapshot({path, data, error:''})
      return data
    } catch (error) {
      const message = controller.signal.aborted ? 'Сервер не ответил за минуту. Повторите запрос.' : error.message
      if (pending.current === controller) setSnapshot(s => ({path, data:s.path === path ? s.data : null, error:message}))
    } finally {
      clearTimeout(timeout)
      if (pending.current === controller) pending.current = null
    }
  }, [path])
  useEffect(() => {
    reload()
    // A slow response must still render when it takes longer than the polling interval.
    const timer = interval && setInterval(() => {if (!document.hidden && !pending.current) reload()}, interval)
    return () => {
      clearInterval(timer)
      pending.current?.abort()
      pending.current = null
    }
  }, [reload, interval])
  return {...(snapshot.path === path ? snapshot : {data:null, error:''}), reload}
}

export function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const running = useRef(false)
  async function run(action) {
    if (running.current) return
    running.current = true
    setBusy(true)
    setError('')
    try { return await action() } catch (error) { setError(error.message) }
    finally { running.current = false; setBusy(false) }
  }
  return {busy, error, run, setError}
}

export const flags = {general:'Общий', autopilot:'Автопилот', public:'Публичный'}
export const fullName = a => [a?.first_name,a?.last_name].filter(Boolean).join(' ') || a?.name || '—'
export const url = encodeURIComponent
export const accountPath = name => '/api/accounts/' + url(name)
export const connected = items => items.filter(account => account.available && account.id && !account.frozen)
const numbers = new Intl.NumberFormat('ru-RU', {maximumFractionDigits:2})
export const num = n => n == null || !Number.isFinite(+n) ? '—' : numbers.format(+n)
export function durationClock(seconds) {
  const remaining=Math.ceil(seconds)
  return [Math.floor(remaining/3600),Math.floor(remaining/60)%60,remaining%60]
    .map(part=>String(part).padStart(2,'0')).join(':')
}
export function timestamp(value) {
  const time = typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  return value && Number.isFinite(time.getTime()) ? time : null
}
export function moscow(value, options = {dateStyle:'short',timeStyle:'short'}) {
  const time = timestamp(value)
  return time ? new Intl.DateTimeFormat('ru-RU',{...options,timeZone:'Europe/Moscow'}).format(time) : '—'
}
