import { info } from "../session";
import { Library } from "./Library";
import { Recents } from "./Recents";
import { Group } from "./ui";

/** Everything that can be queued: what was played lately, and the media folder. */
export function LibraryScreen() {
  const browsing = info.value?.media_browsing ?? false;
  return (
    <section class="screen library-screen" aria-label="Library">
      <Group title="Recently played">
        <Recents empty="Nothing has been played yet." clearable />
      </Group>
      {browsing && (
        <Group title="Files">
          <Library />
        </Group>
      )}
      {!browsing && (
        <p class="note md-body-small">
          Set a media folder (<code>paths.media</code>) to browse files here.
        </p>
      )}
    </section>
  );
}
