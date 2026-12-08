import socket
import threading

from .core.contracts import MemoryReader
from .core.models import RetroArchStatus


class RetroArchError(RuntimeError):
    pass


class PartialMemoryWrite(RetroArchError):
    def __init__(self, address: int, written: int, expected: int) -> None:
        super().__init__(f"RetroArch wrote only {written} of {expected} bytes at ${address:04X}")
        self.written = written


def parse_status_response(response: str) -> RetroArchStatus:
    parts = response.strip().split(" ", 2)
    if len(parts) < 2 or parts[0] != "GET_STATUS":
        raise RetroArchError(f"Unexpected status response: {response!r}")

    detail = parts[2] if len(parts) == 3 else ""
    core, separator, content_detail = detail.partition(",")
    content = content_detail.strip() if separator else ""
    content_crc32 = ""
    content_match = content.rsplit(",crc32=", 1)
    if len(content_match) == 2 and len(content_match[1]) == 8:
        content, content_crc32 = content_match[0], content_match[1].lower()
    return RetroArchStatus(parts[1], core.strip(), content, content_crc32)


def parse_memory_response(response: str, address: int) -> bytes:
    parts = response.strip().split()
    expected_address = f"{address:x}"
    if len(parts) < 2 or parts[0] != "READ_CORE_MEMORY":
        raise RetroArchError(f"Unexpected memory response: {response!r}")
    if parts[1].lower() != expected_address:
        raise RetroArchError(f"Memory response address mismatch: {response!r}")
    if len(parts) >= 3 and parts[2] == "-1":
        raise RetroArchError("RetroArch core has no descriptor for that address")
    try:
        return bytes(int(value, 16) for value in parts[2:])
    except ValueError as error:
        raise RetroArchError(f"Invalid memory response: {response!r}") from error


class RetroArchClient:
    _ALLOWED_COMMANDS = frozenset({"GET_STATUS", "READ_CORE_MEMORY"})
    _MEMORY_CHUNK_SIZE = 256

    def __init__(self, host: str = "127.0.0.1", port: int = 55355, timeout: float = 0.4,
                 *, practice_writes: bool = False):
        if practice_writes and host != "127.0.0.1":
            raise ValueError("Practice writes require a local RetroArch connection at 127.0.0.1")
        self.host = host
        self.port = port
        self.timeout = timeout
        self._connection: socket.socket | None = None
        self._lock = threading.RLock()
        self._practice_writes = practice_writes

    @property
    def practice_writes(self) -> bool:
        return self._practice_writes

    def close(self) -> None:
        with self._lock:
            self._close_connection()

    def _close_connection(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _connected_socket(self) -> socket.socket:
        if self._connection is None:
            connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            connection.settimeout(self.timeout)
            connection.connect((self.host, self.port))
            self._connection = connection
        return self._connection

    def _request(self, command: str) -> str:
        verb = command.partition(" ")[0]
        if verb not in self._ALLOWED_COMMANDS and not (self._practice_writes and verb == "WRITE_CORE_MEMORY"):
            raise RetroArchError(f"Command is not permitted: {verb}")

        with self._lock:
            connection = self._connected_socket()
            try:
                connection.send(command.encode("ascii"))
                response = connection.recv(65_535)
            except (OSError, TimeoutError) as error:
                self._close_connection()
                raise RetroArchError(
                    f"RetroArch is not listening on {self.host}:{self.port}. "
                    "Enable Settings > Network > Network Commands and restart RetroArch."
                ) from error
        return response.decode("ascii", errors="replace")

    def get_status(self) -> RetroArchStatus:
        return parse_status_response(self._request("GET_STATUS"))

    def compare_and_write(self, address: int, before: bytes, after: bytes, status: RetroArchStatus) -> None:
        """Perform an explicitly enabled, bounded practice edit against the same content."""
        if not self._practice_writes:
            raise RetroArchError("Practice writes are disabled")
        if (len(before) != len(after) or not 1 <= len(after) <= self._MEMORY_CHUNK_SIZE
                or not 0 <= address <= 0xFFFF or address + len(after) > 0x10000):
            raise ValueError("Practice writes require equal-sized expected and replacement bytes in NES memory")
        if status.state not in {"PAUSED", "PLAYING"} or not status.content_crc32:
            raise RetroArchError("The writable RetroArch session is unverified")
        with self._lock:
            if self.get_status() != status or self.read_memory(address, len(before)) != before:
                raise RetroArchError("RetroArch mode, content, or target bytes changed before the write")
            response = self._request(f"WRITE_CORE_MEMORY {address:x} {after.hex(' ')}").strip().split(maxsplit=3)
            if response[:2] == ["WRITE_CORE_MEMORY", f"{address:x}"] and len(response) == 3:
                count = response[2]
                if count.isascii() and count.isdecimal() and 0 <= int(count) < len(after):
                    raise PartialMemoryWrite(address, int(count), len(after))
            if response != ["WRITE_CORE_MEMORY", f"{address:x}", str(len(after))]:
                raise RetroArchError(f"RetroArch did not confirm the write at ${address:04X}: {' '.join(response)}")
            if self.get_status() != status or self.read_memory(address, len(after)) != after:
                raise RetroArchError(f"Could not verify the write at ${address:04X}; data may have changed")

    def read_memory(self, address: int, size: int) -> bytes:
        if address < 0 or not 1 <= size <= 4096:
            raise ValueError("Memory reads require a non-negative address and 1-4096 bytes")

        chunks = []
        offset = 0
        while offset < size:
            chunk_address = address + offset
            chunk_size = min(self._MEMORY_CHUNK_SIZE, size - offset)
            response = self._request(
                f"READ_CORE_MEMORY {chunk_address:x} {chunk_size}"
            )
            data = parse_memory_response(response, chunk_address)
            if not data or len(data) > chunk_size:
                raise RetroArchError(
                    f"Expected {chunk_size} bytes at 0x{chunk_address:X}, "
                    f"received {len(data)}"
                )
            # RetroArch truncates a read at the end of the core memory
            # descriptor holding its start address (for example Game Boy WRAM
            # banks split at 0xD000), so resume from the next descriptor.
            chunks.append(data)
            offset += len(data)
        return b"".join(chunks)
