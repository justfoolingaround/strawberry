"""
DAVE (Discord Audio & Video End-to-End Encryption) session glue.

The MLS half (groups, key packages, proposals, commits, welcomes, media
frame encryption) is handled by the `davey` package. This module owns the
voice-gateway opcode flow around it: https://daveprotocol.com

`on_*` methods are called by the voice websocket handler with payloads
already stripped of sequence numbers and opcode headers.
"""

import asyncio
import threading
from collections.abc import Callable, Iterable
from typing import Annotated

import davey

from strawberry_remote.common.logs import get_logger
from strawberry_remote.core.media.crypto.constants import (
    DAVE_INVALID_COMMIT_WELCOME,
    DAVE_TRANSITION_READY,
    MLS_COMMIT_WELCOME,
    MLS_KEY_PACKAGE,
    PASSTHROUGH_SECONDS,
)

logger = get_logger("dave")


SendJson = Callable[[int, dict[str, int]], None]
SendBinary = Callable[[int, bytes], None]


class DaveSessionManager:
    def __init__(
        self,
        user_id: int,
        channel_id: int,
        send_json: SendJson,
        send_binary: SendBinary,
    ) -> None:
        """
        `send_json`/`send_binary` are callables (op, data) / (op, bytes)
        that schedule a websocket send; they need not be awaited.
        """
        self.user_id: int = user_id
        self.channel_id: int = channel_id
        self.send_json: SendJson = send_json
        self.send_binary: SendBinary = send_binary

        self.protocol_version: int = 0
        self.session: davey.DaveSession | None = None
        self.pending_transitions: dict[int, int] = {}
        self.downgraded: bool = False
        self.connected_user_ids: set[int] = set()

        self.reinitializing: bool = False
        self.last_transition_id: int | None = None
        self.ready_event: asyncio.Event = asyncio.Event()
        self.downgraded_event: Annotated[
            asyncio.Event, "set when the group falls back to transport-only"
        ] = asyncio.Event()
        self._external_sender: bytes | None = None
        self._lock: threading.RLock = threading.RLock()

    @property
    def ready(self) -> bool:
        return self.session_or_none is not None

    @property
    def session_or_none(self) -> davey.DaveSession | None:
        """The session, but only once its MLS group is established."""
        if self.protocol_version == 0 or self.session is None:
            return None
        with self._lock:
            return self.session if self.session.ready else None

    def _check_ready(self) -> None:
        if self.ready and not self.ready_event.is_set():
            self.ready_event.set()
            session = self.session_or_none
            logger.info(
                "DAVE group established (epoch {}, members: {})",
                session.epoch if session else "?",
                ", ".join(session.get_user_ids()) if session else "?",
            )

    def encrypt_frame(
        self, media_type: davey.MediaType, codec: davey.Codec, frame: bytes
    ) -> bytes:
        """Frames are sent transport-only until the DAVE group is established."""
        with self._lock:
            session = self.session_or_none
            return session.encrypt(media_type, codec, frame) if session else frame

    def _reinit_session(self) -> None:
        try:
            with self._lock:
                if self.protocol_version > 0:
                    if self.session is None:
                        self.session = davey.DaveSession(
                            self.protocol_version, self.user_id, self.channel_id
                        )
                    else:
                        self.session.reinit(
                            self.protocol_version, self.user_id, self.channel_id
                        )
                    if self._external_sender is not None:
                        self.session.set_external_sender(self._external_sender)
                    key_package = self.session.get_serialized_key_package()
                elif self.session is not None:
                    self.session.reset()
                    self.session.set_passthrough_mode(True, 10)
                    key_package = None
                else:
                    key_package = None
            if key_package:
                logger.info("sending MLS key package ({} bytes)", len(key_package))
                self.send_binary(MLS_KEY_PACKAGE, key_package)
        except Exception as e:
            logger.error("DAVE session reinit failed: {}", e)

    def _recover(self, transition_id: int) -> None:
        if self.reinitializing:
            return
        self.reinitializing = True
        logger.warning("Recovering from invalid commit/welcome ({})", transition_id)
        self.send_json(DAVE_INVALID_COMMIT_WELCOME, {"transition_id": transition_id})
        self._reinit_session()

    def on_session_description(self, dave_protocol_version: int) -> None:
        """op 4: the initial DAVE protocol version for this media session."""
        logger.info(
            "DAVE protocol version negotiated: {} (channel {})",
            dave_protocol_version,
            self.channel_id,
        )
        self.protocol_version = dave_protocol_version
        self._reinit_session()

    def on_external_sender(self, payload: bytes) -> None:
        """op 25 binary: external sender credential + public key."""
        logger.info("DAVE external sender package ({} bytes)", len(payload))
        if self.session is None:
            self._external_sender = payload
            return
        try:
            with self._lock:
                self.session.set_external_sender(payload)
        except Exception as e:
            logger.warning("Setting external sender failed: {}", e)

    def on_proposals(self, operation_type: int, payload: bytes) -> None:
        """op 27 binary: proposals to append or proposal refs to revoke."""
        if self.session is None:
            return
        optype = (
            davey.ProposalsOperationType.append
            if operation_type == 0
            else davey.ProposalsOperationType.revoke
        )
        logger.info("DAVE proposals: operation {}", operation_type)
        cw = None
        try:
            with self._lock:
                cw = self.session.process_proposals(
                    optype, payload, list(self.connected_user_ids)
                )
        except Exception as e:
            logger.warning("MLS proposals errored: {}", e)
            if self.last_transition_id is not None:
                self._recover(self.last_transition_id)
            return
        if cw is not None and cw.commit:
            logger.info(
                "DAVE committing proposals (commit {} bytes, welcome {} bytes)",
                len(cw.commit),
                len(cw.welcome or b""),
            )
            self.send_binary(MLS_COMMIT_WELCOME, cw.commit + (cw.welcome or b""))

    def on_commit(self, payload: bytes, transition_id: int) -> None:
        """op 29 binary: commit to process for an upcoming transition."""
        self._take_group_message(
            "commit",
            lambda session, message: session.process_commit(message),
            payload,
            transition_id,
        )

    def on_welcome(self, payload: bytes, transition_id: int) -> None:
        """op 30 binary: welcome adding us to the group."""
        self._take_group_message(
            "welcome",
            lambda session, message: session.process_welcome(message),
            payload,
            transition_id,
        )

    def _take_group_message(
        self,
        kind: str,
        process: Callable[[davey.DaveSession, bytes], None],
        payload: bytes,
        transition_id: int,
    ) -> None:
        """Apply an MLS commit or welcome, then acknowledge the transition it
        belongs to, or recover if it could not be applied."""
        logger.info("DAVE {} for transition {}", kind, transition_id)
        session = self.session
        if session is None:
            logger.warning(
                "{} for transition {} before any session",
                kind.capitalize(),
                transition_id,
            )
            return
        try:
            with self._lock:
                process(session, payload)
        except Exception as e:
            logger.warning("MLS {} errored ({}): {}", kind, transition_id, e)
            self._recover(transition_id)
            return
        if transition_id != 0:
            self.pending_transitions[transition_id] = self.protocol_version
            self.send_json(DAVE_TRANSITION_READY, {"transition_id": transition_id})
        else:
            self.reinitializing = False
            self.last_transition_id = 0
        self._check_ready()

    def on_prepare_transition(self, transition_id: int, protocol_version: int) -> None:
        """op 21 json: announces a (usually downgrade) transition."""
        self.pending_transitions[transition_id] = protocol_version
        if transition_id == 0:
            self._execute_transition(transition_id)
            return
        if protocol_version == 0:
            if self.session is not None:
                with self._lock:
                    self.session.set_passthrough_mode(True, PASSTHROUGH_SECONDS)
        self.send_json(DAVE_TRANSITION_READY, {"transition_id": transition_id})

    def on_execute_transition(self, transition_id: int) -> None:
        """op 22 json: all participants are ready, execute the transition."""
        self._execute_transition(transition_id)

    def on_prepare_epoch(self, epoch: int, protocol_version: int) -> None:
        """op 24 json: epoch 1 means a new MLS group is being created."""
        if epoch == 1:
            self.protocol_version = protocol_version
            self._reinit_session()

    def on_clients_connect(self, user_ids: Iterable[int | str]) -> None:
        """op 11 json: user ids present in the media session."""
        self.connected_user_ids.update(int(uid) for uid in user_ids)

    def on_client_disconnect(self, user_id: int | str) -> None:
        """op 13 json."""
        self.connected_user_ids.discard(int(user_id))

    def _execute_transition(self, transition_id: int) -> None:
        if transition_id not in self.pending_transitions:
            logger.warning(
                "Execute transition {} without a pending transition", transition_id
            )
            return
        old_version = self.protocol_version
        self.protocol_version = self.pending_transitions.pop(transition_id)

        if old_version != self.protocol_version and self.protocol_version == 0:
            self.downgraded = True
            self.downgraded_event.set()
        elif transition_id > 0 and self.downgraded:
            self.downgraded = False
            if self.session is not None:
                with self._lock:
                    self.session.set_passthrough_mode(True, 10)
