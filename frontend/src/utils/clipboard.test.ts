import { afterEach, describe, expect, it, vi } from 'vitest'

import { copyText } from './clipboard'

describe('copyText', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('uses the Clipboard API when it is available', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })

    await copyText('install command')

    expect(writeText).toHaveBeenCalledWith('install command')
  })

  it('falls back to document copy when the Clipboard API is unavailable or denied', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('not allowed'))
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    const execCommand = vi.fn(() => true)
    Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand })

    await copyText('install command')

    expect(execCommand).toHaveBeenCalledWith('copy')
  })

  it('reports an empty value or a browser-blocked fallback', async () => {
    await expect(copyText('')).rejects.toThrow('nothing to copy')

    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined })
    Object.defineProperty(document, 'execCommand', { configurable: true, value: () => false })
    await expect(copyText('install command')).rejects.toThrow('blocked')
  })
})
