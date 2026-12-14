import { describe, expect, it } from 'vitest'
import { serialReload } from './serialReload'

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('serialReload', () => {
  it('runs once when nothing is in flight', async () => {
    let runs = 0
    const reload = serialReload(async () => {
      runs += 1
    })
    await reload()
    expect(runs).toBe(1)
  })

  it('never has two runs at once, and re-runs once with the latest params', async () => {
    let params = 'a'
    let active = 0
    let overlapped = false
    const seen = []
    const gates = []
    const reload = serialReload(() => {
      active += 1
      if (active > 1) overlapped = true
      seen.push(params)
      const gate = deferred()
      gates.push(gate)
      return gate.promise.finally(() => {
        active -= 1
      })
    })

    const first = reload()
    await Promise.resolve()
    params = 'b'
    reload()
    params = 'c'
    const last = reload()
    // The calls made during the run share its promise.
    expect(last).toBe(first)
    expect(seen).toEqual(['a'])

    gates[0].resolve()
    await new Promise((resolve) => setTimeout(resolve))
    expect(seen).toEqual(['a', 'c'])
    gates[1].resolve()
    await first
    expect(seen).toEqual(['a', 'c'])
    expect(overlapped).toBe(false)
  })

  it('swallows a failed run and still serves the queued call', async () => {
    const outcomes = [new Error('boom'), 'ok']
    const seen = []
    const gates = []
    const reload = serialReload(() => {
      const gate = deferred()
      gates.push(gate)
      return gate.promise.then((value) => {
        seen.push(value)
      })
    })
    const done = reload()
    await Promise.resolve()
    reload()
    gates[0].reject(outcomes[0])
    await new Promise((resolve) => setTimeout(resolve))
    gates[1].resolve(outcomes[1])
    await expect(done).resolves.toBeUndefined()
    expect(seen).toEqual(['ok'])
  })

  it('starts afresh after it has settled', async () => {
    let runs = 0
    const reload = serialReload(async () => {
      runs += 1
    })
    await reload()
    await reload()
    expect(runs).toBe(2)
  })
})
