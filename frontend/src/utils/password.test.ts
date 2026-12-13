import { describe, expect, it } from 'vitest'

import { passwordPolicyIssues, passwordPolicyMessage } from './password'

describe('password policy', () => {
  it('accepts uppercase, number and special characters including quotes', () => {
    expect(passwordPolicyIssues("Valid123'")).toEqual([])
    expect(passwordPolicyIssues('Valid123"')).toEqual([])
    expect(passwordPolicyMessage('Valid123!')).toBeNull()
  })

  it('reports every missing requirement', () => {
    expect(passwordPolicyMessage('lower')).toMatch(
      /at least 8 characters, an uppercase letter, a number, a special character/,
    )
  })
})
