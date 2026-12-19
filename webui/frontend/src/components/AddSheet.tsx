import { useState } from "preact/hooks";
import { api } from "../api";
import { checkUrl, isPlaylistOnly, isVideoInPlaylist } from "../format";
import { addOpen, info, tryAct } from "../store";
import { Library } from "./Library";
import { Button, Chip, Icon, Segmented, Sheet, SwitchRow, TextField } from "./ui";

type Source = "link" | "files";

function LinkForm({ onDone }: { onDone: () => void }) {
  const [url, setUrl] = useState("");
  const [next, setNext] = useState(false);
  const [whole, setWhole] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);
  const canPaste = typeof navigator !== "undefined" && !!navigator.clipboard?.readText;

  const check = checkUrl(url);
  const invalid = touched && check === "invalid";
  const playlistChoice = isVideoInPlaylist(url);
  const playlistOnly = isPlaylistOnly(url);

  async function paste() {
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (text) { setUrl(text); setTouched(true); setFailed(null); }
    } catch {
      setFailed("The browser did not allow reading the clipboard. Paste into the field instead.");
    }
  }
  async function submit(e: Event) {
    e.preventDefault();
    if (check !== "valid") { setTouched(true); return; }
    setBusy(true);
    setFailed(null);
    const error = await tryAct(() => api.enqueue({ url: url.trim(), play_next: next, playlist: playlistChoice && whole }));
    setBusy(false);
    if (error) setFailed(error);
    else onDone();
  }

  return (
    <form class="add-form" onSubmit={submit} noValidate>
      <TextField id="add-url" label="Link" leading="link" type="url" inputMode="url" placeholder="https://"
        value={url} autoFocus autoComplete="off"
        onInput={(v) => { setUrl(v); setFailed(null); }}
        error={invalid ? "That is not a web link. It should start with https://" : failed}
        supporting={playlistOnly ? "A playlist: every video in it will be added." : "A video or music link, or a direct link to a file."} />
      <div class="chips">
        {canPaste && <Chip icon="content_paste" onClick={paste}>Paste</Chip>}
        <Chip icon="queue_music" selected={next} onClick={() => setNext(!next)}>Play next</Chip>
      </div>
      {playlistChoice && (
        <SwitchRow checked={whole} onChange={setWhole} label="Add the whole playlist"
          supporting="This video is part of a playlist. Add every video, not only this one." />
      )}
      <Button variant="filled" icon="add" type="submit" loading={busy} disabled={check !== "valid"}>
        {busy ? "Adding" : next ? "Add to play next" : "Add to queue"}
      </Button>
    </form>
  );
}

/** Add something to the queue: a link, or a file from the server's folder. */
export function AddSheet() {
  const browsing = info.value?.media_browsing ?? false;
  const [source, setSource] = useState<Source>("link");
  const close = () => { addOpen.value = false; };
  return (
    <Sheet open={addOpen.value} onClose={close} title="Add to queue">
      {browsing && (
        <Segmented<Source> label="What to add" value={source} onChange={setSource} hideCheck
          options={[{ value: "link", label: "Link", icon: "link" }, { value: "files", label: "Files", icon: "folder" }]} />
      )}
      {source === "files" && browsing ? <Library /> : <LinkForm onDone={close} />}
      {source === "files" && browsing && (
        <p class="md-body-small sheet-note"><Icon name="check" /> Files are added to the end of the queue.</p>
      )}
    </Sheet>
  );
}
