import { useEffect, useRef } from "preact/hooks";
import { watchArtwork } from "../artwork";
import { act, auth, bootstrap, clock, state, tab, toast, wsStatus } from "../store";
import { startSocket, stopSocket } from "../ws";
import { classify, windowClass } from "../window";
import { AddSheet } from "./AddSheet";
import { Announcer } from "./Announcer";
import { ChannelSheet } from "./ChannelSheet";
import { Login } from "./Login";
import { MiniPlayer } from "./MiniPlayer";
import { Nav } from "./Nav";
import { Remote } from "./Remote";
import { Settings } from "./Settings";
import { Stats } from "./Stats";
import { Toasts } from "./Toasts";
import { TopBar } from "./TopBar";
import { resumeText } from "../format";
import { api } from "../api";
import { Banner, Button } from "./ui";

/** The signed-in app: a top bar, one screen, and navigation. The layout is
 * chosen by the app's own width (Material window size classes). */
function Shell() {
  const s = state.value;
  const screen = tab.value;
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = root.current;
    if (!el) return;
    const measure = () => { windowClass.value = classify(el.getBoundingClientRect().width); };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // keep the picture of what is playing current, for the player and the mini-player
  const playingId = s?.current?.id ?? null;
  useEffect(() => (playingId ? watchArtwork() : undefined), [playingId]);

  // say so when the channel goes away, whoever made it go
  const channel = s?.channel?.channel_name ?? s?.channel?.channel_id ?? null;
  const was = useRef<string | null>(channel);
  useEffect(() => {
    if (was.current && !channel) toast(`Left ${was.current}`, "info");
    was.current = channel;
  }, [channel]);

  const offline = wsStatus.value === "closed";
  const discordDown = !offline && wsStatus.value === "open" && s && !s.ready;
  return (
    <div ref={root} class="app">
     <div class="frame" data-window={windowClass.value} data-screen={screen}>
      <TopBar screen={screen} />
      <div class="banners">
        {offline && <Banner icon="cloud_off">Can’t reach the Strawberry server. Trying again…</Banner>}
        {s?.resume && !s.channel && (
          <Banner icon="refresh" tone="info"
            action={<Button variant="filled" onClick={() => void act(api.resumeSession)}>Resume</Button>}>
            {resumeText(s.resume)}
          </Banner>
        )}
        {discordDown && <Banner icon="sync">Discord isn’t connected yet. Playback starts once it is.</Banner>}
      </div>
      <main class="main" id="main">
        {screen === "remote" ? <Remote /> : screen === "stats" ? <Stats /> : <Settings />}
      </main>
      {screen !== "remote" && <MiniPlayer />}
      <Nav />
      <Toasts />
     </div>
      <AddSheet />
      <ChannelSheet />
      <Announcer />
    </div>
  );
}

export function App() {
  useEffect(() => { void bootstrap(); }, []);

  useEffect(() => {
    if (auth.value === "in") startSocket();
    else stopSocket();
    return stopSocket;
  }, [auth.value]);

  // Re-render the position display only while playing.
  const playing = state.value?.status === "playing";
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(() => { clock.value = performance.now(); }, 250);
    return () => clearInterval(id);
  }, [playing]);

  return (
    <>
      {auth.value === "unknown" && <div class="splash" aria-busy="true"><span class="md-body-large">Loading…</span></div>}
      {auth.value === "out" && <Login />}
      {auth.value === "in" && state.value && <Shell />}
    </>
  );
}
