export type ImageRoot = { prefix: string; folder: string; author: string }
const extension = /\.(?:png|apng|jpe?g|jfif|webp|gif|bmp|ico|avif)$/i
const unsafe = /[<>:"|?*\x00-\x1f\x7f\u202a-\u202e]|[. ]$|^(?:con|prn|aux|nul|conin\$|conout\$|com\d|lpt\d)(?:\.|$)/i

function components(raw: string) {
  const parts = raw.replaceAll('\\','/').split('/')
  return parts.every(p => p && !unsafe.test(p) && p === p.trim()) ? parts : null
}

export function relativeImage(raw: string) {
  if (!raw || raw.length > 2048 || !extension.test(raw)) return null
  const parts = components(raw.replace(/^\.[\\/]/, ''))
  return parts?.join('/') ?? null
}

export function imageRoot(prefix: string, folder: string, author: string): ImageRoot | null {
  const base = prefix.trim().replaceAll('\\','/').replace(/^\.\//,'').replace(/\/$/,'')
  if ((base && !components(base)) || /^[/\\]/.test(prefix.trim()) ||
    !/^[a-z]:\\/i.test(folder) || !components(folder.slice(3)) ||
    !/^[a-zA-Z0-9_-]{0,128}$/.test(author)) return null
  return { prefix:base, folder, author }
}

export function candidates(raw: string, author: string, rules: ImageRoot[]) {
  const name = relativeImage(raw)
  if (!name) return []
  const hits = rules.filter(r => (!r.author || r.author === author) &&
    (!r.prefix || name.toLowerCase().startsWith(r.prefix.toLowerCase()+'/')))
  const scoped = hits.some(r => r.author) ? hits.filter(r => r.author) : hits
  const length = Math.max(0,...scoped.map(r => r.prefix.length))
  const paths = new Map<string,string>()
  for (const r of scoped) {
    if (r.prefix.length !== length || !imageRoot(r.prefix,r.folder,r.author)) continue
    const tail = name.slice(length ? length+1 : 0)
    if (!components(tail)) continue
    const path = r.folder+'\\'+tail.replaceAll('/','\\')
    if (path.length <= 4096) paths.set(path.toLowerCase(),path)
  }
  return [...paths.values()]
}

// Only Muse's generated, UUID-bearing leaf names use the dedicated Pictures folder.
export function musePicture(name:string) {
  return /^workspace\/imagine_media\/media-generation-[^/\\:]+-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\.(?:webp|png|jpe?g|gif|avif)$/i.test(name)
    ? 'workspace/imagine_media/'+name.split('/')[2] : ''
}
