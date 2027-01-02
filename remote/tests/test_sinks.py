"""Encrypting a frame and handing it on are one step."""

import threading
import time
from itertools import count
from types import SimpleNamespace
from typing import cast

from strawberry_remote.core.media.codecs.specs import VIDEO_CODECS
from strawberry_remote.core.playback.sinks import AudioSink, FrameSink, SendConnection


def connection():
    """A connection whose encryption numbers frames and is slow enough for
    another thread to get in between the numbering and the sending."""
    numbers = count()
    sent: list[int] = []

    def encrypt(media_type, codec, frame):
        number = next(numbers)
        time.sleep(0.002)
        return number.to_bytes(4, "big")

    def send(frame, pts=None):
        data = frame if isinstance(frame, bytes) else frame.data
        sent.append(int.from_bytes(data, "big"))

    conn = SimpleNamespace(
        dave_manager=SimpleNamespace(encrypt_frame=encrypt),
        video_codec=next(iter(VIDEO_CODECS.values())),
        send_order=threading.Lock(),
        note_encoded_frame=lambda media: None,
        send_video_frame=send,
        send_audio_frame=send,
    )
    return cast("SendConnection", conn), sent


def test_two_threads_send_frames_in_the_order_dave_numbered_them():
    conn, sent = connection()
    audio, video = AudioSink(conn), FrameSink(conn)

    def run(sink):
        for _ in range(60):
            sink.send(b"payload", 0.0)

    threads = [threading.Thread(target=run, args=(sink,)) for sink in (audio, video)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sent == sorted(sent) and len(sent) == 120
