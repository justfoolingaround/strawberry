import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api", () => {
  class ApiError extends Error {
    constructor(
      public status: number,
      public detail: string,
    ) {
      super(detail);
    }
  }
  return {
    ApiError,
    UNAUTHORIZED: 401,
    setUnauthorizedHandler: () => {},
    api: { diagnostics: vi.fn(), startDiagnostics: vi.fn(), cancelDiagnostics: vi.fn() },
  };
});

import { ApiError, api } from "./api";
import {
  deviceSurvey,
  refresh,
  SURVEY_POLL_MS,
  startSurvey,
  stopSurvey,
  surveyCommand,
  surveyProblem,
  watchSurvey,
} from "./deviceSurvey";
import type { Diagnostics } from "./types";

const get = vi.mocked(api.diagnostics);
const start = vi.mocked(api.startDiagnostics);
const cancel = vi.mocked(api.cancelDiagnostics);

const status = (state: Diagnostics["state"], over: Partial<Diagnostics> = {}): Diagnostics => ({
  state,
  results: [],
  survey: null,
  error: null,
  run: 0,
  stopping: false,
  can_start: state !== "running",
  blocked: "",
  ...over,
});

/** A promise the test resolves when it chooses. */
function later<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

describe("the device survey's state", () => {
  let stop: () => void = () => {};
  beforeEach(() => {
    vi.useFakeTimers();
    get.mockReset();
    start.mockReset();
    cancel.mockReset();
    deviceSurvey.value = null;
    surveyProblem.value = null;
  });
  afterEach(() => {
    stop();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("asks again only after each answer while a survey runs, then stops asking", async () => {
    get.mockResolvedValueOnce(status("running")).mockResolvedValueOnce(status("running"));
    get.mockResolvedValue(status("done"));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(get).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(deviceSurvey.value?.state).toBe("done");
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS * 5);
    expect(get).toHaveBeenCalledTimes(3); // nothing running: no more questions
  });

  it("never has two questions out: a slow answer is not asked over", async () => {
    const slow = later<Diagnostics>();
    get.mockReturnValueOnce(slow.promise);
    get.mockResolvedValue(status("done"));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS * 10);
    expect(get).toHaveBeenCalledTimes(1);
    slow.resolve(status("done"));
    await vi.advanceTimersByTimeAsync(0);
    expect(deviceSurvey.value?.state).toBe("done");
  });

  it("does not let an old answer overwrite a newer start", async () => {
    const stale = later<Diagnostics>();
    get.mockReturnValueOnce(stale.promise);
    get.mockResolvedValue(status("running", { run: 1 }));
    start.mockResolvedValue(status("running", { run: 1 }));
    stop = watchSurvey();
    expect(await startSurvey()).toBeNull();
    expect(deviceSurvey.value?.state).toBe("running");
    stale.resolve(status("idle")); // asked before the start; answers after it
    await vi.advanceTimersByTimeAsync(0);
    expect(deviceSurvey.value?.state).toBe("running");
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(get).toHaveBeenCalledTimes(2); // still following the run it started
  });

  it("sends one start however often it is tapped, and says why the server refused", async () => {
    const answer = later<Diagnostics>();
    start.mockReturnValueOnce(answer.promise);
    get.mockResolvedValue(status("idle"));
    stop = watchSurvey();
    const first = startSurvey();
    expect(surveyCommand.value).toBe("start");
    expect(await startSurvey()).toBeNull();
    expect(start).toHaveBeenCalledTimes(1);
    answer.resolve(status("running"));
    await first;
    expect(surveyCommand.value).toBeNull();
    cancel.mockRejectedValueOnce(new ApiError(409, "no survey is running"));
    expect(await stopSurvey()).toBe("no survey is running");
  });

  it("keeps asking through an outage while running, and says so once", async () => {
    get.mockResolvedValueOnce(status("running"));
    get.mockRejectedValueOnce(new ApiError(0, "Network error"));
    get.mockResolvedValue(status("done"));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(surveyProblem.value).toBe("Network error");
    expect(deviceSurvey.value?.state).toBe("running"); // the last thing known
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(surveyProblem.value).toBeNull();
    expect(deviceSurvey.value?.state).toBe("done");
  });

  it("stops asking when nothing shows it, and drops what was still out", async () => {
    const out = later<Diagnostics>();
    get.mockResolvedValueOnce(status("running")).mockReturnValueOnce(out.promise);
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(get).toHaveBeenCalledTimes(2);
    const signal = get.mock.calls[1]?.[0];
    stop();
    stop = () => {};
    expect(signal?.aborted).toBe(true);
    out.resolve(status("done"));
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS * 3);
    expect(deviceSurvey.value?.state).toBe("running");
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("does not start asking on its own when nothing shows it", async () => {
    start.mockResolvedValue(status("running"));
    get.mockResolvedValue(status("running"));
    expect(await startSurvey()).toBeNull();
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS * 5);
    expect(get).not.toHaveBeenCalled();
  });

  it("asks again when the page comes back into view", async () => {
    const page = new EventTarget();
    vi.stubGlobal("document", Object.assign(page, { hidden: false }));
    get.mockResolvedValue(status("done"));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    page.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(2);
    await refresh();
    expect(get).toHaveBeenCalledTimes(3);
  });
});
