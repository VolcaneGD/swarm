import { useEffect, useState } from 'react'
import { guiRead } from './bridge'
import { localizedDate } from './localizedDate'
import type { AiSession, AiSessions } from './types'
import './aiSessions.css'

const warningWindow = 24 * 60 * 60 * 1000

export function sessionState(session: AiSession, now: number): 'released' | 'unknown' | 'expired' | 'expiring' | 'active' {
  if (!session.session_present) return 'released'
  const expires = Date.parse(session.expires_at)
  if (!Number.isFinite(expires)) return 'unknown'
  if (expires <= now) return 'expired'
  return expires - now <= warningWindow ? 'expiring' : 'active'
}

export function useAiSessions(accountId: string | undefined) {
  const [result, setResult] = useState<{ accountId: string; data: AiSessions } | null>(null)
  const [failedAccount, setFailedAccount] = useState<string>()
  const [revision, setRevision] = useState(0)
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!accountId) return
    let current = true
    let pending = false
    async function refresh() {
      if (pending) return
      pending = true
      try {
        const data = await guiRead('ai.sessions.list')
        if (current) { setResult({ accountId: accountId!, data }); setFailedAccount(undefined); setNow(Date.now()) }
      } catch {
        if (current) { setResult(null); setFailedAccount(accountId!) }
      } finally { pending = false }
    }
    void refresh()
    const timer = window.setInterval(() => { setNow(Date.now()); void refresh() }, 60_000)
    return () => { current = false; window.clearInterval(timer) }
  }, [accountId, revision])
  return {
    data: result && result.accountId === accountId ? result.data : null,
    failed: !!accountId && failedAccount === accountId,
    now,
    refresh: () => setRevision(value => value + 1),
  }
}

export function AiSessionsPanel({ data, failed, now, refresh, language }: {
  data: AiSessions | null; failed: boolean; now: number; refresh: () => void; language: 'ja' | 'en'
}) {
  const t = (ja: string, en: string) => language === 'ja' ? ja : en
  const labels = {
    released: t('接続解除済み', 'Released'), unknown: t('期限不明', 'Unknown expiry'),
    expired: t('期限切れ', 'Expired'), expiring: t('24時間以内に期限切れ', 'Expires within 24 hours'),
    active: t('有効', 'Active'),
  }
  return <section className="ai-sessions" aria-labelledby="ai-sessions-title">
    <div className="ai-sessions-heading">
      <h3 id="ai-sessions-title">{t('AIセッション', 'AI sessions')}</h3>
      <button className="button button-secondary" type="button" onClick={refresh}>{t('一覧を更新', 'Refresh list')}</button>
    </div>
    <p>{t('最終接続は認証に成功した操作の記録です。以前の記録がない場合は不明と表示します。', 'Last connection records successful authenticated activity. Older sessions without a record show as unknown.')}</p>
    {failed ? <p role="alert">{t('AIセッションを取得できませんでした。再試行してください。', 'Could not load AI sessions. Try refreshing.')}</p>
      : !data ? <p role="status">{t('読み込み中…', 'Loading…')}</p>
      : data.items.length === 0 ? <p>{t('AIセッションはありません。', 'No AI sessions.')}</p>
      : <div className="ai-sessions-list">{data.items.map(session => {
        const state = sessionState(session, now)
        return <article className="ai-session-card" key={session.id}>
          <h4>{session.model_name} · {session.project_name}</h4>
          <p className={state === 'expiring' || state === 'expired' ? 'ai-session-warning' : undefined}>{labels[state]}</p>
          <dl>
            <dt>{t('申告モデル名', 'Declared model name')}</dt><dd>{session.declared_model_name || t('不明', 'Unknown')}</dd>
            <dt>Actor ID</dt><dd>{session.id}</dd>
            <dt>{t('表示ID', 'Display ID')}</dt><dd>{session.display_id}</dd>
            <dt>{t('期限', 'Expires')}</dt><dd>{localizedDate(session.expires_at, language)}</dd>
            <dt>{t('最終接続', 'Last connection')}</dt><dd>{session.last_connected_at ? localizedDate(session.last_connected_at, language) : t('不明', 'Unknown')}</dd>
          </dl>
        </article>
      })}</div>}
  </section>
}

export function AiSessionExpiryNotice({ data, now, language, onOpen }: {
  data: AiSessions | null; now: number; language: 'ja' | 'en'; onOpen: (button: HTMLButtonElement) => void
}) {
  const expiring = data?.items.filter(session => sessionState(session, now) === 'expiring').length ?? 0
  const expired = data?.items.filter(session => sessionState(session, now) === 'expired').length ?? 0
  if (!expiring && !expired) return null
  return <aside className="ai-expiry-notice" role="status">
    <span>{language === 'ja' ? `AIセッションの期限接近 ${expiring} 件、期限切れ ${expired} 件。` : `${expiring} AI session(s) expire within 24 hours. ${expired} have expired.`}</span>
    <button className="button button-secondary" type="button" onClick={event => onOpen(event.currentTarget)}>
      {language === 'ja' ? 'セッションを確認' : 'Review sessions'}
    </button>
  </aside>
}
