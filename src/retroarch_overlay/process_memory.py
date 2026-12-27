"""Windows process-memory primitives for plugins that write into the running emulator.

RetroArch's network command channel is read-only, so a plugin that changes the game finds the
core's copy of a memory block inside retroarch.exe and writes there. This module is the shared
Win32 layer: finding RetroArch, opening it, walking and searching its memory, and checked reads
and writes. Plugins keep their game knowledge (which block, how to recognize it, what may be
written) and verify every write against RetroArch's own read.

Every function raises ProcessMemoryError (or OSError from Win32) on failure. A write that lands
only partly raises PartialProcessWrite with the number of bytes written, so the caller can undo it.
"""

from __future__ import annotations

import ctypes
import socket
import sys
from collections.abc import Iterable, Mapping
from ctypes import wintypes
from pathlib import Path

RETROARCH_EXECUTABLE = "retroarch.exe"
SCAN_CHUNK = 0x400000
MAX_REGION = 0x10000000
USER_SPACE_END = 0x00007FFFFFFFFFFF

_PROCESS_ACCESS = 0x0400 | 0x0010 | 0x0020 | 0x0008  # QUERY_INFORMATION | VM_READ | VM_WRITE | VM_OPERATION
_QUERY_LIMITED_INFORMATION = 0x1000
_MEM_COMMIT, _MEM_PRIVATE, _MEM_MAPPED, _MEM_IMAGE = 0x1000, 0x20000, 0x40000, 0x1000000
_PAGE_NOACCESS, _PAGE_GUARD = 0x01, 0x100
_PAGE_READWRITE, _PAGE_WRITECOPY, _PAGE_EXECUTE_READWRITE, _PAGE_EXECUTE_WRITECOPY = 0x04, 0x08, 0x40, 0x80
_ERROR_INSUFFICIENT_BUFFER = 122


class ProcessMemoryError(RuntimeError):
    pass


class PartialProcessWrite(ProcessMemoryError):
    def __init__(self, address: int, written: int, total: int) -> None:
        super().__init__(f"Process wrote only {written} of {total} bytes at ${address:04X}")
        self.address = address
        self.written = written
        self.total = total


def require_windows(feature: str = "Writing game memory") -> None:
    if sys.platform != "win32":
        raise ProcessMemoryError(f"{feature} is available on Windows only")


def _kernel32():
    require_windows()
    return ctypes.WinDLL("kernel32", use_last_error=True)


# ---- finding RetroArch ---------------------------------------------------------


class _ProcessEntry32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


class _ModuleEntry32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD), ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
        ("szModule", wintypes.WCHAR * 256), ("szExePath", wintypes.WCHAR * 260),
    ]


def _snapshot(flags: int, process_id: int) -> int:
    create = _kernel32().CreateToolhelp32Snapshot
    create.argtypes = [wintypes.DWORD, wintypes.DWORD]
    create.restype = wintypes.HANDLE
    snapshot = create(flags, process_id)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(snapshot)


def retroarch_processes() -> tuple[tuple[int, str], ...]:
    """(process id, executable path, "" if unreadable) for each running retroarch.exe."""
    kernel32 = _kernel32()
    snapshot = _snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    try:
        entry = _ProcessEntry32()
        entry.dwSize = ctypes.sizeof(entry)
        first, following = kernel32.Process32FirstW, kernel32.Process32NextW
        for function in (first, following):
            function.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32)]
            function.restype = wintypes.BOOL
        if not first(snapshot, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        found = []
        while True:
            if entry.szExeFile.casefold() == RETROARCH_EXECUTABLE:
                process_id = int(entry.th32ProcessID)
                found.append((process_id, process_image_path(process_id)))
            if not following(snapshot, ctypes.byref(entry)):
                break
        return tuple(found)
    finally:
        close_handle(snapshot, check=False)


def _image_name(handle: int) -> str:
    query = _kernel32().QueryFullProcessImageNameW
    query.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query.restype = wintypes.BOOL
    buffer = ctypes.create_unicode_buffer(32768)
    size = wintypes.DWORD(len(buffer))
    if not query(handle, 0, buffer, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buffer.value


def process_image_path(process_id: int) -> str:
    """The executable path of a process, or "" when it cannot be queried."""
    open_function = _kernel32().OpenProcess
    open_function.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_function.restype = wintypes.HANDLE
    handle = open_function(_QUERY_LIMITED_INFORMATION, False, process_id)
    if not handle:
        return ""
    try:
        return _image_name(int(handle))
    except OSError:
        return ""
    finally:
        close_handle(int(handle), check=False)


def udp_port_owner(port: int) -> int:
    """The one local process bound to this UDP port (RetroArch's network command port)."""
    require_windows()
    get_table = ctypes.WinDLL("iphlpapi", use_last_error=True).GetExtendedUdpTable
    get_table.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG), wintypes.BOOL,
                          wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    get_table.restype = wintypes.ULONG
    size = wintypes.ULONG()
    result = get_table(None, ctypes.byref(size), False, socket.AF_INET, 1, 0)  # UDP_TABLE_OWNER_PID
    if result != _ERROR_INSUFFICIENT_BUFFER:
        raise ProcessMemoryError(f"Unable to inspect RetroArch UDP endpoint ({result})")
    for _ in range(3):  # the table can grow between the size query and the read
        buffer = ctypes.create_string_buffer(size.value)
        result = get_table(buffer, ctypes.byref(size), False, socket.AF_INET, 1, 0)
        if result != _ERROR_INSUFFICIENT_BUFFER:
            break
    if result:
        raise ProcessMemoryError(f"Unable to inspect RetroArch UDP endpoint ({result})")
    count = int.from_bytes(buffer.raw[:4], "little")
    owners = set()
    for index in range(count):
        row = buffer.raw[4 + 12 * index:16 + 12 * index]
        address = int.from_bytes(row[:4], "little")
        local_port = socket.ntohs(int.from_bytes(row[4:8], "little") & 0xFFFF)
        if local_port == port and address in (0, 0x0100007F):  # any or loopback
            owners.add(int.from_bytes(row[8:12], "little"))
    if len(owners) != 1:
        raise ProcessMemoryError("Cannot uniquely identify the local RetroArch network process")
    return owners.pop()


def verify_retroarch(handle: int, process_id: int, core_module: str | None = None) -> None:
    """The handle is retroarch.exe and, if named, has the core DLL (e.g. mesen_libretro.dll) loaded."""
    if Path(_image_name(handle)).name.casefold() != RETROARCH_EXECUTABLE:
        raise ProcessMemoryError("The network endpoint does not belong to RetroArch")
    if core_module is not None and not has_module(process_id, core_module):
        raise ProcessMemoryError(f"RetroArch is not running the {core_module} core")


def has_module(process_id: int, module_name: str) -> bool:
    kernel32 = _kernel32()
    snapshot = _snapshot(0x08 | 0x10, process_id)  # TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32
    try:
        entry = _ModuleEntry32()
        entry.dwSize = ctypes.sizeof(entry)
        first, following = kernel32.Module32FirstW, kernel32.Module32NextW
        for function in (first, following):
            function.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ModuleEntry32)]
            function.restype = wintypes.BOOL
        if not first(snapshot, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        wanted = module_name.casefold()
        while True:
            if entry.szModule.casefold() == wanted:
                return True
            if not following(snapshot, ctypes.byref(entry)):
                return False
    finally:
        close_handle(snapshot, check=False)


# ---- handles, reads and writes -----------------------------------------------------


def open_process(process_id: int) -> int:
    open_function = _kernel32().OpenProcess
    open_function.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_function.restype = wintypes.HANDLE
    handle = open_function(_PROCESS_ACCESS, False, process_id)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def close_handle(handle: int, *, check: bool = True) -> None:
    close = _kernel32().CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    if not close(handle) and check:
        raise ctypes.WinError(ctypes.get_last_error())


def read_process(handle: int, address: int, size: int) -> bytes:
    read = _kernel32().ReadProcessMemory
    read.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                     ctypes.POINTER(ctypes.c_size_t)]
    read.restype = wintypes.BOOL
    buffer, done = ctypes.create_string_buffer(size), ctypes.c_size_t()
    if not read(handle, ctypes.c_void_p(address), buffer, size, ctypes.byref(done)):
        raise ctypes.WinError(ctypes.get_last_error())
    if done.value != size:
        raise ProcessMemoryError(f"Short process read at 0x{address:X}")
    return buffer.raw


def write_process(handle: int, address: int, data: bytes, game_address: int | None = None) -> None:
    """Write all of data or raise; game_address (for messages) defaults to the process address."""
    write = _kernel32().WriteProcessMemory
    write.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                      ctypes.POINTER(ctypes.c_size_t)]
    write.restype = wintypes.BOOL
    buffer, done = ctypes.create_string_buffer(data, len(data)), ctypes.c_size_t()
    success = write(handle, ctypes.c_void_p(address), buffer, len(data), ctypes.byref(done))
    if done.value != len(data):
        if not done.value and not success:
            raise ctypes.WinError(ctypes.get_last_error())
        raise PartialProcessWrite(address if game_address is None else game_address, done.value, len(data))
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())


# ---- finding a memory block ------------------------------------------------------------


class _MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD),
    ]


def memory_regions(handle: int, *, include_image: bool = False, writable: bool = True,
                   copy_on_write: bool | None = None, min_size: int = 0x800,
                   max_size: int = MAX_REGION, mapped: bool = False) -> list[tuple[int, int]]:
    """(base, size) of committed, accessible regions in user space.

    Private heap regions always; DLL image sections (a core's static arrays) with include_image.
    mapped lists file-mapping sections instead (cores such as melonDS DS keep guest RAM in one).
    writable keeps read-write pages; copy_on_write (default: same as include_image) also keeps
    write-copy pages, as image data sections are.
    """
    query = _kernel32().VirtualQueryEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_MemoryBasicInformation), ctypes.c_size_t]
    query.restype = ctypes.c_size_t
    kinds = (_MEM_PRIVATE, _MEM_IMAGE) if include_image else (_MEM_PRIVATE,)
    if mapped:
        kinds = (_MEM_MAPPED,)
    protection = _PAGE_READWRITE | _PAGE_EXECUTE_READWRITE
    if include_image if copy_on_write is None else copy_on_write:
        protection |= _PAGE_WRITECOPY | _PAGE_EXECUTE_WRITECOPY
    regions = []
    address = 0x10000
    while address < USER_SPACE_END:
        information = _MemoryBasicInformation()
        if not query(handle, ctypes.c_void_p(address), ctypes.byref(information), ctypes.sizeof(information)):
            break
        base, size = int(information.BaseAddress or 0), int(information.RegionSize)
        accessible = (information.Protect & protection if writable
                      else not information.Protect & _PAGE_NOACCESS)
        if (information.State == _MEM_COMMIT and information.Type in kinds and accessible
                and not information.Protect & _PAGE_GUARD and min_size <= size <= max_size):
            regions.append((base, size))
        if base + size <= address:
            break
        address = base + size
    return regions


def search(handle: int, needles: Iterable[bytes], regions: Iterable[tuple[int, int]]) -> dict[bytes, set[int]]:
    """Every process address where each needle starts, scanning the regions in overlapping chunks."""
    hits: dict[bytes, set[int]] = {needle: set() for needle in needles}
    if not hits:
        return hits
    overlap = max(map(len, hits)) - 1
    for base, size in regions:
        for offset in range(0, size, SCAN_CHUNK):
            try:
                chunk = read_process(handle, base + offset, min(SCAN_CHUNK + overlap, size - offset))
            except (OSError, ProcessMemoryError):
                continue  # a page went away mid-scan; the rest of the region may still read
            for needle in hits:
                position = chunk.find(needle)
                while position >= 0:
                    hits[needle].add(base + offset + position)
                    position = chunk.find(needle, position + 1)
    return hits


def stable_windows(before: bytes, after: bytes, live: Mapping[int, bytes], window: int,
                   min_distinct: int = 6) -> tuple[int, int]:
    """(windows considered, windows matching the live read) for a candidate block.

    live was read between the two process reads, so a window that held still in both must equal
    the live value if this is the right block. Windows that changed, or are too uniform to tell
    blocks apart, are not considered.
    """
    considered = matched = 0
    for offset, expected in live.items():
        candidate = before[offset:offset + window]
        if candidate != after[offset:offset + window] or len(set(candidate)) < min_distinct:
            continue
        considered += 1
        matched += candidate == expected
    return considered, matched


def mostly_matches(considered: int, matched: int, minimum: int = 4) -> bool:
    """At least minimum stable windows, and 90% of them match."""
    return considered >= minimum and matched * 10 >= considered * 9
