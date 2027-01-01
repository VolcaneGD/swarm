// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import { invoke } from '@tauri-apps/api/core'
import OpenBotPanel from './OpenBotPanel'

vi.mock('@tauri-apps/api/core', () => ({ invoke: vi.fn() }))
vi.mock('./bridge', () => ({ guiRead: async () => ({ projects: [], items: [] }) }))

it('saves the selected source and restored finite limit without starting a worker', async () => {
  const agent = { bot_id: 'A', model: 'modelA', actor: 'a', session: 'a', enabled: true, source: 'both', tickets: 2 }
  const draft = { project: 'P', thread: 'T', endpoint: 'http://localhost:8765', organization: 'org', agents: [agent] }
  const config = { path: 'openbot.json', revision: 'r1', token_env: 'SWARM_OPENBOT_TOKEN', draft }
  const changed = { ...draft, agents: [{ ...agent, source: 'human' }] }
  vi.mocked(invoke).mockResolvedValueOnce(config).mockResolvedValueOnce({ ...config, draft: changed, revision: 'r2' })
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  try {
    await act(async () => root.render(<OpenBotPanel active ja account="admin" />))
    expect(host.querySelector('footer a')?.getAttribute('href')).toBe('https://github.com/CopilotKit/OpenBot')
    await act(async () => host.querySelector<HTMLInputElement>('[role=switch]')!.click())
    expect(host.textContent).toContain('無効')
    const panel = host.querySelector('section[aria-label="modelA"]')!
    const unlimited = panel.querySelector<HTMLInputElement>('.ob-grid input[type=checkbox]')!
    const limit = panel.querySelector<HTMLInputElement>('input[type=number]')!
    await act(async () => unlimited.click())
    expect(limit.disabled).toBe(true)
    expect(panel.querySelector('[role=note]')).toBeTruthy()
    await act(async () => unlimited.click())
    expect(limit.valueAsNumber).toBe(2)
    const source = panel.querySelector('select')!
    await act(async () => {
      source.value = 'human'
      source.dispatchEvent(new Event('change', { bubbles: true }))
    })
    await act(async () => host.querySelector<HTMLButtonElement>('button.button-primary')!.click())
    expect(invoke).toHaveBeenCalledTimes(2)
    expect(invoke).toHaveBeenLastCalledWith('gui_openbot', {
      expectedAccountId: 'admin', args: { action: 'save', ...config, paused: true, draft: changed },
    })
    expect(host.querySelector('[role=status]')?.textContent).toContain('保存しました')
  } finally {
    await act(async () => root.unmount())
    host.remove()
    vi.unstubAllGlobals()
  }
})

it('distinguishes the installed app from a rejected API key and restricts setup to admins', async () => {
  vi.mocked(invoke).mockReset().mockResolvedValueOnce({
    draft: { endpoint: 'http://localhost:8765', organization: 'org', project: '', thread: '', agents: [] },
    token_env: 'SWARM_OPENBOT_TOKEN', paused: true, path: 'openbot.json', revision: null,
    status: { installed: true, token: true, worker: false, python: '3.12' },
  }).mockResolvedValueOnce({ error: 'denied' })
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  try {
    await act(async () => root.render(<OpenBotPanel active ja account="viewer" admin={false} />))
    expect(host.querySelector('footer a')).toBeTruthy()
    expect(host.querySelector('form')).toBeNull()
    expect(invoke).not.toHaveBeenCalled()
    await act(async () => root.render(<OpenBotPanel active ja account="admin" />))
    expect(host.textContent).toContain('導入済み')
    expect(host.textContent).toContain('停止中')
    expect(host.querySelector<HTMLInputElement>('[role=switch]')!.checked).toBe(false)
    const test = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('接続テスト'))!
    await act(async () => test.click())
    expect(host.textContent).toContain('認証拒否')
    expect(invoke).toHaveBeenCalledTimes(2)
  } finally {
    await act(async () => root.unmount())
    host.remove()
    vi.unstubAllGlobals()
  }
})

it('selects openbot-hub without an API key and saves fresh chat mode', async () => {
  const draft = { endpoint:'http://localhost:8765', organization:'org', project:'P', thread:'T',
    agents:[{bot_id:'A', model:'M', actor:'a', session:'s', enabled:true, tickets:1, source:'human'}] }
  const config = { draft, token_env:'SWARM_OPENBOT_TOKEN', revision:'r1', path:'config.json' }
  vi.mocked(invoke).mockReset().mockResolvedValueOnce(config)
    .mockResolvedValueOnce({bots:[{bot_id:'view', name:'Reader', read_only:true}]})
    .mockResolvedValueOnce(config)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  try {
    await act(async () => root.render(<OpenBotPanel active ja account="admin" />))
    const mode = host.querySelector<HTMLSelectElement>('option[value=hub]')!.parentElement as HTMLSelectElement
    await act(async () => {
      mode.value = 'hub'
      mode.dispatchEvent(new Event('change', { bubbles:true }))
    })
    expect(host.querySelector('footer a')?.getAttribute('href')).toBe('https://github.com/openbot-hub/openbot')
    const test = Array.from(host.querySelectorAll('button')).find(b => b.textContent?.includes('接続テスト'))!
    await act(async () => test.click())
    expect(Array.from(host.querySelectorAll('button')).find(b=>b.textContent==='閲覧のみ')?.disabled).toBe(true)
    const fresh = Array.from(host.querySelectorAll('label')).find(l=>l.textContent?.includes('新しいチャット'))!
    await act(async () => fresh.querySelector('input')!.click())
    await act(async () => host.querySelector<HTMLButtonElement>('button.button-primary')!.click())
    expect(invoke).toHaveBeenLastCalledWith('gui_openbot',expect.objectContaining({args:expect.objectContaining({
      action:'save',draft:{...draft,endpoint:'openbot-hub://local',organization:'fresh',agents:[{...draft.agents[0],enabled:false}]}
    })}))
  } finally {
    await act(async () => root.unmount())
    host.remove()
    vi.unstubAllGlobals()
  }
})

it('opts into reply-only explicitly and saves a disabled dedicated Bot without credentials', async () => {
  const agent = {bot_id:'A', model:'OCC-4B-Q5_K_M', actor:'a', session:'s', enabled:true, tickets:1, source:'human'}
  const draft = {endpoint:'openbot-hub://local', organization:'fresh', project:'P', thread:'T', agents:[agent]}
  const config = {draft, token_env:'SWARM_OPENBOT_TOKEN', revision:'r1', path:'config.json'}
  const saved = {...draft, organization:'reply-only', agents:[{...agent, enabled:false}]}
  vi.mocked(invoke).mockReset().mockResolvedValueOnce(config).mockResolvedValueOnce({...config,draft:saved})
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true)
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  try {
    await act(async () => root.render(<OpenBotPanel active ja account="admin" />))
    const lite = () => Array.from(host.querySelectorAll('label')).find(l=>l.textContent?.includes('軽量返信'))!.querySelector('input')!
    expect(lite().checked).toBe(false)
    await act(async () => lite().click())
    expect(host.textContent).toContain('推奨 · OCC-4B-Q5_K_M')
    expect(host.textContent).toContain('127.0.0.1:18086/v1')
    await act(async () => host.querySelector<HTMLButtonElement>('button.button-primary')!.click())
    expect(invoke).toHaveBeenLastCalledWith('gui_openbot',expect.objectContaining({args:expect.objectContaining({action:'save',draft:saved})}))
    expect(lite().checked).toBe(true)
  } finally {
    await act(async () => root.unmount())
    host.remove()
    vi.unstubAllGlobals()
  }
})
