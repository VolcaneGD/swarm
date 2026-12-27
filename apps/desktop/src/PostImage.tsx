import { useEffect, useRef, useState, type ReactNode } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { normalizeSafeExternalUrl } from './safe-links'
import './PostImage.css'
import { relativeImage } from './imagePaths'

type SizePair = { small: string; large: string }
type Preview = SizePair & { alternate?: SizePair; original?: string }
// Treat a format hint as a reason to try the WebView image decoder, never as a MIME guarantee.
const pictureFormat = /^(?:apng|avif|avifs|bmp|cur|dib|gif|heic|heif|ico|jfif|jpe?g|jpe|jxl|jp2|pjpeg|pjp|png|svgz?|tiff?|webp|xbm)$/i
function pictureName(name: string) {
  const leaf = name.split('/').pop() ?? ''
  const dot = leaf.lastIndexOf('.')
  return dot >= 0 && pictureFormat.test(leaf.slice(dot + 1).replace(/:(?:large|small|orig|medium)$/i, ''))
}
function pictureHint(url: URL) {
  let path = url.pathname
  try { path = decodeURIComponent(path) } catch { /* Keep literal path for malformed percent escapes. */ }
  if (pictureName(path.replace(/\/+$/, ''))) return true
  for (const [key, value] of url.searchParams) {
    if (/^(?:format|fm|ext|output|type|mime|content-type|response-content-type)$/i.test(key)
      && pictureFormat.test(value.replace(/^image\//i, ''))) return true
    if (/^(?:filename|file|name|image|src|url)$/i.test(key) && pictureName(value.split(/[?#]/, 1)[0])) return true
  }
  return false
}

export function imageUrl(raw: string, explicit = false): Preview | null {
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
  if (explicit || pictureHint(url)) return { small: safe, large: safe }
  // GFM may include trailing Japanese punctuation in an autolink.
  if (!url.search && !url.hash) {
    const trimmed = url.pathname.replace(/(?:(?:%E3%80%(?:81|82|8D|8F|91))|%EF%BC%(?:89|81|9F))+$/i, '')
    if (trimmed !== url.pathname) {
      url.pathname = trimmed
      if (pictureHint(url)) return { small: url.href, large: url.href }
    }
  }
  return null
}

// Transform text nodes only, never link targets, raw HTML, or fenced examples.
type Node = { type: string; tagName?: string; value?: string; children?: Node[]; properties?: Record<string,string> }
export function localPictures() {
  const pattern = /(?<![a-zA-Z0-9_\\/:])https:\/\/[^\s<>"`「」『』【】、。！？（）]+|(?<![a-zA-Z0-9_\\/:])[a-z]:[\\/][^\r\n<>:"|?*]*?\.(?:jpe?g|jfif|png|apng|gif|webp|bmp|ico|avif)(?![\w.])/gi
  let remaining = 8
  function relativeNodes(value:string, labels:Set<string>): Node[] {
    const parts: Node[] = []
    let end = 0
    // Permit spaces in a quoted path or an entire labelled line. Never extract
    // a suffix from a URL, UNC path, absolute path or parent traversal.
    const pattern = /(^|[\r\n])[ \t]*(?:(?:パス|画像|path|image)[ \t]*[:：][ \t]*)?([^\r\n<>:"|?*]+?\.(?:jpe?g|jfif|png|apng|gif|webp|bmp|ico|avif))(?=[ \t]*(?:[\r\n]|$))|(?:^|[\s「（("'：])([^\s<>:"'|?*「」（）()]+?\.(?:jpe?g|jfif|png|apng|gif|webp|bmp|ico|avif))(?=$|[\s」）)"'。、,])/gim
    for (const match of value.matchAll(pattern)) {
      const raw = match[2] ?? match[3]
      if (labels.has(raw.toLowerCase())) continue
      const start = match.index+match[0].length-raw.length
      if (!relativeImage(raw) || /(?:https?|file):$/i.test(value.slice(0,start))) continue
      if (start>end) parts.push({ type:'text',value:value.slice(end,start) })
      parts.push({type:'element',tagName:'span',properties:{dataRelativePicture:raw,dataDeferred:remaining<=0?'yes':'no'},children:[{type:'text',value:raw}]})
      end=start+raw.length
      remaining--
    }
    if (end<value.length) parts.push({type:'text',value:value.slice(end)})
    return parts
  }
  // A filename caption followed by the full path in the same list item
  // describes one image. Leave the caption intact, including inline code.
  function filenames(node: Node, labels: Set<string>) {
    if (node.type === 'text') {
      for (const match of (node.value ?? '').matchAll(pattern)) {
        if (!match[0].startsWith('http')) labels.add(match[0].split(/[\\/]/).pop()!.toLowerCase())
      }
    } else if (!['a','pre','ul','ol'].includes(node.tagName || '')) {
      node.children?.forEach(child => filenames(child, labels))
    }
  }
  function visit(node: Node, labels = new Set<string>()) {
    if (!node.children || ['a','pre','script','style'].includes(node.tagName || '')) return
    if (node.tagName === 'li' || node.tagName === 'p') {
      labels = new Set<string>()
      filenames(node, labels)
    }
    node.children = node.children.flatMap(child => {
      if (child.type !== 'text' || !child.value) { visit(child, labels); return [child] }
      if (node.tagName === 'code' && imageUrl(child.value)) {
        return [{ type:'element', tagName:'a', properties:{ href:child.value }, children:[child] } as Node]
      }
      const parts: Node[] = []
      let end = 0
      for (const m of child.value.matchAll(pattern)) {
        const https = /^https:\/\//i.test(m[0])
        const value = https ? m[0].replace(/[.,;!]+$/, '') : m[0]
        if (https && (node.tagName === 'code' || !imageUrl(value))) continue
        if (m.index > end) parts.push({ type:'text', value:child.value.slice(end,m.index) })
        parts.push(https
          ? { type:'element', tagName:'a', properties:{ href:value }, children:[{ type:'text',value }] }
          : { type:'element', tagName:'span', properties:{ dataLocalPicture:value }, children:[{ type:'text',value }] })
        end = m.index + value.length
      }
      if (!end) return relativeNodes(child.value, labels)
      if (end < child.value.length) parts.push({ type:'text', value:child.value.slice(end) })
      return parts.flatMap(part => part.type === 'text' && part.value ? relativeNodes(part.value, labels) : [part])
    })
  }
  return (node: Node) => { remaining = 8; visit(node) }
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
        const mime = ['jpg','jfif'].includes(ext) ? 'jpeg' : ext === 'ico' ? 'x-icon' : ext === 'apng' ? 'png' : ext
        blob = URL.createObjectURL(new Blob([data], { type:'image/' + mime }))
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
