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

### Open issues found while testing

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
