// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import { AiSessionExpiryNotice, AiSessionsPanel, sessionState } from './AiSessionsPanel'
import type { AiSession } from './types'

const now = Date.parse('2026-12-26T00:00:00.000Z')
const session: AiSession = {
  id: 'actor', project_id: 'project', project_name: 'Project', model_name: 'Model',
  display_id: 'display', expires_at: '2026-12-27T00:00:00.000Z',
  session_present: true, last_connected_at: null, declared_model_name: 'Declared model',
}

it('distinguishes expiry boundaries, released sessions and invalid dates', () => {
  expect(sessionState(session, now)).toBe('expiring')
  expect(sessionState(session, now - 1)).toBe('active')
  expect(sessionState(session, now + 86_400_000)).toBe('expired')
  expect(sessionState({ ...session, session_present: false }, now)).toBe('released')
  expect(sessionState({ ...session, expires_at: 'invalid' }, now)).toBe('unknown')
})

it('shows recorded activity and links the expiry notice to the review action', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const host = document.body.appendChild(document.createElement('div'))
  const root = createRoot(host)
  const onOpen = vi.fn()
  const data = { items: [session], server_time: new Date(now).toISOString() }
  try {
    await act(async () => root.render(<>
      <AiSessionExpiryNotice data={data} now={now} language="en" onOpen={onOpen} />
      <AiSessionsPanel data={data} now={now} language="en" failed={false} refresh={() => undefined} />
    </>))
    expect(host.textContent).toContain('Expires within 24 hours')
    expect(host.textContent).toContain('Last connectionUnknown')
    const button = host.querySelector<HTMLButtonElement>('aside button')!
    await act(async () => button.click())
    expect(onOpen).toHaveBeenCalledWith(button)
  } finally {
    await act(async () => root.unmount())
    host.remove()
    vi.unstubAllGlobals()
  }
})
