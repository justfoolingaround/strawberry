import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => ({ api: { artwork: vi.fn() } }));

import { api } from "./api";
import { ARTWORK_REFRESH_MS, ARTWORK_RETRY_MS, artworkUrl, watchArtwork } from "./artwork";

const artwork = vi.mocked(api.artwork);
const blob = (n: number) => ({ n }) as unknown as Blob;

describe("artwork", () => {
  let revoked: string[];
  beforeEach(() => {
    vi.useFakeTimers();
    revoked = [];
    let made = 0;
    vi.stubGlobal("URL", {
      createObjectURL: (b: { n: number }) => `blob:${b.n}-${made++}`,
      revokeObjectURL: (u: string) => revoked.push(u),
    });
    artwork.mockReset();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("asks again soon until there is a picture, then every few seconds", async () => {
    artwork.mockResolvedValueOnce(null).mockResolvedValue(blob(1));
    const stop = watchArtwork();
    await vi.advanceTimersByTimeAsync(0);
    expect(artworkUrl.value).toBeNull();
    await vi.advanceTimersByTimeAsync(ARTWORK_RETRY_MS);
    expect(artworkUrl.value).toBe("blob:1-0");
    expect(artwork).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(ARTWORK_REFRESH_MS - 1);
    expect(artwork).toHaveBeenCalledTimes(2); // not before its time
    await vi.advanceTimersByTimeAsync(1);
    expect(artwork).toHaveBeenCalledTimes(3);
    stop();
  });

  it("lets go of the old picture when a new one replaces it, and when it stops", async () => {
    artwork.mockResolvedValueOnce(blob(1)).mockResolvedValueOnce(blob(2));
    const stop = watchArtwork();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(ARTWORK_REFRESH_MS);
    expect(revoked).toEqual(["blob:1-0"]);
    stop();
    expect(revoked).toEqual(["blob:1-0", "blob:2-1"]);
    expect(artworkUrl.value).toBeNull();
    await vi.advanceTimersByTimeAsync(ARTWORK_REFRESH_MS * 3);
    expect(artwork).toHaveBeenCalledTimes(2); // and it does not carry on asking
  });

  it("starting again for the next item clears the last one's picture at once", async () => {
    artwork.mockResolvedValue(blob(1));
    watchArtwork();
    await vi.advanceTimersByTimeAsync(0);
    expect(artworkUrl.value).not.toBeNull();
    artwork.mockResolvedValue(null);
    const stop = watchArtwork();
    expect(artworkUrl.value).toBeNull();
    stop();
  });

  it("ignores an answer that arrives after it was replaced", async () => {
    let release: (b: Blob | null) => void = () => {};
    artwork.mockImplementationOnce(() => new Promise((r) => (release = r)));
    watchArtwork();
    artwork.mockResolvedValue(null);
    const stop = watchArtwork();
    release(blob(9)); // the first one's answer, late
    await vi.advanceTimersByTimeAsync(0);
    expect(artworkUrl.value).toBeNull();
    stop();
  });
});
