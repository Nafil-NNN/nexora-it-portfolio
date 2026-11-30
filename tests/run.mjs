// Runs Playwright with its own temporary audit folder, and removes it afterwards.
//
// The API started by the browser tests must never write to the project's audit log. Each run
// has one folder in the system temporary directory. It is handed to the Playwright
// configuration and removed only after both servers have stopped, whether the tests passed or
// not. The folder is created here, or by scripts/run_e2e.py, which then passes its exact path
// in E2E_RUN_ROOT. A launcher that is killed outright leaves its folder behind.

import { spawn } from 'node:child_process'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const PREFIX = 'nexora-test-run-e2e-'
const PORTS = [8000, 5173]
const testsDir = path.dirname(fileURLToPath(import.meta.url))
const appAuditDir = path.join(testsDir, '..', 'backend', 'logs', 'audit')

function listening(port, host) {
  return new Promise((resolve) => {
    const socket = net.connect({ port, host })
    const done = (value) => {
      socket.destroy()
      resolve(value)
    }
    socket.setTimeout(1000, () => done(false))
    socket.once('connect', () => done(true))
    socket.once('error', () => done(false))
  })
}

async function busyPorts() {
  const busy = []
  for (const port of PORTS) {
    if ((await listening(port, '127.0.0.1')) || (await listening(port, '::1'))) busy.push(port)
  }
  return busy
}

async function waitForFreePorts(milliseconds) {
  const deadline = Date.now() + milliseconds
  let busy = await busyPorts()
  while (busy.length && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 200))
    busy = await busyPorts()
  }
  return busy
}

// Name, size and time of every file in the application's own audit folder.
function snapshot(directory) {
  if (!fs.existsSync(directory)) return ''
  return fs
    .readdirSync(directory)
    .sort()
    .map((name) => {
      const info = fs.lstatSync(path.join(directory, name))
      return `${name}:${info.size}:${info.mtimeMs}`
    })
    .join('|')
}

// A folder with a run folder's name, directly in the temporary directory, and not a link.
function isRunFolder(root) {
  if (!path.isAbsolute(root) || !/^nexora-test-run-e2e-\w{6,8}$/.test(path.basename(root))) {
    return false
  }
  if (!fs.existsSync(root)) return false
  const info = fs.lstatSync(root)
  return (
    info.isDirectory() &&
    !info.isSymbolicLink() &&
    fs.realpathSync.native(path.dirname(root)) === fs.realpathSync.native(os.tmpdir())
  )
}

// Removes the run folder and nothing else. Links and junctions inside it are not followed.
function removeRunFolder(root) {
  if (!isRunFolder(root)) throw new Error(`refusing to remove an unexpected folder: ${path.basename(root)}`)
  fs.rmSync(root, { recursive: true, maxRetries: 5, retryDelay: 200 })
}

async function main() {
  const busy = await busyPorts()
  if (busy.length) {
    console.error(`Port(s) ${busy.join(', ')} in use. Stop the running servers first.`)
    return 1
  }
  const cli = createRequire(import.meta.url).resolve('@playwright/test/cli')
  const given = process.env.E2E_RUN_ROOT
  if (given !== undefined && !(isRunFolder(given) && fs.readdirSync(given).length === 0)) {
    console.error('E2E_RUN_ROOT is not an empty run folder. Nothing was started or removed.')
    return 1
  }
  const before = snapshot(appAuditDir)
  const root = given ?? fs.mkdtempSync(path.join(os.tmpdir(), PREFIX))
  let code = 1
  try {
    // Ctrl+C reaches Playwright too; this process stays to clean up after it.
    process.on('SIGINT', () => {})
    process.on('SIGBREAK', () => {})
    code = await new Promise((resolve, reject) => {
      const env = { ...process.env, E2E_AUDIT_DIR: path.join(root, 'audit') }
      delete env.E2E_RUN_ROOT
      const child = spawn(process.execPath, [cli, 'test', ...process.argv.slice(2)], {
        cwd: testsDir,
        env,
        stdio: 'inherit',
      })
      child.once('error', reject)
      child.once('exit', (status) => resolve(status ?? 1))
    })
  } finally {
    const stillBusy = await waitForFreePorts(15_000)
    if (stillBusy.length) {
      // A server may still be writing: leave the folder and fail.
      console.error(`Port(s) ${stillBusy.join(', ')} still in use. Left behind: ${root}`)
      code = 1
    } else {
      removeRunFolder(root)
    }
  }
  if (snapshot(appAuditDir) !== before) {
    console.error('The application audit folder changed during the run.')
    code = 1
  }
  return code
}

process.exitCode = await main()
