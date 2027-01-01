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

  it("goes on past a run whose answer never comes, and ignores it if it does", async () => {
    const lost = later();
    const asked: (() => boolean)[] = [];
    const task = vi.fn<(wanted: () => boolean) => Promise<void>>((wanted) => {
      asked.push(wanted);
      return asked.length === 1 ? lost.promise : Promise.resolve();
    });
    const stop = poll(task, 1000, 5000);
    await vi.advanceTimersByTimeAsync(6000);
    expect(task).toHaveBeenCalledTimes(2);
    expect(asked[0]?.()).toBe(false); // overtaken: its answer is not used
    lost.resolve();
    await vi.advanceTimersByTimeAsync(1000);
    expect(task).toHaveBeenCalledTimes(3);
    stop();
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
