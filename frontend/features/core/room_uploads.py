"""Bounded frontend upload reading and user-facing validation errors."""

import zipfile
from pathlib import Path

from werkzeug.exceptions import RequestEntityTooLarge

from shared.atomic_files import atomic_write


MAX_UPLOAD_REQUEST_BYTES = 400 * 1024 * 1024
MAX_ARCHIPELAGO_FILE_BYTES = 100 * 1024 * 1024
MAX_ZIP_ENTRY_COUNT = 2000
MAX_ZIP_ENTRY_COMPRESSION_RATIO = 200
READ_CHUNK_SIZE_BYTES = 64 * 1024


def store_room_upload(directory: Path, room_id: int, data: bytes) -> None:
    """Publish an upload while the caller holds the room's database row lock."""
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"room_{int(room_id)}.archipelago"
    with atomic_write(destination, binary=True) as stream:
        stream.write(data)
    destination.with_suffix(".json").unlink(missing_ok=True)


def _rewind_stream_if_possible(source) -> None:
    if not hasattr(source, "seek"):
        return
    try:
        source.seek(0)
    except (OSError, ValueError):
        pass


def _read_limited_bytes(
    source,
    *,
    max_bytes: int,
    empty_error: str,
    too_large_error: str,
) -> bytes:
    chunks: list[bytes] = []
    total_size = 0
    while True:
        chunk = source.read(READ_CHUNK_SIZE_BYTES)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > max_bytes:
            raise ValueError(too_large_error)
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise ValueError(empty_error)
    return data


def _extract_archipelago_bytes_from_zip(uploaded_room_file) -> bytes:
    stream = uploaded_room_file.stream
    if not stream:
        raise ValueError("The uploaded .zip file could not be read.")
    _rewind_stream_if_possible(stream)
    with zipfile.ZipFile(stream, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRY_COUNT:
            raise ValueError("The uploaded .zip file contains too many entries.")
        candidates = [
            info
            for info in infos
            if not info.is_dir() and str(info.filename or "").lower().endswith(".archipelago")
        ]
        if not candidates:
            raise ValueError("The uploaded .zip does not contain a .archipelago file.")
        candidate = candidates[0]
        if candidate.file_size > MAX_ARCHIPELAGO_FILE_BYTES:
            raise ValueError("The .archipelago file in the uploaded .zip is too large.")
        compressed_size = int(candidate.compress_size or 0)
        if compressed_size <= 0 and candidate.file_size > 0:
            raise ValueError("The uploaded .zip file contains an invalid .archipelago entry.")
        if compressed_size > 0:
            compression_ratio = float(candidate.file_size) / float(compressed_size)
            if compression_ratio > MAX_ZIP_ENTRY_COMPRESSION_RATIO:
                raise ValueError("The uploaded .zip file appears suspicious and was rejected.")
        if candidate.flag_bits & 0x1:
            raise ValueError("Encrypted .zip files are not supported.")
        with zf.open(candidate, "r") as source:
            return _read_limited_bytes(
                source,
                max_bytes=MAX_ARCHIPELAGO_FILE_BYTES,
                empty_error="The .archipelago file in the uploaded .zip is empty.",
                too_large_error="The .archipelago file in the uploaded .zip is too large.",
            )


def read_room_upload_bytes(uploaded_room_file) -> bytes:
    upload_name = str((uploaded_room_file.filename if uploaded_room_file else "") or "").strip().lower()
    if not uploaded_room_file or not upload_name:
        raise ValueError("Please upload a .archipelago file or a .zip file.")
    try:
        if upload_name.endswith(".archipelago"):
            _rewind_stream_if_possible(uploaded_room_file.stream)
            return _read_limited_bytes(
                uploaded_room_file.stream,
                max_bytes=MAX_ARCHIPELAGO_FILE_BYTES,
                empty_error="Uploaded .archipelago file is empty.",
                too_large_error="Uploaded .archipelago file is too large.",
            )
        if upload_name.endswith(".zip"):
            return _extract_archipelago_bytes_from_zip(uploaded_room_file)
        raise ValueError("Unsupported file type. Please upload a .archipelago or .zip file.")
    except RequestEntityTooLarge as exc:
        raise ValueError("Upload is too large. Maximum total upload size is 400 MB.") from exc
    except zipfile.BadZipFile as exc:
        raise ValueError("The uploaded .zip file is invalid.") from exc
    except RuntimeError as exc:
        raise ValueError("The uploaded .zip file could not be processed.") from exc
