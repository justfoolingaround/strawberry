import clsx from "clsx";
import { useEffect, useRef, useState } from "preact/hooks";
import { behindLabel, formatTime, fractionsOf, pointerToTime, seekTarget } from "../time";

const WAVE_LENGTH_PX = 40;
const WAVE_AMPLITUDE_PX = 3;
const WAVE_HEIGHT_PX = 48;
const WAVE_STEP_PX = 2;
/** The active part must be this wide before it is drawn wavy. */
const MIN_WAVY_PX = 8;

/** One wavelength of the active segment's wave, as an SVG path over `width`. */
function wavePath(width: number, length: number, amplitude: number, y: number): string {
  const end = width + length * 2;
  const parts: string[] = [];
  for (let x = 0; x <= end; x += WAVE_STEP_PX) {
    const dy = Math.sin((x / length) * Math.PI * 2) * amplitude;
    parts.push(`${x === 0 ? "M" : "L"}${x} ${(y + dy).toFixed(2)}`);
  }
  return parts.join(" ");
}

/** The width of an element, kept current as it is resized. */
function useWidth(ref: { readonly current: HTMLElement | null }): number {
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setWidth(el.getBoundingClientRect().width);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

/** The wave drawn over the active part, with one wavelength of slack to scroll through. */
function Wave({ width, percent }: { width: number; percent: number }) {
  const total = width + WAVE_LENGTH_PX * 2;
  return (
    <div class="slider-active wavy" style={{ width: `${percent}%` }}>
      <svg
        class="wave"
        width={total}
        height={WAVE_HEIGHT_PX}
        viewBox={`0 0 ${total} ${WAVE_HEIGHT_PX}`}
        aria-hidden="true"
      >
        <path d={wavePath(width, WAVE_LENGTH_PX, WAVE_AMPLITUDE_PX, WAVE_HEIGHT_PX / 2)} fill="none" />
      </svg>
    </div>
  );
}

/** Dragging on the track: the time under the pointer while it is down, and a seek when it lifts. */
function useScrub(
  track: { readonly current: HTMLDivElement | null },
  duration: number,
  inert: boolean,
  onSeek: (position: number) => void,
) {
  const [drag, setDrag] = useState<number | null>(null);
  const timeAt = (x: number): number | null => {
    const el = track.current;
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    return pointerToTime(x, rect.left, rect.width, duration);
  };
  const pointer = {
    down: (e: PointerEvent) => {
      const t = timeAt(e.clientX);
      if (inert || e.button > 0 || t === null) return;
      track.current?.setPointerCapture(e.pointerId);
      setDrag(t);
    },
    move: (e: PointerEvent) => {
      const t = timeAt(e.clientX);
      if (drag !== null && t !== null) setDrag(t);
    },
    up: (e: PointerEvent) => {
      if (drag === null) return;
      const t = timeAt(e.clientX) ?? drag;
      setDrag(null);
      onSeek(t);
    },
  };
  return { drag, pointer, cancel: () => setDrag(null) };
}

interface Props {
  position: number;
  duration: number | null;
  /** the media cannot be sought (live, or nothing playing) */
  disabled: boolean;
  /** drawn wavy while this is true */
  playing: boolean;
  /** seconds ready to send, as a lighter bar ahead of the position */
  buffered?: number | null;
  loading?: boolean;
  label?: string;
  onSeek: (position: number) => void;
  /** for a live item: how far behind its broadcaster it is, and how to catch up */
  live?: { behind: number | null; onRejoin: () => void };
}

/**
 * Material 3 Expressive slider as a seek bar: a thick track, a handle with a
 * gap either side of it, a 48dp touch target, and (while playing) a wavy
 * active segment. Pointer and keyboard both seek.
 */
export function Slider({
  position,
  duration,
  disabled,
  playing,
  buffered = null,
  loading = false,
  label = "Seek",
  onSeek,
  live,
}: Props) {
  const track = useRef<HTMLDivElement>(null);
  const width = useWidth(track);
  const { drag, pointer, cancel } = useScrub(track, duration ?? 0, disabled || duration === null, onSeek);
  const dur = duration ?? 0;
  const inert = disabled || duration === null;
  const shown = drag ?? position;
  const { played: frac, ready } = fractionsOf(shown, dur, buffered);
  const wavy = playing && !inert && width * frac > MIN_WAVY_PX;
  const key = (e: KeyboardEvent) => {
    const target = inert ? null : seekTarget(e.key, position, dur);
    if (target === null) return;
    e.preventDefault();
    onSeek(target);
  };

  return (
    <div class="slider">
      <div
        ref={track}
        class={clsx("slider-track", inert && "inert", drag !== null && "dragging", loading && "busy")}
        role="slider"
        tabIndex={inert ? -1 : 0}
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={Math.round(dur)}
        aria-valuenow={Math.round(shown)}
        aria-valuetext={`${formatTime(shown)} of ${formatTime(dur)}`}
        aria-disabled={inert}
        onPointerDown={pointer.down}
        onPointerMove={pointer.move}
        onPointerUp={pointer.up}
        onPointerCancel={cancel}
        onKeyDown={key}
      >
        <div class="slider-rail">
          {ready > 0 && <div class="slider-ready" style={{ width: `${ready * 100}%` }} />}
          {wavy ? (
            <Wave width={width} percent={frac * 100} />
          ) : (
            <div class="slider-active" style={{ width: `${frac * 100}%` }} />
          )}
        </div>
        {!inert && <div class="slider-handle" style={{ left: `${frac * 100}%` }} />}
        {drag !== null && (
          <div class="slider-tip md-label-medium" style={{ left: `${frac * 100}%` }}>
            {formatTime(drag)}
          </div>
        )}
      </div>
      <Times shown={shown} duration={duration} live={live} />
    </div>
  );
}

/** Where it is and how long it runs; for a live item, a way back to the edge. */
function Times({ shown, duration, live }: { shown: number; duration: number | null; live: Props["live"] }) {
  return (
    <div class="slider-times md-label-medium">
      <span aria-hidden="true">{formatTime(shown)}</span>
      {duration === null && live ? (
        <button type="button" class="slider-live state" title="Jump to the live edge" onClick={live.onRejoin}>
          {behindLabel(live.behind)}
        </button>
      ) : (
        <span aria-hidden="true">{duration === null ? "Live" : formatTime(duration)}</span>
      )}
    </div>
  );
}
