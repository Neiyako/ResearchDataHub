import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, api } from './api'

afterEach(() => {
  vi.unstubAllGlobals()
})

function stubFetch(body: string, status = 200): void {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response(body, { status, headers: { 'content-type': 'application/json' } }))
  )
}

describe('api client', () => {
  it('returns parsed JSON on success', async () => {
    stubFetch(JSON.stringify({ ok: true }))
    await expect(api.health()).resolves.toEqual({ ok: true })
  })

  it('turns the backend error envelope into ApiError', async () => {
    stubFetch(
      JSON.stringify({ error: { code: 'invalid_arguments', message: 'bad input', detail: { field: 'x' } } }),
      400
    )
    await expect(api.health()).rejects.toMatchObject({
      name: 'Error',
      code: 'invalid_arguments',
      message: 'bad input'
    })
  })

  it('keeps the HTTP status when the body is not JSON', async () => {
    stubFetch('<html>bad gateway</html>', 502)
    const error = await api.health().catch((reason: unknown) => reason)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ code: 'http_502' })
  })
})
