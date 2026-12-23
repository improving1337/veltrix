const moscow = new Intl.DateTimeFormat('ru-RU', {
  timeZone: 'Europe/Moscow', dateStyle: 'short', timeStyle: 'medium'
})

function duration(seconds) {
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds % 3600 / 60)
  return [hours && hours+' ч', minutes && minutes+' мин', (seconds % 60)+' с'].filter(Boolean).join(' ')
}

export function actionTiming(post, key, action, now) {
  if (post.status === 'deleted') return 'Выполнение прекращено'
  if (action.completed) return 'План выполнен'
  if (post.status === 'completed') return 'Срок выполнения истёк'
  if (post.monitoring === false) return 'Мониторинг остановлен'
  if (post.execution_enabled === false) return 'Только наблюдение'
  if (action.running) {
    const start = Date.parse(action.sending_since)
    if (!Number.isFinite(start)) return 'Подготовка к отправке'
    const elapsed = Math.max(0, Math.floor((now - start) / 1000))
    return 'Ждём ответ Telegram · '+duration(elapsed)
  }
  const due = Date.parse(action.next_due_at)
  if (Number.isFinite(due)) {
    const seconds = Math.ceil((due - now) / 1000)
    if (seconds > 0) return 'По плану через '+duration(seconds)+' · '+moscow.format(due)+' МСК'
    if (action.after_views) return 'Ждём просмотры · '+(post.execution_views?.done ?? 0)+' из '+action.after_views
    return seconds < 0 ? 'Задержка запуска · '+duration(-seconds) : 'Ожидает запуска'
  }
  if (key === 'reactions' && post.suggestion?.status === 'pending') return 'Готовится план реакций'
  if (key === 'reactions' && ['error','unavailable'].includes(post.suggestion?.status)) return 'План реакций недоступен'
  if (action.errors && !action.pending) return 'Выполнение завершено с ошибками'
  return 'Время запуска пока не назначено'
}
