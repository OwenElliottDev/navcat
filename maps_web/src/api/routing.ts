import type { LngLat, RoutePath } from '../types'
import { http } from './http'

// Street routing: walk, cycle, drive (GraphHopper, through the backend)

export interface RouteOptions {
  /** Ids of /api/capabilities' avoid options for the travel mode */
  avoid: string[]
  steepHills: boolean
}

export async function getRoute(
  from: LngLat,
  to: LngLat,
  profile: string,
  { avoid, steepHills }: RouteOptions = { avoid: [], steepHills: false },
  signal?: AbortSignal,
): Promise<RoutePath> {
  const { data } = await http.post<RoutePath>(
    '/route',
    { profile, from, to, ...(avoid.length && { avoid }), ...(steepHills && { steepHills }) },
    { signal },
  )
  return data
}
