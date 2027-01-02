# Straw Player

The media node of the `strawlink` branch: Rust binaries that own the voice
connection and the media pipeline, driven by Straw Link (the Python client in
`../link`), as Lavalink drives Lavaplayer's node.

So far it holds the device survey:

```sh
straw-player diag survey --out device.json   # JSON lines: progress, then the survey
straw-player diag probe '<job json>'         # one probe; the survey runs each in a child
```

The survey writes the same `device.json` the Python client writes
(`core/media/probe`), with the same decisions, so either side reads it.

## Crates

| Crate | What |
|---|---|
| `straw-av` | The FFmpeg layer over `rsmpeg`: open, decode, fit (scale, DRM PRIME on a Pi), encode, synthetic clips. All its `unsafe` is in `ffi.rs`. |
| `straw-diag` | The survey: probes, the supervisor that runs each in its own process group, and the recommendation. |
| `straw-player` | The binary. |

## Building

It links the system FFmpeg 7.1 (`rsmpeg` with `link_system_ffmpeg`), so it needs
FFmpeg's development headers and `libclang` for the bindings. On Debian 13:

```sh
sudo apt install libavcodec-dev libavformat-dev libavfilter-dev libavdevice-dev \
  libswscale-dev libswresample-dev libclang-dev pkg-config
cargo build --release
```

Without root, unpack the same packages with `apt-get download` and `dpkg-deb -x`
into a folder, fix the `.pc` files' `prefix`, `libdir` and `includedir`, and point
the build at it:

```sh
R=/path/to/unpacked
export PKG_CONFIG_LIBDIR=$R/usr/lib/$(gcc -dumpmachine)/pkgconfig
export FFMPEG_INCLUDE_DIR=$R/usr/include/$(gcc -dumpmachine)
export LIBCLANG_PATH=$R/usr/lib/llvm-19/lib   # only if libclang is unpacked too
export BINDGEN_EXTRA_CLANG_ARGS="-isystem $R/usr/lib/llvm-19/lib/clang/19/include"
```

Set `FFMPEG_INCLUDE_DIR` explicitly: the bindings take one include folder and
silently skip headers they cannot find there. On a Raspberry Pi, build against the
Pi's own `+rpt` FFmpeg headers: its DRM PRIME and `scale_v4l2m2m` come from
Raspberry Pi's patches.

## Checks

```sh
cargo fmt --all --check
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
```

The tests need libx264 in the linked FFmpeg and no hardware or network.
