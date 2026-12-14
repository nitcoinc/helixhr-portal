import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

// Vite 8's default build target is chrome111, firefox114, safari16.4 and
// ios16.4 (docs/architecture.md, Frontend). It lowers syntax only and
// polyfills no runtime API, so an API newer than that floor ships as written
// and throws on an iOS 16 phone. These four need Safari 17.4 or later; the
// ones above the floor that are fine (toSorted, findLast, .at()) are not here.
const ABOVE_THE_FLOOR = [
  /\bPromise\.withResolvers\b/,
  /\bObject\.groupBy\b/,
  /\bMap\.groupBy\b/,
  /\bArray\.fromAsync\b/,
]

const SRC = path.resolve(import.meta.dirname, '..')
const SELF = path.basename(import.meta.filename)

function sourceFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) return sourceFiles(full)
    return /\.(vue|js)$/.test(entry.name) && entry.name !== SELF ? [full] : []
  })
}

describe('browser floor', () => {
  it('keeps APIs newer than iOS 16.4 out of src/', () => {
    const offenders = sourceFiles(SRC).flatMap((file) => {
      const text = fs.readFileSync(file, 'utf8')
      return ABOVE_THE_FLOOR.filter((api) => api.test(text)).map(
        (api) => `${path.relative(SRC, file)}: ${api.source.replace(/\\b|\\/g, '')}`,
      )
    })
    expect(
      offenders,
      'these need iOS 17.4; write the loop by hand or raise the floor in docs/architecture.md',
    ).toEqual([])
  })
})
