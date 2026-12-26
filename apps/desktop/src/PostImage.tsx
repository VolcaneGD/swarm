import { useEffect, useRef, useState, type ReactNode } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { normalizeSafeExternalUrl } from './safe-links'
import './PostImage.css'

type SizePair = { small: string; large: string }
type Preview = SizePair & { alternate?: SizePair; original?: string }
export function imageUrl(raw: string): Preview | null {
  const safe = normalizeSafeExternalUrl(raw)
  if (!safe) return null
  const url = new URL(safe)
  const host = url.hostname
  if (url.protocol !== 'https:' || url.port || !host.includes('.') ||
    /(?:^|\.)localhost$|\.local$|\.internal$|\.invalid$|\.\d+$/i.test(host)) return null
  if (host === 'drive.google.com' || host === 'drive.usercontent.google.com' || host === 'docs.google.com') {
    const path = url.pathname.replace(/^\/(?:drive\/)?u\/\d+\//, '/')
    const file = /^\/file\/(?:u\/\d+\/)?d\/([\w-]+)(?:\/(?:view|preview|edit))?\/?$/.exec(path)
    const query = /^\/(?:open|uc|thumbnail|download)\/?$/.test(path)
    const id = file?.[1] ?? (query ? url.searchParams.get('id') : null)
    if (!id || !/^[\w-]{10,200}$/.test(id)) return null
    const key = url.searchParams.get('resourcekey') ?? url.searchParams.get('resourceKey')
    if (key && !/^[\w-]{1,256}$/.test(key)) return null
    // Forward only the file identifier and the link's resource key, never tracking parameters.
    const resource = key ? '&resourcekey=' + key : ''
    const base = 'https://drive.google.com/thumbnail?id=' + id + resource + '&sz=w'
    const direct = (width: number) => 'https://lh3.googleusercontent.com/d/' + id + '=w' + width +
      (key ? '?resourcekey=' + key : '')
    return {
      small: base + '480', large: base + '2048',
      alternate: { small: direct(480), large: direct(2048) },
      original: 'https://drive.usercontent.google.com/download?export=view&id=' + id + resource,
    }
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
      if (node.tagName === 'code' && imageUrl(child.value)?.alternate) {
        return [{ type:'element', tagName:'a', properties:{ href:child.value }, children:[child] } as Node]
      }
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
  const [route, setRoute] = useState(0)
  const [largeIndex, setLargeIndex] = useState(0)
  const [loaded, setLoaded] = useState(false)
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
  const alternate = remote?.alternate
  if (failed && !alternate) return <>{fallback}</>
  if (failed) return <span className="drive-unavailable">
    {fallback}
    <small>{ja ? 'プレビューを取得できません。元のリンクで閲覧権限をご確認ください。' : 'Preview unavailable. Check access at the original link.'}</small>
    <button type="button" className="markdown-link" onClick={() => {
      setRoute(0); fail(false)
    }}>{ja ? '再試行' : 'Retry'}</button>
    {route !== 2 && <button type="button" className="markdown-link" onClick={() => {
      setRoute(2); fail(false)
    }}>{ja ? '元ファイルを画像として読み込む' : 'Load original file as an image'}</button>}
  </span>
  const src = (route === 2 ? remote?.original : route === 1 ? alternate?.small : remote?.small) || local
  const sizes = route === 2 ? [src] : [...new Set([
    route === 1 ? alternate?.large : remote?.large,
    route === 1 ? remote?.large : alternate?.large, src,
  ].filter(Boolean))]
  const title = (ja ? '画像を拡大 ' : 'Enlarge image ') + label
  return <>
    <button className="post-picture" disabled={!src} data-loading={!loaded || undefined} ref={button} type="button" aria-label={title}
      title={label} onClick={() => { setLargeIndex(0); expand(true); dialog.current?.showModal() }}>
      {src && <img key={route} loading="lazy" onLoad={() => setLoaded(true)} referrerPolicy="no-referrer" src={src} alt={label} onError={() => route === 0 && alternate ? setRoute(1) : fail(true)} />}
      <span aria-hidden="true">⤢</span>
    </button>
    <dialog ref={dialog} className="post-picture-view" aria-label={title}
      onClose={() => { expand(false); button.current?.focus() }}
      onClick={e => { if (e.target === dialog.current) dialog.current.close() }}>
      {open && <><button className="button button-secondary" type="button" onClick={() => dialog.current?.close()}>{ja ? '閉じる' : 'Close'}</button>
        <img alt={label} referrerPolicy="no-referrer" src={sizes[largeIndex]} onError={() => { if (largeIndex + 1 < sizes.length) setLargeIndex(largeIndex + 1) }} /></>}
    </dialog>
  </>
}
