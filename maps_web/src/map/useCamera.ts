import { useMemo, type RefObject } from 'react'
import type { Map } from 'maplibre-gl'
import type { Bounds, LngLat } from '../types'
import { useMap } from './MapContext'
import { viewportHeight } from '../utils/viewport'

type Padding = { top: number; right: number; bottom: number; left: number }

/** The parts of the UI that sit over the map. */
export interface Overlays {
  /** The side column on desktop */
  panel: RefObject<HTMLElement | null>
  /** The floating search/directions bar on phones */
  top: RefObject<HTMLElement | null>
}

const MARGIN = 40
/** MapLibre's default marker, which stands above the point it marks */
const PIN_HEIGHT = 41
const NO_PADDING: Padding = { top: 0, right: 0, bottom: 0, left: 0 }

/** Shrinks padding so at least `room` pixels of map are left each way to fit things into. */
function leaveRoom(padding: Padding, height: number, room = 120): Padding {
  const shrink = (a: number, b: number, size: number): [number, number] => {
    const excess = a + b + room - size
    if (excess <= 0) return [a, b]
    const scale = Math.max(0, (a + b - excess) / (a + b))
    return [a * scale, b * scale]
  }
  const [top, bottom] = shrink(padding.top, padding.bottom, height)
  const [left, right] = shrink(padding.left, padding.right, window.innerWidth)
  return { top, right, bottom, left }
}

/** The map hidden by the panel (or top bar and sheet on phones), with a margin. */
function covered({ panel, top }: Overlays, map: Map): Padding {
  const height = map.getContainer().clientHeight
  if (window.innerWidth > 640) {
    const right = panel.current?.getBoundingClientRect().right ?? 0
    return { top: 50, right: 70, bottom: height - viewportHeight() + 50, left: right + MARGIN }
  }

  const topBar = top.current?.getBoundingClientRect().bottom ?? 0
  // The height the sheet is opening to, which it may not have reached yet
  const sheet = parseFloat(document.documentElement.style.getPropertyValue('--sheet-visible'))
  const bottom = height - viewportHeight() + (sheet || 0) + 20
  return { top: topBar + 20, right: MARGIN, bottom, left: MARGIN }
}

/** Padding that keeps what the map shows clear of the panel (or top bar and sheet on phones). */
function paddingAround(overlays: Overlays, map: Map): Padding {
  return leaveRoom(covered(overlays, map), map.getContainer().clientHeight)
}

/** Padding to zoom to things in: on phones, also clear of the map controls and the pins. */
function fitPadding(overlays: Overlays, map: Map): Padding {
  const padding = covered(overlays, map)
  if (window.innerWidth <= 640) {
    // The controls down the right, and the same on the left so what's fitted stays centred
    const controls = map
      .getContainer()
      .querySelector('.maplibregl-ctrl-top-right')
      ?.getBoundingClientRect()
    const side = controls?.width ? window.innerWidth - controls.left + 16 : MARGIN
    // The pin's height below too, so a route stays centred
    padding.top += PIN_HEIGHT
    padding.bottom += PIN_HEIGHT
    padding.left = padding.right = side
  }
  return leaveRoom(padding, map.getContainer().clientHeight)
}

export type Camera = ReturnType<typeof useCamera>

export function useCamera(overlays: Overlays) {
  const map = useMap()

  return useMemo(
    () => ({
      flyTo(at: LngLat, minZoom: number) {
        // Measures the overlays a frame later, once a sheet opened or closed by the same change
        // is on screen
        requestAnimationFrame(() => {
          if (!map) return
          const { top, right, bottom, left } = fitPadding(overlays, map)
          const options = {
            center: [at.lng, at.lat] as [number, number],
            zoom: Math.max(map.getZoom(), minZoom),
            // Not `padding`, which stays on the map and is added to the padding of later fits
            offset: [(left - right) / 2, (top - bottom) / 2] as [number, number],
          }
          // With reduced motion flyTo jumps and drops the offset; easeTo jumps and keeps it
          if (matchMedia('(prefers-reduced-motion: reduce)').matches) map.easeTo(options)
          else map.flyTo(options)
        })
      },
      /** `flat` also turns the map back to top-down and north-up, after navigating */
      fitBounds([west, south, east, north]: Bounds, flat = false) {
        // A frame later, as in flyTo
        requestAnimationFrame(() => {
          if (!map) return
          // The fit is made inside the map's own padding, which navigation leaves set
          if (flat) map.setPadding(NO_PADDING)
          map.fitBounds(
            [
              [west, south],
              [east, north],
            ],
            {
              padding: fitPadding(overlays, map),
              maxZoom: 16,
              ...(flat && { pitch: 0, bearing: 0 }),
            },
          )
        })
      },
      /** Turns the map back to top-down and north-up, after navigating. */
      flatten() {
        map?.easeTo({ pitch: 0, bearing: 0, padding: NO_PADDING, duration: 600 })
      },
      /** The part of the map not hidden by the panel, and its middle. */
      visibleArea(): { bounds: Bounds; near: LngLat } | null {
        if (!map) return null
        const padding = paddingAround(overlays, map)
        const { width, height } = map.getContainer().getBoundingClientRect()
        const southWest = map.unproject([padding.left, height - padding.bottom])
        const northEast = map.unproject([width - padding.right, padding.top])
        const middle = map.unproject([
          (padding.left + width - padding.right) / 2,
          (padding.top + height - padding.bottom) / 2,
        ])
        return {
          bounds: [southWest.lng, southWest.lat, northEast.lng, northEast.lat],
          near: { lng: middle.lng, lat: middle.lat },
        }
      },
      /** Where a point is drawn, in pixels from the map's top left. */
      project(at: LngLat): { x: number; y: number } | null {
        return map?.project([at.lng, at.lat]) ?? null
      },
    }),
    [map, overlays],
  )
}
