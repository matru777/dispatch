import { spawn } from 'node:child_process'
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'

export default async function setup() {
  const root = resolve('..')
  mkdirSync('.demo', { recursive: true })
  for (const file of ['stop', 'accounts.json']) rmSync(resolve('.demo', file), { force: true })
  const python = process.env.DISPATCH_TEST_PYTHON || resolve(root, '.venv', 'Scripts', 'python.exe')
  const logPath = resolve('.demo', 'backend.log')
  const log = openSync(logPath, 'w')
  const child = spawn(python, ['frontend/e2e/backend.py'], { cwd: root, windowsHide: true, stdio: ['ignore', log, log] })
  closeSync(log)
  let spawnError: Error | undefined
  child.on('error', error => { spawnError = error })
  async function stop() {
    writeFileSync(resolve('.demo', 'stop'), '')
    for (let attempt = 0; attempt < 80 && child.exitCode === null && !spawnError; attempt++) await delay(250)
    if (child.exitCode === null && !spawnError) {
      child.kill()
      throw new Error('Disposable backend did not stop. Check frontend/.demo/backend.log.')
    }
    if (child.exitCode !== 0 && !spawnError) {
      throw new Error(readFileSync(logPath, 'utf8'))
    }
  }
  try {
    for (let attempt = 0; attempt < 100 && !existsSync('.demo/accounts.json'); attempt++) {
      if (spawnError) throw spawnError
      if (child.exitCode !== null) throw new Error(readFileSync(logPath, 'utf8'))
      await delay(250)
    }
    if (!existsSync('.demo/accounts.json')) throw new Error('Disposable backend did not start.')
  } catch (error) {
    await stop()
    throw error
  }
  return stop
}
