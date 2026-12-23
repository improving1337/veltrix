import test from 'node:test'
import assert from 'node:assert/strict'
import {actionTiming} from './src/autopilotTiming.js'

const now = Date.parse('2026-12-23T21:26:48+03:00')
const at = seconds => new Date(now + seconds*1000).toISOString()
const post = {monitoring:true, execution_enabled:true, execution_views:{done:31}}
const timing = action => actionTiming(post,'reactions',action,now)

test('running first reaction takes precedence over future actions', () => {
  const action = {done:0, target:23, running:1, next_due_at:at(824)}
  assert.equal(timing(action),'Подготовка к отправке')
  assert.equal(timing({...action,sending_since:at(-7)}),'Ждём ответ Telegram · 7 с')
})

test('a later slot cannot conceal an overdue action or a view milestone', () => {
  const action = {next_due_at:at(-12),next_scheduled_at:at(824)}
  assert.equal(timing(action),'Задержка запуска · 12 с')
  assert.equal(timing({...action, after_views:38}),'Ждём просмотры · 31 из 38')
  assert.match(timing({next_due_at:at(824)}),/13 мин 44 с.*21:40:32 МСК/)
})

test('paused and completed posts have no countdown', () => {
  const action = {next_due_at:at(30)}
  assert.equal(actionTiming({...post,monitoring:false},'views',action,now),'Мониторинг остановлен')
  assert.equal(timing({...action,completed:true}),'План выполнен')
})
