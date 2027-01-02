import { useSignalEffect } from "@preact/signals";
import { useEffect, useRef } from "preact/hooks";
import { watchArtwork } from "../artwork";
import { installShortcuts } from "../keyboard";
import { installMediaSession, syncMediaSession } from "../mediasession";
import { tab } from "../nav";
import { auth, bootProblem, bootstrap, clock, state, wsStatus } from "../session";
import { toast } from "../toasts";
import { classify, windowClass } from "../window";
import { startSocket, stopSocket } from "../ws";
import { Announcer } from "./Announcer";
import { ChannelSheet } from "./ChannelSheet";
import { LibraryScreen } from "./LibraryScreen";
import { LinkSheet } from "./LinkSheet";
import { Login } from "./Login";
import { MiniPlayer } from "./MiniPlayer";
import { Nav } from "./Nav";
import { Palette } from "./Palette";
import { Remote } from "./Remote";
import { SearchScreen } from "./SearchScreen";
import { Settings } from "./Settings";
import { Shortcuts } from "./Shortcuts";
import { Stats } from "./Stats";
import { Toasts } from "./Toasts";
import { TopBar } from "./TopBar";
import { Banner } from "./ui";

/** The signed-in app: a top bar, one screen, and navigation. The layout is
 * chosen by the app's own width (Material window size classes). */
function Shell() {
  const s = state.value;
  const screen = tab.value;
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = root.current;
    if (!el) return;
    const measure = () => {
      windowClass.value = classify(el.getBoundingClientRect().width);
    };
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

  // the lock screen and headset controls follow what is playing
  useEffect(installMediaSession, []);
  useSignalEffect(syncMediaSession);

  // Ctrl+P, Ctrl+Shift+P and the single keys
  useEffect(installShortcuts, []);

  const offline = wsStatus.value === "closed";
  return (
    <div ref={root} class="app">
      <div class="frame" data-window={windowClass.value} data-screen={screen}>
        <TopBar screen={screen} />
        <div class="banners">
          {offline && <Banner icon="cloud_off">Can’t reach the Strawberry server. Trying again…</Banner>}
        </div>
        <main class="main" id="main">
          {screen === "remote" ? (
            <Remote />
          ) : screen === "search" ? (
            <SearchScreen />
          ) : screen === "library" ? (
            <LibraryScreen />
          ) : screen === "stats" ? (
            <Stats />
          ) : (
            <Settings />
          )}
        </main>
        {screen !== "remote" && <MiniPlayer />}
        <Nav />
        <Toasts />
      </div>
      <ChannelSheet />
      <Palette />
      <LinkSheet />
      <Shortcuts />
      <Announcer />
    </div>
  );
}

/** How often the position display refreshes while playing. */
const CLOCK_TICK_MS = 250;

export function App() {
  useEffect(() => {
    void bootstrap();
  }, []);

  // the socket is open exactly while signed in
  useSignalEffect(() => {
    if (auth.value === "in") startSocket();
    else stopSocket();
    return stopSocket;
  });

  // Re-render the position display only while playing.
  const playing = state.value?.status === "playing";
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(() => {
      clock.value = performance.now();
    }, CLOCK_TICK_MS);
    return () => clearInterval(id);
  }, [playing]);

  return (
    <>
      {auth.value === "unknown" && (
        <div class="splash" aria-busy="true">
          {bootProblem.value ? (
            <p class="md-body-large" role="status">
              Can’t reach the Strawberry server. Trying again…
              <br />
              <span class="md-body-small">{bootProblem.value}</span>
            </p>
          ) : (
            <span class="md-body-large">Loading…</span>
          )}
        </div>
      )}
      {auth.value === "out" && <Login />}
      {auth.value === "in" && state.value && <Shell />}
    </>
  );
}
