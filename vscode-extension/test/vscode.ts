type Listener<T> = (value: T) => unknown

export class EventEmitter<T> {
  private listeners = new Set<Listener<T>>()
  event = (listener: Listener<T>) => {
    this.listeners.add(listener)
    return { dispose: () => this.listeners.delete(listener) }
  }
  fire(value: T): void {
    for (const listener of this.listeners) listener(value)
  }
  dispose(): void {
    this.listeners.clear()
  }
}

export const state = {
  commands: new Map<string, () => Promise<void>>(),
  subscriptions: [] as Array<{ dispose(): void }>,
  picks: [] as unknown[],
  inputs: [] as Array<string | undefined>,
  opens: [] as Array<Array<{ fsPath: string }>>,
  saves: [] as Array<{ fsPath: string }>,
  warnings: [] as string[],
  errors: [] as string[],
  output: [] as string[],
  information: [] as string[],
  debugStartResult: true,
  debugStarts: [] as Array<{ folder: unknown; config: unknown }>,
  debugTerminateListeners: [] as Array<(session: { name: string }) => void>,
  createdTerminals: [] as unknown[],
}

function take<T>(items: T[]): T | undefined {
  return items.shift()
}

export const commands = {
  registerCommand(command: string, handler: () => Promise<void>) {
    state.commands.set(command, handler)
    return { dispose: () => state.commands.delete(command) }
  },
}

export const workspace = {
  getConfiguration: () => ({ get: (_key: string, fallback: string) => fallback }),
  workspaceFolders: [{ name: 'workspace', uri: { fsPath: '/workspace' } }],
}

export const extensions = {
  getExtension: (_id: string) => ({}),
}

export const window = {
  async showQuickPick<T>(items: T[]): Promise<T | undefined> {
    return (take(state.picks) as T | undefined) ?? items[0]
  },
  async showInputBox(): Promise<string | undefined> {
    return take(state.inputs)
  },
  async showOpenDialog(): Promise<undefined> {
    return (take(state.opens) as unknown as undefined) ?? undefined
  },
  async showSaveDialog(): Promise<{ fsPath: string } | undefined> {
    return take(state.saves)
  },
  async showInformationMessage(message: string): Promise<undefined> {
    state.information.push(message)
    return undefined
  },
  async showErrorMessage(): Promise<undefined> {
    state.errors.push('error')
    return undefined
  },
  async showWarningMessage(message: string): Promise<undefined> {
    state.warnings.push(message)
    return undefined
  },
  async withProgress<T>(_options: unknown, task: () => Promise<T>): Promise<T> {
    return task()
  },
  createTerminal: (options?: unknown) => {
    state.createdTerminals.push(options)
    return { show() {} }
  },
  createOutputChannel: () => ({
    appendLine(value: string) {
      state.output.push(value)
    },
    show() {},
    dispose() {},
  }),
}

export const env = { machineId: 'machine-123456' }
export const ProgressLocation = { Notification: 15 }
export const debug = {
  onDidTerminateDebugSession(listener: (session: { name: string }) => void) {
    state.debugTerminateListeners.push(listener)
    return {
      dispose: () => {
        state.debugTerminateListeners = state.debugTerminateListeners.filter((item) => item !== listener)
      },
    }
  },
  async startDebugging(folder: unknown, config: unknown): Promise<boolean> {
    state.debugStarts.push({ folder, config })
    return state.debugStartResult
  },
}
export const __reset = () => {
  state.commands.clear()
  state.subscriptions.length = 0
  state.picks.length = 0
  state.inputs.length = 0
  state.opens.length = 0
  state.saves.length = 0
  state.warnings.length = 0
  state.errors.length = 0
  state.output.length = 0
  state.information.length = 0
  state.debugStartResult = true
  state.debugStarts.length = 0
  state.debugTerminateListeners.length = 0
  state.createdTerminals.length = 0
}
