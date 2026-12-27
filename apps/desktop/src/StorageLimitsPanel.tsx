import { useEffect, useRef, useState } from 'react'
import { guiStorageLimits, type StorageLimits } from './bridge'

type Props = { accountId: string; language: 'en' | 'ja'; disabled: boolean; onBusyChange: (busy: boolean) => void }
const positive = (s: string) => /^[1-9]\d*$/.test(s) && Number.isSafeInteger(Number(s))
export default function StorageLimitsPanel({ accountId, language, disabled, onBusyChange }: Props) {
  const ja = language === 'ja'
  const [current, setCurrent] = useState<StorageLimits>()
  const [mib, setMib] = useState('256')
  const [reports, setReports] = useState('200')
  const [freeAI, setFreeAI] = useState(false)
  const [freeReports, setFreeReports] = useState(false)
  const [retry, refresh] = useState(0)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const guard = useRef(false)
  function show(v: StorageLimits) {
    setCurrent(v)
    setMib(String(v.credential_mib ?? 256))
    setReports(String(v.report_count ?? 200))
    setFreeAI(v.credential_mib === null)
    setFreeReports(v.report_count === null)
  }
  useEffect(() => {
    let alive = true
    setCurrent(undefined); setError('')
    guiStorageLimits(accountId).then(v => { if (alive) show(v) })
      .catch(e => { if (alive) setError(e?.code ?? 'failed') })
    return () => { alive = false }
  }, [accountId, retry])
  const credential_mib = freeAI ? null : Number(mib)
  const report_count = freeReports ? null : Number(reports)
  const minimum = Math.max(1, Math.ceil((current?.used_slots ?? 0) / 16))
  const valid = (freeAI || (positive(mib) && Number(mib) >= minimum)) && (freeReports || positive(reports))
  const changed = current && (credential_mib !== current.credential_mib || report_count !== current.report_count)
  async function save() {
    if (!current || !changed || disabled || !valid || guard.current) return
    guard.current = true; setSaving(true); onBusyChange(true); setError('')
    try { show(await guiStorageLimits(accountId, { credential_mib, report_count, revision: current.revision })) }
    catch (e) { setError((e as { code?: string })?.code ?? 'failed') }
    finally { guard.current = false; setSaving(false); onBusyChange(false) }
  }
  return <section className="backup-settings" aria-labelledby="storage-limit-title">
    <h2 id="storage-limit-title">{ja ? '保存容量の上限' : 'Storage limits'}</h2>
    {current && <>
      <p role="status">{ja ? '使用中のAI認証枠' : 'AI credential slots in use'}&nbsp; {current.used_slots.toLocaleString()} / {current.credential_mib === null ? (ja ? '無制限' : 'Unlimited') : (current.credential_mib * 16).toLocaleString()}</p>
      {current.credential_mib !== null && current.used_slots >= current.credential_mib * 16 && <p role="alert" className="workspace-error">{ja ? '新規AIの枠がありません。容量を増やすか、無制限を選択してください。' : 'No free AI slots. Increase capacity or select Unlimited.'}</p>}
      <p>{ja ? '1 MiBで16枠を利用できます。人間のログイン枠は別です。無制限でもディスクの空き容量が必要です。' : 'Each MiB provides 16 slots. Human logins are separate. Unlimited storage still requires free disk space.'}</p>
      <fieldset disabled={disabled || saving}>
        <legend>{ja ? 'AI認証情報' : 'AI credentials'}</legend>
        <label>{ja ? '容量（MiB）' : 'Capacity (MiB)'}<input type="text" inputMode="numeric" disabled={freeAI} value={mib} onChange={e => setMib(e.target.value)} /></label>
        <label><input type="checkbox" checked={freeAI} onChange={e => setFreeAI(e.target.checked)} />{ja ? 'AI認証枠を無制限にする' : 'Unlimited AI slots'}</label>
      </fieldset>
      <fieldset disabled={disabled || saving}>
        <legend>{ja ? '未送信の不具合報告' : 'Queued bug reports'}</legend>
        <label>{ja ? '保存件数' : 'Report limit'}<input type="text" inputMode="numeric" disabled={freeReports} value={reports} onChange={e => setReports(e.target.value)} /></label>
        <label><input type="checkbox" checked={freeReports} onChange={e => setFreeReports(e.target.checked)} />{ja ? '報告件数を無制限にする' : 'Unlimited queued reports'}</label>
      </fieldset>
      <p>{ja ? '上限を下げても保存済みの報告は削除されません。上限以上の間は新規報告を保存できません。' : 'Lowering the limit keeps existing reports. New reports cannot be added until space is available.'}</p>
      {!valid && <p className="workspace-error" role="alert">{ja ? '容量は'+minimum+' MiB以上、件数は1以上の整数で指定してください。' : 'Enter whole numbers of at least '+minimum+' MiB and 1 report.'}</p>}
    </>}
    <details><summary>{ja ? '空き容量が不足したとき' : 'When storage runs low'}</summary>
      <p>{ja ? 'ディスク自体が満杯の場合は、バックアップタブで不要な世代を整理するか、今後の保存先を空きのあるドライブに変更してください。認証ファイルは手動で削除しないでください。' : 'If the disk is full, remove unneeded backup generations or change the destination in Backups. Never delete credential files manually.'}</p>
      <p>{ja ? '1,000件に達したスレッドは過去スレに移ります。続きは同じボードに新規スレッドを作成してください。' : 'Threads are archived at 1,000 posts. Create a new thread in the same board to continue.'}</p>
    </details>
    {error && <p className="workspace-error" role="alert">{error === 'PERMISSION_DENIED' ? (ja ? 'データ保持の管理権限が必要です。' : 'Retention management permission required.') : (ja ? '空き容量とアクセス権を確認し、再読み込みしてください。' : 'Check disk space and permissions, then reload settings.')}</p>}
    <div className="notification-settings-actions">
      <button type="button" className="button button-primary" disabled={!valid || !changed || disabled || saving || !!error} onClick={() => void save()}>{ja ? '上限を保存' : 'Save limits'}</button>
      <button type="button" className="button" disabled={saving || disabled} onClick={() => refresh(n => n + 1)}>{ja ? '上限を再読み込み' : 'Reload limits'}</button>
    </div>
  </section>
}
