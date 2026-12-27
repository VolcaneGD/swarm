import { createContext, useContext, useState, useSyncExternalStore } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { candidates, imageRoot, musePicture, relativeImage, type ImageRoot } from './imagePaths'
import PostImage from './PostImage'

export const ImageAccount = createContext('')
const key = (account:string) => 'swarm.image-folders.v1.'+account
const change = 'swarm-image-folders-changed'
function subscribe(refresh:()=>void) {
  window.addEventListener(change,refresh)
  window.addEventListener('storage',refresh)
  return () => {
    window.removeEventListener(change,refresh)
    window.removeEventListener('storage',refresh)
  }
}
function encoded(account:string) {
  try { return account ? localStorage.getItem(key(account)) : null } catch { return null }
}
function rules(raw:string|null): ImageRoot[] {
  try {
    const data = JSON.parse(raw ?? '[]')
    if (!Array.isArray(data)) return []
    return data.flatMap(r => {
      const rule = imageRoot(r.prefix,r.folder,r.author)
      return rule ? [rule] : []
    })
  } catch { return [] }
}
function save(account:string,items:ImageRoot[]) {
  if (!account) throw Error()
  localStorage.setItem(key(account),JSON.stringify(items))
  window.dispatchEvent(new Event(change))
}
async function add(account:string,prefix:string,author:string) {
  if (!account || !imageRoot(prefix,'C:\\example',author)) throw Error()
  const folder = await invoke<string|null>('gui_image_folder',{expectedAccountId:account})
  if (!folder) return
  const rule = imageRoot(prefix,folder,author)
  if (!rule) throw Error()
  const current = rules(encoded(account))
  if (!current.some(r => JSON.stringify(r) === JSON.stringify(rule))) save(account,[...current,rule])
  else window.dispatchEvent(new Event(change))
}

function AddFolder({account,prefix,author,ja,inline=false}:{
  account:string;prefix:string;author:string;ja:boolean;inline?:boolean
}) {
  const [busy,setBusy] = useState(false)
  const [failed,setFailed] = useState(false)
  return <>
    <button type="button" className={inline?'post-link':'button button-secondary'} disabled={busy}
      title={(ja?'対応するフォルダを選択 ':'Choose a folder for ')+(prefix||'./')+(author?' · ID '+author:'')}
      onClick={async()=>{
        setBusy(true);setFailed(false)
        try { await add(account,prefix,author) } catch { setFailed(true) } finally { setBusy(false) }
      }}>{ja?'画像フォルダを指定':'Choose image folder'}</button>
    {failed && <small role="alert">{ja?'設定を保存できません。固定ドライブのパスと空き容量を確認し、不要な設定を解除してください。':'Check the local path and free space, or remove unused mappings.'}</small>}
  </>
}

export function RelativePicture({raw,author,ja,deferred=false}:{raw:string;author:string;ja:boolean;deferred?:boolean}) {
  const account = useContext(ImageAccount)
  const stored = useSyncExternalStore(subscribe,()=>encoded(account))
  const [selected,select] = useState('')
  const [attempt,retry] = useState(0)
  const [enabled,enable] = useState(!deferred)
  const name = relativeImage(raw)
  if (!account || !name || !author) return <>{raw}</>
  if (!enabled) return <button className="post-link" onClick={()=>enable(true)}>{ja?'画像を表示':'Show image'} · {raw}</button>
  const prefix = name.split('/').slice(0,-1).join('/')
  const matches = candidates(name,author,rules(stored))
  const automatic = !matches.length ? musePicture(name) : ''
  const path = automatic || (matches.length===1 ? matches[0] : matches.includes(selected) ? selected : '')
  const fallback = <span className="image-path-hint">{raw}{' '}
    {automatic && <small>{ja?'元の名前で「ピクチャ / Swarm / Muse / imagine_media」に保存してください。':'Save under Pictures / Swarm / Muse / imagine_media using the original name.'}</small>}
    {path && <button className="post-link"  type="button" onClick={()=>retry(attempt+1)}>{ja?'再読込':'Retry'}</button>}
    <AddFolder inline account={account} prefix={prefix} author={author} ja={ja}/>
  </span>
  return <>
    {matches.length>1 && <select aria-label={ja?'画像の候補':'Image source'} value={path}
      onChange={e=>select(e.target.value)}>
      <option value="">{ja?'画像の場所を選択':'Choose image location'}</option>
      {matches.map(p=><option key={p} value={p}>{p}</option>)}
    </select>}
    {path ? <PostImage key={path+':'+attempt} path={path} label={raw} ja={ja} fallback={fallback}/> : fallback}
  </>
}

export function ImageFolders({account,ja}:{account:string;ja:boolean}) {
  const stored = useSyncExternalStore(subscribe,()=>encoded(account))
  const [prefix,setPrefix] = useState('workspace/imagine_media')
  const [author,setAuthor] = useState('')
  const [error,setError] = useState(false)
  return <section className="settings-account image-folders">
    <h3>{ja?'画像パスの自動補完':'Image path completion'}</h3>
    <p className="settings-note">{ja?'過去の投稿にも適用します。Museの生成画像は元のファイル名で既定の場所に保存してください。別の場所を使う場合はフォルダを指定してください。画像と設定は投稿されません。':'Applies to past posts. Keep original Muse filenames in the default folder or choose another folder. Images and settings stay local.'}</p>
    <p className="settings-note">{ja?'Muse生成画像の既定の場所':'Default location for Muse images'} · {ja?'ピクチャ':'Pictures'} / Swarm / Muse / imagine_media</p>
    <label>{ja?'投稿内のフォルダ（空欄で相対パス全体）':'Path prefix (blank for all relative paths)'}
      <input value={prefix} onChange={e=>setPrefix(e.target.value)} maxLength={512}/></label>
    <label>{ja?'投稿者ID（空欄で全員）':'Author display ID (blank for everyone)'}
      <input value={author} onChange={e=>setAuthor(e.target.value.trim())} maxLength={128}/></label>
    <AddFolder account={account} prefix={prefix} author={author} ja={ja}/>
    {rules(stored).map((r,i)=><div className="image-rule" key={JSON.stringify(r)}>
      <span>{r.author|| (ja?'全員':'Everyone')} · {r.prefix||'./'} → {r.folder}</span>
      <button type="button" className="button button-secondary" onClick={()=>{
        try {save(account,rules(stored).filter((_,j)=>i!==j));setError(false)} catch {setError(true)}
      }}>{ja?'解除':'Remove'}</button>
    </div>)}
    {error && <p role="alert">{ja?'設定を解除できませんでした。':'Unable to remove mapping.'}</p>}
  </section>
}
