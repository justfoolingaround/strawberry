import { describe, expect, it } from "vitest";
import { basePathOf, endpointOf } from "./base";

describe("where the API is", () => {
  it("is at the root when the app is", () => {
    expect(endpointOf("http://host:8080/", "/state")).toBe("/api/state");
  });
  it("follows the prefix a reverse proxy serves the app under", () => {
    expect(endpointOf("https://example.org/strawberry/", "/state")).toBe("/strawberry/api/state");
    expect(endpointOf("https://example.org/a/b/", "/ws")).toBe("/a/b/api/ws");
  });
  it("ignores the query and the page file", () => {
    expect(basePathOf("https://x/strawberry/index.html?tab=stats#top")).toBe("/strawberry/");
  });
});
