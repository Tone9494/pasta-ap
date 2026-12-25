import asyncio
import json
import uuid
from typing import Any

import websockets

from shared.archipelago_protocol import build_connect_payload, matches_player_count


RELEASE_TIMEOUT_SECONDS = 30


class ArchiClientError(RuntimeError):
    pass


class ArchipelagoProtocolError(ArchiClientError):
    pass


class RoomSizeMismatchError(ArchipelagoProtocolError):
    pass


def _parse_packets(raw_message: str | bytes) -> list[dict[str, Any]]:
    if isinstance(raw_message, bytes):
        raw_message = raw_message.decode("utf-8")
    try:
        decoded = json.loads(raw_message)
    except json.JSONDecodeError as exc:
        raise ArchipelagoProtocolError("Invalid JSON from Archipelago server.") from exc
    if not isinstance(decoded, list):
        raise ArchipelagoProtocolError("Unexpected payload type from Archipelago server (expected list).")
    return [packet for packet in decoded if isinstance(packet, dict)]


class ArchipelagoClientSession:
    def __init__(
        self,
        server_url: str,
        room_password: str | None = None,
        *,
        expected_player_count: int,
    ) -> None:
        self.server_url = server_url
        self.room_password = room_password
        self.expected_player_count = expected_player_count

    async def send_location_checks(
        self,
        username: str,
        game: str,
        location_ids: list[int],
        tag_username: str = "",
    ) -> None:
        username = (username or "").strip()
        game = (game or "").strip()
        if not username:
            raise ArchiClientError("Username is empty; cannot connect to Archipelago server.")
        if not game:
            raise ArchiClientError("Game is empty; cannot connect to Archipelago server.")
        if not self.server_url:
            raise ArchiClientError("SERVER_URL is empty; cannot connect to Archipelago server.")

        locations = sorted({int(location_id) for location_id in location_ids if int(location_id) > 0})
        if not locations:
            return

        connect_payload = build_connect_payload(
            player_name=username,
            player_game=game,
            password=self.room_password,
            tag_username=tag_username,
            client_uuid=uuid.getnode(),
        )

        try:
            await asyncio.wait_for(
                self._send_location_checks(connect_payload, locations),
                timeout=RELEASE_TIMEOUT_SECONDS,
            )
        except websockets.exceptions.ConnectionClosed as exc:
            raise ArchiClientError(
                f"WebSocket connection closed unexpectedly: code={exc.code} reason={exc.reason}"
            ) from exc
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise ArchiClientError("Timeout while communicating with Archipelago server.") from exc

    async def _send_location_checks(self, connect_payload: dict, locations: list[int]) -> None:
        async with websockets.connect(
            uri=self.server_url,
            open_timeout=20,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=10,
        ) as ws:
            await ws.send(json.dumps([connect_payload]))

            async for message in ws:
                packets = _parse_packets(message)
                for packet in packets:
                    cmd = packet.get("cmd")

                    if cmd == "ConnectionRefused":
                        errors = packet.get("errors") or "unknown reason"
                        raise ArchipelagoProtocolError(f"Connection refused by server: {errors}")

                    if cmd != "Connected":
                        continue

                    if not matches_player_count(packet, self.expected_player_count):
                        raise RoomSizeMismatchError("Could not verify the room's player count.")
                    await ws.send(json.dumps([{"cmd": "LocationChecks", "locations": locations}]))
                    return
        raise ArchiClientError("Client exited before LocationChecks release flow completed.")
