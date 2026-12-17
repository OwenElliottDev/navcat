import type { Itinerary, LngLat, TransitLeg, TripTime } from '../types'
import { decodePolyline } from '../utils/geo'
import { http } from './http'

// Public transport journeys: the backend asks OpenTripPlanner and passes on its planConnection

/** OTP couldn't plan a journey; `code` says why (e.g. NO_TRANSIT_CONNECTION). */
export class TransitPlanError extends Error {
  code: string

  constructor(code: string) {
    super(`No journey found (${code})`)
    this.code = code
  }
}

interface OtpTime {
  scheduledTime: string
  estimated: { time: string } | null
}

interface OtpLeg {
  mode: string
  transitLeg: boolean
  headsign: string | null
  distance: number
  duration: number
  start: OtpTime
  end: OtpTime
  from: { name: string | null }
  to: { name: string | null }
  route: {
    shortName: string | null
    longName: string | null
    color: string | null
    textColor: string | null
  } | null
  legGeometry: { points: string } | null
  steps: {
    distance: number
    relativeDirection: string
    absoluteDirection: string | null
    streetName: string | null
    /** The name is made up, e.g. "path" */
    bogusName: boolean | null
    lat: number
    lon: number
    exit: string | null
  }[]
}

interface OtpItinerary {
  start: string
  end: string
  duration: number
  legs: OtpLeg[]
}

interface PlanConnection {
  routingErrors: { code: string }[]
  edges: { node: OtpItinerary }[]
}

/** Live time when there is one, otherwise the timetable. */
const timeOf = (t: OtpTime) => t.estimated?.time ?? t.scheduledTime

const hexColor = (value: string | null) => (value ? `#${value}` : undefined)

function toLeg(leg: OtpLeg): TransitLeg {
  return {
    mode: leg.mode,
    isTransit: leg.transitLeg,
    start: timeOf(leg.start),
    end: timeOf(leg.end),
    duration: leg.duration,
    distance: leg.distance,
    from: leg.from.name ?? '',
    to: leg.to.name ?? '',
    headsign: leg.headsign ?? undefined,
    route: leg.route
      ? {
          name: leg.route.shortName || leg.route.longName || '',
          color: hexColor(leg.route.color),
          textColor: hexColor(leg.route.textColor),
        }
      : undefined,
    geometry: { type: 'LineString', coordinates: decodePolyline(leg.legGeometry?.points ?? '') },
    steps: leg.steps.map((step) => ({
      relativeDirection: step.relativeDirection,
      absoluteDirection: step.absoluteDirection,
      streetName: step.bogusName ? null : step.streetName,
      distance: step.distance,
      at: { lng: step.lon, lat: step.lat },
      exit: step.exit,
    })),
  }
}

export interface TransitOptions {
  /** null to leave now */
  time: TripTime | null
  /** Transit modes the journey may use (e.g. ["TRAM", "BUS"]); null for any */
  modes: string[] | null
}

/** Journey options between two points. */
export async function planTransit(
  from: LngLat,
  to: LngLat,
  { time, modes }: TransitOptions,
  signal?: AbortSignal,
): Promise<Itinerary[]> {
  const request = {
    from,
    to,
    ...(time && { [time.type]: new Date(time.time).toISOString() }),
    ...(modes && { modes }),
  }
  const { data } = await http.post<PlanConnection>('/transit', request, { signal })

  const { edges, routingErrors } = data
  if (!edges.length) throw new TransitPlanError(routingErrors[0]?.code ?? 'NO_TRANSIT_CONNECTION')

  const journeys = edges.map(({ node }) => ({
    start: node.start,
    end: node.end,
    duration: node.duration,
    legs: node.legs.map(toLeg),
  }))
  // The first to arrive, or arriving by a time the last to leave; the quicker of two that tie
  return journeys.toSorted(
    time?.type === 'arriveBy'
      ? (a, b) => Date.parse(b.start) - Date.parse(a.start) || a.duration - b.duration
      : (a, b) => Date.parse(a.end) - Date.parse(b.end) || a.duration - b.duration,
  )
}
