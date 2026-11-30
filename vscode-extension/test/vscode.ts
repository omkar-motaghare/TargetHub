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
  output: [] as string[],
  information: [] as string[],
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
}

export const window = {
  async showQuickPick<T>(items: T[]): Promise<T | undefined> {
    return (take(state.picks) as T | undefined) ?? items[0]
  },
  async showInputBox(): Promise<string | undefined> {
    return take(state.inputs)
  },
  async showOpenDialog(): Promise<undefined> {
    return undefined
  },
  async showInformationMessage(message: string): Promise<undefined> {
    state.information.push(message)
    return undefined
  },
  async showErrorMessage(): Promise<undefined> {
    return undefined
  },
  async showWarningMessage(): Promise<undefined> {
    return undefined
  },
  async withProgress<T>(_options: unknown, task: () => Promise<T>): Promise<T> {
    return task()
  },
  createTerminal: () => ({ show() {} }),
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
export const __reset = () => {
  state.commands.clear()
  state.subscriptions.length = 0
  state.picks.length = 0
  state.inputs.length = 0
  state.output.length = 0
  state.information.length = 0
}
