import { apiErrorCode, apiErrorMessage } from '../api/http'
import { getRoute, type RouteOptions } from '../api/routing'
import type { LngLat, RoutePath } from '../types'
import { isUnreachable, useFetch, type FetchState } from './useFetch'

export type RouteState = FetchState<RoutePath>

// The backend's codes for why there's no route
const NO_ROUTE_MESSAGES: Record<string, string> = {
  point_not_found:
    "One of the points isn't near a road this travel mode can use. Move the pin closer to a road.",
  outside_area: 'One of the points is outside the area routing covers.',
  too_far: 'These places are too far apart for a route with these options.',
  no_route: 'No route connects these places for this travel mode.',
}

function errorMessage(err: unknown): string {
  if (isUnreachable(err))
    return "Routing isn't responding. Check that the GraphHopper container is running."

  return NO_ROUTE_MESSAGES[apiErrorCode(err) ?? ''] ?? apiErrorMessage(err, 'Routing failed.')
}

/**
 * A walking, cycling or driving route between two points (null ends skip the request), steered by
 * the options (things to avoid, steep hills) if there are any.
 */
export function useRoute(
  from: LngLat | null,
  to: LngLat | null,
  profile: string,
  options: RouteOptions,
): RouteState {
  const key = from && to ? JSON.stringify([profile, from, to, options]) : null
  return useFetch(key, (signal) => getRoute(from!, to!, profile, options, signal), errorMessage)
}
