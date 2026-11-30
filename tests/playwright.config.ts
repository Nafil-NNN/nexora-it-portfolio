import { defineConfig, devices } from '@playwright/test'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import process from 'node:process'

// The audit folder comes from the launcher (run.mjs). Without a valid one nothing starts, so
// no run can fall back to the project's own audit log.
function auditDirectory(): string {
  const refuse = (why: string): never => {
    throw new Error(`Refusing to start: ${why}. Run the tests with "npm run test:e2e".`)
  }
  const value = process.env.E2E_AUDIT_DIR
  if (!value || !path.isAbsolute(value)) return refuse('E2E_AUDIT_DIR is not an absolute path')
  const root = path.dirname(value)
  if (path.basename(value) !== 'audit' || !/^nexora-test-run-e2e-\w{6,8}$/.test(path.basename(root))) {
    return refuse('E2E_AUDIT_DIR is not a run folder of the launcher')
  }
  if (!fs.existsSync(root)) return refuse('the run folder does not exist')
  const info = fs.lstatSync(root)
  if (!info.isDirectory() || info.isSymbolicLink()) return refuse('the run folder is a link')
  if (fs.realpathSync.native(path.dirname(root)) !== fs.realpathSync.native(os.tmpdir())) {
    return refuse('the run folder is not in the temporary directory')
  }
  // What is already inside must be exactly what a run creates, as real folders and files.
  // Playwright empties its output folder, so a link there must never be accepted.
  for (const name of fs.readdirSync(root)) {
    const child = fs.lstatSync(path.join(root, name))
    if (name !== 'audit' && name !== 'results') return refuse('the run folder holds something else')
    if (child.isSymbolicLink() || !child.isDirectory()) {
      return refuse(`"${name}" in the run folder is a link or not a folder`)
    }
  }
  if (fs.readdirSync(root).includes('audit')) {
    const inside = path.join(fs.realpathSync.native(root), 'audit')
    if (fs.realpathSync.native(value) !== inside) return refuse('the audit folder is elsewhere')
    for (const name of fs.readdirSync(value)) {
      const file = fs.lstatSync(path.join(value, name))
      if (!/^audit-\d{4}-\d{2}-\d{2}\.jsonl$/.test(name) || !file.isFile() || file.nlink > 1) {
        return refuse('the audit folder holds something other than audit files')
      }
    }
  }
  return value
}

const auditDir = auditDirectory()

// Set by backend/scripts/run_e2e.py, which prepares and seeds nexora_e2e first.
const withData = process.env.E2E_DATA === '1'

function dataDatabase(): string {
  const url = process.env.E2E_API_DATABASE_URL
  if (!url) throw new Error('Refusing to start: run the data tests with scripts/run_e2e.py')
  return url
}

// Child servers do not need the test accounts' passwords or, for the web server, the database.
const withoutSecrets = {
  E2E_API_DATABASE_URL: '',
  E2E_ADMIN_PASSWORD: '',
  E2E_DEMO_PASSWORD: '',
}

// The API runs from the backend virtual environment, which must exist first.
const python = process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python'

export default defineConfig({
  testDir: './e2e',
  // ui/ replaces the API with stubs and needs no data; data/ needs the seeded database.
  testIgnore: withData ? ['ui/**'] : ['data/**'],
  workers: 1,
  retries: 0,
  reporter: 'list',
  // Inside the run folder, so anything a failure writes is removed with it.
  outputDir: path.join(path.dirname(auditDir), 'results'),
  use: {
    baseURL: 'http://localhost:5173',
    // These can record what was typed or sent, so they stay off.
    trace: 'off',
    video: 'off',
    screenshot: 'off',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  // Playwright starts both servers and stops them afterwards. It refuses to reuse
  // a server that is already running, so a stale one cannot make a test pass.
  webServer: [
    {
      command: `${python} -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-proxy-headers`,
      cwd: '../backend',
      env: {
        ...withoutSecrets,
        APP_ENV: 'test',
        // Without data: synthetic settings, no password, nothing connects to a database.
        DATABASE_URL: withData
          ? dataDatabase()
          : 'postgresql+psycopg://nexora_test_app@localhost:5432/nexora_e2e',
        ALLOWED_ORIGIN: 'http://localhost:5173',
        AUDIT_LOG_DIR: auditDir,
        // Browser journeys sign in often. Overrides are accepted only when APP_ENV is test.
        ...(withData
          ? {
              RATE_LIMIT_LOGIN_PER_IP: '1000',
              RATE_LIMIT_LOGIN_GLOBAL: '1000',
              RATE_LIMIT_PASSWORD_CHANGE: '1000',
              RATE_LIMIT_TICKETS_SHORT: '1000',
              RATE_LIMIT_TICKETS_DAILY: '1000',
            }
          : {}),
      },
      url: 'http://127.0.0.1:8000/api/v1/health',
      reuseExistingServer: false,
    },
    {
      command: 'npm run dev',
      cwd: '../frontend',
      env: withoutSecrets,
      url: 'http://localhost:5173',
      reuseExistingServer: false,
    },
  ],
})
