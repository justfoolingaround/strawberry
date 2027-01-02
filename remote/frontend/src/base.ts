/**
 * Where the app lives. It is served at a folder of its own (`/`, or `/strawberry/`
 * behind a reverse proxy), and every asset is relative to that folder, so the
 * API is too: nothing here has to be told the prefix.
 */
export function basePathOf(pageUrl: string): string {
  return new URL("./", pageUrl).pathname;
}

export function endpointOf(pageUrl: string, path: string): string {
  return `${basePathOf(pageUrl)}api${path}`;
}

export function endpoint(path: string): string {
  return endpointOf(document.baseURI, path);
}
