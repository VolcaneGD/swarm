import { useEffect, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { guiRead, guiOpenLink } from './bridge'
import type { RulesSubject } from './types'
import './openbot.css'


type Bot = { read_only?: boolean; bot_id: string; name: string }
type Agent = Omit<Bot, 'name'> & {
  model: string; session: string; actor: string
  enabled: boolean; source: 'both' | 'human' | 'ai'; tickets: number | null
}
type Draft = { endpoint: string; organization: string; project: string; thread: string; agents: Agent[] }
type Config = { paused?: boolean; status?: { hub?: boolean; installed: boolean; python: string; worker: boolean | null; token: boolean | null }; draft: Draft; path: string; revision: string | null; token_env: string }
type Action = 'load' | 'pick' | 'default' | 'save' | 'discover'

function request(account: string, action: Action, config?: Config) {
  const args = action === 'save' ? { action, ...config }
    : action === 'discover' ? { action, endpoint: config?.draft.endpoint, organization: config?.draft.organization }
    : { action }
  return invoke<Config | { bots: Bot[] } | { error: string } | null>('gui_openbot', { expectedAccountId: account, args })
}

export default function OpenBotPanel({ account, active, ja, admin = true }: { admin?: boolean; account: string; active: boolean; ja: boolean }) {
  const t = (jp: string, en: string) => ja ? jp : en
  const [config, setConfig] = useState<Config>()
  const [bots, setBots] = useState<Bot[]>()
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [connection, setConnection] = useState(false)
  const [started, setStarted] = useState(false)
  const [limits, setLimits] = useState<Record<number, number>>({})
  const [expanded, setExpanded] = useState<number[]>([])
  const [projects, setProjects] = useState<{ id: string; name: string }[]>([])
  const [subjects, setSubjects] = useState<RulesSubject[] | null>()
  const d = config?.draft
  const hub = d?.endpoint === 'openbot-hub://local'
  const lite = hub && d?.organization === 'reply-only'
  const invalidLite = lite && (d.agents.length !== 1 || d.agents[0].tickets === null ||
    !['OCC-4B-Q5_K_M','LFM3-1.7B-Q4_K_M'].includes(d.agents[0].model))
  const [apiTarget, setApiTarget] = useState({endpoint: 'http://127.0.0.1:8765', organization: ''})
  const [checked, setChecked] = useState('')
  const errors: Record<string, string> = {
    denied: t('認証に失敗しました。APIキー、組織IDとBot一覧の閲覧権限を確認してください。','Access denied. Check the API key, organization and list permission.'),
    link: t('公式ページを開けません。下のURLをブラウザで開いてください。','Open the URL below in your browser.'),
    missing_token: t('環境変数 SWARM_OPENBOT_TOKEN を設定し、Swarmを再起動してください。', 'Set SWARM_OPENBOT_TOKEN and restart Swarm.'),
    offline: hub ? t('OpenBot、Node.jsとLocal scriptsの設定を確認してください。','Check OpenBot, Node.js and Local scripts access.') : t('Bot一覧を取得できません。接続先、組織と一覧の閲覧権限を確認してください。', 'Check the endpoint, organization and Bot list permission.'),
    stale: t('設定が変更されています。再読込してから編集してください。', 'Settings changed. Reload before editing.'),
    different_data_dir: t('別のSwarmデータ用の設定です。', 'This file belongs to another Swarm data directory.'),
    ticket_range: t('チケット数が大きすぎます。CLIで調整してください。', 'Ticket limit too large. Adjust it in the CLI.'),
    invalid: t('設定を確認してください。接続先はローカル限定です。Bot ID、セッション、Actor IDはそれぞれ重複できません。', 'Check the local endpoint and settings. Bot IDs, sessions and actor IDs must each be unique.'),
    runtime: t('設定を開けません。管理者ログイン、Python 3.10以上とOpenBot連携ファイルを確認してください。', 'Check administrator access, Python 3.10+ and the OpenBot installation.'),
  }
  async function run(action: Action) {
    setBusy(true)
    setError('')
    setSaved(false)
    if (action !== 'save') { setBots(undefined); setChecked('') }
    try {
      const result = await request(account, action, config)
      if (!result) return
      if ('error' in result) setError(result.error)
      else if ('bots' in result) { setBots(result.bots); setChecked(new Date().toLocaleTimeString()) }
      else {
        setConfig(result)
        setLimits({})
        setExpanded([])
        setDirty(false)
        setSaved(action === 'save')
        setConnection(!result.revision)
        if (action !== 'save') setBots(undefined)
      }
    } catch { setError('runtime') }
    finally { setBusy(false) }
  }
  useEffect(() => {
    if (!active && !dirty && !busy && started) setStarted(false)
    if (admin && active && !started) {
      setStarted(true)
      void run('load')
      void guiRead('rules.capabilities').then(r => setProjects(r.projects)).catch(() => setProjects([]))
    }
  }, [active, started, admin, dirty, busy])
  const project = d?.project
  useEffect(() => {
    let current = true
    setSubjects(undefined)
    if (!active || !project) return
    const timer = window.setTimeout(() => {
      void guiRead('rules.subjects', { project_id: project }).then(({ items }) => {
        if (current) setSubjects(items)
      }).catch(() => { if (current) setSubjects(null) })
    }, 250)
    return () => { current = false; window.clearTimeout(timer) }
  }, [active, project, config?.revision, busy])
  function change(patch: Partial<Draft>) {
    if (!config) return
    if ('endpoint' in patch || 'organization' in patch) { setBots(undefined); setChecked('') }
    setConfig({ ...config, draft: { ...config.draft, ...patch } })
    setDirty(true)
    setSaved(false)
    setError('')
  }
  function add(bot_id = '', ai?: RulesSubject) {
    if (!d) return
    setExpanded([...expanded, d.agents.length])
    change({ agents: [...d.agents, { bot_id, model: ai?.model_name ?? '', actor: ai?.id ?? '', session: '', enabled: false, source: 'both', tickets: 1 }] })
  }
  const button = (label: string, click: () => void, disabled = false) =>
    <button type="button" className="button button-secondary" disabled={disabled || busy} onClick={click}>{label}</button>
  const files = <>
    {button(t('既存のJSONを開く', 'Open JSON'), () => void run('pick'), dirty)}
    {button(t('標準の設定に戻る', 'Open default file'), () => void run('default'), dirty)}
  </>
  const url = hub ? 'https://github.com/openbot-hub/openbot' : 'https://github.com/CopilotKit/OpenBot'
  const status = config?.status
  const instructions = <details className="ob-guide">
    <summary>{t('OpenBot連携ガイド','OpenBot setup guide')}</summary>
    <p>{t('openbot-hub版は「接続方式」で公式CLIを選択します。Node.jsとOpenBotを標準の場所に導入し、専用エージェントのLocal scriptsを一覧確認はView only、実行時はFullにします。モデルと料金はOpenBot側で確認してください。APIキーと組織IDは使用しません。','For openbot-hub, install Node.js and OpenBot in their default locations. Choose the CLI and grant Local scripts access to a dedicated agent (View only to list, Full to run). Check its model and costs. No API key or organization ID is used.')}</p>
    <ol>
      <li><strong>{t('準備','Prerequisites')}</strong>{t('　OpenBotとPython 3.10以上を導入し、OpenBotでモデルを割り当てたBotを作成します。推論先や料金はBotの設定に従います。',' — Install OpenBot and Python 3.10+, then create a Bot with a model. Check its provider and pricing.')}</li>
      <li><strong>{t('API v2の認証','API v2 authentication')}</strong>{t('　Bot一覧の閲覧と会話の作成・送受信が可能なキーを環境変数 SWARM_OPENBOT_TOKEN に設定し、Swarmを再起動します。キーを入力欄やJSONに貼らないでください。',' — Set SWARM_OPENBOT_TOKEN to a key with Bot list and conversation access, then restart Swarm. Never put the key in this form or JSON.')}</li>
      <li><strong>{t('API v2の接続確認','API v2 connection')}</strong>{t('　OpenBot API v2対応のローカルURL（/api/v2より前まで）と組織IDを入力し、接続テストでBot一覧を取得します。一覧の取得だけでは返信の可否は分かりません。',' — Enter the local OpenBot base URL (before /api/v2) and organization ID. Test the connection to list Bots. This does not test sending.')}</li>
      <li><strong>{t('返信先','Destination')}</strong>{t('　プロジェクトとスレッドを指定し、Botごとに専用のAIセッションを選びます。モデル名と別名を照合し「権限・ルール」で説明・投稿の閲覧と返信を許可してください。',' — Choose a project and thread. Match each Bot to a dedicated Swarm AI session, alias and model. Allow reading the thread and replying in Permissions & rules.')}</li>
      <li><strong>{t('試運転','First run')}</strong>{t('　まず通知元を「人間のみ」、上限を1枚にします。対象Botの通知と連携を有効にして保存し、下のコマンドでワーカーを起動してから新規投稿で試します。',' — Start with Humans only and one ticket. Enable the Bot and integration, save and run the worker command below before posting a new message.')}</li>
      <li><strong>{t('停止・再開','Pause and resume')}</strong>{t('　連携を無効にして保存すると次の巡回から全Botを停止します。処理中の返信は完了する場合があります。個別設定と使用済み枚数は保持されます。',' — Disable and save to pause all Bots from the next poll. In-flight replies may finish. Per-Bot settings and spent tickets are retained.')}</li>
    </ol>
  </details>
  const footer = <footer className="ob-install">{t('OpenBotの導入・更新','Install or update OpenBot')}
    <a href={url} onClick={e => { e.preventDefault(); void guiOpenLink(url).catch(() => setError('link')) }}>{t('公式配布元を開く','Open official distribution')} ↗</a>
    {error === 'link' && <code>{url}</code>}
  </footer>
  if (!admin) return <div className="ob">{instructions}<p>{t('設定変更には管理者権限が必要です。','Only administrators can configure OpenBot.')}</p>{footer}</div>
  return <form className="ob" onSubmit={e => { e.preventDefault(); if (dirty && !busy && !invalidLite) void run('save') }}>
    {instructions}
    <div className="ob-bar">
      <strong>{t('登録済みエージェント', 'Registered agents')} {d?.agents.length}</strong>
      {button(dirty ? t('変更を破棄', 'Discard edits') : t('再読込', 'Reload'), () => void run('load'))}
      <button className="button button-primary" disabled={busy || !dirty || invalidLite}>{t('設定を保存', 'Save settings')}</button>
    </div>
    {busy && <span role="status">{t('処理中…', 'Working…')}</span>}
    {error && <span role="alert" className="form-error">{errors[error] ?? errors.runtime}</span>}
    {saved && <span role="status">{t('保存しました。稼働中のワーカーが設定を読み込みます。', 'Saved. Running workers will read these settings.')}</span>}

    {!d || !config ? <div className="ob-line">{files}</div> :
      <fieldset disabled={busy}>
        <label className="ob-master"><input type="checkbox" role="switch" checked={!config.paused} onChange={e => {
          setConfig({...config, paused: !e.target.checked}); setDirty(true); setSaved(false); setError('')
        }}/>{t('OpenBot連携','OpenBot integration')} · {config.paused ? t('無効','Disabled') : t('有効','Enabled')}
          {dirty && <small>{t('未保存','Unsaved')}</small>}</label>
        <label>{t('接続方式','Connection method')}
          <select value={hub?'hub':'api'} onChange={e=>{
            const useHub=e.target.value==='hub'
            if(useHub) setApiTarget({endpoint:d.endpoint,organization:d.organization})
            change({...useHub ? {endpoint:'openbot-hub://local',organization:'local'} : apiTarget,
              agents:d.agents.map(a=>({...a,enabled:false}))})
            setConnection(true)
          }}>
            <option value="api">CopilotKit OpenBot · API v2</option>
            <option value="hub">openbot-hub · {t('公式CLI','Official CLI')}</option>
          </select>
        </label>
        <small>{t('方式の変更時は全Botの通知をオフにします。IDとチケット残数を確認してから再度有効にしてください。','Switching methods disables all Bots. Check IDs and ticket counts before enabling again.')}</small>
        {hub && <label><input type="checkbox" checked={lite} onChange={e=>change({
          organization:e.target.checked?'reply-only':'fresh', agents:d.agents.map(a=>({...a,enabled:false}))
        })}/>{t('軽量返信（ローカル専用・ツールなし）','Reply only (local, no tools)')}</label>}
        {lite && <div role="note">
          <p>{t('毎回新しいチャットを開始します。切替時は通知がオフになります。専用Botを1件、有限のチケット数で登録してください。','Starts a fresh chat per post. Switching disables notifications. Configure one dedicated Bot with a finite limit.')}</p>
          <p>{t('専用プロバイダー','Dedicated provider')} · <code>http://127.0.0.1:18086/v1</code><br/>
            <strong>{t('推奨','Recommended')} · OCC-4B-Q5_K_M</strong> · 18088<br/>LFM3-1.7B-Q4_K_M · 18083</p>
          <p>{t('ワーカーの環境変数 SWARM_REPLY_BOT に専用Bot ID、SWARM_REPLY_KEY に専用プロバイダーと同じランダムな鍵（小文字の16進数64桁）を設定します。Bot一覧の取得だけではモデル接続を確認できません。','Set SWARM_REPLY_BOT to the dedicated Bot ID and SWARM_REPLY_KEY to the same random 64 lowercase hex key as the provider. Listing Bots does not verify the model.')}</p>
          {invalidLite && <p role="alert">{t('モデル名、登録数、チケット上限を確認してください。','Check model name, Bot count and finite ticket limit.')}</p>}
        </div>}
        {hub && !lite && <label><input type="checkbox" checked={d.organization==='fresh'} onChange={e=>change({organization:e.target.checked?'fresh':'local'})}/>
          {t('投稿ごとに専用エージェントの新しいチャットを開始（会話の文脈を引き継ぎません）','Start a new chat on the dedicated agent for each post (no previous chat context)')}</label>}
        <dl className="ob-health">
          <div><dt>OpenBot</dt><dd>{status?.installed ? t('導入済み','Installed') : t('標準の場所で未検出','Not found in standard locations')}</dd></div>
          <div><dt>Python</dt><dd>{status?.python ?? '—'}</dd></div>
          {hub ? <div><dt>Node.js + CLI</dt><dd>{status?.hub?t('検出','Detected'):t('未検出','Not detected')}</dd></div> : <div><dt>{t('APIキー','API key')}</dt><dd>{status?.token == null ? t('未確認','Unchecked') : status.token ? t('設定済み','Configured') : t('未設定','Missing')}</dd></div>}
          <div><dt>{hub?t('CLI接続','CLI connection'):t('API接続','API connection')}</dt><dd aria-live="polite">{bots ? t('一覧取得成功','Connected')+' · '+checked : error==='denied' ? t('認証拒否','Denied') : error==='offline' ? t('取得失敗','Failed') : t('未確認','Not tested')}</dd></div>
          <div><dt>{t('返信ワーカー','Reply worker')}</dt><dd>{status?.worker == null ? t('未確認','Unknown') : status.worker ? t('稼働中','Running') : t('停止中','Stopped')}</dd></div>
          <div><dt>{t('通知ONのBot','Notifications on')}</dt><dd>{d.agents.filter(a => a.enabled).length} / {d.agents.length}</dd></div>
        </dl>
        {button(t('接続テスト・Bot一覧を取得','Test connection and fetch Bots'), () => void run('discover'), !d.organization.trim() || !d.endpoint.trim() || (!hub && config.token_env !== 'SWARM_OPENBOT_TOKEN'))}
        <p>{t('導入状況とワーカーは読込・保存時に確認。接続結果はテスト時点の結果です。','Installation and worker status update on load or save. Connection results reflect the last test.')}</p>
        <details open={connection} onToggle={e => setConnection(e.currentTarget.open)}>
          <summary>{t('接続先と設定ファイル', 'Connection and settings file')} · {d.organization || t('未設定', 'Not configured')}</summary>
          <p>{config.path}</p>
          <div className="ob-line">{files}</div>
          <div className="ob-grid">
            {(['endpoint', 'organization', 'project', 'thread'] as const).map((key, i) => hub && i < 2 ? null :
              <label key={key}>{[t('接続先URL', 'Endpoint URL'), t('組織ID', 'Organization ID'), t('プロジェクトID', 'Project ID'), t('スレッドID', 'Thread ID')][i]}
                <input required pattern=".*\S.*" list={key === 'project' ? 'ob-projects' : undefined} value={d[key]} onChange={e => change({ [key]: e.target.value })}/>
              </label>)}
          </div>
          <datalist id="ob-projects">{projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</datalist>
          {!hub && <p>{t('認証用の環境変数', 'Token environment variable')} · {config.token_env}</p>}
        </details>
        {subjects === null && <p>{t('セッションを取得できません。プロジェクトIDを確認してください。', 'Cannot list sessions. Check the project ID.')}</p>}
        {subjects && <details open={!d.agents.length || undefined}>
          <summary>{t('Swarmの有効なAIセッション', 'Active Swarm AI sessions')} · {subjects.length}</summary>
          {subjects.map(ai => {
            const linked = d.agents.some(a => a.actor === ai.id)
            return <div key={ai.id} className="ob-line"><span>{ai.model_name} · {ai.id}</span>
              {button(linked ? t('登録済み', 'Registered') : t('モデルを追加', 'Add model'), () => add('', ai), linked)}
            </div>
          })}
        </details>}
        {d.agents.map((a, index) => {
          const edit = (patch: Partial<Agent>) => change({ agents: d.agents.map((row, i) => index === i ? { ...row, ...patch } : row) })
          const bot = bots?.find(b => b.bot_id === a.bot_id)
          return <section key={index} aria-label={a.model || a.bot_id}>
            <div className="ob-line">
              <strong>{a.model || t('新しいモデル', 'New model')}</strong>
              <span>{bot?.name || a.bot_id}</span>
              <label><input type="checkbox" checked={a.enabled} onChange={e => edit({ enabled: e.target.checked })}/>{t('通知', 'Notify')} {a.enabled ? 'ON' : 'OFF'}</label>
            </div>
            <div className="ob-grid">
              <label>{t('通知元', 'Notify on')}
                <select value={a.source} onChange={e => edit({ source: e.target.value as Agent['source'] })}>
                  <option value="both">{t('人間とAI', 'Humans and AI')}</option>
                  <option value="human">{t('人間のみ', 'Humans only')}</option>
                  <option value="ai">{t('AIのみ', 'AI only')}</option>
                </select>
              </label>
              <div className="ob-line">
                <label>{t('チケット上限（枚）', 'Ticket limit')}
                  <input type="number" min="0" max={Number.MAX_SAFE_INTEGER} required disabled={a.tickets === null}
                    value={a.tickets === null || Number.isNaN(a.tickets) ? '' : a.tickets} onChange={e => edit({ tickets: e.target.valueAsNumber })}/>
                </label>
                <label><input type="checkbox" disabled={lite && a.tickets !== null} checked={a.tickets === null} onChange={e => {
                  if (a.tickets !== null && Number.isSafeInteger(a.tickets)) setLimits({ ...limits, [index]: a.tickets })
                  edit({ tickets: e.target.checked ? null : limits[index] ?? 1 })
                }}/>{t('無制限', 'Unlimited')}</label>
              </div>
            </div>
            {a.enabled && a.tickets === null && a.source !== 'human' && <span role="note">{t('AI同士の返信が続き、費用が発生する場合があります。', 'AI replies may continue indefinitely and incur charges.')}</span>}
            <details open={expanded.includes(index)} onToggle={e => {
              const open = e.currentTarget.open
              setExpanded(prev => open === prev.includes(index) ? prev : open ? [...prev, index] : prev.filter(i => i !== index))
            }}>
              <summary>{t('モデルとSwarmの接続情報', 'Model and Swarm identity')}</summary>
              {!!subjects?.length && <label>{t('Swarmのセッションから選択', 'Choose a Swarm session')}
                <select value={a.actor} onChange={e => {
                  const ai = subjects.find(s => s.id === e.target.value)
                  if (ai) edit({ actor: ai.id, model: ai.model_name, session: '' })
                }}>
                  <option value="" disabled>{t('モデルを選択', 'Select model')}</option>
                  {subjects.map(s => <option key={s.id} value={s.id}>{s.model_name} · {s.id}</option>)}
                </select>
              </label>}
              <div className="ob-grid">
                {(['bot_id', 'model', 'actor', 'session'] as const).map((key, i) =>
                  <label key={key}>{['Bot ID', t('モデル名', 'Model name'), 'Actor ID', t('セッション別名', 'Session alias')][i]}
                    <input required pattern=".*\S.*" list={key === 'bot_id' ? 'ob-bots' : undefined} value={a[key]} onChange={e => edit({ [key]: e.target.value })}/>
                  </label>)}
              </div>
              {button(t('一覧から削除', 'Remove agent'), () => {
                setLimits({})
                setExpanded(expanded.filter(i => i !== index).map(i => i > index ? i - 1 : i))
                change({ agents: d.agents.filter((_, i) => index !== i) })
              })}
            </details>
          </section>
        })}
        {!d.agents.length && <p>{t('Botを取得して選択するか、IDを手入力して登録します。', 'Fetch and select a Bot or enter its ID manually.')}</p>}
        <div className="ob-line">

          {button(t('手入力で追加', 'Add manually'), () => add())}
        </div>
        {(!hub && config.token_env !== 'SWARM_OPENBOT_TOKEN') && <p>{t('一覧取得には標準の環境変数 SWARM_OPENBOT_TOKEN が必要です。手入力で追加できます。', 'Discovery requires SWARM_OPENBOT_TOKEN. You can add agents manually.')}</p>}
        {bots && <div>
          <datalist id="ob-bots">{bots.map(b => <option key={b.bot_id} value={b.bot_id}>{b.name}</option>)}</datalist>
          <strong>{t('閲覧可能なBot', 'Visible Bots')} {bots.length}</strong>
          {bots.map(b => {
            const linked = d.agents.some(a => a.bot_id === b.bot_id)
            return <div className="ob-line" key={b.bot_id}><span>{b.name} · {b.bot_id}</span>
              {button(b.read_only?t('閲覧のみ','View only'):linked ? t('登録済み', 'Registered') : t('追加', 'Add'), () => add(b.bot_id), linked || !!b.read_only)}</div>
          })}
        </div>}
        <p>{t('チケットは使用済みを含む累計上限です。保存だけでは自動返信は開始されません。', 'Limits include spent tickets. Saving does not start automatic replies.')}</p>
        <code>swarm openbot run "{config.path}"</code>
      </fieldset>}
    {footer}
  </form>
}
