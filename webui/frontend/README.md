# strawberry-webui frontend

Vite + Preact + TypeScript (strict) + `@preact/signals`. Talks to the API in `../API.md`.

```sh
npm install
npm run dev     # http://localhost:5173, proxies /api (and the WebSocket) to 127.0.0.1:8080
npm test        # vitest: time formatting, interpolation, scrub mapping, reorder helpers
npm run build   # typechecks, then writes ../src/strawberry_webui/static (emptied first)
npx tsc --noEmit
```

Layout: `src/api.ts` (typed fetch, `ApiError`), `src/store.ts` (signals, toasts, auth),
`src/ws.ts` (socket + backoff), `src/time.ts` (pure helpers), `src/components/*`.
