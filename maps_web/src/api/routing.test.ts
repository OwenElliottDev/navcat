import { beforeEach, describe, expect, it, vi } from 'vitest'
import { http } from './http'
import { getRoute } from './routing'

vi.mock('./http', () => ({ http: { post: vi.fn() } }))
const post = vi.mocked(http.post)

const FROM = { lng: 144.96, lat: -37.81 }
const TO = { lng: 144.97, lat: -37.8 }

beforeEach(() => {
  post.mockReset()
  post.mockResolvedValue({ data: { distance: 1 } })
})

const body = () => post.mock.calls[0][1] as Record<string, unknown>

describe('getRoute', () => {
  it('asks the backend for a route', async () => {
    expect(await getRoute(FROM, TO, 'foot')).toEqual({ distance: 1 })
    expect(post.mock.calls[0][0]).toBe('/route')
    expect(body()).toEqual({ profile: 'foot', from: FROM, to: TO })
  })

  it('sends the options chosen', async () => {
    await getRoute(FROM, TO, 'car', { avoid: ['tolls', 'motorways'], steepHills: false })
    expect(body()).toEqual({ profile: 'car', from: FROM, to: TO, avoid: ['tolls', 'motorways'] })
    post.mockClear()
    await getRoute(FROM, TO, 'foot', { avoid: [], steepHills: true })
    expect(body()).toEqual({ profile: 'foot', from: FROM, to: TO, steepHills: true })
  })
})
