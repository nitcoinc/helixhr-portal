import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('frappe-ui', () => ({ frappeRequest: vi.fn() }))

import { frappeRequest } from 'frappe-ui'
import { apiRequest } from './api'
import { PALETTE_RECENTS_PREFIX } from './viewerStorage'

describe('a login-required response', () => {
  const data = new Map([
    [`${PALETTE_RECENTS_PREFIX}a@x`, '[{"type":"person","label":"Ann"}]'],
    ['frappe.something', 'kept'],
  ])
  const storage = {
    get length() {
      return data.size
    },
    key: (index) => [...data.keys()][index] ?? null,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => data.set(key, String(value)),
    removeItem: (key) => data.delete(key),
  }
  const location = { pathname: '/helixhr/leave', search: '', href: '' }
  let keysAtRedirect

  beforeEach(() => {
    vi.stubGlobal('localStorage', storage)
    vi.stubGlobal('window', {
      location: {
        ...location,
        set href(value) {
          keysAtRedirect = [...data.keys()]
          location.href = value
        },
      },
    })
  })

  it("empties this account's recents from storage before it redirects", async () => {
    frappeRequest.mockRejectedValue({ exc_type: 'AuthenticationError', messages: [] })

    await expect(apiRequest({ url: 'helixhr.api.get_bootstrap' })).rejects.toBeTruthy()

    expect(keysAtRedirect).toEqual(['frappe.something'])
    expect(location.href).toBe('/login?redirect-to=%2Fhelixhr%2Fleave')
  })
})
