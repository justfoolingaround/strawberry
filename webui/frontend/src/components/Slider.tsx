import { useEffect, useRef, useState } from "preact/hooks";
import { clamp, formatTime, pointerToTime } from "../time";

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
}

/** One wavelength of the active segment's wave, as an SVG path over `width`. */
export function wavePath(width: number, length: number, amplitude: number, y: number): string {
  const end = width + length * 2;
  const parts: string[] = [];
  for (let x = 0; x <= end; x += 2) {
    const dy = Math.sin((x / length) * Math.PI * 2) * amplitude;
    parts.push(`${x === 0 ? "M" : "L"}${x} ${(y + dy).toFixed(2)}`);
  }
  return parts.join(" ");
}

/**
 * Material 3 Expressive slider as a seek bar: a thick track, a handle with a
 * gap either side of it, a 48dp touch target, and (while playing) a wavy
 * active segment. Pointer and keyboard both seek.
 */
export function Slider({ position, duration, disabled, playing, buffered = null, loading = false, label = "Seek", onSeek }: Props) {
  const track = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const [width, setWidth] = useState(0);
  const dur = duration ?? 0;
  const inert = disabled || duration === null;
  const shown = drag ?? position;
  const frac = dur > 0 ? clamp(shown / dur, 0, 1) : 0;
  const ready = dur > 0 && buffered !== null ? clamp(buffered / dur, 0, 1) : 0;

  useEffect(() => {
    const el = track.current;
    if (!el) return;
    const measure = () => setWidth(el.getBoundingClientRect().width);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const timeAt = (x: number) => {
    const r = track.current!.getBoundingClientRect();
    return pointerToTime(x, r.left, r.width, dur);
  };
  const down = (e: PointerEvent) => {
    if (inert || e.button > 0) return;
    track.current!.setPointerCapture(e.pointerId);
    setDrag(timeAt(e.clientX));
  };
  const move = (e: PointerEvent) => { if (drag !== null) setDrag(timeAt(e.clientX)); };
  const up = (e: PointerEvent) => {
    if (drag === null) return;
    const t = timeAt(e.clientX);
    setDrag(null);
    onSeek(t);
  };
  const key = (e: KeyboardEvent) => {
    if (inert) return;
    const step: Record<string, number> = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5, PageDown: -30, PageUp: 30 };
    let target: number | null = null;
    if (e.key in step) target = position + step[e.key];
    else if (e.key === "Home") target = 0;
    else if (e.key === "End") target = dur;
    if (target === null) return;
    e.preventDefault();
    onSeek(clamp(target, 0, dur));
  };

  // the wave is drawn over the active part, one wavelength of slack to scroll through
  const activePx = width * frac;
  const wavy = playing && !inert && activePx > 8;
  const length = 40;
  return (
    <div class="slider">
      <div ref={track} class={`slider-track${inert ? " inert" : ""}${drag !== null ? " dragging" : ""}${loading ? " busy" : ""}`}
        role="slider" tabIndex={inert ? -1 : 0} aria-label={label} aria-valuemin={0} aria-valuemax={Math.round(dur)}
        aria-valuenow={Math.round(shown)} aria-valuetext={`${formatTime(shown)} of ${formatTime(dur)}`}
        aria-disabled={inert} onPointerDown={down} onPointerMove={move} onPointerUp={up}
        onPointerCancel={() => setDrag(null)} onKeyDown={key}>
        <div class="slider-rail">
          {ready > 0 && <div class="slider-ready" style={{ width: `${ready * 100}%` }} />}
          {wavy ? (
            <div class="slider-active wavy" style={{ width: `${frac * 100}%` }}>
              <svg class="wave" width={width + length * 2} height="48" viewBox={`0 0 ${width + length * 2} 48`} aria-hidden="true">
                <path d={wavePath(width, length, 3, 24)} fill="none" />
              </svg>
            </div>
          ) : (
            <div class="slider-active" style={{ width: `${frac * 100}%` }} />
          )}
        </div>
        {!inert && <div class="slider-handle" style={{ left: `${frac * 100}%` }} />}
        {drag !== null && <div class="slider-tip md-label-medium" style={{ left: `${frac * 100}%` }}>{formatTime(drag)}</div>}
      </div>
      <div class="slider-times md-label-medium" aria-hidden="true">
        <span>{formatTime(shown)}</span>
        <span>{duration === null ? "Live" : formatTime(dur)}</span>
      </div>
    </div>
  );
}
