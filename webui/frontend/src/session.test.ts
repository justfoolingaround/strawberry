import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api } from "./api";
import {
  auth,
  BOOT_RETRY_MS,
  bootProblem,
  bootstrap,
  changeOffer,
  currentPosition,
  info,
  isStale,
  logout,
  setState,
  state,
  wsStatus,
} from "./session";
import { toasts } from "./toasts";
import type { Info, State } from "./types";

const at = (boot: string, rev: number) => ({ boot, rev }) as State;

describe("isStale", () => {
  it("accepts anything when nothing is shown yet", () => {
    expect(isStale(null, at("a", 0))).toBe(false);
  });
  it("rejects an older state from the same server run", () => {
    expect(isStale(at("a", 5), at("a", 4))).toBe(true);
  });
  it("accepts the same or a newer one", () => {
    expect(isStale(at("a", 5), at("a", 5))).toBe(false);
    expect(isStale(at("a", 5), at("a", 6))).toBe(false);
  });
  it("accepts a lower rev from a restarted server", () => {
    expect(isStale(at("a", 50), at("b", 1))).toBe(false);
  });
});

describe("the position shown", () => {
  const playing = {
    boot: "a",
    rev: 1,
    status: "playing",
    position: 10,
    duration: 100,
    buffering: null,
  } as unknown as State;
  const stall = { have: 1, need: 4, eta: null, text: "1MiB/4MiB", fraction: 0.25 };
  let now = 1000;
  beforeEach(() => {
    now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    state.value = null;
    wsStatus.value = "open";
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("runs on between updates while playing", () => {
    setState(playing);
    now += 5000;
    expect(currentPosition()).toBe(15);
  });

  it("holds still while the server waits on what has not been made yet", () => {
    setState({ ...playing, buffering: stall });
    now += 5000;
    expect(currentPosition()).toBe(10);
  });

  it("holds still while the socket is down, with nothing to say what happened", () => {
    setState(playing);
    wsStatus.value = "closed";
    now += 5000;
    expect(currentPosition()).toBe(10);
  });
});

describe("getting in", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    auth.value = "unknown";
    bootProblem.value = null;
    toasts.value = [];
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("says the server cannot be reached, asks again, and gets in when it answers", async () => {
    const getState = vi.spyOn(api, "state").mockRejectedValueOnce(new ApiError(0, "Network error"));
    vi.spyOn(api, "info").mockResolvedValue({} as Info);
    await bootstrap();
    expect(auth.value).toBe("unknown"); // not the login screen: nothing says the password is wrong
    expect(bootProblem.value).toBe("Network error");
    getState.mockResolvedValue({ boot: "a", rev: 1 } as State);
    await vi.advanceTimersByTimeAsync(BOOT_RETRY_MS);
    expect(auth.value).toBe("in");
    expect(bootProblem.value).toBeNull();
  });

  it("treats a failing or unknown answer as the server's trouble, not a sign-in", async () => {
    for (const failure of [new ApiError(500, "Internal Server Error"), new ApiError(502, "Reload")]) {
      vi.spyOn(api, "state").mockRejectedValueOnce(failure);
      vi.spyOn(api, "info").mockResolvedValue({} as Info);
      await bootstrap();
      expect(auth.value).toBe("unknown");
      expect(bootProblem.value).toBe(failure.detail);
    }
  });

  it("leaves a 401 to the login screen, and does not keep asking", async () => {
    const getState = vi.spyOn(api, "state").mockRejectedValue(new ApiError(401, "sign in"));
    vi.spyOn(api, "info").mockResolvedValue({} as Info);
    await bootstrap();
    expect(bootProblem.value).toBeNull();
    await vi.advanceTimersByTimeAsync(BOOT_RETRY_MS * 3);
    expect(getState).toHaveBeenCalledTimes(1);
  });

  it("stays signed in, and says so, when the server cannot be told to sign out", async () => {
    auth.value = "in";
    vi.spyOn(api, "logout").mockRejectedValueOnce(new ApiError(0, "Network error"));
    expect(await logout()).toBe(false);
    expect(auth.value).toBe("in");
    expect(toasts.value.map((t) => t.message)).toEqual(["Not signed out: Network error"]);
    vi.spyOn(api, "logout").mockResolvedValueOnce();
    expect(await logout()).toBe(true);
    expect(auth.value).toBe("out");
  });
});

describe("a change to what the server offers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("reads what it offers only once the change has landed", async () => {
    let landed: (s: State) => void = () => {};
    vi.spyOn(api, "settings").mockReturnValueOnce(
      new Promise<State>((r) => {
        landed = r;
      }),
    );
    const offered = { developer_tools: true } as Info;
    const readInfo = vi.spyOn(api, "info").mockResolvedValue(offered);
    const changing = changeOffer({ adult: "off" });
    await Promise.resolve();
    expect(readInfo).not.toHaveBeenCalled(); // an answer from now could be from before the change
    landed({ boot: "a", rev: 2 } as State);
    expect(await changing).toBe(true);
    expect(readInfo).toHaveBeenCalledTimes(1);
    expect(info.value).toBe(offered);
  });

  it("keeps the answer after the later of two changes", async () => {
    vi.spyOn(api, "settings").mockResolvedValue({ boot: "a", rev: 3 } as State);
    let first: (i: Info) => void = () => {};
    const older = { developer_tools: false } as Info;
    const newer = { developer_tools: true } as Info;
    vi.spyOn(api, "info")
      .mockReturnValueOnce(
        new Promise<Info>((r) => {
          first = r;
        }),
      )
      .mockResolvedValueOnce(newer);
    const one = changeOffer({ adult: "off" });
    await vi.waitFor(() => expect(api.info).toHaveBeenCalledTimes(1));
    await changeOffer({ adult: "blur" });
    first(older);
    await one;
    expect(info.value).toBe(newer);
  });
});
