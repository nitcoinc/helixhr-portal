import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
// frappe-ui's FormControl declares `description` as a prop, so on a checkbox
// it is swallowed and never rendered; and a native checkbox already carries
// its state, so `aria-checked` on it only repeats `checked`. Both build clean
// and fail silently, so the source is checked here.

const SRC = path.resolve(import.meta.dirname, '..')

function vueFiles(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) return vueFiles(full)
    return entry.name.endsWith('.vue') ? [full] : []
  })
}

// An opening tag, quoted attribute values (which may hold `>`) included.
const TAG = (name) => new RegExp(`<${name}\\b(?:[^>"']|"[^"]*"|'[^']*')*>`, 'g')
const hasAttr = (tag, attr) => new RegExp(`\\s:?${attr}(?=[\\s=>/])`).test(tag)

/** Rule breaks in one component's template, as readable strings. */
function formControlViolations(source) {
  const found = []
  for (const tag of source.match(TAG('FormControl')) || []) {
    if (/\stype="checkbox"/.test(tag) && hasAttr(tag, 'description')) {
      found.push('FormControl type="checkbox" with description: it never renders; use a label and a linked <p>')
    }
  }
  for (const tag of source.match(TAG('input')) || []) {
    if (/\stype="checkbox"/.test(tag) && hasAttr(tag, 'aria-checked')) {
      found.push('checkbox with aria-checked: `checked` already says it')
    }
  }
  return found
}

describe('form control source guard', () => {
  it('catches a checkbox FormControl with a description', () => {
    const fixture = `<FormControl
      v-model="x"
      type="checkbox"
      label="Carry forward"
      description="Unused days roll."
    />`
    expect(formControlViolations(fixture)).toHaveLength(1)
  })

  it('catches aria-checked on a native checkbox', () => {
    const fixture = `<input v-model="x" type="checkbox" switch :aria-checked="x ? 'true' : 'false'">`
    expect(formControlViolations(fixture)).toHaveLength(1)
  })

  it('passes a described number field and a plain checkbox FormControl', () => {
    const fixture = [
      '<FormControl v-model="n" type="number" label="Days" description="0 = none." />',
      '<FormControl v-model="on" type="checkbox" label="Active" />',
      '<input v-model="y" type="checkbox" :aria-describedby="id">',
    ].join('\n')
    expect(formControlViolations(fixture)).toEqual([])
  })

  it('finds none in the app', () => {
    const findings = vueFiles(SRC).flatMap((file) =>
      formControlViolations(fs.readFileSync(file, 'utf8')).map(
        (problem) => `${path.relative(SRC, file)}: ${problem}`,
      ),
    )
    expect(findings).toEqual([])
  })
})
