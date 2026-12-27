// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { expect, it, vi } from 'vitest'
import StorageLimitsPanel from './StorageLimitsPanel'
import { guiStorageLimits } from './bridge'
vi.mock('./bridge', () => ({ guiStorageLimits: vi.fn() }))
it('shows current use, prevents shrinking below it and saves independent unlimited settings', async () => {
  const host = document.createElement('div')
  const root = createRoot(host)
  const value = { credential_mib: 256, report_count: 200, used_slots: 17, revision: 1 }
  vi.mocked(guiStorageLimits).mockResolvedValueOnce(value).mockResolvedValueOnce({ ...value, credential_mib: null, revision: 2 })
  await act(async () => root.render(<StorageLimitsPanel accountId="admin" language="en" disabled={false} onBusyChange={() => {}} />))
  const save = host.querySelector('button')!
  const input = host.querySelector('input')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, '1')
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
  expect(save.disabled).toBe(true)
  expect(host.textContent).toContain('at least 2 MiB')
  await act(async () => host.querySelector<HTMLInputElement>('input[type=checkbox]')!.click())
  expect(save.disabled).toBe(false)
  await act(async () => save.click())
  expect(guiStorageLimits).toHaveBeenLastCalledWith('admin', { credential_mib: null, report_count: 200, revision: 1 })
  expect(save.disabled).toBe(true)
  await act(async () => root.unmount())
})
