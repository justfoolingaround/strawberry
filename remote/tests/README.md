# Tests

```sh
(cd player && cargo build -p straw-player)        # for the tests that run the real player
uv run pytest                                     # whole suite, four workers, random order
uv run pytest tests/test_link_cli.py -n 0         # one file, in this process
uv run pytest -p no:randomly                      # fixed order
uv run pytest --cov=strawberry_link --cov-branch  # coverage
```

The suite needs no network and no Discord account. Media is generated
(`support/media.py`) and Discord is `support/fake_discord.py`: the gateway, the voice
websocket and UDP, and a viewer that decrypts (transport and DAVE), depacketizes and
decodes what it receives. It is written from the specifications, sharing no code with
the player, so the two cannot agree on a mistake.

| Tests | What runs |
|---|---|
| `test_e2e_link.py` | Straw Link and the real `straw-player`, watched by the fake's viewer |
| `test_link_cli.py` | `straw-link`'s options, and whole runs of the command as above |
| `test_link_binary.py` | The protocol client against the real `straw-player` |
| `test_link_gateway*.py`, `test_link_discord.py` | The gateway: heartbeats, resume, loss, joining, streams |
| `test_link_facade.py`, `_playback.py`, `_client.py`, `_process.py` | Straw Link against a fake player (`support/straw_player.py`) |
| `test_link_models.py`, `_tracks.py`, `_logs.py` | Protocol models, track requests, what reaches the log |

Worth knowing:

- Tests that run the real player are **skipped when it is not built**. `STRAW_PLAYER`
  names another binary to test.
- They run on the wall clock, encoding video: under heavy CPU load they can time out.
- **Hypothesis** runs with a fixed profile (`suite` in `conftest.py`: derandomized, no
  example database), so a failure reproduces.
- `golden/python_engine_ops.json` is what the Python engine that Straw Player replaced said
  to the voice server (recorded at commit 9754ebf); the player must say the same.

## A test never encodes a bug

If a test fails because the code is wrong, the code is wrong: the test keeps
asserting the correct behaviour, and the problem is written down here. Do not
loosen an assertion to make a defect pass, and do not pin today's wrong output.
A known defect may be marked `xfail` with the reason, so the test starts
failing the day it is fixed.

### Bugs found while testing, and fixed

Those of the Python engine and web remote are in this file's history (commit 9754ebf).

- **The second of two files ended as it began.** The player answers a new track at once,
  with the state of the one that had just finished, and Straw Link took that as the new
  one's end. Ends now come only from the track's own event.
  (`test_link_playback.py::test_a_new_track_does_not_end_on_what_the_player_says_of_the_old_one`,
  `test_link_cli.py::test_files_are_heard_in_order_in_the_voice_channel`)
- **Someone else in the channel became our voice state**, so their session id could be
  used for our voice connection.
  (`test_link_gateway.py::test_someone_else_in_the_channel_does_not_become_our_voice_state`)
- **Requests on a dead gateway waited for ever**, or 30 s each while leaving; so did joining
  a channel Discord does not answer for.
  (`test_link_gateway_e2e.py::test_a_request_on_a_gateway_closed_for_good_fails_at_once`,
  `::test_a_channel_discord_does_not_let_us_into_is_given_up_on`,
  `test_link_facade.py::test_a_gateway_closed_for_good_lets_everything_end_at_once`)
- **A voice server update without an endpoint** (Discord is moving the channel) raised, and
  the move that followed was missed.
  (`test_link_facade.py::test_a_voice_server_that_went_away_is_not_passed_on_and_its_successor_is`)
