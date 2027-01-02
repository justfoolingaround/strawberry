"""Run with .venv/bin/python from the repository root. No network I/O.

The Python it imports left the repository when Straw Player took over: run it in a
checkout of commit 9754ebf. The JSON beside it is what the Rust tests read."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from strawberry.core.transport import stream_connection as sc
from strawberry.core.media.crypto.dave import DaveSessionManager


async def main():
    out = {}
    ws = AsyncMock()
    ws.closed = False
    session = Mock(ws_connect=AsyncMock(return_value=ws))
    args = dict(endpoint="localhost", user_id="1", channel_id="2", guild_id="3",
                session_id="dummy", token="dummy")
    factory = Mock()
    factory.return_value.transport_ready.wait = AsyncMock()
    factory.return_value.failed = None
    await sc.open_media_connection(session, factory, stream_type="video", **args)
    out["voice"] = ws.send_json.call_args.args[0]
    await sc.open_media_connection(session, factory, rtc_server_id="4", **args)
    out["identify"] = ws.send_json.call_args.args[0]

    conn = object.__new__(sc.StreamConnection)
    sc.BaseConnection.__init__(conn, "auto")
    conn.set_ssrc(10, 11, 12)
    conn.ws = ws
    conn.ws_sequence = 7
    conn._ws_ready = asyncio.Event()
    conn._ws_ready.set()
    conn._resume_info = factory.call_args.kwargs["resume"]
    conn._reconnect = session.ws_connect
    conn.heartbeat_task = None
    conn.resumes = conn._unconfirmed = 0
    conn._closed = False
    await conn._resume()
    out["resume"] = ws.send_json.call_args.args[0]
    conn.send_udp_keepalive = Mock(side_effect=lambda: setattr(ws, "closed", True))
    with patch.object(sc, "time", Mock(time=lambda: 1)):
        await conn.setup_heartbeat(0)
    out["heartbeat"] = ws.send_json.call_args.args[0]
    for active in [True, False]:
        await conn.set_speaking(active)
        out["speaking" if active else "silent"] = ws.send_json.call_args.args[0]
        await conn.set_video_state(active)
        out["video" if active else "withdraw"] = ws.send_json.call_args.args[0]

    conn.rtc_connection_id = "dummy"
    conn.experiments = ["test"]
    conn.loop = Mock()
    protocol = Mock()
    protocol.discovery = asyncio.Future()
    protocol.discovery.set_result(("127.0.0.1", 1234))
    transport = Mock()
    transport.get_extra_info.return_value = None
    conn.loop.create_datagram_endpoint = AsyncMock(return_value=(transport, protocol))
    conn.pacer = Mock()
    await conn._setup_udp("127.0.0.1", 1234, "aead_aes256_gcm_rtpsize")
    out["select"] = ws.send_json.call_args.args[0]
    out["discovery"] = list(transport.sendto.call_args.args[0])

    def capture(op, data):
        out[str(int(op))] = {"op": op, "d": data}

    dave = DaveSessionManager(1, 2, capture, Mock())
    dave.on_prepare_transition(7, 0)
    dave.on_session_description(1)
    dave.on_welcome(b"invalid", 7)
    for op in [sc.VoiceOpCodes.DAVE_MLS_KEY_PACKAGE, sc.VoiceOpCodes.DAVE_MLS_COMMIT_WELCOME]:
        await conn._send_binary(op, b"dummy")
        out[str(int(op))] = list(ws.send_bytes.call_args.args[0])
    Path(__file__).with_suffix(".json").write_text(json.dumps(out, indent=2) + "\n")


asyncio.run(main())
