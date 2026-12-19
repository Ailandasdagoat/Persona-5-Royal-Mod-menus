"""Win32 memory reading, writing, exact scanning, and snapshot diffing for P5R.exe."""

from __future__ import annotations

import array
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import struct
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_OPERATION = 0x0008
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_ACCESS_FLAGS = (
    PROCESS_VM_READ
    | PROCESS_VM_WRITE
    | PROCESS_VM_OPERATION
    | PROCESS_QUERY_INFORMATION
)

TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
MEM_IMAGE = 0x1000000

PAGE_READWRITE = 0x04
PAGE_WRITECOPY = 0x08
PAGE_EXECUTE_READWRITE = 0x40
PAGE_EXECUTE_WRITECOPY = 0x80
PAGE_GUARD = 0x100
PAGE_NOACCESS = 0x01

WRITABLE_PROTECTIONS = (
    PAGE_READWRITE
    | PAGE_WRITECOPY
    | PAGE_EXECUTE_READWRITE
    | PAGE_EXECUTE_WRITECOPY
)


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.POINTER(ctypes.c_byte)),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", ctypes.c_wchar * 256),
        ("szExePath", ctypes.c_wchar * 260),
    ]


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32FirstW.restype = wintypes.BOOL
kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.restype = wintypes.BOOL
kernel32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
kernel32.Module32FirstW.restype = wintypes.BOOL
kernel32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
kernel32.Module32NextW.restype = wintypes.BOOL
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.VirtualQueryEx.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    ctypes.POINTER(MEMORY_BASIC_INFORMATION),
    ctypes.c_size_t,
]
kernel32.VirtualQueryEx.restype = ctypes.c_size_t
kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.WriteProcessMemory.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.WriteProcessMemory.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    name: str


@dataclass(frozen=True)
class ModuleInfo:
    name: str
    base_address: int
    size: int
    path: str


@dataclass(frozen=True)
class MemoryRegion:
    base: int
    size: int
    is_image: bool
    allocation_base: int


class MemoryEngineError(RuntimeError):
    """Raised when attaching to or reading/writing a target process fails."""


_FMT_MAP = {
    "uint8": "<B",
    "uint16": "<H",
    "int32": "<i",
    "uint32": "<I",
    "int64": "<q",
    "uint64": "<Q",
    "float": "<f",
    "double": "<d",
}

_SIZE_MAP = {
    "uint8": 1,
    "uint16": 2,
    "int32": 4,
    "uint32": 4,
    "int64": 8,
    "uint64": 8,
    "float": 4,
    "double": 8,
}

_ARRAY_CODE_MAP = {
    "uint8": "B",
    "uint16": "H",
    "int32": "i",
    "uint32": "I",
    "int64": "q",
    "uint64": "Q",
    "float": "f",
    "double": "d",
}

DEFAULT_SCAN_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MiB per ReadProcessMemory call
DEFAULT_SCAN_MAX_REGION_BYTES = 1024 * 1024 * 1024  # chunked scans handle up to 1 GiB regions


def list_processes() -> List[ProcessInfo]:
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        raise MemoryEngineError(f"CreateToolhelp32Snapshot failed: {ctypes.get_last_error()}")

    processes: List[ProcessInfo] = []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                processes.append(ProcessInfo(pid=entry.th32ProcessID, name=entry.szExeFile))
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return processes


def find_processes_by_names(names: Sequence[str]) -> List[ProcessInfo]:
    wanted = {name.lower() for name in names}
    return [proc for proc in list_processes() if proc.name.lower() in wanted]


def pack_value(value: float | int, value_type: str) -> bytes:
    if value_type not in _FMT_MAP:
        raise ValueError(f"Unsupported value type: {value_type!r}")
    if value_type in ("float", "double"):
        return struct.pack(_FMT_MAP[value_type], float(value))
    return struct.pack(_FMT_MAP[value_type], int(value))


def unpack_value(raw: bytes, value_type: str) -> float | int:
    if value_type not in _FMT_MAP:
        raise ValueError(f"Unsupported value type: {value_type!r}")
    return struct.unpack(_FMT_MAP[value_type], raw)[0]


def value_type_size(value_type: str) -> int:
    if value_type not in _SIZE_MAP:
        raise ValueError(f"Unsupported value type: {value_type!r}")
    return _SIZE_MAP[value_type]


def is_key_just_pressed(vk_code: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk_code) & 0x0001)


class ProcessMemory:
    """Manages an attached Windows process handle, exact scans, and diff snapshots."""

    def __init__(self) -> None:
        self.handle: Optional[int] = None
        self.pid: Optional[int] = None
        self.process_name: str = ""
        self.base_address: Optional[int] = None
        self.modules: List[ModuleInfo] = []

    @property
    def is_attached(self) -> bool:
        return self.handle is not None and self.pid is not None

    def attach(self, pid: int, process_name: str = "") -> None:
        self.detach()
        handle = kernel32.OpenProcess(PROCESS_ACCESS_FLAGS, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            raise MemoryEngineError(
                f"Failed to open PID {pid} (Win32 error {err}). "
                "Try running as Administrator if using Xbox App / Game Pass."
            )
        self.handle = handle
        self.pid = pid
        self.process_name = process_name
        self.modules = self._enumerate_modules(pid)
        self.base_address = self.modules[0].base_address if self.modules else None

    def attach_by_names(self, names: Sequence[str]) -> ProcessInfo:
        matches = find_processes_by_names(names)
        if not matches:
            raise MemoryEngineError(
                f"Could not find any running process matching: {', '.join(names)}"
            )
        target = matches[0]
        self.attach(target.pid, target.name)
        return target

    def detach(self) -> None:
        if self.handle:
            kernel32.CloseHandle(self.handle)
        self.handle = None
        self.pid = None
        self.process_name = ""
        self.base_address = None
        self.modules = []

    def _ensure_attached(self) -> int:
        if not self.handle:
            raise MemoryEngineError("Not attached to any process.")
        return self.handle

    def _enumerate_modules(self, pid: int) -> List[ModuleInfo]:
        snapshot = kernel32.CreateToolhelp32Snapshot(
            TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid
        )
        if snapshot == INVALID_HANDLE_VALUE:
            return []

        modules: List[ModuleInfo] = []
        entry = MODULEENTRY32W()
        entry.dwSize = ctypes.sizeof(MODULEENTRY32W)
        try:
            if kernel32.Module32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    base_addr = ctypes.cast(entry.modBaseAddr, ctypes.c_void_p).value or 0
                    modules.append(
                        ModuleInfo(
                            name=entry.szModule,
                            base_address=base_addr,
                            size=entry.modBaseSize,
                            path=entry.szExePath,
                        )
                    )
                    if not kernel32.Module32NextW(snapshot, ctypes.byref(entry)):
                        break
        finally:
            kernel32.CloseHandle(snapshot)
        return modules

    def read_bytes(self, address: int, size: int) -> bytes:
        handle = self._ensure_attached()
        if size <= 0:
            return b""
        buf = (ctypes.c_ubyte * size)()
        bytes_read = ctypes.c_size_t(0)
        ok = kernel32.ReadProcessMemory(
            handle, ctypes.c_void_p(address), buf, size, ctypes.byref(bytes_read)
        )
        if not ok or bytes_read.value == 0:
            err = ctypes.get_last_error()
            raise MemoryEngineError(f"ReadProcessMemory failed at 0x{address:X} (err {err}).")
        # ctypes.string_at copies the raw C buffer directly to bytes. Slicing the
        # ctypes array (`buf[:n]`) would build a multi-million-element Python list.
        return ctypes.string_at(ctypes.addressof(buf), bytes_read.value)

    def write_bytes(self, address: int, data: bytes) -> int:
        handle = self._ensure_attached()
        if not data:
            return 0
        buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        bytes_written = ctypes.c_size_t(0)
        ok = kernel32.WriteProcessMemory(
            handle, ctypes.c_void_p(address), buf, len(data), ctypes.byref(bytes_written)
        )
        if not ok or bytes_written.value != len(data):
            err = ctypes.get_last_error()
            raise MemoryEngineError(f"WriteProcessMemory failed at 0x{address:X} (err {err}).")
        return bytes_written.value

    def read_value(self, address: int, value_type: str = "int32") -> float | int:
        size = value_type_size(value_type)
        raw = self.read_bytes(address, size)
        if len(raw) != size:
            raise MemoryEngineError(f"Short read at 0x{address:X}.")
        return unpack_value(raw, value_type)

    def write_value(self, address: int, value: float | int, value_type: str = "int32") -> None:
        self.write_bytes(address, pack_value(value, value_type))

    def iter_writable_region_infos(
        self,
        include_image: bool = True,
        max_region_bytes: int = 64 * 1024 * 1024,
    ) -> Iterable[MemoryRegion]:
        """Yield `MemoryRegion` info for writable committed memory (private heap first, then image)."""
        handle = self._ensure_attached()
        mbi = MEMORY_BASIC_INFORMATION()
        address = 0x10000
        max_address = 0x7FFFFFFFFFFF
        image_regions: List[MemoryRegion] = []

        while address < max_address:
            queried = kernel32.VirtualQueryEx(
                handle, ctypes.c_void_p(address), ctypes.byref(mbi), ctypes.sizeof(mbi)
            )
            if queried == 0:
                break
            base = mbi.BaseAddress or 0
            region_size = mbi.RegionSize
            if region_size == 0:
                break

            is_committed = mbi.State == MEM_COMMIT
            is_guarded = bool(mbi.Protect & (PAGE_GUARD | PAGE_NOACCESS))
            is_writable = bool(mbi.Protect & WRITABLE_PROTECTIONS)

            if is_committed and not is_guarded and is_writable and 0 < region_size <= max_region_bytes:
                info = MemoryRegion(
                    base=base,
                    size=region_size,
                    is_image=(mbi.Type == MEM_IMAGE),
                    allocation_base=mbi.AllocationBase or 0,
                )
                if mbi.Type == MEM_PRIVATE:
                    yield info
                elif include_image and mbi.Type == MEM_IMAGE:
                    image_regions.append(info)

            next_addr = base + region_size
            if next_addr <= address:
                break
            address = next_addr

        for region in image_regions:
            yield region

    def iter_writable_regions(
        self,
        include_image: bool = True,
        max_region_bytes: int = 64 * 1024 * 1024,
    ) -> Iterable[Tuple[int, int]]:
        """Yield `(base, size)` for writable committed memory (private heap first, then image)."""
        for region in self.iter_writable_region_infos(
            include_image=include_image, max_region_bytes=max_region_bytes
        ):
            yield region.base, region.size

    def iter_memory_chunks(
        self,
        base: int,
        size: int,
        chunk_size: int = DEFAULT_SCAN_CHUNK_SIZE,
        overlap: int = 0,
    ) -> Iterator[Tuple[int, int, bytes]]:
        """
        Read a memory range in bounded chunks for fast, low-memory scanning.

        Yields `(chunk_base, valid_len, data)`: `valid_len` bytes belong to this
        chunk's unique range and up to `overlap` trailing bytes are included so
        needles matching across a chunk boundary are still found. A failed chunk
        is yielded with `data == b""` so scanning can continue.
        """
        if chunk_size <= 0:
            raise ValueError("chunk_size must be > 0.")
        if overlap < 0:
            raise ValueError("overlap must be >= 0.")
        offset = 0
        while offset < size:
            valid_len = min(chunk_size, size - offset)
            read_len = min(size - offset, valid_len + overlap)
            chunk_base = base + offset
            try:
                data = self.read_bytes(chunk_base, read_len)
            except MemoryEngineError:
                data = b""
            yield chunk_base, valid_len, data
            offset += valid_len

    def read_values_batch(
        self,
        addresses: Sequence[int],
        value_type: str = "int32",
    ) -> Dict[int, float | int]:
        """
        Read values at many addresses with coalesced `ReadProcessMemory` calls.

        Addresses are sorted into small clusters and each cluster is read in a
        single call (falling back to individual reads if a span is unreadable).
        Missing/unreadable addresses are simply absent from the result dict.
        """
        width = value_type_size(value_type)
        fmt = _FMT_MAP[value_type]
        unique = sorted({int(addr) for addr in addresses if addr is not None and int(addr) > 0})
        values: Dict[int, float | int] = {}
        if not unique:
            return values

        clusters: List[List[int]] = []
        cluster: List[int] = [unique[0]]
        for addr in unique[1:]:
            # Coalesce nearby addresses; cap each span at 64 KiB.
            if addr - cluster[-1] <= 256 and (addr + width - cluster[0]) <= 64 * 1024:
                cluster.append(addr)
            else:
                clusters.append(cluster)
                cluster = [addr]
        clusters.append(cluster)

        for cluster_addrs in clusters:
            start = cluster_addrs[0]
            end = cluster_addrs[-1] + width
            try:
                raw = self.read_bytes(start, end - start)
            except MemoryEngineError:
                raw = b""
            if len(raw) == end - start:
                for addr in cluster_addrs:
                    offset = addr - start
                    values[addr] = struct.unpack_from(fmt, raw, offset)[0]
                continue
            for addr in cluster_addrs:
                try:
                    raw_one = self.read_bytes(addr, width)
                    if len(raw_one) == width:
                        values[addr] = struct.unpack(fmt, raw_one)[0]
                except MemoryEngineError:
                    pass
        return values

    def scan_exact(
        self,
        value: float | int,
        value_type: str = "int32",
        aligned: bool = True,
        max_results: int = 500_000,
        include_image: bool = True,
        tolerance: float = 0.05,
        chunk_size: int = DEFAULT_SCAN_CHUNK_SIZE,
        max_region_bytes: int = DEFAULT_SCAN_MAX_REGION_BYTES,
    ) -> List[int]:
        """
        Fast exact-value scan over writable memory, reading in bounded chunks.

        Integers use C-speed `bytes.find`; floats use `array` decoding and the
        tolerance filter. Large regions are supported via chunking instead of
        being skipped or allocated in one piece.
        """
        width = value_type_size(value_type)
        results: List[int] = []
        regions = self.iter_writable_regions(
            include_image=include_image, max_region_bytes=max_region_bytes
        )

        if value_type in ("float", "double"):
            target_f = float(value)
            code = _ARRAY_CODE_MAP[value_type]
            for base, size in regions:
                for chunk_base, valid_len, data in self.iter_memory_chunks(
                    base, size, chunk_size=chunk_size, overlap=width - 1
                ):
                    if not data:
                        continue
                    if not aligned:
                        fmt = _FMT_MAP[value_type]
                        limit = min(len(data), valid_len + width - 1) - width + 1
                        for byte_off in range(max(0, limit)):
                            if abs(struct.unpack_from(fmt, data, byte_off)[0] - target_f) <= tolerance:
                                results.append(chunk_base + byte_off)
                                if len(results) >= max_results:
                                    return results
                        continue
                    usable = min(len(data), valid_len + width - 1)
                    first_byte = (-chunk_base) % width
                    if usable <= first_byte:
                        continue
                    usable = first_byte + ((usable - first_byte) // width) * width
                    if usable <= first_byte:
                        continue
                    arr = array.array(code)
                    arr.frombytes(data[first_byte:usable])
                    for idx in range(len(arr)):
                        start_off = first_byte + idx * width
                        if start_off >= valid_len:
                            break
                        candidate = arr[idx]
                        if abs(candidate - target_f) <= tolerance:
                            results.append(chunk_base + start_off)
                            if len(results) >= max_results:
                                return results
            return results

        needle = pack_value(value, value_type)
        for base, size in regions:
            for chunk_base, valid_len, data in self.iter_memory_chunks(
                base, size, chunk_size=chunk_size, overlap=width - 1
            ):
                if not data:
                    continue
                search_from = 0
                # A match may start anywhere in [0, valid_len); the overlap tail lets
                # the full needle finish beyond valid_len at a chunk boundary.
                search_end = min(len(data), valid_len + width - 1)
                while search_from < valid_len:
                    idx = data.find(needle, search_from, search_end)
                    if idx == -1:
                        break
                    addr = chunk_base + idx
                    if not aligned or (addr % width == 0):
                        results.append(addr)
                        if len(results) >= max_results:
                            return results
                    search_from = idx + 1
        return results

    def filter_addresses(
        self,
        addresses: Sequence[int],
        value: float | int,
        value_type: str = "int32",
        tolerance: float = 0.05,
    ) -> List[int]:
        values = self.read_values_batch(addresses, value_type=value_type)
        target_f = float(value)
        matched: List[int] = []
        for addr in addresses:
            if addr not in values:
                continue
            current = values[addr]
            if value_type in ("float", "double"):
                if abs(float(current) - target_f) <= tolerance:
                    matched.append(addr)
            elif current == value:
                matched.append(addr)
        return matched

    def capture_snapshot(
        self,
        include_image: bool = True,
        max_total_bytes: int = 512 * 1024 * 1024,
    ) -> Dict[int, bytes]:
        """Capture writable memory regions for Unknown Initial Value / Changed-Unchanged scans (image regions first)."""
        snapshot: Dict[int, bytes] = {}
        total = 0
        regions = list(self.iter_writable_region_infos(include_image=include_image))
        regions.sort(key=lambda r: (not r.is_image, r.base))
        for region in regions:
            if total + region.size > max_total_bytes:
                continue
            try:
                data = self.read_bytes(region.base, region.size)
            except MemoryEngineError:
                continue
            snapshot[region.base] = data
            total += len(data)
        return snapshot

    def diff_snapshot(
        self,
        snapshot: Dict[int, bytes],
        mode: str,
        value_type: str = "int32",
        max_results: int = 500_000,
    ) -> List[Tuple[int, float | int]]:
        """
        Compare live process memory against `snapshot` using `mode`:
        'changed', 'unchanged', 'increased', or 'decreased'.
        Returns list of `(address, current_value)`.
        """
        if mode not in ("changed", "unchanged", "increased", "decreased"):
            raise ValueError(f"Unsupported diff mode: {mode!r}")

        width = value_type_size(value_type)
        code = _ARRAY_CODE_MAP[value_type]
        results: List[Tuple[int, float | int]] = []

        for base, old_bytes in snapshot.items():
            try:
                new_bytes = self.read_bytes(base, len(old_bytes))
            except MemoryEngineError:
                continue
            count = min(len(old_bytes), len(new_bytes)) // width
            if count <= 0:
                continue
            old_arr = array.array(code)
            old_arr.frombytes(old_bytes[: count * width])
            new_arr = array.array(code)
            new_arr.frombytes(new_bytes[: count * width])
            for idx, (old_val, new_val) in enumerate(zip(old_arr, new_arr)):
                if mode == "unchanged":
                    matched = old_val == new_val
                elif mode == "changed":
                    matched = old_val != new_val
                elif mode == "increased":
                    matched = new_val > old_val
                else:
                    matched = new_val < old_val
                if matched:
                    results.append((base + idx * width, new_val))
                    if len(results) >= max_results:
                        return results
        return results

    def filter_candidates_by_diff(
        self,
        prev_candidates: Sequence[Tuple[int, float | int]],
        mode: str,
        value_type: str = "int32",
    ) -> List[Tuple[int, float | int]]:
        """Filter an existing `(address, last_value)` list by 'changed'/'unchanged'/'increased'/'decreased'."""
        if mode not in ("changed", "unchanged", "increased", "decreased"):
            raise ValueError(f"Unsupported diff mode: {mode!r}")
        current_values = self.read_values_batch(
            [addr for addr, _prev in prev_candidates], value_type=value_type
        )
        out: List[Tuple[int, float | int]] = []
        for addr, prev_val in prev_candidates:
            if addr not in current_values:
                continue
            cur_val = current_values[addr]
            if (
                (mode == "unchanged" and cur_val == prev_val)
                or (mode == "changed" and cur_val != prev_val)
                or (mode == "increased" and cur_val > prev_val)
                or (mode == "decreased" and cur_val < prev_val)
            ):
                out.append((addr, cur_val))
        return out
