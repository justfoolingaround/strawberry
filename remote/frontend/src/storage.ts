import { type Signal, signal } from "@preact/signals";

/** How a preference is written to, and read back from, the browser's storage. */
export interface Codec<T> {
  parse: (raw: string | null) => T;
  format: (value: T) => string;
}

/** A yes/no kept as "on"/"off"; anything else stored means `fallback`. */
export const onOff = (fallback: boolean): Codec<boolean> => ({
  parse: (raw) => (raw === "on" ? true : raw === "off" ? false : fallback),
  format: (on) => (on ? "on" : "off"),
});

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private mode: the choice still applies until the page closes
  }
}

export interface Preference<T> {
  value: Signal<T>;
  set: (next: T) => void;
}

/** A choice kept on this browser only, as a signal that survives a reload. */
export function preference<T>(key: string, codec: Codec<T>): Preference<T> {
  const value = signal(codec.parse(read(key)));
  return {
    value,
    set: (next) => {
      value.value = next;
      write(key, codec.format(next));
    },
  };
}
