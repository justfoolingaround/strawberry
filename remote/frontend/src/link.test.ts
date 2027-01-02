import { describe, expect, it } from "vitest";
import { checkUrl, isPlaylistOnly, isVideoInPlaylist, linkNote, playlistUrl } from "./link";

describe("a link someone pasted", () => {
  it("is valid for web and magnet links", () => {
    expect(checkUrl("")).toBe("empty");
    expect(checkUrl("magnet:?xt=urn:btih:abc")).toBe("valid");
    expect(checkUrl("magnet:")).toBe("invalid");
    expect(checkUrl("   ")).toBe("empty");
    expect(checkUrl("https://youtu.be/abc")).toBe("valid");
    expect(checkUrl("http://example.com/a.mp4")).toBe("valid");
    expect(checkUrl("ftp://example.com/a")).toBe("invalid");
    expect(checkUrl("not a link")).toBe("invalid");
  });

  it("tells a playlist from a video that sits in one", () => {
    expect(playlistUrl("https://www.youtube.com/watch?v=a&list=PL1")).toBe(
      "https://www.youtube.com/playlist?list=PL1",
    );
    expect(isPlaylistOnly("https://www.youtube.com/playlist?list=PL1")).toBe(true);
    expect(isVideoInPlaylist("https://www.youtube.com/watch?v=a&list=PL1")).toBe(true);
    expect(isPlaylistOnly("https://www.youtube.com/watch?v=a&list=PL1")).toBe(false);
    expect(isVideoInPlaylist("https://www.youtube.com/watch?v=a")).toBe(false);
    expect(isVideoInPlaylist("nonsense")).toBe(false);
  });

  it("gets a note only when there is something to say", () => {
    expect(linkNote("")).toBeNull();
    expect(linkNote("https://youtu.be/abc")).toBeNull();
    expect(linkNote("nope")).toMatch(/web link/);
    expect(linkNote("https://www.youtube.com/playlist?list=PL1")).toBe(
      "Choose which videos to add or add them all.",
    );
  });
});
