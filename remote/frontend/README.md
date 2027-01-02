# strawberry-remote frontend

Vite + Preact + TypeScript (strict) + `@preact/signals`. Talks to the API in `../API.md`.

```sh
npm install
npm run dev      # http://localhost:5173, proxies /api (and the WebSocket) to 127.0.0.1:8080
npm run check    # the standard below: types, lint + format, dead code, tests
npm run format   # apply the formatter and the safe lint fixes
npm run build    # typechecks, then writes ../src/strawberry_remote/web/static (emptied first)
npm run tokens   # regenerate the colour/size tokens and the theme-colour table
npm run icons    # regenerate the icon table from the icons the code names
```

## Layout

```
src/
  types.ts  time.ts  format.ts  link.ts  channels.ts  stats.ts  history.ts  base.ts  describe.ts
                       pure: functions and types, no page, no signals          (the "pure" layer)
  storage.ts  theme.ts  toasts.ts  session.ts  nav.ts  api.ts  ws.ts  artwork.ts  mediasession.ts
                       state: signals, the browser, the server                  (the "state" layer)
  components/          what is drawn
    ui/                stateless widgets (buttons, fields, menus, sheets), exported through ui/index.ts
```

`src/layers.test.ts` enforces the direction `components → state → pure` (and that `components/ui`
imports nothing of the app), the way `lint-imports` does for the Python side. A new module must be
placed in a layer there.

## The standard

The same bar as the Python code: nothing is merged that fails `npm run check`.

| Python | Frontend |
| --- | --- |
| `ruff check` / `ruff format` | `biome check` (lint and format; CSS is linted, not reformatted) |
| `basedpyright`, no `Any` | `tsc` with `strict`, `noUncheckedIndexedAccess`, `exactOptionalPropertyTypes`, `noPropertyAccessFromIndexSignature`, `verbatimModuleSyntax`; `noExplicitAny`, `noNonNullAssertion` |
| `lint-imports` | `src/layers.test.ts` |
| dead code / duplication review | `knip` (unused files, exports, types, dependencies) |
| complexity | Biome's cognitive-complexity rule, at most 15 per function |
| tests | `vitest`: every pure helper has one |

No `biome-ignore`, `@ts-ignore` or `as any`. Four things are switched off in `biome.json`, each with a reason:

- `useLiteralKeys`: it asks for `dataset.theme`, while `noPropertyAccessFromIndexSignature` requires `dataset["theme"]`. The compiler wins.
- `noImportantStyles`: `!important` appears only in the one `prefers-reduced-motion` rule that collapses every animation.
- `noDescendingSpecificity`: the modifier pairs (`.btn-filled`, then `.btn.danger.btn-filled`) are meant to win by specificity.
- `noConsole` in `scripts/`: the generators exist to print.

Where the code is allowed to trust, it says so once: `api.ts` takes the response shapes from `API.md`
as they are (the server checks them with pydantic); `ui/field.tsx` narrows `type` for Preact's
per-input-type typings.
