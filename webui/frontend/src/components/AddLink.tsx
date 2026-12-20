import { useSignalEffect } from "@preact/signals";
import { useRef, useState } from "preact/hooks";
import { api } from "../api";
import { checkUrl, isVideoInPlaylist, linkNote } from "../link";
import { focusAdd } from "../nav";
import { tryAct } from "../session";
import { Chip, Icon, IconButton } from "./ui";

/** How long the sheet takes to open before the cursor can land in the field. */
const FOCUS_DELAY_MS = 60;
const CLIPBOARD_DENIED = "The browser did not allow reading the clipboard. Paste into the field instead.";

/** Put the cursor in `input` whenever something asks to add a link. */
function useFocusWhenAsked(input: { readonly current: HTMLInputElement | null }): void {
  const seen = useRef(focusAdd.value);
  useSignalEffect(() => {
    if (focusAdd.value === seen.current) return;
    seen.current = focusAdd.value;
    window.setTimeout(() => input.current?.focus(), FOCUS_DELAY_MS);
  });
}

/** The link being typed, its options, and what happens when it is sent. */
function useAddLink(input: { readonly current: HTMLInputElement | null }) {
  const [url, setUrl] = useState("");
  const [next, setNext] = useState(false);
  const [whole, setWhole] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const check = checkUrl(url);
  const choosePlaylist = isVideoInPlaylist(url);

  const edit = (text: string) => {
    setUrl(text);
    setFailed(null);
  };
  const paste = async () => {
    try {
      const text = (await navigator.clipboard.readText()).trim();
      if (!text) return;
      edit(text);
      input.current?.focus();
    } catch {
      setFailed(CLIPBOARD_DENIED);
    }
  };
  const submit = async (e: Event) => {
    e.preventDefault();
    if (check !== "valid" || busy) return;
    setBusy(true);
    setFailed(null);
    const error = await tryAct(() =>
      api.enqueue({ url: url.trim(), play_next: next, playlist: choosePlaylist && whole }),
    );
    setBusy(false);
    if (error) return setFailed(error);
    setUrl("");
    setNext(false);
    setWhole(false);
  };
  return { url, edit, next, setNext, whole, setWhole, busy, failed, check, choosePlaylist, paste, submit };
}

/** Send when there is a link; otherwise offer to paste one, where the browser allows it. */
function Trailing(props: {
  typing: boolean;
  ready: boolean;
  busy: boolean;
  next: boolean;
  onPaste: () => void;
}) {
  if (props.typing) {
    return (
      <IconButton
        icon="add"
        label={props.next ? "Add to play next" : "Add to queue"}
        tone="filled"
        type="submit"
        disabled={!props.ready || props.busy}
      />
    );
  }
  const canPaste = typeof navigator !== "undefined" && !!navigator.clipboard?.readText;
  return canPaste ? (
    <IconButton icon="content_paste" label="Paste from the clipboard" onClick={props.onPaste} />
  ) : null;
}

/** The one way to add a link: paste it here and press Enter. Nothing else has
 * to be opened first; the choices (play next, a whole playlist) appear only
 * once there is a link to choose about. */
export function AddLink() {
  const input = useRef<HTMLInputElement>(null);
  const add = useAddLink(input);
  useFocusWhenAsked(input);

  const typing = add.url.trim().length > 0;
  const invalid = typing && add.check === "invalid";
  const bad = invalid || add.failed !== null;
  const note = add.failed ?? linkNote(add.url);
  return (
    <form class="addlink" onSubmit={add.submit} noValidate>
      <div class={`addbar${bad ? " invalid" : ""}`}>
        <Icon name="link" class="addbar-icon" />
        <input
          ref={input}
          type="url"
          inputMode="url"
          autoComplete="off"
          value={add.url}
          placeholder="Paste a link to add it"
          aria-label="Link to add"
          aria-invalid={invalid || undefined}
          onInput={(e) => add.edit(e.currentTarget.value)}
        />
        <Trailing
          typing={typing}
          ready={add.check === "valid"}
          busy={add.busy}
          next={add.next}
          onPaste={add.paste}
        />
      </div>
      {note && (
        <p class={`addlink-note md-body-small${bad ? " bad" : ""}`} role={bad ? "alert" : undefined}>
          {note}
        </p>
      )}
      {add.check === "valid" && (
        <div class="chips">
          <Chip icon="queue_music" selected={add.next} onClick={() => add.setNext(!add.next)}>
            Play next
          </Chip>
          {add.choosePlaylist && (
            <Chip icon="library_music" selected={add.whole} onClick={() => add.setWhole(!add.whole)}>
              Whole playlist
            </Chip>
          )}
        </div>
      )}
    </form>
  );
}
