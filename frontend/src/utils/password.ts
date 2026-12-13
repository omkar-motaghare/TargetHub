export const PASSWORD_POLICY =
  'Use at least 8 characters with an uppercase letter, a number and a special character.'

export function passwordPolicyIssues(password: string): string[] {
  const issues: string[] = []
  if (password.length < 8) issues.push('at least 8 characters')
  if (!/\p{Lu}/u.test(password)) issues.push('an uppercase letter')
  if (!/\p{N}/u.test(password)) issues.push('a number')
  if (!/[^\p{L}\p{N}\s]/u.test(password)) issues.push('a special character')
  return issues
}

export function passwordPolicyMessage(password: string): string | null {
  const issues = passwordPolicyIssues(password)
  return issues.length ? `Password needs ${issues.join(', ')}.` : null
}
