import { readFileSync } from "node:fs";
import * as v from "valibot";
import { describe, expect, it } from "vitest";
import {
  adviceOf,
  engineName,
  HEADROOM,
  probeKey,
  resultLine,
  resultsHeading,
  shownResults,
  supportReport,
  surveyStatus,
  testedOn,
} from "./diagnostics";
import { type Diagnostics, DiagnosticsSchema, type ProbeResultOut } from "./types";

const done: Diagnostics = v.parse(
  DiagnosticsSchema,
  JSON.parse(readFileSync(new URL("./fixtures/diagnostics.json", import.meta.url), "utf8")),
);

const probe = (over: Partial<ProbeResultOut>, job: Partial<ProbeResultOut["job"]> = {}): ProbeResultOut => ({
  job: {
    kind: "encode",
    width: 1280,
    height: 720,
    fps: 60,
    encoder: "h264_nvenc",
    decoder: "software",
    scale: "bicubic",
    clip: "",
    bitrate: 0,
    ...job,
  },
  status: "ok",
  reason: "",
  explanation: "",
  remedy: "",
  fps: 0,
  cores: 0,
  realtime: 0,
  frames: 0,
  keyframes: 0,
  ...over,
});

const idle: Diagnostics = {
  state: "idle",
  results: [],
  survey: null,
  error: null,
  run: 0,
  stopping: false,
  can_start: true,
  blocked: "",
};

describe("the device survey, in words", () => {
  it("names the hardware, and leaves unknown names as they are", () => {
    expect(engineName("h264_v4l2m2m")).toBe("Raspberry Pi VideoCore");
    expect(engineName("software")).toBe("CPU");
    expect(engineName("av1_amf")).toBe("av1_amf");
  });

  it("says why a probe failed and what would fix it", () => {
    const line = resultLine(
      probe({
        status: "failed",
        reason: "driver_too_old",
        explanation: "needs driver 570",
        remedy: "update the driver",
      }),
    );
    expect(line).toEqual({
      title: "Encode on NVIDIA NVENC, 720p60",
      verdict: "Failed",
      detail: "needs driver 570. Fix: update the driver",
      tone: "error",
    });
  });

  it("marks what this FFmpeg lacks as a warning, not an error", () => {
    expect(resultLine(probe({ status: "unavailable", reason: "unavailable" })).tone).toBe("warn");
  });

  it("shows a pipeline's speed against real time", () => {
    const line = resultLine(
      probe(
        { realtime: 1.32, cores: 0.77 },
        { kind: "pipeline", decoder: "h264_v4l2m2m", encoder: "h264_v4l2m2m" },
      ),
    );
    expect(line.title).toBe("Raspberry Pi VideoCore → Raspberry Pi VideoCore, 720p60");
    expect(line.detail).toBe("1.32× real time on 0.8 cores");
  });

  it("warns about a pipeline that works but cannot keep up", () => {
    const slow = resultLine(probe({ realtime: 0.81, cores: 3.02 }, { kind: "pipeline" }));
    expect([slow.tone, slow.verdict]).toEqual(["warn", "Too slow"]);
    const fast = resultLine(probe({ realtime: HEADROOM, cores: 1 }, { kind: "pipeline" }));
    expect([fast.tone, fast.verdict]).toEqual(["ok", "Works"]);
  });

  it("does not call a pipeline that keeps up without the server's headroom working", () => {
    for (const realtime of [1.0, 1.04, 1.24]) {
      const line = resultLine(probe({ realtime, cores: 1 }, { kind: "pipeline" }));
      expect([line.tone, line.verdict]).toEqual(["warn", "No headroom"]);
      expect(line.detail).toMatch(/needs 1\.25× to be used$/);
    }
  });

  it("copies everything the survey found for support, how each size was made included", () => {
    const copied = JSON.parse(supportReport(done));
    const advice = copied.survey.recommendation;
    expect(advice.qualified[0]).toHaveProperty("source", null);
    expect(advice.transitions).toEqual([
      expect.objectContaining({
        point: { width: 1280, height: 720, fps: 60 },
        source: { width: 1920, height: 1080, fps: 60 },
      }),
    ]);
    const failed: Diagnostics = {
      ...done,
      state: "failed",
      error: "OSError: no space",
      results: [probe({})],
    };
    expect(JSON.parse(supportReport(failed))).toMatchObject({ error: "OSError: no space", results: [{}] });
  });

  it("after a test failed or was stopped, shows that test, not the saved one", () => {
    const attempt = probe({ status: "timeout" });
    for (const state of ["failed", "cancelled"] as const) {
      const d: Diagnostics = { ...done, state, results: [attempt] };
      expect(shownResults(d)).toEqual([attempt]);
    }
    expect(resultsHeading({ ...done, state: "cancelled" })).toBe("The test that was stopped");
    expect(shownResults(done)).toEqual(shownResults({ ...done, results: [attempt] })); // done: the saved one
  });

  it("names encoders run by the system's FFmpeg readably", () => {
    expect(engineName("ffmpeg:h264_nvenc")).toBe("NVIDIA NVENC (system FFmpeg)");
    expect(engineName("ffmpeg:h264_qsv")).toBe("Intel Quick Sync (system FFmpeg)");
  });

  it("keys probes that differ only in size, scaler or place apart", () => {
    const a = probe({}, { kind: "pipeline" });
    const keys = new Set([
      probeKey(a, 0),
      probeKey(a, 1),
      probeKey(probe({}, { kind: "pipeline", width: 1920 }), 0),
      probeKey(probe({}, { kind: "pipeline", scale: "bilinear" }), 0),
    ]);
    expect(keys.size).toBe(4);
  });

  it("hides test clips that were made, and shows one that could not be", () => {
    expect(shownResults(done).some((r) => r.job.kind === "fixture")).toBe(false);
    const broken = probe({ status: "failed", explanation: "no space left" }, { kind: "fixture" });
    const failed: Diagnostics = { ...idle, state: "failed", results: [broken] };
    expect(shownResults(failed)).toEqual([broken]);
  });

  it("shows live results while running, and says when it is stopping", () => {
    const running: Diagnostics = { ...idle, state: "running", results: [probe({})], survey: done.survey };
    expect(shownResults(running)).toHaveLength(1);
    expect(surveyStatus(running)).toBe("Testing… 1 test done");
    expect(surveyStatus({ ...running, stopping: true })).toBe("Stopping after the current test finishes…");
  });

  it("does not claim safe sizes before any test", () => {
    expect(surveyStatus(idle)).toBe("Not tested yet: everything runs on the CPU, at the quality you choose.");
  });

  it("dates the last test, and leaves out a date it does not have", () => {
    expect(testedOn(0)).toBe("");
    expect(testedOn(Date.UTC(2027, 0, 1, 12) / 1000, "en-GB")).toBe("1 Jan 2027");
    expect(surveyStatus(done)).toMatch(/^Tested on .+: x86_64, 12 cores\.$/);
  });

  it("sums up the advice", () => {
    const advice = adviceOf(done);
    expect(advice?.keeps).toMatch(/1080p/);
    expect(adviceOf(idle)).toBeNull();
  });
});
