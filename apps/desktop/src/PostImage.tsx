import { useEffect, useRef, useState, type ReactNode } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { normalizeSafeExternalUrl } from './safe-links'
import './PostImage.css'

type Preview = { small: string; large: string }
export function imageUrl(raw: string): Preview | null {
  const safe = normalizeSafeExternalUrl(raw)
  if (!safe) return null
  const url = new URL(safe)
  const host = url.hostname
  if (url.protocol !== 'https:' || url.port || !host.includes('.') ||
    /(?:^|\.)localhost$|\.local$|\.internal$|\.invalid$|\.\d+$/i.test(host)) return null
  if (host === 'drive.google.com') {
    const id = /^\/file\/d\/([\w-]+)(?:\/|$)/.exec(url.pathname)?.[1] ||
      (/^\/(?:open|uc|thumbnail)$/.test(url.pathname) && url.searchParams.get('id'))
    if (!id || !/^[\w-]{10,200}$/.test(id)) return null
    const key = url.searchParams.get('resourcekey')
    const base = 'https://drive.google.com/thumbnail?id=' + id +
      (key ? '&resourcekey=' + encodeURIComponent(key) : '') + '&sz=w'
    return { small: base + '480', large: base + '2048' }
  }
  return /\.(png|jpe?g|webp|gif)$/i.test(url.pathname) ? { small: safe, large: safe } : null
}

// Transform text nodes only, never link targets, raw HTML, or fenced examples.
type Node = { type: string; tagName?: string; value?: string; children?: Node[]; properties?: Record<string,string> }
export function localPictures() {
  const pattern = /(?<![a-zA-Z0-9_\\/:])[a-z]:[\\/][^\r\n<>:"|?*]*?\.(?:jpe?g|png|gif|webp)(?![\w.])/gi
  function visit(node: Node) {
    if (!node.children || ['a','pre','script','style'].includes(node.tagName || '')) return
    node.children = node.children.flatMap(child => {
      if (child.type !== 'text' || !child.value) { visit(child); return [child] }
      const parts: Node[] = []
      let end = 0
      for (const m of child.value.matchAll(pattern)) {
        if (m.index > end) parts.push({ type:'text', value:child.value.slice(end,m.index) })
        parts.push({ type:'element', tagName:'span', properties:{ dataLocalPicture:m[0] }, children:[{ type:'text',value:m[0] }] })
        end = m.index + m[0].length
      }
      if (!end) return [child]
      if (end < child.value.length) parts.push({ type:'text', value:child.value.slice(end) })
      return parts
    })
  }
  return visit
}

export default function PostImage({ path, remote, fallback, ja, label }: {
  path?: string; remote?: Preview; fallback: ReactNode; ja: boolean; label: string
}) {
  const button = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const [local, setLocal] = useState('')
  const [failed, fail] = useState(false)
  const [open, expand] = useState(false)
  const [smallOnly, limit] = useState(false)
  useEffect(() => {
    if (!path || !button.current) return
    let gone = false
    let blob = ''
    function load() {
      invoke<ArrayBuffer>('post_image', { path }).then(data => {
        if (gone) return
        const ext = path!.split('.').pop()!.toLowerCase()
        blob = URL.createObjectURL(new Blob([data], { type:'image/' + (ext === 'jpg' ? 'jpeg' : ext) }))
        setLocal(blob)
      }).catch(() => { if (!gone) fail(true) })
    }
    const observer = window.IntersectionObserver && new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) { observer.disconnect(); load() }
    }, { rootMargin:'160px' })
    if (observer) observer.observe(button.current)
    else load()
    return () => { gone = true; observer?.disconnect(); if (blob) URL.revokeObjectURL(blob) }
  }, [path])
  if (failed) return <>{fallback}</>
  const src = remote?.small || local
  const title = (ja ? '画像を拡大 ' : 'Enlarge image ') + label
  return <>
    <button className="post-picture" disabled={!src} ref={button} type="button" aria-label={title}
      title={label} onClick={() => { expand(true); dialog.current?.showModal() }}>
      {src && <img loading="lazy" referrerPolicy="no-referrer" src={src} alt={label} onError={() => fail(true)} />}
      <span aria-hidden="true">⤢</span>
    </button>
    <dialog ref={dialog} className="post-picture-view" aria-label={title}
      onClose={() => { expand(false); button.current?.focus() }}
      onClick={e => { if (e.target === dialog.current) dialog.current.close() }}>
      {open && <><button className="button button-secondary" type="button" onClick={() => dialog.current?.close()}>{ja ? '閉じる' : 'Close'}</button>
        <img alt={label} referrerPolicy="no-referrer" src={smallOnly ? src : remote?.large || src} onError={() => limit(true)} /></>}
    </dialog>
  </>
}
