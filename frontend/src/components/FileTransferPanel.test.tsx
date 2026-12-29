import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as api from '../services/api'
import FileTransferPanel from './FileTransferPanel'

vi.mock('../services/api')

describe('FileTransferPanel', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(api.openFileSession).mockResolvedValue({
      session_id: 's1', protocol: 'sftp', connected: true, root: '/',
    })
    vi.mocked(api.listSessionFiles).mockResolvedValue({
      session_id: 's1', path: '/', entries: [
        { name: 'logs', path: '/logs', kind: 'directory', size_bytes: null, modified_at: null },
        { name: 'fw.bin', path: '/fw.bin', kind: 'file', size_bytes: 4, modified_at: null },
      ], truncated: false,
    })
    vi.mocked(api.closeFileSession).mockResolvedValue({ connected: false })
  })
  afterEach(cleanup)

  async function connect() {
    render(<FileTransferPanel sessionId="s1" protocol="sftp" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'lab' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    await screen.findByText('fw.bin')
  }

  it('connects once, clears one-time secrets and never shows target endpoint details', async () => {
    await connect()
    expect(api.openFileSession).toHaveBeenCalledWith('s1', {
      username: 'lab',
      password: 'secret',
    })
    expect(screen.queryByLabelText('Password')).toBeNull()
    expect(document.body.textContent).not.toContain('192.168.')
  })

  it('navigates directories and runs reserve-put-poll upload flow', async () => {
    vi.mocked(api.listSessionFiles)
      .mockResolvedValueOnce({
        session_id: 's1', path: '/', entries: [
          { name: 'logs', path: '/logs', kind: 'directory', size_bytes: null, modified_at: null },
          { name: 'fw.bin', path: '/fw.bin', kind: 'file', size_bytes: 4, modified_at: null },
        ], truncated: false,
      })
      .mockResolvedValue({
        session_id: 's1', path: '/logs', entries: [], truncated: false,
      })
    vi.mocked(api.sha256File).mockResolvedValue('a'.repeat(64))
    vi.mocked(api.reserveFileUpload).mockResolvedValue({
      transfer_id: 't1', direction: 'upload', path: '/logs/new.bin', name: 'new.bin',
      size_bytes: 3, sha256: 'a'.repeat(64), status: 'pending', created_at: '', completed_at: null,
    })
    vi.mocked(api.uploadFileContent).mockResolvedValue({
      transfer_id: 't1', direction: 'upload', path: '/logs/new.bin', name: 'new.bin',
      size_bytes: 3, sha256: 'a'.repeat(64), status: 'pending', created_at: '', completed_at: null,
    })
    vi.mocked(api.getFileTransfer).mockResolvedValue({
      transfer_id: 't1', direction: 'upload', path: '/logs/new.bin', name: 'new.bin',
      size_bytes: 3, sha256: 'a'.repeat(64), status: 'completed', created_at: '', completed_at: '',
    })
    await connect()
    fireEvent.click(screen.getByRole('button', { name: 'logs/' }))
    await waitFor(() => expect(api.listSessionFiles).toHaveBeenLastCalledWith('s1', '/logs'))
    const file = new File(['new'], 'new.bin')
    fireEvent.change(screen.getByLabelText('Upload file'), { target: { files: [file] } })
    await waitFor(() => expect(api.reserveFileUpload).toHaveBeenCalledWith(
      's1', '/logs/new.bin', 3, 'a'.repeat(64),
    ))
    expect(api.uploadFileContent).toHaveBeenCalledWith('s1', 't1', file)
    await screen.findByText('Uploaded new.bin')
  })

  it('downloads a Blob only after transfer is ready and closes on unmount', async () => {
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:test')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => undefined)
    vi.mocked(api.reserveFileDownload).mockResolvedValue({
      transfer_id: 'd1', direction: 'download', path: '/fw.bin', name: 'fw.bin',
      size_bytes: 4, sha256: 'b'.repeat(64), status: 'ready', created_at: '', completed_at: null,
    })
    vi.mocked(api.getFileTransfer).mockResolvedValue({
      transfer_id: 'd1', direction: 'download', path: '/fw.bin', name: 'fw.bin',
      size_bytes: 4, sha256: 'b'.repeat(64), status: 'ready', created_at: '', completed_at: null,
    })
    vi.mocked(api.getFileTransferContent).mockResolvedValue(new Blob(['data']))
    const view = render(<FileTransferPanel sessionId="s1" protocol="sftp" />)
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'lab' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Download' }))
    await waitFor(() => expect(api.getFileTransferContent).toHaveBeenCalledWith('s1', 'd1'))
    view.unmount()
    expect(api.closeFileSession).toHaveBeenCalledWith('s1')
  })
})
