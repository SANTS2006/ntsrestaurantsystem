import { describe, expect, it } from 'vitest'
import { tenantBase } from '../lib/config'

describe('the administration secret address', () => {
  it('keeps the exact case of the 32-character secret (it is case-sensitive on the server)', () => {
    expect(tenantBase('/a8Kp92LmQx7Nw4BcT5Yz1Rj6Hd3Fs9Vb/login', 'localhost')).toBe('/a8Kp92LmQx7Nw4BcT5Yz1Rj6Hd3Fs9Vb')
  })
  it('still lowercases a restaurant slug', () => {
    expect(tenantBase('/Alpha/menu', 'localhost')).toBe('/alpha')
  })
})
