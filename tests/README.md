# Tests

```sh
uv run pytest                      # whole suite, four workers, random order
uv run pytest tests/test_wire.py -n 0   # one file, in this process
uv run pytest -p no:randomly       # fixed order
```

The suite needs no network, no Discord account and no ffmpeg binary. Media is
generated (`support/media.py`), Discord is `support/fake_discord.py`, and
`conftest.py` blocks the YouTube quick route so a test cannot reach the
internet.

Things worth knowing:

- **Media time is sped up** for tests that wait on playback (`fast_time`,
  `support/clock.py`). A test that needs real time carries `@pytest.mark.real_time`.
- **Hypothesis** runs with a fixed profile (`suite` in `conftest.py`: derandomized,
  no example database), so a failure reproduces.
- **Fixtures** in `fixtures/` are small captures: a 150-frame AV1 stream, an
  encoder probe clip, and real InnerTube replies (`innertube/`).
- **Coverage and mutation**: `uv run pytest --cov=strawberry --cov-branch`, and
  `mutmut` for the pure modules (rtp/packetize, bitstream, pacing, queue).

## A test never encodes a bug

If a test fails because the code is wrong, the code is wrong: the test keeps
asserting the correct behaviour, and the problem is written down here. Do not
loosen an assertion to make a defect pass, and do not pin today's wrong output.
A known defect may be marked `xfail` with the reason, so the test starts
failing the day it is fixed.

### Bugs found while testing, and fixed

Each was found by a test that asserts the correct behaviour; the test failed
first, then the source was fixed.

- **A full sound buffer ended the buffering screen while the picture came.**
  `buffer_complete` counted any full buffer as "nothing more will come", but
  a full buffer holds up only its own file's reader. With the sound in a file
  of its own (YouTube), the player resumed, starved and looped every 2.5 s.
  (`test_audio_only.py::test_a_full_sound_buffer_holds_up_the_picture_only_from_the_same_file`)
- **The last picture of a piped H.264 stream lost its slice.**
  `NalPacketIterator` kept the NAL unit after the final start code in its buffer
  and never let it out at the end of the stream, so the system ffmpeg encoder's
  last picture came out as a delimiter and an SEI. The end now flushes it.
  (`test_accel.py::test_the_last_nal_unit_of_a_stream_is_kept_at_its_end`)
- **A device survey from another architecture was trusted.** `fits_here`
  compared the survey version, core count, PyAV and libavcodec, not the machine.
  (`test_diagnostics.py::test_a_survey_made_elsewhere_is_ignored_and_says_so`)
- **A rate below every measured one fell back to 480p.** `Recommendation.best`
  only looked at points at that rate or lower, though a point makes any lower
  rate too: auto at 15 fps on a 1080p30 device streamed 854x480.
  (`test_diagnostics.py::test_a_lower_rate_than_any_measured_keeps_the_size_the_device_makes`)
- **A device that kept up with nothing still fetched 1080p.** `max_height`
  ignored an empty survey while the stream fell back to 480p.
  (`test_diagnostics.py::test_a_device_that_keeps_up_with_nothing_fetches_no_more_than_it_sends`)
- **A hand-picked 1080p with an automatic rate streamed 1080p60.** The survey
  cut "auto" quality to 720p60, then the chosen size was put back without
  cutting the rate to what 1080p was measured at (30 on a Pi).
  (`test_diagnostics.py::test_a_chosen_size_gets_the_rate_measured_at_that_size`)
- **A survey stopped during its last probe was kept and applied.**
  (`test_diagnostics.py::test_a_survey_cancelled_during_its_last_probe_is_not_kept`)
- **Skip did nothing while an item was opening.** The item's interrupt was made
  only once it had opened, so a Skip during a slow open (a torrent finding
  peers) was accepted and ignored. A source that opens after the skip is closed.
  (`test_webui_playback.py::test_skip_works_while_an_item_is_still_opening`)
- **A batch of links was logged whole.** A command's list argument went through
  `str()`, so query strings, magnets with their trackers and `user:pass@` hosts
  reached the log. (`test_logging.py::test_nested_arguments_keep_no_links_passwords_or_secrets`)
- **Survey progress carried the scratch clip's path** (the temp folder) to the
  remote and the log; only the kept results were scrubbed.
  (`test_probe.py::test_probes_run_at_the_stream_s_bitrate_and_report_no_private_paths`)
- **A probe that answered, then crashed, counted as a measurement**; so did an
  answer for another job. (`test_probe.py::test_an_answer_that_cannot_be_trusted_is_a_failure`)
- **A system encoder that stopped reading hung the player.** The write blocked
  forever, so the software fallback never ran; a watchdog now kills it.
  (`test_accel.py::test_a_system_encoder_that_stops_is_killed_and_says_so`)
- **The torrent being played could be evicted.** Opening a torrent again did
  not mark it used, and the bridge dropped the oldest ready torrent regardless
  of whether it was being played or read.
  (`test_torrent_bridge.py::test_browsing_other_torrents_never_drops_the_one_held_for_playback`,
  `::test_a_torrent_still_being_read_is_kept_after_release_until_reading_stops`)
- **One over-long line from the bridge hung every later torrent call.** The
  reader died, the pipe filled, and the restart's `wait()` never returned while
  holding the start lock. (`test_torrent_engine.py::test_a_bridge_whose_output_nobody_reads_is_still_reaped`,
  `::test_lines_longer_than_the_reader_limit_are_skipped_not_fatal`)
- **A bridge that was alive but not answering was never replaced.**
  (`test_torrent_engine.py::test_a_bridge_that_stops_answering_is_replaced_on_the_next_request`)
- **Torrent subtitles were read only partly**, and their errors could carry the
  signed address. (`test_torrent_subtitles.py`)
- **A network source that sent nothing blocked forever** (no open or read
  deadline). (`test_source_network.py::test_a_server_that_never_sends_fails_the_open`)
- **A source that broke part-way looked like its end**, so the queue moved on
  as though it had finished. (`test_source_lifecycle.py::test_a_worker_that_breaks_fails_the_readers_instead_of_ending_them`)
- **Remuxing at half the rate dropped every other packet**, sending pictures
  that referenced missing ones (a wire bug).
  (`test_source_lifecycle.py::test_halving_a_remuxable_clip_reencodes_and_every_picture_is_right`)
- **The headless player opened its source on the event loop it waited on.**
  (`test_headless.py::test_a_looked_up_source_opens_without_blocking_the_loop`)
- **A source's shutdown could close containers under a running worker.**
  (`test_source_lifecycle.py::test_close_never_pulls_a_container_from_under_a_worker`)
- **A media handshake that failed left its connection running** (UDP, pacer,
  tasks); only the socket was closed. (`test_e2e_crypto.py::test_an_unusable_cipher_fails_fast`)
- **A Go Live connection lost for good went unnoticed** while the gateway
  lived. (`test_webui_playback.py::test_a_lost_go_live_connection_is_reopened_and_the_item_carries_on`)
- **A source that kept failing was retried forever.**
  (`test_playback.py::test_a_source_that_keeps_failing_is_given_up_on`,
  `test_webui_playback.py::test_an_item_that_keeps_failing_says_so_and_the_queue_moves_on`)
- **A magnet over 2,048 characters could not be queued.**
  (`test_webui_api.py::test_only_http_urls_can_be_queued`)
- **Auto quality sent a 1080p60 file as 720p60 on a Pi**, a move (scaling)
  the survey never measured; it runs at 0.8x there.
  (`test_diagnostics.py::test_a_big_source_goes_out_as_what_was_measured_from_a_big_source`)
- **A logged-out session came back at the last instant of its life.**
  `Authenticator.valid` accepts a token while `expires >= now`, but the
  revocation list only held a logout while `until > now`, so at exactly the
  expiry time a logged-out token was accepted again. `Revocations` now holds a
  logout through the same instant (`>=`).
  (`test_credentials.py::test_a_login_lasts_through_its_last_second_and_a_logout_does_too`)
- **VP9 profile 3 frame type.** `VP9Packetizer.is_inter_frame` read
  `frame_type` from the second byte for profile 3; the spec puts it in the first
  byte, one bit after a reserved bit. Our encoder only emits profile 0, so it
  never showed, but a profile 3 stream would have been marked inter/key wrongly.
  (`test_packetizers.py::TestVp9FrameType`)

- **DAVE nonce order at the start of a stream.** DAVE numbers a frame when it is
  encrypted. A receiver accepts frames a little out of order (it tracks the
  nonces it skipped), but only after its first frame: if that is a later nonce,
  every earlier one is rejected. Audio skips the video pacer, so when video was
  encrypted first, audio could reach the viewer first and the first key frame
  was dropped. Two threads also interleaved "encrypt" and "submit". Now encrypt
  and submit are one step (`send_order`), and `Pacer` queues audio behind video
  already submitted until that has gone out, at the start and after every DAVE
  key change (`arm_order`); otherwise audio is still immediate. The cost is that
  audio waits for the first frame's paced packets. It could be reproduced only
  as a rare failure under load; the reorder itself is covered by
  `test_pacer.py` and `test_sinks.py`, which fail without the fix.
  Not checked against a real Discord client.
- **`wire.ffmpeg_args` / `--ffmpeg-arg` did nothing.** The in-process encoder
  replaced the ffmpeg command line, so the setting was accepted, carried down and
  ignored. Removed from the settings, the CLI and the source interfaces; a
  configuration file that still sets it is now rejected like any unknown key.
- **Log redaction of IPv6.** `::ffff:203.0.113.9` kept its `::ffff:` prefix, and
  addresses starting with `::` were not masked. A mapped address now becomes the
  same tag as the plain IPv4 address, and `::2001:db8:7` is masked; `::1` and a
  mapped loopback stay readable. (`test_logging.py`)
- **Sources already in the stream's codec were re-encoded.** A 1080p60 H.264
  file with no B-frames was cut to 1080p30 and re-encoded on a Pi, because the
  planner only planned re-encodes; a seek or resume also always re-encoded. Such
  an item is now sent as it is, at its own size, from the key frame at or before
  the position asked for, and the idle stream returns to its usual size after.
  (`test_diagnostics.py`, `test_source_lifecycle.py`, `test_seek.py`,
  `test_webui_playback.py`)
- **A passed-through MP4 ran ahead unpaced.** The Annex-B branch of the remux
  path never ticked the producer's pacer, so it read as fast as the buffer let
  it. (Found in review.)
- **Private links on the stream and in logs.** A lookup that failed put the whole
  query (a magnet with its trackers, a signed URL, a link's password) into the
  error, which was drawn on the status screen everyone in the call sees, sent as
  a notice and logged. Errors, notices and the status screen now show a link's
  host and a magnet's short hash only; every log line drops credentials, query
  strings and trackers. A link with nothing after its last slash was titled by
  its `user:password@host`; now by its host. (`test_privacy.py`,
  `test_logging.py`)
- **An ended item could leave the queue waiting forever.** The last track set
  "finished" after letting go of the lock, so a callback added in that gap was
  queued and never called. A track ending just as the item was repositioned also
  counted against the new position. (`test_playback.py`)
- **A track that gave up waited for the other.** A failing picture with a live
  sound track kept the failed item going indefinitely; the whole playback now
  ends at once, saying why. (`test_playback.py`)
- **The system encoder's watchdog had holes.** It quit as soon as ffmpeg closed
  its output, leaving a producer blocked on a child that lived on and read no
  more; a child letting out one picture now and then hid a growing backlog; and
  a finish that failed or hung lost the end of the stream silently. It now watches
  until the child is ended on purpose, judges the oldest picture still held, and
  a failed finish raises. (`test_accel.py`)
- **V4L2 pictures came back 4294 s late.** For a file whose first packets sit
  below zero (an MP4 cut from a longer one), the Pi's V4L2 decoder handed times
  back shifted by 2^32 us. The rate cut, seeking, the times sent and the decoder's
  own pacing (which guards against the wedge past ~16 packets) all read them. The
  decoder wrapper now gives each picture its packet's time. It also drops the
  pictures of packets the container says to discard, which the software decoder
  drops and V4L2 showed (0.9 s of run-up). (`test_accel.py`)
- **Scaling a hardware-decoded picture forced software decoding.** Reading V4L2
  memory is slow, so any scaled source was decoded on the CPU (3 cores on a Pi for
  1080p60). Each kept picture is now copied out once and scaled.
  (`test_copyout.py`)
- **Certificates were never checked.** Every network open ran with TLS
  verification off (FFmpeg finds no certificates of its own, so it had been
  switched off rather than given some), so anyone between here and a media host
  could serve the stream. Verification is on, against certifi's authorities.
  (`test_source_network.py`)
- **Incognito from the configuration was not applied.** It took effect only when
  switched on later, so the log named what played and the history kept it.
  (`test_privacy.py`)
- **A new password went into kept output.** Under a service manager or a
  container, printing it once meant keeping it in a log. Off a terminal it is now
  left in a file only the user can read. (`test_credentials.py`)
- **Skip and stop could not reach a waiting sender.** One waiting on a stalled
  source stayed in its buffer until the source sent something or the 90 s network
  deadline failed it; one waiting for a timestamp that jumped ahead slept the
  whole jump; the first-frame gate held its 10 s through a stop; a frame due just
  after a stop was still sent; and the stop joined the senders on the event loop,
  freezing it for each one stuck in a native read. (`test_letting_go.py`)
- **The buffering screen could stay up for good.** It waited for seconds of
  bytes at the planned bitrate, and nothing told it when no more could come: the
  held item reached its end (a torrent two seconds from the end), failed behind
  the slate, or filled its buffer at a low bitrate. A buffer now says when it is
  complete, and the screen comes down; it is not put up for one either.
  (`test_buffer.py`, `test_webui_stall.py`, `test_stall.py`)
- **A refused token was sent again forever.** A fatal close (a rejected token,
  refused intents) was retried every 30 s for as long as the remote ran, which
  cannot help and is the kind of repeated failed login that gets noticed. A
  connection that was never ready now stops at the first refusal; one that
  worked gets one more try. (`test_webui_unit.py`)
- **The audio mode stopped partway through a video.** It built the whole
  picture pipeline and never read it; once the unread pictures filled their
  buffer, the one thread reading the file waited for good and the sound stopped.
  The picture is now never decoded in that mode (a second file of pictures is
  not even read). A video without sound started a playback with no track at all,
  which nothing could end; it is refused, and the queue goes on. Files of sound
  alone are no longer offered from torrents, since they cannot be opened.
  (`test_audio_only.py`, `test_torrent.py`)
- **A source that failed after a moment was retried for ever.** 30 frames (0.6 s
  of sound) counted as a recovery, so a corrupt stretch that played a little and
  failed never ran out of tries; failures of one position also counted against
  the next. Recovery now takes 10 s of sending, each position starts its own
  count, and a live source that only ever ends cleanly has ended rather than
  failed. (`test_playback.py`)
- **A skipped item could still act.** One skipped while it opened and then
  failed put its error on the item playing by then; one whose opening and skip
  landed together was played anyway; one skipped or stopped while its subtitles
  were found kept its source (decoder, encoder, buffers) open.
  (`test_skip_while_opening.py`)
- **A measurement of a 1080p source spoke for a 4K one.** The survey's
  conversions were matched by the size they made alone, so one measured from
  1080p60 chose the pipeline and size for any source. A conversion now applies
  only to sources no wider, taller or faster than the one it was measured on; a
  source bigger than any measured gets the least demanding conversion; and a
  source wider than the stream is not taken as sent whole. (`test_diagnostics.py`)
- **A system encoder slow to start could be killed once it answered.** The
  pictures written while it opened the device were already old when its first
  picture came out, so the stall rule fired on a healthy encoder when it did not
  empty that backlog within one check (seen as a flaky test under load). They now
  age from its first answer. (`test_accel.py`)
- **Torrent holds followed lookups, not playback.** The last two lookups were
  held, so stopping, skipping, a failed item or one opened ahead and dropped kept
  its torrent, and one file of a season pack ending could let go of the next. The
  bridge also marked a torrent held before its file was selected, so a request
  that failed there, or whose answer was lost or given up on, held it for good.
  The item's source now lets go when it is done with, a torrent is let go once
  no file of it is playing, and a failed request lets go of what it may have
  held. (`test_torrent_extension.py`, `test_torrent_bridge.py`,
  `test_link_lifetime.py`)
- **A stream that kept dropping was reopened forever.** Each Go Live drop reopened
  the stream at once with no limit, and a voice resume counted as done once sent,
  so a server that took every RESUME and hung up kept the client resuming. Now a
  reopen waits longer after each recent drop, the third drop in three minutes
  stops playback with the item kept at the front of the queue, a skip during the
  wait is honoured, and three resumes Discord never confirms end the session.
  (`test_stream_drops.py`, `test_e2e_voice.py`)
- **A reopened stream forgot the pause and seeked a live stream.** After a drop
  (or a settings change) the item came back playing even if it was paused, and a
  live stream was told to seek to a position that means nothing to a new
  connection. Now the pause carries over and a live stream rejoins where it is.
  (`test_stream_drops.py`)
- **A survey in voice-only mode started a Go Live.** After a survey the idle
  stream was "brought back" without checking the mode, so a voice-only session
  began streaming. The stream manager now refuses voice-only outright.
  (`test_webui_diagnostics.py`)
- **Incognito and link cleaning missed whole outputs.** The state trail logged
  every title incognito or not; an exception's text and its causes were written
  past the cleaning; the structured log kept raw fields; titles reached the
  status screen uncleaned; a malformed link (`https://[x`) made the cleaning
  raise; a magnet in capitals was not recognised; and picking up the last session
  could turn incognito off over the configuration. (`test_logging.py`,
  `test_privacy.py`, `test_webui_session.py`)
- **Artwork skipped the certificate check.** The still taken for audio-only
  artwork opened links itself, without the verified options playback uses. Every
  open now gets the same options; a trusted certificate opens as a control.
  (`test_source_network.py`)
- **Pass-through could outrun the wire and start on the wrong picture.** A
  source averaging up to 1.5 times the budget passed through, past the 1.4 times
  the pacer sends at, so its queue grew without end; 10-bit and 4:4:4 H.264 went
  out as it was; a seek snapped back to the first key frame skipped the re-seek
  and sent the picture after it first; and a live stream joined between key
  frames sent pictures referring to ones never sent. (`test_diagnostics.py`,
  `test_source_lifecycle.py`)
- **A source failing at the same place was retried for ever.** Ten seconds of
  media sent counted as recovered even when each reopening replayed the same
  stretch from the start; and with no picture the reopening asked the empty
  picture buffer where it had got to, so it always started over. Recovery now
  has to get past where the last runs failed, and the sound alone reopens where
  it was. (`test_playback.py`, `test_source_lifecycle.py`)
- **Torrent holds still leaked or dropped one in use.** A file that would not
  open after its torrent was held left no source to let it go; the same link
  queued twice shared one hold; a third torrent let go of one still playing; the
  release after a cancelled request could land after a newer request's hold;
  and opening the next episode ahead deselected the one playing in the bridge.
  Holds now count sources per link, a failed open lets go, requests for one
  torrent take turns, the limit is only a logged safety net, and every file
  asked for stays selected until the torrent is let go. (`test_link_lifetime.py`,
  `test_torrent_extension.py`, `test_torrent_bridge.py`)
- **Each item left a gateway watcher behind.** The wait on the gateway was
  shielded as a fresh task per item, which outlived the item; a server up for
  weeks gathered one per item played. (`test_gateway_watch.py`)
- **A reset session left an idle stream open.** The stream kept open between
  items outlived the Discord session it rode on, and the remote said "live".
  (`test_webui_session.py`)
- **Runners could lose an item or undo each other.** An item queued while the
  last one's stream closed was left unplayed, and stopping one runner cleared
  the state of the next one started meanwhile. (`test_runner_handover.py`)
- **A silent video sought far in waited as long as the seek.** The silence
  standing in for its sound counted from zero on every run, and a run starts at
  the earlier of the two tracks, so after a seek to 60 s the picture (and the
  position shown) waited a minute. The silence now carries no timestamps and is
  paced by count. (`test_silent_seek.py`)
- **A token refused after logging in was tried for ever.** A session that had
  logged in made the next refusal count as a first, and reset the backoff, so a
  revoked token reconnected without end. Now three refused sessions in a row
  stop it, and only a session that lasted resets the backoff.
  (`test_webui_unit.py`)
- **A healthy system encoder was killed while we waited.** It holds its last
  picture until the next arrives; while a full buffer kept us from giving it one,
  that picture aged and the watchdog killed it. Pictures it holds during a pause
  of ours now wait from when we carry on, and a write is aged from its first
  answer. (`test_accel.py`)
- **An item could be played on a pair that failed at its size.** One decoder
  was chosen for every point because it saved CPU at one; an item sent whole at
  a point where only software decoding kept up was decoded in hardware, and a
  source bigger than any measured conversion took the same global pair. Now an
  item sent whole takes the pair qualified at its size, and an unmeasured
  conversion decodes in software with that size's encoder. (`test_diagnostics.py`)
- **The end of the sound was thrown away.** At the end the resampler's last
  samples were dropped and the decoder's never asked for, so a 44.1 kHz file
  lost its last packet of sound. Now the decoder, the resampler and the encoder
  are drained in turn. (`test_audio_only.py`)
- **Skip-decode could leave out what the decoder needed.** A packet was judged
  by its slices alone, so one that also carried new parameter sets, or whose
  lengths did not add up, went undecoded; and after a missing picture, the one
  the cadence would keep instead was skipped for sitting in an odd slot. Now
  only packets read to their end holding nothing but unreferenced slices (and
  SEI, delimiters, filler) are skipped, and never right after a gap.
  (`test_source_lifecycle.py`)
- **Autoplay queued what followed an item that was gone.** The lookup for what
  follows A could land after a stop, or behind another item that had started
  meanwhile, and once A had ended nothing started what it found. Now the answer
  is kept only while A still owns it, and it starts the queue if A has ended.
  (`test_autoplay.py`)
- **A skip while the sound opened still showed the item playing.** In the audio
  mode a skip during opening only settled the item's end, so it was shown as
  playing before it ended. Now it is looked at as soon as the sound is open.
  (`test_audio_only.py`)
- **A buffered seek could move the picture and not the sound.** The picture's
  reader was moved first, then the sound's landing was found trimmed; the seek
  failed with the picture already moved. Both landings are now checked, under
  the lock they share, before either moves. (`test_source_lifecycle.py`)
- **Changing subtitles on the buffering screen restarted from the wrong place.**
  It ended the stall first and then read the position, which by then was the
  slate's. The item's position is now taken first. (`test_stall.py`)
- **A stale sender could eat the first picture of a new run.** A buffer handed
  out an entry that was waiting before it checked whether the reader had been
  told to let go, so a sender from before a switch could take the new run's
  first picture (its key frame, often). The check now comes first.
  (`test_buffer.py`)
- **A pause during the last short wait let one more frame out.** Pause was
  checked before the last sleep before a send, not after it. A frame now waits
  through a pause that began while it slept. (`test_playback.py`)
- **The stream's size was chosen for a stream that was not played.** With two
  video streams, the size and hardware were chosen for the biggest while the
  first was decoded. Every policy now looks at the first.
  (`test_webui_diagnostics.py`)
- **A Twitch variant with no stated frame rate counted as a slow one.** A
  missing FRAME-RATE read as 0, so a 1080p variant that may be 60 fps passed
  on a device that keeps up with 1080p30 only. Only a 60 fps point takes it now.
  (`test_twitch_live.py`)
- **A reopen whose sound failed left the picture's container open.** It is
  closed before acquiring afresh. (`test_source_lifecycle.py`)
- **Why an item failed was wiped off the stream at once.** The error slate was
  drawn, then the return to the slate, and the queue winding down, drew the
  idle one over it. It now stays until the next item opens or playback is
  stopped. (`test_webui_playback.py`)
- **Queued items lost being from an adult source.** Items from a listing, and
  items restored from a saved session, had no site and were never marked adult,
  so the screens and the lock screen showed them unblurred. Both now ask the
  extensions, as a single link always did. (`test_webui_api.py`)
- **A restored session queued adult links while adult sources were off.** A
  saved session is now restored without them, as such a link is refused when
  added. (`test_webui_api.py`)
- **The web remote trusted stale answers.** Hardware polls could overwrite the
  answer to a start or stop; a hung request left buttons disabled; pipelines
  without the server's headroom were shown as working; progress ran on while
  buffering or disconnected; an unreachable server was shown as a failed login;
  leaving search while it loaded left it loading for good; polls overlapped; and
  incognito still handed titles and artwork to the phone's lock screen.
  (frontend: `deviceSurvey`, `diagnostics`, `session`, `searching`, `usePolling`,
  `mediasession`, `ws` tests)

### Open issues found while testing

- **Audio-only torrent files.** The torrent extension offers `.mp3`, `.flac`
  and the like, but the source needs a video stream, so they fail to open.
  Either an audio-only pipeline comes, or those suffixes go.
- **A lost Go Live connection while idle** (the status screen only) is not yet
  noticed; during an item it is, and the stream is reopened.
- **A Twitch ad hold longer than about 85 s** (`ad_break_wait` above the
  default 60) hits the 90 s network read deadline.
- **A dead network source costs up to three 90 s attempts** before it is
  reported; there is no overall acquisition deadline yet.
- **Dead code removed.** `VideoCodec.container`, `variants`/`encoder_for`
  (hardware-encoder variants nothing used), `EncoderSpec`/`WireSpec` and the
  `.encoding`/`.wire` views, and the ffmpeg-only `-bsf:v *_metadata=aud=insert`
  arguments: no production code read them (nothing here runs ffmpeg). The
  options handed to the in-process encoder are identical for every codec,
  profile, preset and CRF. vulture's other findings (`Record`, `Rational`,
  `PacketFilter`, `GatewayInfo`) are names used in string casts and annotations,
  not dead.
- **Gateway READY payloads** are read with casts rather than validated
  (`typed_payload` validates the transport payloads). It cannot be checked
  against a real account here.
- **Timing-sensitive tests.** Under heavy CPU load (twice as many busy loops as
  cores) `test_every_codec_reaches_a_viewer_decodable[AV1]` can time out on the
  encode, and
  `test_auto_quality_is_raised_in_place_for_a_faster_item`,
  `test_produces_frames_in_realtime` and the 50 ms wake-latency assertions can
  fail; they pass on an idle machine.
- **Upstream.** `starlette.testclient` warns that `httpx` is deprecated in
  favour of `httpx2`. yt-dlp returns a googlevideo URL that 403s about one
  time in eight (the CLI does too); resolution retries absorb it.
- **Seek lands on a keyframe, not the exact time.** A seek or skip inside the
  buffer snaps to the nearest buffered keyframe within `SNAP_SECONDS` (1.5 s),
  and returns where it landed; if the target is not buffered yet it can land
  up to 1.5 s *before* the request. It is by design (it avoids reopening the
  source) and the seek returns where it landed. The seek tests wait for the
  buffer first, so they check the cut, not the race.
- **Stale preview (UI).** When the next queue item starts, the old preview
  lingers for a moment. Parked; no test pins it.
