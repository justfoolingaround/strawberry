# Tests

```sh
(cd ../player && cargo build -p straw-player)     # for the tests that play something
uv run pytest                                     # whole suite, four workers, random order
uv run pytest tests/test_search.py -n 0           # one file, in this process
uv run pytest -p no:randomly                      # fixed order
uv run pytest --cov=strawberry_remote --cov-branch  # coverage
```

The suite needs no network and no Discord account. `test_webui_*.py` drive the web
remote through its HTTP API while the real `straw-player` streams to the fake Discord of
`strawberry-cord-testing`, whose viewer decrypts and decodes what it receives. The other
tests cover one part each: search, queue, settings, extensions, screens, logs.

Worth knowing:

- Tests that play something are **skipped when the player is not built**. `STRAW_PLAYER`
  names another binary to test.
- They run on the wall clock, encoding video: under heavy CPU load they can time out.
- **Hypothesis** runs with a fixed profile (`suite` in `conftest.py`: derandomized, no
  example database), so a failure reproduces.

## A test never encodes a bug

If a test fails because the code is wrong, the code is wrong: the test keeps
asserting the correct behaviour. Do not loosen an assertion to make a defect pass, and do
not pin today's wrong output. A known defect may be marked `xfail` with the reason, so the
test starts failing the day it is fixed.
