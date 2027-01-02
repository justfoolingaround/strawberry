import { useState } from "preact/hooks";
import { ApiError, api } from "../api";
import { bootstrap } from "../session";
import { Button, TextField } from "./ui";

export function Login() {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: Event) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(password);
      setPassword("");
      await bootstrap();
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.status === 401
            ? "That password is not right"
            : err.detail
          : String(err),
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <main class="login">
      <form class="login-card" onSubmit={submit}>
        <img src="./icon.svg" alt="" width="64" height="64" />
        <h1 class="md-headline-medium">Strawberry</h1>
        <p class="md-body-large login-sub">Sign in to the remote</p>
        <TextField
          id="pw"
          label="Password"
          type="password"
          autoComplete="current-password"
          autoFocus
          required
          value={password}
          onInput={setPassword}
          error={error}
        />
        <Button variant="filled" type="submit" loading={busy} disabled={!password}>
          {busy ? "Signing in" : "Sign in"}
        </Button>
      </form>
    </main>
  );
}
