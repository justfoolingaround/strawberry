import { describe, expect, it } from "vitest";
import { codecLabel, modeLabel, parseFrameRate, rateLabel, resolutionLabel } from "./settings";

describe("the words for settings", () => {
  it("name the automatic choices by what they do", () => {
    expect(resolutionLabel("auto")).toBe("Auto (best available)");
    expect(resolutionLabel("720p")).toBe("720p");
    expect(rateLabel("auto")).toBe("Auto (the video's own)");
    expect(codecLabel("auto")).toBe("Auto");
    expect(codecLabel("H264")).toBe("H264");
  });
  it("say frame rates and modes as people do", () => {
    expect(rateLabel("30")).toBe("30 fps");
    expect(modeLabel("go_live")).toBe("Go Live");
    expect(modeLabel("camera")).toBe("Camera");
  });
});

describe("a picked frame rate", () => {
  const offered = ["auto", 60, 30, 15] as const;
  it("is the offered value it stands for, number or auto", () => {
    expect(parseFrameRate("auto", offered)).toBe("auto");
    expect(parseFrameRate("30", offered)).toBe(30);
  });
  it("is nothing when the server did not offer it", () => {
    expect(parseFrameRate("24", offered)).toBeUndefined();
  });
});
