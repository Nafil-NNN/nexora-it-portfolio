import { defineConfig } from 'vitest/config'

// Pure logic only, in Node: no DOM. Components and pages are checked in the browser (tests/).
export default defineConfig({
  test: {
    include: ['src/**/*.test.ts'],
    environment: 'node',
  },
})
