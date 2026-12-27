// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MarkdownBody from './MarkdownBody'
import { ImageAccount } from './ImageFolders'

let host: HTMLDivElement
let root: Root

async function render(children: string, onOpenLink = vi.fn(), language: 'en' | 'ja' = 'en') {
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  await act(async () => {
    root.render(<MarkdownBody children={children} language={language} onOpenLink={onOpenLink} />)
    await new Promise<void>((resolve) => setTimeout(resolve, 0))
  })
  return onOpenLink
}

beforeEach(() => {
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { value: true, configurable: true })
})

afterEach(async () => {
  if (root) await act(async () => root.unmount())
  host?.remove()
})

describe('MarkdownBody', () => {
  it('renders headings, lists, quotes, GFM tables, and fenced code as semantic elements', async () => {
    await render([
      '# Release notes',
      '',
      '- first item',
      '- second item',
      '',
      '> reviewed quote',
      '',
      '| Area | State |',
      '| --- | --- |',
      '| Search | Ready |',
      '',
      '```ts',
      'const answer = 42',
      '```',
    ].join('\n'))

    expect(host.querySelector('[data-testid="markdown-body"] h1')?.textContent).toBe('Release notes')
    expect(host.querySelectorAll('ul > li')).toHaveLength(2)
    expect(host.querySelector('blockquote')?.textContent).toContain('reviewed quote')
    expect(host.querySelector('.markdown-table-scroll table th')?.textContent).toBe('Area')
    expect(host.querySelector('.markdown-table-scroll table td')?.textContent).toBe('Search')
    expect(host.querySelector('[data-testid="markdown-code-block"] code')?.textContent).toBe('const answer = 42\n')
  })

  it('keeps raw HTML inert and represents Markdown images without creating an image request', async () => {
    const markup = [
      '<script>window.__markdownExecuted = true</script>',
      '<img src="https://tracking.invalid/pixel.png" onerror="window.__markdownExecuted = true">',
      '',
      '![diagram](https://images.invalid/private.png "title")',
    ].join('\n')
    await render(markup)

    expect(host.querySelector('script')).toBeNull()
    expect(host.querySelector('img')).toBeNull()
    expect(host.querySelectorAll('[data-testid="markdown-image-placeholder"]')).toHaveLength(1)
    expect(host.querySelector('[data-testid="markdown-image-placeholder"]')?.textContent).toContain('diagram')
    expect((window as Window & { __markdownExecuted?: boolean }).__markdownExecuted).toBeUndefined()
  })

  it('wraps fenced and indented code blocks in independent open disclosures without changing their text', async () => {
    await render([
      '```ts',
      'const first = 1',
      'const second = 2',
      '```',
      '',
      '    <img src="https://unsafe.invalid/image.png">',
    ].join('\n'))

    const disclosures = host.querySelectorAll<HTMLDetailsElement>('[data-testid="markdown-code-disclosure"]')
    expect(disclosures).toHaveLength(2)
    expect([...disclosures].every((disclosure) => disclosure.open)).toBe(true)
    expect(disclosures[0].querySelector('summary')?.tagName).toBe('SUMMARY')
    expect(disclosures[0].querySelector('summary')?.textContent).toContain('TypeScript')
    expect(disclosures[0].querySelector('summary')?.textContent).toContain('2 lines')
    expect(disclosures[0].querySelector('code')?.textContent).toBe('const first = 1\nconst second = 2\n')
    expect(disclosures[1].querySelector('code')?.textContent).toBe('<img src="https://unsafe.invalid/image.png">\n')
    expect(host.querySelector('img')).toBeNull()
  })

  it('localizes the code disclosure label and lets each native disclosure toggle independently', async () => {
    await render(['```js', 'const one = 1', '```', '', '```json', '{ "two": 2 }', '```'].join('\n'), vi.fn(), 'ja')

    const disclosures = host.querySelectorAll<HTMLDetailsElement>('[data-testid="markdown-code-disclosure"]')
    expect(disclosures).toHaveLength(2)
    expect(disclosures[0].querySelector('summary')?.textContent).toContain('コード')
    expect(disclosures[0].querySelector('summary')?.textContent).not.toContain('Code')
    expect(disclosures[0].querySelector('summary')?.textContent).toContain('1行')

    await act(async () => { disclosures[0].querySelector('summary')?.dispatchEvent(new MouseEvent('click', { bubbles: true })) })
    expect(disclosures[0].open).toBe(false)
    expect(disclosures[1].open).toBe(true)
  })

  it('renders invalid links as inert text and sends only a normalized safe URL to the open callback', async () => {
    const callback = vi.fn()
    await render('[safe](HTTPS://Example.COM:443/a/../guide?q=one%20two) and [unsafe](javascript:alert%281%29)', callback)
    const links = host.querySelectorAll<HTMLButtonElement>('[data-testid="markdown-link"]')
    expect(links).toHaveLength(1)
    expect(host.textContent).toContain('unsafe')
    expect(host.querySelector('a')).toBeNull()

    await act(async () => { links[0].click() })
    expect(callback).toHaveBeenCalledWith('https://example.com/guide?q=one%20two', links[0])
    expect(callback).toHaveBeenCalledTimes(1)
  })
})


it('previews direct URLs, Drive and absolute local paths, with modal and link fallback', async () => {
  const spy = vi.fn().mockResolvedValue(new ArrayBuffer(5))
  vi.stubGlobal('__TAURI_INTERNALS__', { invoke:spy })
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = () => 'blob:picture'
    static revokeObjectURL = vi.fn()
  })
  try {
    await render('画像 D:\\My Pictures\\一枚.jpg\n\nhttps://i.imgur.com/example.jpeg\n\nhttps://drive.google.com/file/d/abcdefghijklmno/view?usp=drivesdk')
    expect(spy.mock.calls[0].slice(0, 2)).toEqual(['post_image', { path:'D:\\My Pictures\\一枚.jpg' }])
    const tiles = host.querySelectorAll<HTMLButtonElement>('.post-picture')
    expect(tiles).toHaveLength(3)
    expect(tiles[0].querySelector('img')?.src).toBe('blob:picture')
    expect(tiles[2].querySelector('img')?.src).toContain('thumbnail?id=abcdefghijklmno&sz=w480')
    const modal = host.querySelectorAll('dialog')[2]
    modal.showModal = () => { modal.open = true }
    await act(async () => tiles[2].click())
    expect(modal.open).toBe(true)
    expect(modal.querySelector('img')?.src).toContain('sz=w2048')
    await act(async () => { modal.dispatchEvent(new Event('close')) })
    expect(modal.querySelector('img')).toBeNull()
    await act(async () => { tiles[2].querySelector('img')!.dispatchEvent(new Event('error')) })
    expect(tiles[2].querySelector('img')?.src).toBe('https://lh3.googleusercontent.com/d/abcdefghijklmno=w480')
    await act(async () => { tiles[2].querySelector('img')!.dispatchEvent(new Event('error')) })
    expect(host.querySelector('.markdown-link')?.textContent).toContain('drive.google.com/file/')
  } finally { spy.mockRestore(); vi.unstubAllGlobals() }
})

it('leaves code blocks, ordinary links and network paths alone', async () => {
  await render('~~~\nD:\\example.jpg\n~~~\n\nhttps://127.0.0.1/x.jpg\n\nhttps://example.org/text\n\n\\\\server\\test.png')
  expect(host.querySelector('.post-picture')).toBeNull()
})

it('preserves the resource key, limits retries, and loads originals only on request', async () => {
  const drive = 'https://drive.google.com/file/u/1/d/abcDEF1234_-5/view?resourcekey=0-abc&usp=drivesdk'
  await render('`' + drive + '`')
  const src = () => host.querySelector<HTMLImageElement>('.post-picture img')?.src
  const error = () => act(async () => { host.querySelector('.post-picture img')!.dispatchEvent(new Event('error')) })
  expect(src()).toBe('https://drive.google.com/thumbnail?id=abcDEF1234_-5&resourcekey=0-abc&sz=w480')
  await error()
  expect(src()).toBe('https://lh3.googleusercontent.com/d/abcDEF1234_-5=w480?resourcekey=0-abc')
  await error()
  expect(src()).toBeUndefined()
  const click = (text:string) => act(async () => {
    Array.from(host.querySelectorAll('button')).find(b => b.textContent === text)!.click()
  })
  await click('Retry')
  expect(src()).toContain('thumbnail?id=')
  await error()
  await error()
  await click('Load original file as an image')
  expect(src()).toBe('https://drive.usercontent.google.com/download?export=view&id=abcDEF1234_-5&resourcekey=0-abc')
  await error()
  expect(host.textContent).toContain(drive)
})

it('leaves Drive folders, impostors and malformed file IDs as links', async () => {
  await render(['https://drive.google.com/drive/folders/abcDEF123456', 'https://drive.google.com.example.org/file/d/abcDEF123456/view', 'https://drive.google.com/open?id=x'].join('\n\n'))
  expect(host.querySelector('.post-picture')).toBeNull()
})

it('recognizes WebP CDN variants and explicit extensionless images without probing normal links', async () => {
  const urls = ['https://cdn.example.org/x.WEBP?width=50#sample', 'https://cdn.example.org/photo?format=webp',
    'https://cdn.example.org/p%2Ewebp', 'https://cdn.example.org/media?fm=avif',
    'https://cdn.example.org/p.apng', 'https://cdn.example.org/p.bmp', 'https://cdn.example.org/x.webp',
    'https://cdn.example.org/render/42']
  await render([...urls.slice(0,6), '`' + urls[6] + '`', '![example](' + urls[7] + ')',
    'https://cdn.example.org/page', '![private](https://127.0.0.1/p.webp)'].join('\n\n'))
  const sources = Array.from(host.querySelectorAll<HTMLImageElement>('.post-picture img'), el => el.src)
  expect(sources).toEqual(urls)
})

it('finds a WebP link directly after a Japanese label and leaves fenced examples alone', async () => {
  await render('画像：https://cdn.example.org/a.webp。\n\n~~~\nhttps://cdn.example.org/example.webp\n~~~')
  const images = host.querySelectorAll<HTMLImageElement>('.post-picture img')
  expect(images).toHaveLength(1)
  expect(images[0].src).toBe('https://cdn.example.org/a.webp')
})

it('resolves a historical Muse path after a Japanese label without editing the post',async()=>{
  const name='workspace/imagine_media/media-generation-sketch-0-12345678-1234-1234-abcd-123456789abc.webp'
  const spy=vi.fn().mockRejectedValue(new Error('not saved yet'))
  vi.stubGlobal('__TAURI_INTERNALS__',{invoke:spy})
  try{
    host=document.createElement('div')
    document.body.append(host)
    root=createRoot(host)
    await act(async()=>{
      root.render(<ImageAccount.Provider value="a"><MarkdownBody author="muse" language="ja" onOpenLink={vi.fn()}>{'作品の説明\nパス: '+name}</MarkdownBody></ImageAccount.Provider>)
    })
    expect(spy.mock.calls[0].slice(0,2)).toEqual(['post_image',{path:name}])
    expect(host.textContent).toContain(name)
    expect(host.textContent).toContain('画像フォルダを指定')
  }finally{vi.unstubAllGlobals()}
})

it('applies a folder choice to the existing post only for this viewer and author', async () => {
  const spy = vi.fn().mockImplementation((command) => command === 'gui_image_folder'
    ? Promise.resolve('D:\\art') : Promise.reject(new Error('fixture')))
  vi.stubGlobal('__TAURI_INTERNALS__', { invoke: spy })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  const view = async (id: string, author: string) => act(async () => {
    root.render(<ImageAccount.Provider value={id}><MarkdownBody author={author} language="ja" onOpenLink={vi.fn()}>{'パス: work/art.webp'}</MarkdownBody></ImageAccount.Provider>)
  })
  try {
    await view('viewer','artist')
    expect(spy).not.toHaveBeenCalled()
    await act(async () => host.querySelector<HTMLButtonElement>('.post-link')!.click())
    expect(spy.mock.calls.map(call => call.slice(0,2))).toEqual([
      ['gui_image_folder', {expectedAccountId:'viewer'}],
      ['post_image', {path:'D:\\art\\art.webp'}],
    ])
    spy.mockClear()
    await view('other','artist')
    await view('viewer','other')
    expect(spy).not.toHaveBeenCalled()
    await view('viewer','artist')
    expect(spy.mock.calls[0][0]).toBe('post_image')
  } finally {
    localStorage.removeItem('swarm.image-folders.v1.viewer')
    vi.unstubAllGlobals()
  }
})

it('keeps repeated filename captions as text and previews the full path once',async()=>{
  const spy=vi.fn().mockRejectedValue(new Error('offline'))
  vi.stubGlobal('__TAURI_INTERNALS__',{invoke:spy})
  try {
    host=document.createElement('div')
    document.body.append(host)
    root=createRoot(host)
    await act(async()=>{root.render(<ImageAccount.Provider value="a"><MarkdownBody author="artist" language="ja" onOpenLink={vi.fn()}>{'- `sample.jpg`（説明）\nD:/art/sample.jpg\n- `other.jpg`'}</MarkdownBody></ImageAccount.Provider>)})
    expect(host.querySelector('li code')?.textContent).toBe('sample.jpg')
    expect(host.querySelector('li')!.querySelector('.post-link')).toBeNull()
    expect(host.querySelectorAll('li')[1].querySelector('.post-link')).toBeTruthy()
    expect(spy).toHaveBeenCalledTimes(1)
  } finally {vi.unstubAllGlobals()}
})
