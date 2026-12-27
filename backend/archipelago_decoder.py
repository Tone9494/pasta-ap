"""Bounded Archipelago decoding and in-memory room data preparation."""

import builtins
import collections
import enum
import io
import pickle
import typing
import zlib
from collections.abc import Sequence


MAX_ARCHIPELAGO_UNPACKED_BYTES = 256 * 1024 * 1024


class ByValue:
    """
    Mixin for enums to pickle value instead of name (restores pre-3.11 behavior).
    """

    def __reduce_ex__(self, _prot):
        return self.__class__, (getattr(self, "value"),)


class NetworkItem(typing.NamedTuple):
    item: int
    location: int
    player: int
    flags: int = 0


class ClientStatus(ByValue, enum.IntEnum):
    CLIENT_UNKNOWN = 0
    CLIENT_CONNECTED = 5
    CLIENT_READY = 10
    CLIENT_PLAYING = 20
    CLIENT_GOAL = 30


class HintStatus(ByValue, enum.IntEnum):
    HINT_UNSPECIFIED = 0
    HINT_NO_PRIORITY = 10
    HINT_AVOID = 20
    HINT_PRIORITY = 30
    HINT_FOUND = 40


class _HintFields(typing.NamedTuple):
    receiving_player: int
    finding_player: int
    location: int
    item: int
    found: bool
    entrance: str = ""
    item_flags: int = 0
    status: HintStatus = HintStatus.HINT_UNSPECIFIED
    hidden: bool = False
    item_hidden: bool = False


class Hint(_HintFields):
    __slots__ = ()

    def __new__(cls, *fields, **kwargs):
        # Hints are discarded after decoding. Keep defaults for shorter tuples
        # and ignore appended fields without permitting any new pickle globals.
        return super().__new__(cls, *fields[:len(cls._fields)], **kwargs)


class SlotType(ByValue, enum.IntFlag):
    spectator = 0b00
    player = 0b01
    group = 0b10


class NetworkSlot(typing.NamedTuple):
    name: str
    game: str
    type: SlotType
    group_members: Sequence[int] = ()


SAFE_BUILTINS = frozenset((
    "set",
    "frozenset",
))

NETUTILS_CLASSES = {
    "NetworkItem": NetworkItem,
    "ClientStatus": ClientStatus,
    "Hint": Hint,
    "SlotType": SlotType,
    "NetworkSlot": NetworkSlot,
    "HintStatus": HintStatus,
}


class RestrictedUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> type:
        if module == "builtins" and name in SAFE_BUILTINS:
            return getattr(builtins, name)
        if module == "collections" and name == "Counter":
            return collections.Counter
        if module == "NetUtils" and name in NETUTILS_CLASSES:
            return NETUTILS_CLASSES[name]
        raise pickle.UnpicklingError(f"global '{module}.{name}' is forbidden")


def restricted_loads(data: bytes):
    return RestrictedUnpickler(io.BytesIO(data)).load()


def decompress(data: bytes) -> dict:
    if not data:
        raise RuntimeError("The uploaded .archipelago file is empty.")
    format_version = data[0]
    if format_version > 3:
        raise RuntimeError(
            f"Unsupported Archipelago multidata format version {format_version}. "
            "Please upload a file created by a supported Archipelago version."
        )
    decompressor = zlib.decompressobj()
    try:
        unpacked = decompressor.decompress(data[1:], MAX_ARCHIPELAGO_UNPACKED_BYTES + 1)
    except zlib.error as exc:
        raise RuntimeError("The uploaded .archipelago file contains invalid compressed data.") from exc
    if len(unpacked) > MAX_ARCHIPELAGO_UNPACKED_BYTES:
        limit_mib = MAX_ARCHIPELAGO_UNPACKED_BYTES // (1024 * 1024)
        raise RuntimeError(f"The uploaded .archipelago file exceeds the unpacked data limit of {limit_mib} MiB.")
    if not decompressor.eof:
        raise RuntimeError("The uploaded .archipelago file contains incomplete compressed data.")
    if not unpacked:
        raise RuntimeError("The uploaded .archipelago file contains no multidata.")
    return restricted_loads(unpacked)


def _integer(value: object, field: str) -> int:
    if type(value) is int:
        return value
    if isinstance(value, (int, str)) and not isinstance(value, bool):
        try:
            return int(value)
        except ValueError:
            pass
    raise RuntimeError(f"Invalid {field} in multidata.")


def _normalize_slots(slots: dict) -> dict:
    normalized = {}
    for raw_id, slot in slots.items():
        slot_id = _integer(raw_id, "slot ID")
        if slot_id < 1 or slot_id in normalized:
            raise RuntimeError("Invalid or duplicate slot ID.")
        if not isinstance(slot, (tuple, list)) or len(slot) < 3:
            raise RuntimeError("Invalid slot_info entry.")
        name, game = slot[:2]
        slot_type = _integer(slot[2], "slot type")
        if slot_type in (SlotType.player, SlotType.group) and not (
            isinstance(name, str) and name.strip() and isinstance(game, str) and game.strip()
        ):
            raise RuntimeError("Missing player or ItemLink name/game.")
        members = []
        if slot_type == SlotType.group:
            if len(slot) < 4 or not isinstance(slot[3], (list, tuple, set, frozenset)):
                raise RuntimeError("Invalid ItemLink group_members.")
            members = list(slot[3])
            if any(type(member) is not int or member < 1 for member in members):
                raise RuntimeError("Invalid ItemLink member ID.")
        normalized[slot_id] = [name, game, slot_type, members]
    return normalized


def normalize_spheres(multidata: dict) -> list:
    """Ignore addressless entries while preserving every sphere's position."""
    if not isinstance(multidata, dict):
        raise RuntimeError("Expected a multidata dictionary.")
    if "spheres" not in multidata:
        raise RuntimeError("This Archipelago file is too old. It does not contain sphere data.")
    spheres = multidata["spheres"]
    if not isinstance(spheres, (list, tuple)):
        raise RuntimeError("Invalid 'spheres' in multidata.")

    result = list(spheres) if isinstance(spheres, tuple) else spheres
    for index, sphere in enumerate(spheres):
        if not isinstance(sphere, dict):
            raise RuntimeError("Invalid sphere entry.")
        for finder, ids in sphere.items():
            _integer(finder, "sphere finder ID")
            if not isinstance(ids, (list, tuple, set, frozenset)):
                raise RuntimeError("Invalid sphere location IDs.")
            # Copy only affected collections. An empty sphere still counts.
            if None in ids:
                if result is spheres:
                    result = spheres.copy()
                if result[index] is sphere:
                    result[index] = sphere.copy()
                ids = [location for location in ids if location is not None]
                result[index][finder] = ids
            for location in ids:
                _integer(location, "sphere location ID")
    return result


def normalize_room_data(multidata: dict) -> dict:
    """Select generation fields and retain the large decoded collections by reference."""
    spheres = normalize_spheres(multidata)
    for key in ("slot_info", "locations", "datapackage"):
        if not isinstance(multidata.get(key), dict):
            raise RuntimeError(f"Missing or invalid '{key}' in multidata.")

    slots = _normalize_slots(multidata["slot_info"])
    for finder, entries in multidata["locations"].items():
        _integer(finder, "finder ID")
        if not isinstance(entries, dict):
            raise RuntimeError("Invalid finder locations.")
        for location, entry in entries.items():
            _integer(location, "location ID")
            if not isinstance(entry, (tuple, list)) or len(entry) < 3:
                raise RuntimeError("Invalid location entry.")
            _integer(entry[0], "item ID")
            _integer(entry[1], "receiver ID")
            _integer(entry[2], "progression flags")
    return {
        "slot_info": slots,
        "locations": multidata["locations"],
        "spheres": spheres,
        "datapackage": multidata["datapackage"],
    }


def decode_room(data: bytes) -> dict:
    """Decode a complete upload for in-memory tracker validation and row construction."""
    return normalize_room_data(decompress(data))
