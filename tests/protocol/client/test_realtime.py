# -*- coding: utf-8 -*-

import asyncio
import json
import secrets
from unittest.mock import create_autospec

import pytest
from websockets.asyncio.client import ClientConnection
from websockets.asyncio.server import (
    ServerConnection,
    serve,
)

from protocol.client import realtime
from protocol.schema.realtime import (
    ActionProposal,
    HEADER,
    InputAck,
    MAX_AUDIO,
    MAX_VIDEO,
    MediaCapabilities,
    MediaClosed,
    MediaReady,
    MediaTicket,
    ResponseAudio,
    ResponseText,
    unpack_audio,
)

READY = MediaReady(
    type="session.ready", generation="gen-1", protocol="duplex.v1", server_ms=1000, video_fps=10,
    video_codec="jpeg", video_ttl_ms=2000, max_video_bytes=196608, audio_codec="pcm_s16le",
    sample_rate=24000, channels=1, max_audio_bytes=65536, idle_seconds=60, lifetime_seconds=600,
)
SCOPE = MediaCapabilities(
    session_id="sid", session_epoch=1, provider="provider", endpoint_id="test", model="model",
    video_fps=10, audio_output=True, text_input=True, actions=True,
)
JPEG = b"\xff\xd8\xff\x01\xff\xd9"
ACK = InputAck(
    type="input.ack", generation="gen-1", channel="video", seq=1, revision=1,
    status="accepted", observation_seq=7, server_ms=1000,
)
PROPOSAL = ActionProposal(
    type="action.proposal", generation="gen-1", revision=1, action_seq=1, observation_seq=7,
    video_seq=1, expires_ms=3000, action={"kind": "inspect"},
)
TEXT = ResponseText(
    type="response.text", generation="gen-1", seq=1, revision=1, response_seq=1,
    text="片段", final=True, provisional=False,
)
CLOSED = MediaClosed(
    type="session.closed", generation="gen-1", reason="client_closed", video_received=1,
    video_dropped=0, video_coalesced=0, video_missing=0, unknown_action=None,
    unforwarded_receipt=None, input_tokens=3, output_tokens=5, unknown_responses=0,
)


def _ticket() -> MediaTicket:
    return MediaTicket(
        ticket=secrets.token_urlsafe(32), expires_in=30, path="/v1/realtime/ws",
        protocol="duplex.v1", capabilities=SCOPE,
    )


@pytest.mark.anyio
async def test_ticket_and_independent_channels_on_wire(monkeypatch: pytest.MonkeyPatch) -> None:
    ticket = _ticket()
    assert ticket.ticket not in repr(ticket)
    received: list[str | bytes] = []
    headers: list[str] = []

    async def peer(ws: ServerConnection) -> None:
        assert ws.request is not None
        headers.extend([ws.request.path, ws.request.headers["Authorization"]])
        await ws.send(READY.model_dump_json())
        for _ in range(3):
            received.append(await ws.recv())
        await ws.send(ACK.model_dump_json())
        await ws.send(TEXT.model_dump_json())
        await ws.send(HEADER.pack(b"DPX1", 2, 1, 0, 1, 1020, 1, 1) + b"\x01\x00")
        received.append(await ws.recv())
        await ws.send(CLOSED.model_dump_json())

    async with asyncio.timeout(8), serve(peer, "127.0.0.1", 0, subprotocols=["duplex.v1"]) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(realtime.service_endpoints, "domain", lambda: f"http://127.0.0.1:{port}")
        async with realtime.open_realtime(ticket) as client:
            assert await asyncio.gather(
                client.send_video(JPEG, captured_ms=1003),
                client.send_audio(b"\0\0", checkpoint=True, captured_ms=1004),
                client.send_text("你好"),
            ) == [1, 1, 1]
            assert await client.receive() == ACK
            assert await client.receive() == TEXT
            assert await client.receive() == ResponseAudio(1, 1020, 1, 1, True, False, b"\x01\x00")
            assert await client.finish() == 2
            with pytest.raises(RuntimeError):
                await client.ping()
            assert await client.receive() == CLOSED
            with pytest.raises(RuntimeError):
                await client.receive()

    assert headers == [ticket.path, "Bearer " + ticket.ticket]
    assert received[0] == HEADER.pack(b"DPX1", 1, 0, 0, 1, 1003, 0, 0) + JPEG
    assert received[1] == HEADER.pack(b"DPX1", 2, 2, 0, 1, 1004, 0, 0) + b"\0\0"
    assert json.loads(received[2]) == {"type": "input.text", "generation": "gen-1", "seq": 1, "text": "你好"}
    assert json.loads(received[3]) == {"type": "session.close", "generation": "gen-1", "seq": 2}


@pytest.mark.anyio
async def test_proposal_must_match_observation_and_is_never_replayed(monkeypatch: pytest.MonkeyPatch) -> None:
    socket = create_autospec(ClientConnection, instance=True)
    socket.recv.side_effect = [
        ACK.model_dump_json(), PROPOSAL.model_dump_json(),
        ACK.model_copy(update={"seq": 2, "status": "coalesced"}).model_dump_json(),
    ]
    client = realtime.RealtimeClient(socket, READY, SCOPE)
    monkeypatch.setattr(client, "now_ms", lambda: 1001)
    await client.send_video(JPEG)
    await client.receive()
    proposal = await client.receive()
    assert isinstance(proposal, ActionProposal)
    assert client.is_current(proposal)
    assert not client.is_current(PROPOSAL)
    await client.send_video(JPEG)
    await client.receive()
    assert client.is_current(proposal)
    with pytest.raises(ValueError):
        await client.send_result(PROPOSAL, outcome="completed", result="unrelated")
    await client.interrupt()
    assert not client.is_current(proposal)
    await client.send_result(proposal, outcome="unknown", result="interrupted")
    assert json.loads(socket.send.call_args.args[0]) == {
        "type": "action.result", "generation": "gen-1", "seq": 2, "revision": 1, "observation_seq": 7,
        "action_seq": 1, "outcome": "unknown", "result": "interrupted",
    }
    with pytest.raises(ValueError):
        await client.send_result(proposal, outcome="completed", result="duplicate")


@pytest.mark.anyio
@pytest.mark.parametrize("expiry,observation", [(3000, 7), (1001, 8)])
async def test_expired_or_unbound_action_is_not_current(monkeypatch: pytest.MonkeyPatch, expiry: int, observation: int) -> None:
    socket = create_autospec(ClientConnection, instance=True)
    socket.recv.side_effect = [
        ACK.model_dump_json(), PROPOSAL.model_copy(update={"observation_seq": observation}).model_dump_json(),
    ]
    client = realtime.RealtimeClient(socket, READY, SCOPE)
    monkeypatch.setattr(client, "now_ms", lambda: expiry)
    await client.send_video(JPEG)
    await client.receive()
    proposal = await client.receive()
    assert isinstance(proposal, ActionProposal)
    assert not client.is_current(proposal)


@pytest.mark.anyio
@pytest.mark.parametrize("event", [
    ACK, ACK.model_copy(update={"seq": 2}), ACK.model_copy(update={"status": "pong", "seq": 2}),
    TEXT.model_copy(update={"generation": "another"}), TEXT.model_copy(update={"revision": 0}),
    TEXT.model_copy(update={"seq": 2}), PROPOSAL.model_copy(update={"video_seq": 3}),
])
async def test_invalid_server_message_stops_writes(event: InputAck | ResponseText | ActionProposal) -> None:
    socket = create_autospec(ClientConnection, instance=True)
    socket.recv.side_effect = [ACK.model_dump_json(), TEXT.model_dump_json(), event.model_dump_json()]
    client = realtime.RealtimeClient(socket, READY, SCOPE)
    await client.send_video(JPEG)
    if isinstance(event, InputAck) and event.status == "pong":
        await client.send_video(JPEG)
    await client.receive()
    await client.receive()
    with pytest.raises(ValueError):
        await client.receive()
    with pytest.raises(RuntimeError):
        await client.ping()


@pytest.mark.anyio
async def test_input_bounds_and_denied_capabilities() -> None:
    socket = create_autospec(ClientConnection, instance=True)
    scope = SCOPE.model_copy(update={"audio_output": False, "actions": False, "text_input": False})
    client = realtime.RealtimeClient(socket, READY, scope)
    with pytest.raises(ValueError):
        await client.send_text("test")
    with pytest.raises(ValueError):
        await client.send_audio(b"\0\0", checkpoint=True, final=True)
    for raw in (b"", b"\0", bytes(MAX_AUDIO + 2)):
        with pytest.raises(ValueError):
            await client.send_audio(raw)
    for raw in (b"not jpeg", JPEG + bytes(MAX_VIDEO) + JPEG):
        with pytest.raises(ValueError):
            await client.send_video(raw)
    socket.send.assert_not_awaited()
    socket.recv.return_value = HEADER.pack(b"DPX1", 2, 1, 0, 1, 1020, 1, 1)
    with pytest.raises(ValueError, match="not authorized"):
        await client.receive()


@pytest.mark.parametrize("raw", [
    b"DPX1", HEADER.pack(b"DPX1", 1, 1, 0, 1, 1, 1, 1),
    HEADER.pack(b"DPX1", 2, 0, 0, 1, 1, 1, 1), HEADER.pack(b"DPX1", 2, 1, 1, 1, 1, 1, 1),
    HEADER.pack(b"DPX1", 2, 1, 0, 1, 1, 1, 1) + b"\0",
])
def test_invalid_audio_header(raw: bytes) -> None:
    with pytest.raises(ValueError):
        unpack_audio(raw)


@pytest.mark.parametrize("origin", ["http://example.org", "https://user@example.org", "https://localhost/?x", "ws://localhost"])
def test_ticket_cannot_be_redirected_or_sent_cleartext(origin: str) -> None:
    with pytest.raises(ValueError):
        realtime._endpoint(origin, "/v1/realtime/ws")
