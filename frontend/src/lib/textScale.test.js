import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'

// A font size in px ignores the browser's and the OS's text size, so a person
// who has asked for larger text gets none. frappe-ui sets every size in px;
// tailwind.config.cjs restates them in rem, and nothing in src/ may go back.

const require = createRequire(import.meta.url)
const SRC = path.resolve(import.meta.dirname, '..')
const loadConfig = require('tailwindcss/loadConfig')
const resolveConfig = require('tailwindcss/resolveConfig')
const theme = resolveConfig(loadConfig(path.resolve(SRC, '..', 'tailwind.config.cjs'))).theme

function sourceFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(full)
    return /\.(vue|css|js)$/.test(entry.name) && !entry.name.endsWith('.test.js') ? [full] : []
  })
}

describe('text follows the user text size', () => {
  it('every named font size is in rem', () => {
    const px = Object.entries(theme.fontSize)
      .filter(([, value]) => String(Array.isArray(value) ? value[0] : value).endsWith('px'))
      .map(([name]) => name)
    expect(px).toEqual([])
  })

  it('keeps frappe-ui sizes at the default 16px root', () => {
    const size = (name) => parseFloat(theme.fontSize[name][0]) * 16
    expect(['xs', 'sm', 'base', 'lg', 'xl', '2xl', '3xl'].map(size)).toEqual([12, 13, 14, 16, 18, 20, 24])
  })

  it('no source file sets a bare px font size', () => {
    const offenders = []
    for (const file of sourceFiles(SRC)) {
      const text = fs.readFileSync(file, 'utf8')
      for (const pattern of [/text-\[\d+(\.\d+)?px\]/, /font-size:\s*\d+(\.\d+)?px/]) {
        if (pattern.test(text)) offenders.push(`${path.relative(SRC, file)} ${pattern}`)
      }
    }
    expect(offenders).toEqual([])
  })
})
