import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { poll } from "./usePolling";

/** A promise the test resolves when it chooses. */
function later() {
  let resolve: () => void = () => {};
  const promise = new Promise<void>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

describe("polling", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("never has two runs out: the next waits for a slow one to finish", async () => {
    const slow = later();
    const task = vi.fn<() => Promise<void>>().mockReturnValueOnce(slow.promise).mockResolvedValue();
    const stop = poll(task, 1000);
    await vi.advanceTimersByTimeAsync(5000);
    expect(task).toHaveBeenCalledTimes(1);
    slow.resolve();
    await vi.advanceTimersByTimeAsync(1000);
    expect(task).toHaveBeenCalledTimes(2);
    stop();
    await vi.advanceTimersByTimeAsync(5000);
    expect(task).toHaveBeenCalledTimes(2);
  });

  it("skips the runs due while the page is hidden", async () => {
    const page = { hidden: true };
    vi.stubGlobal("document", page);
    const task = vi.fn<() => Promise<void>>().mockResolvedValue();
    const stop = poll(task, 1000);
    await vi.advanceTimersByTimeAsync(3000);
    expect(task).not.toHaveBeenCalled();
    page.hidden = false;
    await vi.advanceTimersByTimeAsync(1000);
    expect(task).toHaveBeenCalledTimes(1);
    stop();
  });
});
