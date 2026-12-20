import { parse } from "valibot";
import { afterEach, expect, it, vi } from "vitest";
import { addChosen, addLink, cancelLink, pendingLink } from "./addLink";
import { ApiError, api } from "./api";
import listing from "./fixtures/listing.json";
import single from "./fixtures/listing-single.json";
import stateFixture from "./fixtures/state.json";
import { batchRequest } from "./selection";
import { state, wsStatus } from "./session";
import { toasts } from "./toasts";
import { StateSchema } from "./types";

const url = "https://example.org/watch?list=a&part=1";
const answer = parse(StateSchema, stateFixture);

afterEach(() => {
  cancelLink();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  toasts.value = [];
  state.value = null;
  wsStatus.value = "connecting";
});

it("checks the escaped link before adding one search hit with its title and position", async () => {
  vi.stubGlobal("document", { baseURI: "https://example.org/app/" });
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(Response.json(single))
    .mockResolvedValueOnce(Response.json(answer));
  vi.stubGlobal("fetch", fetch);
  expect(await addLink(url, { title: "Song", playNext: true })).toBe(true);
  expect(fetch).toHaveBeenNthCalledWith(
    1,
    `/app/api/listing?url=${encodeURIComponent(url)}`,
    expect.objectContaining({ method: "GET" }),
  );
  expect(fetch).toHaveBeenNthCalledWith(
    2,
    "/app/api/queue",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ url, play_next: true, title: "Song" }),
    }),
  );
  expect(state.value).toEqual(answer);
});

it("does not enqueue a late single answer after dismissal", async () => {
  const read = vi.spyOn(api, "listing").mockResolvedValue(single);
  const enqueue = vi.spyOn(api, "enqueue").mockResolvedValue(answer);
  const done = addLink(url);
  cancelLink();
  expect(await done).toBe(false);
  expect(read.mock.calls[0]?.[1]?.aborted).toBe(true);
  expect(enqueue).not.toHaveBeenCalled();
});

it("reports listing failures without enqueueing", async () => {
  vi.spyOn(api, "listing").mockRejectedValue(new ApiError(502, "Could not read files"));
  expect(await addLink(url)).toBe(false);
  expect(toasts.value[0]?.message).toBe("Could not read files");
  expect(pendingLink.value).toBeNull();
});

it("waits for a choice, keeps a failed batch open and sends a retry only once", async () => {
  wsStatus.value = "open";
  vi.spyOn(api, "listing").mockResolvedValue(listing);
  const send = vi
    .spyOn(api, "enqueueMany")
    .mockRejectedValueOnce(new ApiError(422, "Unavailable"))
    .mockResolvedValue(answer);
  const done = addLink(url, { playNext: true });
  await Promise.resolve();
  expect(pendingLink.value).toMatchObject({ kind: "choosing", playNext: true });
  expect(send).not.toHaveBeenCalled();
  const request = batchRequest(listing, true);
  await addChosen(request);
  expect(pendingLink.value).toMatchObject({ error: "Unavailable" });
  const retry = addChosen(request);
  expect(pendingLink.value).toMatchObject({ saving: true, error: null });
  await Promise.all([retry, addChosen(request)]);
  expect(send).toHaveBeenCalledTimes(2);
  expect(await done).toBe(true);
  expect(pendingLink.value).toBeNull();
  expect(toasts.value).toEqual([]);
});

it("uses a local count when the socket is down", async () => {
  vi.spyOn(api, "listing").mockResolvedValue(listing);
  vi.spyOn(api, "enqueueMany").mockResolvedValue(answer);
  const done = addLink(url);
  await Promise.resolve();
  await addChosen(batchRequest(listing, false));
  expect(await done).toBe(true);
  expect(toasts.value[0]?.message).toBe("Added 4 items");
});

it.each(["late listing", "late failure"])("ignores a %s when a new link replaces a read", async (outcome) => {
  const read = vi.spyOn(api, "listing").mockResolvedValue(listing);
  if (outcome === "late failure") read.mockRejectedValueOnce(Error("old failure"));
  const first = addLink(url);
  const second = addLink("https://example.org/new");
  expect(read.mock.calls[0]?.[1]?.aborted).toBe(true);
  await Promise.resolve();
  expect(pendingLink.value).toMatchObject({ kind: "choosing", url: "https://example.org/new" });
  cancelLink();
  expect(await Promise.all([first, second])).toEqual([false, false]);
  expect(toasts.value).toEqual([]);
});

it("rejects duplicate reads and single adds, then allows retry after a failed POST", async () => {
  const read = vi.spyOn(api, "listing").mockResolvedValue(single);
  const send = vi.spyOn(api, "enqueue").mockRejectedValueOnce(Error("offline")).mockResolvedValue(answer);
  const first = addLink(url);
  const repeated = addLink(url);
  await Promise.resolve();
  expect(await addLink(url)).toBe(false);
  expect(await repeated).toBe(false);
  expect(await first).toBe(false);
  expect(read).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledTimes(1);
  expect(toasts.value[0]?.message).toContain("offline");
  expect(await addLink(url)).toBe(true);
});

it("does not treat a sign-in challenge as a successful batch", async () => {
  vi.spyOn(api, "listing").mockResolvedValue(listing);
  const send = vi.spyOn(api, "enqueueMany").mockRejectedValue(new ApiError(401, "Sign in"));
  const done = addLink(url);
  await Promise.resolve();
  expect(await addLink("other")).toBe(false);
  await addChosen({ items: [] });
  expect(send).not.toHaveBeenCalled();
  await addChosen(batchRequest(listing, false));
  expect(pendingLink.value).toBeNull();
  expect(await done).toBe(false);
  expect(toasts.value).toEqual([]);
});

it("keeps a retryable error even for an empty server message", async () => {
  vi.spyOn(api, "listing").mockResolvedValue(listing);
  vi.spyOn(api, "enqueueMany").mockRejectedValue(new ApiError(500, ""));
  const done = addLink(url);
  await Promise.resolve();
  await addChosen(batchRequest(listing, false));
  expect(pendingLink.value).toMatchObject({ saving: false, error: "The request failed." });
  cancelLink();
  expect(await done).toBe(false);
});

it("does not let a dismissed batch close a new chooser", async () => {
  vi.spyOn(api, "listing").mockResolvedValue(listing);
  vi.spyOn(api, "enqueueMany").mockResolvedValue(answer);
  const first = addLink(url);
  await Promise.resolve();
  const post = addChosen(batchRequest(listing, false));
  cancelLink();
  const second = addLink("other");
  await post;
  expect(pendingLink.value).toMatchObject({ kind: "choosing", url: "other" });
  cancelLink();
  expect(await Promise.all([first, second])).toEqual([false, false]);
});
