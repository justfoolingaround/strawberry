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
  SURVEY_DEADLINE_MS,
  SURVEY_POLL_MS,
  startSurvey,
  stopSurvey,
  surveyCommand,
  surveyProblem,
  watchSurvey,
} from "./deviceSurvey";
import { state, wsStatus } from "./session";
import type { Diagnostics, State } from "./types";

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
    state.value = null;
    wsStatus.value = "connecting";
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
    await vi.advanceTimersByTimeAsync(SURVEY_DEADLINE_MS - 1); // slow, but not yet given up on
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

  it("lets no poll cross a stop: the stop's answer is what shows", async () => {
    const answer = later<Diagnostics>();
    get.mockResolvedValue(status("running"));
    cancel.mockReturnValueOnce(answer.promise);
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    const stopping = stopSurvey();
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS * 3);
    expect(get).toHaveBeenCalledTimes(1); // the poll that was due waits for the stop
    answer.resolve(status("running", { stopping: true }));
    expect(await stopping).toBeNull();
    expect(deviceSurvey.value?.stopping).toBe(true);
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(get).toHaveBeenCalledTimes(2); // and then follows the run to its end
  });

  it("does not let a read sent during a start end the following of the run", async () => {
    const page = new EventTarget();
    vi.stubGlobal("document", Object.assign(page, { hidden: false }));
    let started = false;
    get.mockImplementation(async () => status(started ? "running" : "idle", { run: started ? 1 : 0 }));
    const answer = later<Diagnostics>();
    start.mockReturnValueOnce(answer.promise);
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    const starting = startSurvey();
    page.dispatchEvent(new Event("visibilitychange")); // shown again while the start is out
    await vi.advanceTimersByTimeAsync(0);
    started = true;
    answer.resolve(status("running", { run: 1 }));
    expect(await starting).toBeNull();
    await vi.advanceTimersByTimeAsync(0);
    expect(deviceSurvey.value?.state).toBe("running");
    const asked = get.mock.calls.length;
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS);
    expect(get.mock.calls.length).toBe(asked + 1); // still following the run
  });

  it("gives up on a command the server never answers, and asks where things are", async () => {
    start.mockReturnValueOnce(new Promise<Diagnostics>(() => {}));
    get.mockResolvedValue(status("idle"));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    const starting = startSurvey();
    await vi.advanceTimersByTimeAsync(SURVEY_DEADLINE_MS);
    expect(await starting).toBe("The server did not answer in time");
    expect(surveyCommand.value).toBeNull();
    expect(start.mock.calls[0]?.[0]?.aborted).toBe(true);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("gives up on a question the server never answers, and says so", async () => {
    get.mockReturnValueOnce(new Promise<Diagnostics>(() => {}));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(SURVEY_DEADLINE_MS);
    expect(surveyProblem.value).toBe("The server did not answer in time");
  });

  it("asks again when playback stops or starts, and when the socket is back", async () => {
    state.value = { current: { id: "q1" } } as unknown as State;
    get.mockResolvedValue(status("idle", { can_start: false, blocked: "something is playing" }));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(1);
    get.mockResolvedValue(status("idle"));
    state.value = { current: null } as unknown as State; // stopped without leaving the screen
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(2);
    expect(deviceSurvey.value?.can_start).toBe(true);
    state.value = { current: { id: "q2" } } as unknown as State;
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(3);
    wsStatus.value = "closed";
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(3);
    wsStatus.value = "open";
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(4);
  });

  it("does not ask while the page is hidden, and asks as soon as it is shown", async () => {
    const page = Object.assign(new EventTarget(), { hidden: false });
    vi.stubGlobal("document", page);
    get.mockResolvedValue(status("running"));
    stop = watchSurvey();
    await vi.advanceTimersByTimeAsync(0);
    page.hidden = true;
    page.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(SURVEY_POLL_MS * 5);
    expect(get).toHaveBeenCalledTimes(1);
    page.hidden = false;
    page.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
    expect(get).toHaveBeenCalledTimes(2);
  });
});
