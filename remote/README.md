# Strawberry web remote

A single-user FastAPI + Preact app for driving Strawberry from a phone or browser: pick a voice channel, queue media, skip, pause, seek, change quality.

```sh
(cd ../player && cargo build --release)
export STRAW_PLAYER=$PWD/../player/target/release/straw-player
uv sync --all-packages
uv run strawberry-webui --media-dir ~/Videos     # http://127.0.0.1:8080
```

Configuration is `strawberry.yaml` (`--config` or `STRAWBERRY_CONFIG` to move it); flags beat the file. The token comes from `STRAWBERRY_TOKEN`, `token_file`, or the file itself.

| Flag | |
|---|---|
| `--host`, `--port` | bind address (default `127.0.0.1:8080`) |
| `--media-dir`, `--state-dir` | library folder; where the queue, password hash and session key live |
| `--password` | plain or argon2 hash (also `STRAWBERRY_WEBUI_PASSWORD`) |
| `--reset-password` | forget the stored password and make a new one |
| `--secure-cookies` | set when served over HTTPS |

`strawberry-webui hash-password` prints a hash for the config; `check-config` validates it; `diagnose` surveys this machine's hardware encoders and decoders, prints what works (and why the rest does not), and keeps the advice in the state folder for the remote to use (`--json` for the full survey, to attach to a support request). The same survey runs from Settings > Hardware.

Without a password, one is generated and stored hashed in the state folder. On a terminal it is shown once; when the output is not a terminal (a service or a container, whose output is kept) it is left in `login-password.txt` in the state folder, readable only by you, and only that path is printed. Sessions are signed cookies that survive restarts; logging out is remembered; changing the password ends every session.

Behind a reverse proxy at a prefix (say `https://example.org/strawberry/`), set `web.base_path: /strawberry` (or `STRAWBERRY_WEB__BASE_PATH`), plus `trust_proxy` and `secure_cookies` as fits. The proxy may strip the prefix or pass it on; both work, and the login cookie is scoped to it. Forward WebSocket upgrades for `/api/ws`.

For a phone, bind to your Tailscale address (or `0.0.0.0` on a trusted network), open it, and "Add to Home Screen".

Frontend work: `cd frontend && npm run dev`; `npm run build` writes the shipped `static/`. The HTTP and WebSocket API is in [API.md](API.md).
