"""Ailandas P5R Injection Machine — domain logic, social caps, HP/SP, Yen, palace auto-complete, SaveData auto-find and quicksave."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import struct
import time
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from memory_engine import MemoryEngineError, ProcessMemory

APP_TITLE = "Ailandas P5R Injection Machine"

P5R_PROCESS_NAMES = ("P5R.exe",)

MAX_YEN = 9_999_999
DEFAULT_YEN_STEP = 100_000

# Verified Persona 5 Royal Social Stat internal point thresholds for Ranks 2, 3, 4, 5 (Max).
# Rank 1 starts at 0; Rank 5 is the hard default ceiling for each stat.
SOCIAL_STAT_THRESHOLDS: Dict[str, Tuple[int, int, int, int]] = {
    "knowledge": (34, 82, 126, 192),
    "charm": (6, 52, 92, 132),
    "proficiency": (12, 34, 60, 87),
    "guts": (11, 38, 68, 113),
    "kindness": (14, 47, 94, 136),
}

SOCIAL_STAT_LABELS: Dict[str, str] = {
    "knowledge": "Knowledge",
    "charm": "Charm",
    "proficiency": "Proficiency",
    "guts": "Guts",
    "kindness": "Kindness",
}

PALACE_PRESETS: Tuple[str, ...] = (
    "1. Kamoshida's Palace (Castle)",
    "2. Madarame's Palace (Museum)",
    "3. Kaneshiro's Palace (Bank)",
    "4. Futaba's Palace (Pyramid)",
    "5. Okumura's Palace (Spaceport)",
    "6. Sae's Palace (Casino)",
    "7. Shido's Palace (Cruiser)",
    "8. Mementos Depths / Qliphoth",
    "9. Maruki's Palace (Lab — 3rd Semester)",
)

# ---------------------------------------------------------------------------
# SaveData memory layout
# Verified against the P5R Steam 1.04 v30 cheat table (SaveData direct
# children) and the Amicitia wiki flag tables. All offsets are relative to the
# in-memory SaveData base; the bitflag array base is SaveData base + 4.
# ---------------------------------------------------------------------------
SAVE_DATA_MONEY_OFFSET = 0x0
SAVE_DATA_FLAGS_OFFSET = 0x4
SAVE_DATA_FLAGS_SIZE = 1600  # 12,800 flags = 1,600 bytes = 0x640
SAVE_DATA_WEATHER_OFFSET = 0x5C6  # low nibble: 1 Sunny, 2 Rainy, 4 Cloudy, 8 Snowy
SAVE_DATA_DIFFICULTY_OFFSET = 0x5D0  # one-hot: 1 SAFE, 2 EASY, 4 NORMAL, 8 HARD, 16 MERCILESS
SAVE_DATA_SECURITY_OFFSET = 0x850  # Palace security % (CT: +1455C - 0x13D0C -> +0x850)
SAVE_DATA_DATE_OFFSET = 0x7050  # u16 day, u8 time, u8 next_enabled, u16 next_day, u8 next_time
SAVE_DATA_LAST_NAME_OFFSET = 0x102BA  # 20 bytes, Atlus custom glyph encoding
SAVE_DATA_FIRST_NAME_OFFSET = 0x102CE  # 20 bytes
SAVE_DATA_FULL_NAME_OFFSET = 0x102E2  # 40 bytes
SAVE_DATA_GROUP_NAME_OFFSET = 0x1030A  # 24 bytes
SAVE_DATA_PLAYTIME_OFFSET = 0x13C04  # uint32 seconds, always a multiple of 1800 (30 min)
SAVE_DATA_PARTY_MASK_OFFSET = 0x5CA  # 9-bit availability mask: byte+0 bits Skull..Crow, byte+1 bit0 Violet
SAVE_DATA_PARTY_MASK_SIZE = 2
SAVE_DATA_PARTY_MASK_BITS = 9
SAVE_DATA_PARTY_MASK_ALL = (1 << SAVE_DATA_PARTY_MASK_BITS) - 1  # 0x1FF
SAVE_DATA_SOCIAL_STATS_OFFSET = 0x101E0  # five little-endian uint16 points (max per stat)
SAVE_DATA_SOCIAL_STATS_SIZE = 10
SOCIAL_STAT_KEYS: Tuple[str, ...] = ("knowledge", "charm", "proficiency", "guts", "kindness")
SAVE_DATA_SOCIAL_STAT_OFFSETS: Dict[str, int] = {
    "knowledge": SAVE_DATA_SOCIAL_STATS_OFFSET + 0,
    "charm": SAVE_DATA_SOCIAL_STATS_OFFSET + 2,
    "proficiency": SAVE_DATA_SOCIAL_STATS_OFFSET + 4,
    "guts": SAVE_DATA_SOCIAL_STATS_OFFSET + 6,
    "kindness": SAVE_DATA_SOCIAL_STATS_OFFSET + 8,
}
SAVE_DATA_SNAPSHOT_SIZE = 0x149B0  # covers the whole struct through Jazz Club Skills

# ---------------------------------------------------------------------------
# Character / Persona stats block ("Stats / Personas", Game Pass v30.2 CT)
# Lies BEFORE the SaveData base: the Stats/Personas root is at SaveData - 0x34B6.
# Verified live against P5R.exe 1.10.27.0 (Game Pass).
#   Joker group           : root + 0x0
#   Teammate slot 0..8    : root + 0x2D0 + 0x2A0 * slot (Skull..Violet)
#   Level (u8)            : group + 0x2
#   Exp   (u32 LE)        : group + 0x6
# Teammates also expose equipped Persona ID (u16) at group +0, Traits at +4,
# Skills at +0xA and stats at +0x1A. The CT labels the teammate Level/Exp as
# the character's level/EXP, and those fields coincide with the equipped
# Persona's level/EXP, so both stay consistent when written together.
# ---------------------------------------------------------------------------
STATS_PERSONAS_REL_OFFSET = -0x34B6
CHARACTER_LEVEL_OFFSET = 0x2  # u8
CHARACTER_EXP_OFFSET = 0x6  # u32 LE
TEAMMATE_GROUP_BASE_OFFSET = 0x2D0
TEAMMATE_GROUP_STRIDE = 0x2A0
TEAMMATE_GROUP_COUNT = 9
# Covers the Joker group, his 12 Persona stock slots, and all 9 teammate groups.
STATS_PERSONAS_REGION_SIZE = TEAMMATE_GROUP_BASE_OFFSET + TEAMMATE_GROUP_STRIDE * TEAMMATE_GROUP_COUNT  # 0x1A70
LEVEL_CAP = 99
# P5R cumulative EXP to reach Lv99. The live curve is floor(1.4 * L^3) + 10:
# live Lv30/36/43/45 characters sit at exactly 37,810 / 65,328 / 111,319 / 127,585,
# which gives 1,358,428 at Lv99 (also independently reported for P5R).
LEVEL_99_EXP = 1_358_428
# Version-2 quicksave blob layout: Stats/Personas region followed by the SaveData block.
SNAPSHOT_STATS_PERSONAS_SIZE = STATS_PERSONAS_REGION_SIZE
SNAPSHOT_BLOB_SIZE = SNAPSHOT_STATS_PERSONAS_SIZE + SAVE_DATA_SNAPSHOT_SIZE
SNAPSHOT_FORMAT_VERSION = 2

# Static SaveData base RVAs verified against the public v30 cheat tables and the
# live builds. Game Pass / MS Store: 0x1ECD4DC (table 1.10.23.0, verified live on
# 1.10.27.0). Steam 1.04: 0x28551FC.
STEAM_STATIC_SAVE_DATA_RVA = 0x28551FC
GAMEPASS_STATIC_SAVE_DATA_RVA = 0x1ECD4DC
KNOWN_STATIC_SAVE_DATA_RVAS: Tuple[Tuple[str, int], ...] = (
    ("Game Pass / MS Store 1.10.x", GAMEPASS_STATIC_SAVE_DATA_RVA),
    ("Steam 1.04", STEAM_STATIC_SAVE_DATA_RVA),
)

PLAYTIME_UNIT_SECONDS = 1800
MIN_DAY_INDEX = 8  # 04/09
MAX_DAY_INDEX = 371  # 04/07
DIFFICULTY_NAMES: Dict[int, str] = {
    1: "SAFE",
    2: "EASY",
    4: "NORMAL",
    8: "HARD",
    16: "MERCILESS",
}
TIME_NAMES: Tuple[str, ...] = (
    "Early Morning",
    "Morning",
    "Lunch",
    "Afternoon",
    "After School",
    "Evening",
    "Night",
)
DEFAULT_SNAPSHOT_DIR = Path(__file__).parent / "p5r_quicksaves"


@dataclass(frozen=True)
class PartyMemberSpec:
    """One playable Phantom Thief and the SaveData fields that expose them."""

    slot: int
    name: str
    codename: str
    mask_bit: int
    availability_flag: int
    full_member_flag: int
    group_chat_flag: Optional[int]
    follower_flag: Optional[int]


# Party mask lives at SaveData + 0x5CA: bits 0..7 are Skull..Crow in byte 0,
# bit 0 of byte 1 is Violet. The flag IDs come from the verified Amicitia/P5R
# flag list and the Game Pass v30.2 party section. All entries are set by
# `add_all_party_members()`.
PARTY_MEMBER_SPECS: Tuple[PartyMemberSpec, ...] = (
    PartyMemberSpec(0, "Ryuji Sakamoto", "Skull", 0, 11824, 11972, 1168, 6162),
    PartyMemberSpec(1, "Morgana", "Mona", 1, 11825, 11973, None, 6163),
    PartyMemberSpec(2, "Ann Takamaki", "Panther", 2, 11826, 11974, 1169, 6164),
    PartyMemberSpec(3, "Yusuke Kitagawa", "Fox", 3, 11827, 11975, 1170, 6165),
    PartyMemberSpec(4, "Makoto Niijima", "Queen", 4, 11828, 11976, 1171, 6166),
    PartyMemberSpec(5, "Haru Okumura", "Noir", 5, 11829, 11977, 1173, 6167),
    PartyMemberSpec(6, "Futaba Sakura", "Oracle", 6, 11830, 11978, 1172, 6168),
    PartyMemberSpec(7, "Goro Akechi", "Crow", 7, 11831, 11979, 1174, 6169),
    PartyMemberSpec(8, "Kasumi/Sumire Yoshizawa", "Violet", 8, 11832, 11980, 527, 6170),
)
PARTY_AVAILABILITY_FLAGS: Tuple[int, ...] = tuple(
    spec.availability_flag for spec in PARTY_MEMBER_SPECS
)
PARTY_FULL_MEMBER_FLAGS: Tuple[int, ...] = tuple(
    spec.full_member_flag for spec in PARTY_MEMBER_SPECS
)
PARTY_GROUP_CHAT_FLAGS: Tuple[int, ...] = tuple(
    spec.group_chat_flag for spec in PARTY_MEMBER_SPECS if spec.group_chat_flag is not None
)


def get_social_rank(stat_key: str, points: int) -> int:
    """Return P5R Rank (1..5) for a given social stat point total."""
    thresholds = SOCIAL_STAT_THRESHOLDS[stat_key.lower()]
    rank = 1
    for threshold in thresholds:
        if points >= threshold:
            rank += 1
    return rank


def get_social_max_points(stat_key: str) -> int:
    """Return the verified Rank 5 default maximum points for `stat_key`."""
    return SOCIAL_STAT_THRESHOLDS[stat_key.lower()][-1]


def get_points_for_rank(stat_key: str, rank: int) -> int:
    """Return the minimum internal points required for `rank` (1..5)."""
    if rank <= 1:
        return 0
    thresholds = SOCIAL_STAT_THRESHOLDS[stat_key.lower()]
    idx = min(rank, 5) - 2
    return thresholds[idx]


def points_to_next_rank(stat_key: str, points: int) -> Optional[int]:
    """Return remaining points needed to reach next rank, or None if already Rank 5."""
    for threshold in SOCIAL_STAT_THRESHOLDS[stat_key.lower()]:
        if points < threshold:
            return threshold - points
    return None


def filter_social_stat_candidates(
    candidates: Sequence[Tuple[int, float | int]],
    stat_key: str,
    prev_values: Optional[Dict[int, float | int]] = None,
    max_gain_step: Optional[int] = 20,
) -> List[Tuple[int, int]]:
    """
    Filter diff-scanner candidates strictly to realistic P5R social stat values:
    - `0 <= val <= get_social_max_points(stat_key)` (never above default Rank 5 cap)
    - Optionally enforce `1 <= (cur - prev) <= max_gain_step` when previous values are supplied.
    """
    cap = get_social_max_points(stat_key)
    filtered: List[Tuple[int, int]] = []
    for addr, raw_val in candidates:
        val = int(raw_val)
        if not (0 <= val <= cap):
            continue
        if prev_values is not None and max_gain_step is not None and addr in prev_values:
            delta = val - int(prev_values[addr])
            if not (1 <= delta <= max_gain_step):
                continue
        filtered.append((addr, val))
    return filtered


def bitflag_offset_from_id(bit_id: int) -> Tuple[int, int]:
    """Convert a P5R bitflag ID (0..12799 in the 1,600-byte flag block) into `(byte_offset, bit_in_byte)`."""
    if bit_id < 0:
        raise ValueError("Bitflag ID must be >= 0.")
    return bit_id // 8, bit_id % 8


@dataclass
class CheatSlot:
    name: str
    address: Optional[int] = None
    value_type: str = "int32"
    frozen: bool = False
    frozen_value: float | int = 0
    step_amount: float | int = 100
    min_value: float | int = 0
    max_value: float | int = 9_999_999

    def is_bound(self) -> bool:
        return self.address is not None and self.address > 0

    def clamp(self, value: float | int) -> float | int:
        clamped = max(self.min_value, min(self.max_value, value))
        if self.value_type in ("float", "double"):
            return float(clamped)
        return int(round(clamped))

    def to_dict(self) -> dict:
        data = asdict(self)
        data["address"] = f"0x{self.address:X}" if self.address else None
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "CheatSlot":
        raw_addr = data.get("address")
        parsed_addr: Optional[int] = None
        if isinstance(raw_addr, int):
            parsed_addr = raw_addr
        elif isinstance(raw_addr, str) and raw_addr.strip():
            s = raw_addr.strip()
            parsed_addr = int(s, 16 if s.lower().startswith("0x") else 10)
        return cls(
            name=str(data.get("name", "Custom")),
            address=parsed_addr,
            value_type=str(data.get("value_type", "int32")),
            frozen=bool(data.get("frozen", False)),
            frozen_value=data.get("frozen_value", 0),
            step_amount=data.get("step_amount", 100),
            min_value=data.get("min_value", 0),
            max_value=data.get("max_value", 9_999_999),
        )


def parse_hex_or_int(text: str) -> int:
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Address cannot be empty.")
    if cleaned.lower().startswith("0x") or any(c in "abcdefABCDEF" for c in cleaned):
        return int(cleaned, 16)
    return int(cleaned, 10)


def generate_p5rpc_palace_cs(bitflag_id: int, palace_label: str) -> str:
    """Generate a Reloaded-II (AnimatedSwine37/p5rpc.lib) C# BIT_ON helper snippet."""
    return (
        f"// {APP_TITLE} — Reloaded-II (p5rpc.lib) Native Palace Bitflag Helper\n"
        f"// Target: {palace_label} | Bitflag ID: {bitflag_id}\n"
        "// Note: Flipping story/route flags out of sequence can softlock if the\n"
        "// corresponding .bf field script state is not also triggered.\n"
        "using p5rpc.lib.interfaces;\n\n"
        "public static class PalaceTaskHelper\n"
        "{\n"
        "    public static void SetPalaceBitFlag(IP5RLib p5rLib)\n"
        "    {\n"
        "        var flow = p5rLib.FlowCaller;\n"
        f"        if (flow.BIT_CHK({bitflag_id}) == 0)\n"
        "        {\n"
        f"            flow.BIT_ON({bitflag_id});\n"
        "        }\n"
        "    }\n"
        "}\n"
    )


# ---------------------------------------------------------------------------
# Atlus custom glyph name encoding (verified against change-of-heart and the
# Steam CT "[list] Char Keys": printable ASCII 0x21..0x7E -> 0x80, code+0x60;
# space -> 0x20; a few symbols use 0x82 xx; strings are NUL terminated and
# zero padded inside fixed-size fields).
# ---------------------------------------------------------------------------
_ATLUS_SPECIAL_GLYPHS: Dict[bytes, str] = {
    b"\x82\x97": "〆",
    b"\x82\xb6": "★",
    b"\x82\xb7": "♀",
    b"\x82\xc1": "♂",
}
_ATLUS_SPECIAL_ENCODE: Dict[str, bytes] = {v: k for k, v in _ATLUS_SPECIAL_GLYPHS.items()}

# A run of >= 2 valid glyph tokens immediately followed by a NUL. Tokens can
# never start on the second byte of another token, so every match start is a
# real token boundary.
_ATLUS_ANCHOR_RE = re.compile(rb"(?:\x20|\x80[\x81-\xde]|\x82[\x97\xb6\xb7\xc1]){2,}(?=\x00)")
_NAME_ANCHOR_FIELD_OFFSETS: Tuple[int, ...] = (
    SAVE_DATA_LAST_NAME_OFFSET,
    SAVE_DATA_FIRST_NAME_OFFSET,
    SAVE_DATA_FULL_NAME_OFFSET,
    SAVE_DATA_GROUP_NAME_OFFSET,
)
MAX_HEURISTIC_CANDIDATE_BASES = 12000
HEURISTIC_SCAN_CHUNK_SIZE = 8 * 1024 * 1024
HEURISTIC_SCAN_OVERLAP = 256  # > longest name field (40 bytes) so anchors never split


class SaveDataValidationError(ValueError):
    """Raised when a bound bitflag base does not point at a plausible P5R SaveData block."""


def encode_atlus_name(text: str, max_bytes: Optional[int] = None) -> bytes:
    """Encode text into P5R's Atlus custom glyph name encoding (no NUL padding)."""
    out = bytearray()
    for ch in text:
        code = ord(ch)
        if ch == " ":
            glyph = b"\x20"
        elif 0x21 <= code <= 0x7E:
            glyph = bytes((0x80, code + 0x60))
        elif ch in _ATLUS_SPECIAL_ENCODE:
            glyph = _ATLUS_SPECIAL_ENCODE[ch]
        else:
            raise ValueError(f"Character {ch!r} cannot be encoded in P5R's Atlus name codepage.")
        if max_bytes is not None and len(out) + len(glyph) > max_bytes:
            break
        out.extend(glyph)
    return bytes(out)


def _decode_atlus_tokens(raw: bytes) -> Optional[str]:
    chars: List[str] = []
    i = 0
    n = len(raw)
    while i < n:
        b = raw[i]
        if b == 0x20:
            chars.append(" ")
            i += 1
        elif b == 0x80:
            if i + 1 >= n:
                return None
            b2 = raw[i + 1]
            if not (0x81 <= b2 <= 0xDE):
                return None
            chars.append(chr(b2 - 0x60))
            i += 2
        elif b == 0x82:
            if i + 1 >= n:
                return None
            pair = raw[i : i + 2]
            special = _ATLUS_SPECIAL_GLYPHS.get(pair)
            if special is None:
                return None
            chars.append(special)
            i += 2
        else:
            return None
    return "".join(chars)


def validate_atlus_name(raw: bytes, allow_empty: bool = False) -> Tuple[bool, str]:
    """
    Validate a fixed-width name field (e.g. 20/40/24 bytes).
    Requires valid Atlus glyph tokens, a NUL terminator followed only by zero
    padding (or a field filled exactly), and non-blank text unless `allow_empty`.
    """
    nul = raw.find(b"\x00")
    if nul == -1:
        body = raw
    else:
        body = raw[:nul]
        if any(raw[nul:]):
            return False, ""
    text = _decode_atlus_tokens(body)
    if text is None:
        return False, ""
    if not allow_empty and not text.strip():
        return False, ""
    return True, text


def decode_atlus_name(raw: bytes) -> Optional[str]:
    """Decode a fixed-width Atlus name field, or return None if it is not valid."""
    ok, text = validate_atlus_name(raw, allow_empty=True)
    return text if ok else None


def _iter_atlus_token_boundaries(run: bytes) -> Iterable[int]:
    i = 0
    n = len(run)
    while i < n:
        yield i
        b = run[i]
        if b == 0x20:
            i += 1
        elif b in (0x80, 0x82):
            i += 2
        else:
            return


# ---------------------------------------------------------------------------
# SaveData candidate evaluation / auto-find
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SaveDataCandidate:
    save_data_base: int
    bitflag_base: int
    score: int
    source: str
    region: str
    in_main_module: bool
    evidence: Tuple[str, ...]
    money: int
    day: int
    time_index: int
    next_enabled: int
    next_day: int
    next_time: int
    difficulty: int
    difficulty_name: str
    weather: int
    security: int
    playtime: int
    last_name: str
    first_name: str
    full_name: str
    group_name: str

    def summary_text(self) -> str:
        hours = self.playtime // 3600
        minutes = (self.playtime % 3600) // 60
        return (
            f"{self.first_name} {self.last_name} | ¥{self.money:,} | Day {self.day}, "
            f"{TIME_NAMES[self.time_index]} | {self.difficulty_name} | "
            f"playtime {hours}h {minutes:02d}m"
        )


@dataclass(frozen=True)
class AutoFindResult:
    found: bool
    message: str
    bitflag_base: Optional[int] = None
    save_data_base: Optional[int] = None
    source: str = ""
    score: int = 0
    evidence: Tuple[str, ...] = ()
    candidate: Optional[SaveDataCandidate] = None
    top_candidates: Tuple[SaveDataCandidate, ...] = ()
    regions_scanned: int = 0
    bytes_scanned: int = 0
    elapsed_seconds: float = 0.0


def candidate_to_summary(cand: SaveDataCandidate) -> Dict[str, object]:
    """Compact JSON-friendly summary of a validated SaveData candidate."""
    return {
        "money": cand.money,
        "day": cand.day,
        "time_index": cand.time_index,
        "time_name": TIME_NAMES[cand.time_index],
        "next_enabled": cand.next_enabled,
        "next_day": cand.next_day,
        "next_time": cand.next_time,
        "difficulty": cand.difficulty,
        "difficulty_name": cand.difficulty_name,
        "weather": cand.weather,
        "security": cand.security,
        "playtime_seconds": cand.playtime,
        "last_name": cand.last_name,
        "first_name": cand.first_name,
        "full_name": cand.full_name,
        "group_name": cand.group_name,
        "score": cand.score,
    }


def evaluate_save_data_candidate(
    read_at: Callable[[int, int], Optional[bytes]],
    save_data_base: int,
    *,
    source: str = "heuristic",
    region: str = "private",
    in_main_module: bool = False,
) -> Optional[SaveDataCandidate]:
    """
    Validate and score a hypothetical SaveData base using fixed SaveData offsets.
    `read_at(offset, size)` must return bytes relative to SaveData base (or None).
    Returns None unless all hard checks pass (names, date/time, difficulty, etc.).
    """

    def field(off: int, size: int) -> Optional[bytes]:
        raw = read_at(off, size)
        if raw is None or len(raw) != size:
            return None
        return raw

    money_raw = field(SAVE_DATA_MONEY_OFFSET, 4)
    if money_raw is None:
        return None
    money = struct.unpack("<I", money_raw)[0]
    if money > MAX_YEN:
        return None

    date_raw = field(SAVE_DATA_DATE_OFFSET, 7)
    if date_raw is None:
        return None
    day, time_index, next_enabled, next_day, next_time = struct.unpack("<HBBHB", date_raw)
    if not (MIN_DAY_INDEX <= day <= MAX_DAY_INDEX):
        return None
    if time_index >= len(TIME_NAMES):
        return None
    if next_enabled not in (0, 1):
        return None
    if next_day != 0 and not (MIN_DAY_INDEX <= next_day <= MAX_DAY_INDEX):
        return None
    if next_enabled == 1 and not (MIN_DAY_INDEX <= next_day <= MAX_DAY_INDEX):
        return None
    if next_time >= len(TIME_NAMES) and not (next_enabled == 0 and next_time == 0xFF):
        return None

    diff_raw = field(SAVE_DATA_DIFFICULTY_OFFSET, 1)
    weather_raw = field(SAVE_DATA_WEATHER_OFFSET, 1)
    sec_raw = field(SAVE_DATA_SECURITY_OFFSET, 1)
    if diff_raw is None or weather_raw is None or sec_raw is None:
        return None
    difficulty = diff_raw[0]
    weather = weather_raw[0]
    security = sec_raw[0]
    if difficulty not in DIFFICULTY_NAMES:
        return None
    if security > 100:
        return None

    play_raw = field(SAVE_DATA_PLAYTIME_OFFSET, 4)
    if play_raw is None:
        return None
    playtime = struct.unpack("<I", play_raw)[0]
    if playtime > 0x7FFFFFFF:
        return None

    last_raw = field(SAVE_DATA_LAST_NAME_OFFSET, 20)
    first_raw = field(SAVE_DATA_FIRST_NAME_OFFSET, 20)
    full_raw = field(SAVE_DATA_FULL_NAME_OFFSET, 40)
    group_raw = field(SAVE_DATA_GROUP_NAME_OFFSET, 24)
    if last_raw is None or first_raw is None or full_raw is None or group_raw is None:
        return None
    last_ok, last_name = validate_atlus_name(last_raw)
    first_ok, first_name = validate_atlus_name(first_raw)
    full_ok, full_name = validate_atlus_name(full_raw)
    if not (last_ok and first_ok and full_ok):
        return None
    # Group name is normally Atlus-encoded (default "Phantom") but is treated as
    # optional so unusual/custom group fields can't cause a valid SaveData to be missed.
    group_ok, group_name = validate_atlus_name(group_raw, allow_empty=True)
    if not group_ok:
        group_name = ""

    score = 40
    evidence: List[str] = [
        f"names: {first_name} {last_name} (full='{full_name}', group='{group_name or '-'}')",
        f"date/time: day {day}, {TIME_NAMES[time_index]}, next_enabled={next_enabled}, "
        f"next_day={next_day}, next_time={next_time}",
        f"money=¥{money:,}, difficulty={DIFFICULTY_NAMES[difficulty]}, weather=0x{weather:02X}, "
        f"security={security}%, playtime={playtime}s",
    ]

    expected_full = f"{first_name} {last_name}".strip().lower()
    if full_name.strip().lower() == expected_full:
        score += 15
        evidence.append("name fields consistent (full name == first + last)")
    if group_name.strip():
        score += 5
    if playtime % PLAYTIME_UNIT_SECONDS == 0:
        score += 10
        evidence.append("playtime aligns to the 30-minute SaveData counter unit")
    if playtime > 0:
        score += 3
    if weather & 0xF0 == 0 and (weather & 0x0F) in (0, 1, 2, 4, 8):
        score += 4
    if next_enabled == 0 and next_day == 0:
        score += 3
    if money > 0:
        score += 2
    if save_data_base % 4 == 0:
        score += 5
    if in_main_module:
        score += 10
        evidence.append("located inside the main module image")

    flags_raw = read_at(SAVE_DATA_FLAGS_OFFSET, SAVE_DATA_FLAGS_SIZE)
    if flags_raw is not None and len(flags_raw) == SAVE_DATA_FLAGS_SIZE:
        nonzero = sum(1 for b in flags_raw if b)
        if nonzero >= 4:
            score += 5
            evidence.append(f"flag block has {nonzero} nonzero bytes")

    return SaveDataCandidate(
        save_data_base=save_data_base,
        bitflag_base=save_data_base + SAVE_DATA_FLAGS_OFFSET,
        score=score,
        source=source,
        region=region,
        in_main_module=in_main_module,
        evidence=tuple(evidence),
        money=money,
        day=day,
        time_index=time_index,
        next_enabled=next_enabled,
        next_day=next_day,
        next_time=next_time,
        difficulty=difficulty,
        difficulty_name=DIFFICULTY_NAMES[difficulty],
        weather=weather,
        security=security,
        playtime=playtime,
        last_name=last_name,
        first_name=first_name,
        full_name=full_name,
        group_name=group_name,
    )


def _summary_from_snapshot_bytes(blob: bytes) -> Dict[str, object]:
    if len(blob) < SAVE_DATA_SNAPSHOT_SIZE:
        return {}
    cand = evaluate_save_data_candidate(
        lambda off, size: blob[off : off + size] if 0 <= off and off + size <= len(blob) else None,
        0,
        source="snapshot",
        region="file",
        in_main_module=False,
    )
    return candidate_to_summary(cand) if cand is not None else {}


# ---------------------------------------------------------------------------
# SaveData snapshots (in-memory quicksave / restore)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SaveDataSnapshot:
    bin_path: Path
    meta_path: Path
    label: str
    created_at: str
    size: int
    sha256: str
    save_data_base: int
    bitflag_array_base: int
    summary: Dict[str, object]


@dataclass(frozen=True)
class RestoreResult:
    restored_from: Path
    backup_bin_path: Path
    backup_meta_path: Path
    save_data_base: int
    bytes_written: int
    changed_bytes: int
    verified: bool
    summary_after: Dict[str, object]


# ---------------------------------------------------------------------------
# Palace flag bundles
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PalaceFlagSpec:
    bit_id: int
    enabled: bool
    description: str


@dataclass(frozen=True)
class PalaceBundle:
    index: int
    label: str
    flags: Tuple[PalaceFlagSpec, ...]
    confidence: str  # "verified" or "experimental"
    notes: str


@dataclass(frozen=True)
class PalaceFlagChange:
    bit_id: int
    description: str
    desired: bool
    before: bool
    after: bool


@dataclass(frozen=True)
class PalaceCompletionResult:
    palace_index: int
    palace_label: str
    confidence: str
    notes: str
    changes: Tuple[PalaceFlagChange, ...]
    save_data_base: int
    backup_bin_path: Path
    backup_meta_path: Path


@dataclass(frozen=True)
class PartyUnlockResult:
    unlocked_members: Tuple[str, ...]
    flag_changes: Tuple[PalaceFlagChange, ...]
    mask_before: int
    mask_after: int
    group_chat_added: bool
    save_data_base: int
    backup_bin_path: Path
    backup_meta_path: Path


@dataclass(frozen=True)
class CharacterLevelState:
    """Read-only snapshot of one character group in the Stats/Personas block."""

    key: str
    name: str
    slot: Optional[int]  # None for Joker, 0..8 for teammates
    group_address: int
    persona_id: int
    level: int
    exp: int
    in_party: bool
    initialized: bool


@dataclass(frozen=True)
class CharacterLevelEdit:
    """Before/after values for one character targeted by Give Level 99."""

    key: str
    name: str
    slot: Optional[int]
    group_address: int
    level_before: int
    exp_before: int
    level_after: int
    exp_after: int
    changed: bool


@dataclass(frozen=True)
class Level99Result:
    edits: Tuple[CharacterLevelEdit, ...]
    skipped: Tuple[Tuple[str, str], ...]  # (character name, reason)
    backup_bin_path: Optional[Path]
    backup_meta_path: Optional[Path]
    save_data_base: int
    stats_personas_base: int
    party_mask: int
    wrote: bool


PALACE_BUNDLES: Tuple[PalaceBundle, ...] = (
    PalaceBundle(
        index=0,
        label=PALACE_PRESETS[0],
        confidence="verified",
        notes=(
            "Marks Kamoshida as defeated and freezes his deadline countdown. Does not teleport you "
            "out of the Palace: leave it or pass time to the next day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(6344, True, "Kamoshida defeated (prevents deadline game over)"),
            PalaceFlagSpec(113, True, "Disable Kamoshida 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=1,
        label=PALACE_PRESETS[1],
        confidence="verified",
        notes=(
            "Marks Madarame as defeated and freezes his deadline countdown. Leave the Palace / "
            "advance the day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(6744, True, "Madarame defeated (prevents deadline game over)"),
            PalaceFlagSpec(114, True, "Disable Madarame 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=2,
        label=PALACE_PRESETS[2],
        confidence="verified",
        notes=(
            "Marks Kaneshiro as defeated and freezes his deadline countdown. Leave the Palace / "
            "advance the day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(7144, True, "Kaneshiro defeated (prevents deadline game over)"),
            PalaceFlagSpec(115, True, "Disable Kaneshiro 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=3,
        label=PALACE_PRESETS[3],
        confidence="verified",
        notes=(
            "Marks Futaba/Wakaba as defeated and freezes the deadline countdown. Leave the Palace / "
            "advance the day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(7544, True, "Wakaba/Futaba's Palace ruler defeated (prevents deadline game over)"),
            PalaceFlagSpec(116, True, "Disable Futaba 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=4,
        label=PALACE_PRESETS[4],
        confidence="verified",
        notes=(
            "Marks Okumura as defeated and freezes his deadline countdown. Leave the Palace / "
            "advance the day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(7944, True, "Okumura defeated (prevents deadline game over)"),
            PalaceFlagSpec(117, True, "Disable Okumura 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=5,
        label=PALACE_PRESETS[5],
        confidence="verified",
        notes=(
            "Marks Sae/Niijima as defeated, sets her treasure route as established and freezes her "
            "deadline. Leave the Palace / advance the day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(8344, True, "Niijima/Sae defeated (prevents deadline game over)"),
            PalaceFlagSpec(8348, True, "Sae's Palace treasure route established (11/18)"),
            PalaceFlagSpec(8358, True, "Sae's Palace infiltration route established"),
            PalaceFlagSpec(118, True, "Disable Niijima 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=6,
        label=PALACE_PRESETS[6],
        confidence="verified",
        notes=(
            "Marks Shido as defeated, marks the Akechi engine-room duel as done and freezes Shido's "
            "deadline. Leave the Palace / advance the day for the story to react."
        ),
        flags=(
            PalaceFlagSpec(8844, True, "Shido defeated (prevents deadline game over)"),
            PalaceFlagSpec(8854, True, "Set after defeating Akechi in the engine room"),
            PalaceFlagSpec(119, True, "Disable Shido 'days until' deadline countdown"),
        ),
    ),
    PalaceBundle(
        index=7,
        label=PALACE_PRESETS[7],
        confidence="experimental",
        notes=(
            "EXPERIMENTAL: no verified 'Yaldabaoth defeated' flag is public. Sets ruler-portrait flags "
            "(9244 off, 9249/9251 on) and Royal boss logic (11521) only; it does NOT advance the story past the finale."
        ),
        flags=(
            PalaceFlagSpec(9244, False, "Stop disabling Collective Unconscious ruler portrait"),
            PalaceFlagSpec(9249, True, "Enable Collective Unconscious ruler portrait"),
            PalaceFlagSpec(9251, True, "Enable Collective Unconscious ruler portrait (2)"),
            PalaceFlagSpec(11521, True, "Use Royal Yaldabaoth boss-fight logic"),
        ),
    ),
    PalaceBundle(
        index=8,
        label=PALACE_PRESETS[8],
        confidence="experimental",
        notes=(
            "EXPERIMENTAL: no verified 'Maruki defeated' flag is public. Sets treasure route (10249), Day of "
            "Fates (10286) and Third Semester unlock (3186). May skip scripting — roll back via the pre-edit "
            "quicksave if the story state looks wrong."
        ),
        flags=(
            PalaceFlagSpec(10249, True, "Maruki's Palace treasure route established"),
            PalaceFlagSpec(10286, True, "Trigger Day of Fates"),
            PalaceFlagSpec(3186, True, "Third Semester unlock (P5R)"),
        ),
    ),
)


def get_palace_bundle(palace_index: int) -> PalaceBundle:
    if not 0 <= palace_index < len(PALACE_BUNDLES):
        raise ValueError(f"Palace index must be between 0 and {len(PALACE_BUNDLES) - 1}.")
    return PALACE_BUNDLES[palace_index]


def get_palace_bundles() -> Tuple[PalaceBundle, ...]:
    return PALACE_BUNDLES


class P5RTrainerState:
    """Coordinates Ailandas P5R Injection Machine slots, bitflags, and profiles."""

    def __init__(
        self,
        memory: ProcessMemory,
        profile_path: Optional[Path] = None,
        snapshot_dir: Optional[Path] = None,
    ) -> None:
        self.memory = memory
        self.profile_path = profile_path or (Path(__file__).parent / "p5r_profile.json")
        self.snapshot_dir = Path(snapshot_dir) if snapshot_dir else DEFAULT_SNAPSHOT_DIR
        self.bitflag_array_base: Optional[int] = None

        self.yen = CheatSlot(
            name="Yen (Money)",
            value_type="int32",
            step_amount=DEFAULT_YEN_STEP,
            min_value=0,
            max_value=MAX_YEN,
        )

        # Each social stat is strictly capped to its verified Rank 5 default amount.
        # Real SaveData fields are 2-byte little-endian counts at SaveData +0x101E0..+8.
        self.social_stats: Dict[str, CheatSlot] = {
            key: CheatSlot(
                name=SOCIAL_STAT_LABELS[key],
                value_type="uint16",
                step_amount=10,
                min_value=0,
                max_value=get_social_max_points(key),
            )
            for key in SOCIAL_STAT_THRESHOLDS
        }

        self.joker_hp = CheatSlot(
            name="Joker Current HP",
            value_type="int32",
            step_amount=100,
            min_value=1,
            max_value=9999,
        )
        self.joker_sp = CheatSlot(
            name="Joker Current SP",
            value_type="int32",
            step_amount=100,
            min_value=0,
            max_value=9999,
        )
        self.palace_security = CheatSlot(
            name="Palace Security (%)",
            value_type="uint8",
            step_amount=0,
            min_value=0,
            max_value=100,
        )

        self.custom_slots: List[CheatSlot] = []

    def all_slots(self) -> List[CheatSlot]:
        return (
            [self.yen]
            + list(self.social_stats.values())
            + [self.joker_hp, self.joker_sp, self.palace_security]
            + self.custom_slots
        )

    def read_slot(self, slot: CheatSlot) -> float | int:
        if not slot.is_bound():
            raise ValueError(f"{slot.name} has no bound memory address.")
        return self.memory.read_value(slot.address, slot.value_type)  # type: ignore[arg-type]

    def write_slot(self, slot: CheatSlot, value: float | int) -> float | int:
        if not slot.is_bound():
            raise ValueError(f"{slot.name} has no bound memory address.")
        clamped = slot.clamp(value)
        self.memory.write_value(slot.address, clamped, slot.value_type)  # type: ignore[arg-type]
        if slot.frozen:
            slot.frozen_value = clamped
        return clamped

    def write_social_stat(self, stat_key: str, value: int, strict: bool = False) -> int:
        """
        Write social stat points strictly under/up-to the stat's default Rank 5 cap.
        If `strict=True`, raises ValueError when `value` exceeds [0, cap].
        """
        key = stat_key.lower()
        cap = get_social_max_points(key)
        if strict and not (0 <= value <= cap):
            raise ValueError(
                f"{SOCIAL_STAT_LABELS[key]} only allows values between 0 and {cap} (Rank 5 default max)."
            )
        return int(self.write_slot(self.social_stats[key], value))

    def add_social_stat_delta(self, stat_key: str, delta: int) -> int:
        """Add points without ever lowering the stat, even if it is already above the Rank 5 threshold."""
        key = stat_key.lower()
        slot = self.social_stats[key]
        current = int(self.read_slot(slot))
        target = max(0, min(0xFFFF, current + delta))
        if target != current:
            self.memory.write_value(slot.address, target, "uint16")  # type: ignore[arg-type]
            if int(self.read_slot(slot)) != target:
                raise MemoryEngineError(
                    f"{SOCIAL_STAT_LABELS[key]} write did not verify at 0x{slot.address:X}."
                )
        if slot.frozen:
            slot.frozen_value = target
        return target

    def max_social_stat(self, stat_key: str) -> int:
        """
        Raise one social stat to at least its Rank 5 threshold.
        Never lowers a value that is already above the threshold (live saves can exceed 132 Charm, etc.).
        """
        key = stat_key.lower()
        slot = self.social_stats[key]
        if not slot.is_bound():
            raise ValueError(f"{SOCIAL_STAT_LABELS[key]} has no bound memory address.")
        current = int(self.read_slot(slot))
        target = max(current, get_social_max_points(key))
        if target != current:
            self.memory.write_value(slot.address, target, "uint16")  # type: ignore[arg-type]
            if int(self.read_slot(slot)) != target:
                raise MemoryEngineError(
                    f"{SOCIAL_STAT_LABELS[key]} write did not verify at 0x{slot.address:X}."
                )
        if slot.frozen:
            slot.frozen_value = target
        return target

    def _contiguous_social_stats_base(self) -> Optional[int]:
        """Return the SaveData social-stat block address when all five slots are bound in order."""
        addresses = [self.social_stats[key].address for key in SOCIAL_STAT_KEYS]
        if any(addr is None or addr <= 0 for addr in addresses):
            return None
        base = addresses[0]
        assert base is not None
        for key in SOCIAL_STAT_KEYS:
            if self.social_stats[key].address != base + (SAVE_DATA_SOCIAL_STAT_OFFSETS[key] - SAVE_DATA_SOCIAL_STATS_OFFSET):
                return None
        return base

    def add_to_slot(self, slot: CheatSlot, delta: float | int) -> float | int:
        return self.write_slot(slot, self.read_slot(slot) + delta)

    def give_inf_yen(self) -> int:
        written = int(self.write_slot(self.yen, MAX_YEN))
        self.yen.frozen_value = written
        self.yen.frozen = True
        return written

    def max_all_social_stats(self) -> Dict[str, int]:
        """
        Raise all five social stats to at least their Rank 5 thresholds.

        When all five auto-bound slots are contiguous, this writes the full 10-byte
        social-stat block in one WriteProcessMemory call. That avoids the game seeing
        half-updated sibling values and avoids lowering stats that already exceed the
        Rank 5 threshold. P5R caches the Stats screen, so close/reopen it to refresh ranks.
        """
        block_base = self._contiguous_social_stats_base()
        if block_base is not None:
            raw = self.memory.read_bytes(block_base, SAVE_DATA_SOCIAL_STATS_SIZE)
            if len(raw) != SAVE_DATA_SOCIAL_STATS_SIZE:
                raise MemoryEngineError("Short social-stat block read.")
            current_values = list(struct.unpack("<5H", raw))
            target_values = [
                max(current, get_social_max_points(key))
                for key, current in zip(SOCIAL_STAT_KEYS, current_values)
            ]
            if target_values != current_values:
                self.memory.write_bytes(
                    block_base, struct.pack("<5H", *target_values)
                )
                verify_raw = self.memory.read_bytes(
                    block_base, SAVE_DATA_SOCIAL_STATS_SIZE
                )
                if list(struct.unpack("<5H", verify_raw)) != target_values:
                    raise MemoryEngineError(
                        "Social-stat block did not verify after the combined write."
                    )
            for key, value in zip(SOCIAL_STAT_KEYS, target_values):
                slot = self.social_stats[key]
                if slot.frozen:
                    slot.frozen_value = value
            return dict(zip(SOCIAL_STAT_KEYS, target_values))

        # Fallback for manually bound single stats (e.g. the Unknown->Increased scanner).
        updated: Dict[str, int] = {}
        for key, slot in self.social_stats.items():
            if slot.is_bound():
                updated[key] = self.max_social_stat(key)
        if not updated:
            raise ValueError("Bind at least one social stat address first.")
        return updated

    def inspect_nearby_social_candidates(
        self, anchor_address: int, radius_bytes: int = 0x80
    ) -> List[Tuple[int, int, int]]:
        """
        Inspect aligned 4-byte integers around a bound social stat address
        to help locate sibling stats (returning `(offset, address, value)` where `0 <= val <= 192`).
        """
        max_cap = max(get_social_max_points(k) for k in SOCIAL_STAT_THRESHOLDS)
        hits: List[Tuple[int, int, int]] = []
        for off in range(-radius_bytes, radius_bytes + 4, 4):
            addr = anchor_address + off
            if addr <= 0:
                continue
            try:
                val = int(self.memory.read_value(addr, "int32"))
            except MemoryEngineError:
                continue
            if 0 <= val <= max_cap:
                hits.append((off, addr, val))
        return hits

    def set_freeze(self, slot: CheatSlot, enabled: bool) -> None:
        if enabled:
            if not slot.is_bound():
                raise ValueError(f"Bind {slot.name} before freezing.")
            slot.frozen_value = self.read_slot(slot)
            slot.frozen = True
        else:
            slot.frozen = False

    def tick_freezes(self) -> List[str]:
        errors: List[str] = []
        if not self.memory.is_attached:
            return errors
        for slot in self.all_slots():
            if slot.frozen and slot.is_bound():
                try:
                    self.memory.write_value(slot.address, slot.frozen_value, slot.value_type)  # type: ignore[arg-type]
                except Exception as exc:
                    errors.append(f"{slot.name}: {exc}")
        return errors

    def read_bitflag(self, bit_id: int) -> bool:
        if not self.bitflag_array_base:
            raise ValueError("Bitflag Array Base is not bound.")
        byte_off, bit_idx = bitflag_offset_from_id(bit_id)
        val = int(self.memory.read_value(self.bitflag_array_base + byte_off, "uint8"))
        return bool((val >> bit_idx) & 1)

    def write_bitflag(self, bit_id: int, enabled: bool) -> bool:
        if not self.bitflag_array_base:
            raise ValueError("Bitflag Array Base is not bound.")
        byte_off, bit_idx = bitflag_offset_from_id(bit_id)
        addr = self.bitflag_array_base + byte_off
        cur = int(self.memory.read_value(addr, "uint8"))
        nxt = (cur | (1 << bit_idx)) if enabled else (cur & ~(1 << bit_idx))
        self.memory.write_value(addr, nxt, "uint8")
        return bool((nxt >> bit_idx) & 1)

    def save_profile(self, path: Optional[Path] = None) -> Path:
        target = path or self.profile_path
        payload = {
            "bitflag_array_base": (
                f"0x{self.bitflag_array_base:X}" if self.bitflag_array_base else None
            ),
            "yen": self.yen.to_dict(),
            "social_stats": {k: v.to_dict() for k, v in self.social_stats.items()},
            "joker_hp": self.joker_hp.to_dict(),
            "joker_sp": self.joker_sp.to_dict(),
            "palace_security": self.palace_security.to_dict(),
            "custom_slots": [s.to_dict() for s in self.custom_slots],
        }
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return target

    def load_profile(self, path: Optional[Path] = None) -> Path:
        target = path or self.profile_path
        payload = json.loads(target.read_text(encoding="utf-8"))
        raw_base = payload.get("bitflag_array_base")
        self.bitflag_array_base = parse_hex_or_int(raw_base) if raw_base else None

        for key in ("yen", "joker_hp", "joker_sp", "palace_security"):
            if key in payload and isinstance(payload[key], dict):
                loaded_field = CheatSlot.from_dict(payload[key])
                if key == "palace_security":
                    loaded_field.value_type = "uint8"
                setattr(self, key, loaded_field)

        social_map = payload.get("social_stats", {})
        for key in self.social_stats:
            if key in social_map and isinstance(social_map[key], dict):
                loaded = CheatSlot.from_dict(social_map[key])
                # Always enforce authentic default Rank 5 cap and real uint16 field type.
                loaded.value_type = "uint16"
                loaded.min_value = 0
                loaded.max_value = get_social_max_points(key)
                self.social_stats[key] = loaded

        self.custom_slots = [
            CheatSlot.from_dict(item) for item in payload.get("custom_slots", [])
        ]
        return target

    # ------------------------------------------------------------------
    # SaveData validation, auto-find, quicksave and palace auto-complete
    # ------------------------------------------------------------------
    def require_valid_save_data(self) -> SaveDataCandidate:
        """
        Validate the currently bound bitflag base against the live SaveData layout.
        Raises SaveDataValidationError if it does not look like P5R SaveData.
        """
        if not self.memory.is_attached:
            raise MemoryEngineError("Not attached to any process.")
        if not self.bitflag_array_base:
            raise SaveDataValidationError(
                "Bitflag Array Base is not bound. Click 'Auto-Find Bitflag Base' first."
            )
        save_base = self.bitflag_array_base - SAVE_DATA_FLAGS_OFFSET

        def read_at(off: int, size: int) -> Optional[bytes]:
            try:
                raw = self.memory.read_bytes(save_base + off, size)
            except MemoryEngineError:
                return None
            return raw if len(raw) == size else None

        cand = evaluate_save_data_candidate(
            read_at, save_base, source="bound", region="live", in_main_module=False
        )
        if cand is None:
            raise SaveDataValidationError(
                f"The bound bitflag base 0x{self.bitflag_array_base:X} does not point at a valid P5R "
                "SaveData block (names/date/difficulty checks failed). Click 'Auto-Find Bitflag Base' "
                "to re-locate it for this game session."
            )
        return cand

    def _bind_savedata_fields(self, save_data_base: int) -> None:
        """Point fixed SaveData slots (Yen, 5 social stats, palace security) at a validated base."""
        self.yen.address = save_data_base + SAVE_DATA_MONEY_OFFSET
        self.yen.frozen = False
        for key, off in SAVE_DATA_SOCIAL_STAT_OFFSETS.items():
            slot = self.social_stats[key]
            slot.address = save_data_base + off
            slot.frozen = False
        self.palace_security.address = save_data_base + SAVE_DATA_SECURITY_OFFSET
        self.palace_security.frozen = False

    def auto_find_bitflag_base(
        self,
        progress_callback: Optional[Callable[[str], None]] = None,
        chunk_size: int = HEURISTIC_SCAN_CHUNK_SIZE,
    ) -> AutoFindResult:
        """
        Locate the live SaveData block and bind `bitflag_array_base = SaveData base + 4`.

        1. Tries the known static SaveData base RVAs and validates each one:
           - Game Pass / MS Store 1.10.x: P5R.exe + 0x1ECD4DC (verified live)
           - Steam 1.04: P5R.exe + 0x28551FC
        2. If neither validates (e.g. a build shifted the RVA), scans writable
           memory image-first in bounded chunks for Atlus-glyph name anchors,
           hypothesizes SaveData bases, and validates/scores each candidate using
           date/time, difficulty, weather, money, playtime, security and all name
           fields. Main-module memory is scanned first so the fallback normally
           only reads the few MB of the module image containing SaveData.
        """
        if not self.memory.is_attached:
            raise MemoryEngineError("Not attached to any process.")
        started = time.time()
        main_base: Optional[int] = None
        main_end: Optional[int] = None
        if self.memory.modules:
            main = self.memory.modules[0]
            if main.base_address:
                main_base = main.base_address
                main_end = main_base + main.size

        # 1) Known static SaveData base RVAs (instant when they match).
        if main_base is not None:
            for label, rva in KNOWN_STATIC_SAVE_DATA_RVAS:
                static_base = main_base + rva
                try:
                    blob = self.memory.read_bytes(static_base, SAVE_DATA_SNAPSHOT_SIZE)
                except MemoryEngineError:
                    continue
                if blob is None or len(blob) < SAVE_DATA_SNAPSHOT_SIZE:
                    continue

                def static_read(
                    off: int, size: int, data: bytes = blob
                ) -> Optional[bytes]:
                    if off < 0 or off + size > len(data):
                        return None
                    return data[off : off + size]

                cand = evaluate_save_data_candidate(
                    static_read,
                    static_base,
                    source="static",
                    region="image",
                    in_main_module=True,
                )
                if cand is not None:
                    self.bitflag_array_base = cand.bitflag_base
                    self._bind_savedata_fields(cand.save_data_base)
                    elapsed = time.time() - started
                    evidence = (
                        f"known static SaveData RVA: {label} (P5R.exe+0x{rva:X})",
                    ) + cand.evidence
                    return AutoFindResult(
                        found=True,
                        message=(
                            f"Found SaveData via {label} static offset P5R.exe+0x{rva:X}: "
                            f"0x{cand.save_data_base:X} (bitflag base 0x{cand.bitflag_base:X}, "
                            f"score {cand.score})."
                        ),
                        bitflag_base=cand.bitflag_base,
                        save_data_base=cand.save_data_base,
                        source=cand.source,
                        score=cand.score,
                        evidence=evidence,
                        candidate=cand,
                        top_candidates=(cand,),
                        regions_scanned=1,
                        bytes_scanned=len(blob),
                        elapsed_seconds=elapsed,
                    )

        # 2) Heuristic fallback anchored on Atlus-encoded name streams.
        candidates: List[SaveDataCandidate] = []
        seen_bases: set[int] = set()
        regions_scanned = 0
        bytes_scanned = 0

        region_list = list(
            self.memory.iter_writable_region_infos(
                include_image=True, max_region_bytes=1024 * 1024 * 1024
            )
        )

        def region_tier(region: object) -> int:
            # Lower tiers are scanned first. The region that currently hosts a
            # known static RVA is cheapest to try; then the rest of the main
            # module image, other images, and finally private heaps.
            r_base = getattr(region, "base")
            r_size = getattr(region, "size")
            is_image = getattr(region, "is_image")
            if (
                is_image
                and main_base is not None
                and main_base <= r_base < (main_end or 0)
            ):
                for _label, rva in KNOWN_STATIC_SAVE_DATA_RVAS:
                    hint = main_base + rva
                    if r_base <= hint < r_base + r_size:
                        return 0
                return 1
            return 2 if is_image else 3

        region_list.sort(key=region_tier)
        for region in region_list:
            tier = region_tier(region)
            regions_scanned += 1
            if progress_callback is not None and regions_scanned % 8 == 0:
                progress_callback(
                    f"Fallback scan: region #{regions_scanned} at 0x{region.base:X} "
                    f"({region.size / (1024 * 1024):.1f} MB)..."
                )
            region_kind = "image" if region.is_image else "private"
            in_main = bool(
                main_base is not None
                and region.is_image
                and main_base <= region.base < (main_end or 0)
            )
            reached_limit = False
            for chunk_base, valid_len, data in self.memory.iter_memory_chunks(
                region.base,
                region.size,
                chunk_size=chunk_size,
                overlap=HEURISTIC_SCAN_OVERLAP,
            ):
                if not data:
                    continue
                bytes_scanned += valid_len
                # Every non-blank Atlus name contains at least one 0x80/0x82 token
                # byte. This C-speed prefilter skips most heap/image chunks.
                if b"\x80" not in data and b"\x82" not in data:
                    continue

                for match in _ATLUS_ANCHOR_RE.finditer(data):
                    run = data[match.start() : match.end()]
                    for token_off in _iter_atlus_token_boundaries(run):
                        pos_in_chunk = match.start() + token_off
                        for field_off in _NAME_ANCHOR_FIELD_OFFSETS:
                            if len(seen_bases) >= MAX_HEURISTIC_CANDIDATE_BASES:
                                reached_limit = True
                                break
                            base = chunk_base + pos_in_chunk - field_off
                            # SaveData is at least 4-byte aligned; this rejects 3/4 of
                            # impossible token boundaries before any validation reads.
                            if base <= 0 or (base & 3) or base in seen_bases:
                                continue
                            seen_bases.add(base)

                            def read_at(
                                off: int,
                                size: int,
                                cand_base: int = base,
                                buf_base: int = chunk_base,
                                buf_data: bytes = data,
                            ) -> Optional[bytes]:
                                rel = cand_base + off - buf_base
                                if 0 <= rel and rel + size <= len(buf_data):
                                    return buf_data[rel : rel + size]
                                try:
                                    raw = self.memory.read_bytes(cand_base + off, size)
                                except MemoryEngineError:
                                    return None
                                return raw if len(raw) == size else None

                            cand = evaluate_save_data_candidate(
                                read_at,
                                base,
                                source="heuristic",
                                region=region_kind,
                                in_main_module=in_main,
                            )
                            if cand is not None:
                                candidates.append(cand)
                        if reached_limit:
                            break
                    if reached_limit:
                        break
                if reached_limit:
                    break

            if tier <= 1 and candidates and max(c.score for c in candidates) >= 75:
                break
            if reached_limit or len(seen_bases) >= MAX_HEURISTIC_CANDIDATE_BASES:
                break

        elapsed = time.time() - started
        if not candidates:
            return AutoFindResult(
                found=False,
                message=(
                    "No valid P5R SaveData block found in writable memory. Make sure you have loaded "
                    "a save file in-game (not the title screen) and that the mod menu is attached to "
                    f"the right P5R.exe. Scanned {regions_scanned} regions "
                    f"({bytes_scanned / (1024 * 1024):.1f} MB) in {elapsed:.2f}s."
                ),
                top_candidates=(),
                regions_scanned=regions_scanned,
                bytes_scanned=bytes_scanned,
                elapsed_seconds=elapsed,
            )

        candidates.sort(key=lambda c: (-c.score, not c.in_main_module, c.save_data_base))
        best = candidates[0]
        self.bitflag_array_base = best.bitflag_base
        self._bind_savedata_fields(best.save_data_base)
        return AutoFindResult(
            found=True,
            message=(
                f"Auto-found SaveData at 0x{best.save_data_base:X} (bitflag base 0x{best.bitflag_base:X}) "
                f"via heuristic scan — score {best.score}, {regions_scanned} regions / "
                f"{bytes_scanned / (1024 * 1024):.1f} MB scanned in {elapsed:.2f}s."
            ),
            bitflag_base=best.bitflag_base,
            save_data_base=best.save_data_base,
            source=best.source,
            score=best.score,
            evidence=best.evidence,
            candidate=best,
            top_candidates=tuple(candidates[:8]),
            regions_scanned=regions_scanned,
            bytes_scanned=bytes_scanned,
            elapsed_seconds=elapsed,
        )

    def _write_snapshot_files(
        self,
        directory: Path,
        label: str,
        save_data: bytes,
        save_data_base: int,
        bitflag_array_base: int,
        summary: Dict[str, object],
        stats_personas: Optional[bytes] = None,
    ) -> SaveDataSnapshot:
        """Write a v2 snapshot (Stats/Personas region + SaveData) or a legacy SaveData-only file."""
        if len(save_data) != SAVE_DATA_SNAPSHOT_SIZE:
            raise ValueError(
                f"SaveData snapshot block must be {SAVE_DATA_SNAPSHOT_SIZE} bytes, got {len(save_data)}."
            )
        if stats_personas is not None:
            if len(stats_personas) != STATS_PERSONAS_REGION_SIZE:
                raise ValueError(
                    "Stats/Personas snapshot region must be "
                    f"{STATS_PERSONAS_REGION_SIZE} bytes, got {len(stats_personas)}."
                )
            blob = stats_personas + save_data
            version = SNAPSHOT_FORMAT_VERSION
        else:
            blob = save_data
            version = 1
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now()
        stem = f"p5r_quicksave_{stamp:%Y%m%d_%H%M%S_%f}"
        bin_path = directory / f"{stem}.bin"
        counter = 1
        while bin_path.exists() or bin_path.with_suffix(".json").exists():
            counter += 1
            bin_path = directory / f"{stem}_{counter}.bin"
        meta_path = bin_path.with_suffix(".json")
        sha = hashlib.sha256(blob).hexdigest()
        created_at = stamp.astimezone().isoformat(timespec="seconds")
        bin_path.write_bytes(blob)
        meta: Dict[str, object] = {
            "version": version,
            "created_at": created_at,
            "label": label,
            "file": bin_path.name,
            "size": len(blob),
            "sha256": sha,
            "pid": self.memory.pid,
            "process_name": self.memory.process_name,
            "save_data_base": f"0x{save_data_base:X}",
            "bitflag_array_base": f"0x{bitflag_array_base:X}",
            "summary": summary,
        }
        if stats_personas is not None:
            meta["stats_personas_base"] = f"0x{save_data_base + STATS_PERSONAS_REL_OFFSET:X}"
            meta["stats_personas_rel_offset"] = f"-0x{-STATS_PERSONAS_REL_OFFSET:X}"
            meta["stats_personas_size"] = STATS_PERSONAS_REGION_SIZE
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return SaveDataSnapshot(
            bin_path=bin_path,
            meta_path=meta_path,
            label=label,
            created_at=created_at,
            size=len(blob),
            sha256=sha,
            save_data_base=save_data_base,
            bitflag_array_base=bitflag_array_base,
            summary=summary,
        )

    @staticmethod
    def _split_snapshot_blob(data: bytes) -> Tuple[Optional[bytes], bytes]:
        """Split a snapshot file into `(stats_personas_region_or_None, save_data_block)`."""
        if len(data) == SNAPSHOT_BLOB_SIZE:
            return data[:STATS_PERSONAS_REGION_SIZE], data[STATS_PERSONAS_REGION_SIZE:]
        if len(data) == SAVE_DATA_SNAPSHOT_SIZE:
            return None, data  # legacy v1 snapshot: SaveData block only
        raise ValueError(
            f"Snapshot is {len(data)} bytes; expected {SNAPSHOT_BLOB_SIZE} (v2: Stats/Personas + SaveData) "
            f"or {SAVE_DATA_SNAPSHOT_SIZE} (legacy SaveData-only)."
        )

    def capture_diff_snapshot(self) -> Dict[int, bytes]:
        """
        Capture the live SaveData block for fast changed/increased diff scans when
        a validated SaveData base is bound; otherwise fall back to broader memory.
        """
        if self.bitflag_array_base:
            live = self.require_valid_save_data()
            return {
                live.save_data_base: self.memory.read_bytes(
                    live.save_data_base, SAVE_DATA_SNAPSHOT_SIZE
                )
            }
        return self.memory.capture_snapshot(include_image=True)

    def quicksave(
        self,
        label: str = "quicksave",
        directory: Optional[Path] = None,
    ) -> SaveDataSnapshot:
        """
        Copy the live Stats/Personas region (0x1A70 bytes at SaveData - 0x34B6)
        plus the in-memory SaveData block (0x149B0 bytes) to disk (v2 snapshot).

        This is a checkpoint/rollback snapshot of memory - NOT the game's native save
        screen. Scene/position are not included; restore writes the captured regions
        back into live memory only. Use an in-game save to persist to your save slot.
        """
        live = self.require_valid_save_data()
        stats_base = live.save_data_base + STATS_PERSONAS_REL_OFFSET
        if stats_base <= 0:
            raise MemoryEngineError(
                f"Invalid Stats/Personas base 0x{stats_base:X} for SaveData 0x{live.save_data_base:X}."
            )
        stats_personas = self.memory.read_bytes(stats_base, STATS_PERSONAS_REGION_SIZE)
        if len(stats_personas) != STATS_PERSONAS_REGION_SIZE:
            raise MemoryEngineError(
                f"Short Stats/Personas read at 0x{stats_base:X} ({len(stats_personas)} of "
                f"{STATS_PERSONAS_REGION_SIZE} bytes)."
            )
        blob = self.memory.read_bytes(live.save_data_base, SAVE_DATA_SNAPSHOT_SIZE)
        if len(blob) != SAVE_DATA_SNAPSHOT_SIZE:
            raise MemoryEngineError(
                f"Short SaveData read at 0x{live.save_data_base:X} ({len(blob)} of {SAVE_DATA_SNAPSHOT_SIZE} bytes)."
            )
        target_dir = Path(directory) if directory is not None else self.snapshot_dir
        summary = _summary_from_snapshot_bytes(blob)
        return self._write_snapshot_files(
            target_dir,
            label,
            blob,
            live.save_data_base,
            live.bitflag_base,
            summary,
            stats_personas=stats_personas,
        )

    def list_quicksaves(self, directory: Optional[Path] = None) -> List[SaveDataSnapshot]:
        """List saved SaveData snapshots, newest first. Never creates the directory."""
        target_dir = Path(directory) if directory is not None else self.snapshot_dir
        if not target_dir.is_dir():
            return []
        snapshots: List[SaveDataSnapshot] = []
        for meta_path in target_dir.glob("*.json"):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    continue
                file_name = meta.get("file") or f"{meta_path.stem}.bin"
                bin_path = target_dir / str(file_name)
                if not bin_path.is_file():
                    continue
                raw_base = meta.get("save_data_base")
                raw_flags = meta.get("bitflag_array_base")
                save_base = parse_hex_or_int(raw_base) if isinstance(raw_base, str) else int(raw_base or 0)
                flags_base = parse_hex_or_int(raw_flags) if isinstance(raw_flags, str) else int(raw_flags or 0)
                summary = meta.get("summary")
                snapshots.append(
                    SaveDataSnapshot(
                        bin_path=bin_path,
                        meta_path=meta_path,
                        label=str(meta.get("label", "quicksave")),
                        created_at=str(meta.get("created_at", "")),
                        size=int(meta.get("size", bin_path.stat().st_size)),
                        sha256=str(meta.get("sha256", "")),
                        save_data_base=save_base,
                        bitflag_array_base=flags_base,
                        summary=summary if isinstance(summary, dict) else {},
                    )
                )
            except Exception:
                continue
        snapshots.sort(key=lambda s: (s.created_at, s.bin_path.name), reverse=True)
        return snapshots

    def _resolve_snapshot(self, snapshot: "SaveDataSnapshot | Path | str") -> SaveDataSnapshot:
        if isinstance(snapshot, SaveDataSnapshot):
            bin_path = Path(snapshot.bin_path)
            meta_path = Path(snapshot.meta_path)
        else:
            p = Path(snapshot)
            if not p.is_absolute() and not p.exists():
                p = self.snapshot_dir / p
            if p.suffix.lower() == ".json":
                meta_path = p
                bin_path = p.with_suffix(".bin")
            else:
                bin_path = p
                meta_path = p.with_suffix(".json")
        if not meta_path.is_file():
            raise FileNotFoundError(f"Snapshot metadata not found: {meta_path}")
        if not bin_path.is_file():
            raise FileNotFoundError(f"Snapshot data file not found: {bin_path}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            raise ValueError(f"Snapshot metadata is malformed: {meta_path}")
        if str(meta.get("file", bin_path.name)) != bin_path.name:
            raise ValueError(
                f"Snapshot metadata {meta_path.name} does not describe {bin_path.name}."
            )
        raw_base = meta.get("save_data_base")
        raw_flags = meta.get("bitflag_array_base")
        save_base = parse_hex_or_int(raw_base) if isinstance(raw_base, str) else int(raw_base or 0)
        flags_base = parse_hex_or_int(raw_flags) if isinstance(raw_flags, str) else int(raw_flags or 0)
        summary = meta.get("summary")
        return SaveDataSnapshot(
            bin_path=bin_path,
            meta_path=meta_path,
            label=str(meta.get("label", "quicksave")),
            created_at=str(meta.get("created_at", "")),
            size=int(meta.get("size", bin_path.stat().st_size)),
            sha256=str(meta.get("sha256", "")),
            save_data_base=save_base,
            bitflag_array_base=flags_base,
            summary=summary if isinstance(summary, dict) else {},
        )

    def restore_quicksave(self, snapshot: "SaveDataSnapshot | Path | str") -> RestoreResult:
        """
        Write a saved snapshot back into live memory.

        v2 snapshots restore both the Stats/Personas region (levels, EXP, personas)
        and the SaveData block. Legacy v1 snapshots (SaveData-only) remain restorable
        and only rewrite SaveData. The current live state is always backed up to a
        fresh v2 pre-restore snapshot first. Scene/position are untouched, so reload
        or leave the area (and make an in-game save) after restoring for a clean state.
        """
        snap = self._resolve_snapshot(snapshot)
        data = snap.bin_path.read_bytes()
        if snap.sha256:
            actual = hashlib.sha256(data).hexdigest()
            if actual.lower() != snap.sha256.lower():
                raise ValueError(
                    f"Snapshot checksum mismatch for {snap.bin_path.name}; refusing to restore a modified/corrupt file."
                )
        stats_personas, save_data = self._split_snapshot_blob(data)

        live = self.require_valid_save_data()
        stats_base = live.save_data_base + STATS_PERSONAS_REL_OFFSET
        current_tail = self.memory.read_bytes(live.save_data_base, SAVE_DATA_SNAPSHOT_SIZE)
        if len(current_tail) != SAVE_DATA_SNAPSHOT_SIZE:
            raise MemoryEngineError("Short SaveData read before snapshot restore.")
        current_stats = self.memory.read_bytes(stats_base, STATS_PERSONAS_REGION_SIZE)
        if len(current_stats) != STATS_PERSONAS_REGION_SIZE:
            raise MemoryEngineError("Short Stats/Personas read before snapshot restore.")
        backup = self._write_snapshot_files(
            snap.bin_path.parent,
            "pre-restore",
            current_tail,
            live.save_data_base,
            live.bitflag_base,
            _summary_from_snapshot_bytes(current_tail),
            stats_personas=current_stats,
        )

        try:
            if stats_personas is not None:
                self.memory.write_bytes(stats_base, stats_personas)
            self.memory.write_bytes(live.save_data_base, save_data)
            readback_tail = self.memory.read_bytes(live.save_data_base, SAVE_DATA_SNAPSHOT_SIZE)
            verified = readback_tail == save_data
            if stats_personas is not None:
                readback_stats = self.memory.read_bytes(stats_base, STATS_PERSONAS_REGION_SIZE)
                verified = verified and readback_stats == stats_personas
        except Exception:
            # Best-effort rollback to the pre-restore state, already saved on disk above.
            try:
                self.memory.write_bytes(stats_base, current_stats)
                self.memory.write_bytes(live.save_data_base, current_tail)
            except Exception:
                pass
            raise
        if not verified:
            # Best-effort rollback; the verified pre-restore backup is also on disk.
            try:
                self.memory.write_bytes(stats_base, current_stats)
                self.memory.write_bytes(live.save_data_base, current_tail)
            except Exception:
                pass
            raise MemoryEngineError(
                f"Restore verification failed at 0x{live.save_data_base:X}. Your pre-restore backup is at "
                f"{backup.bin_path}."
            )
        changed = sum(1 for a, b in zip(current_tail, save_data) if a != b)
        if stats_personas is not None:
            changed += sum(1 for a, b in zip(current_stats, stats_personas) if a != b)
        return RestoreResult(
            restored_from=snap.bin_path,
            backup_bin_path=backup.bin_path,
            backup_meta_path=backup.meta_path,
            save_data_base=live.save_data_base,
            bytes_written=len(data),
            changed_bytes=changed,
            verified=True,
            summary_after=_summary_from_snapshot_bytes(save_data),
        )

    def palace_bundle_states(self, palace_index: int) -> List[Tuple[PalaceFlagSpec, bool]]:
        """Return `(flag_spec, currently_enabled)` for a palace's auto-complete bundle."""
        bundle = get_palace_bundle(palace_index)
        return [(spec, self.read_bitflag(spec.bit_id)) for spec in bundle.flags]

    def complete_palace(
        self,
        palace_index: int,
        snapshot_dir: Optional[Path] = None,
    ) -> PalaceCompletionResult:
        """
        Apply a palace's verified/supporting story-flag bundle to the live SaveData.

        A pre-edit SaveData quicksave is always written first; if any write or
        verification fails, the original SaveData bytes are restored automatically.
        """
        bundle = get_palace_bundle(palace_index)
        self.require_valid_save_data()
        backup = self.quicksave(
            label=f"pre-palace-{palace_index + 1}",
            directory=Path(snapshot_dir) if snapshot_dir is not None else None,
        )
        original = backup.bin_path.read_bytes()
        save_base = backup.save_data_base
        changes: List[PalaceFlagChange] = []
        try:
            for spec in bundle.flags:
                before = self.read_bitflag(spec.bit_id)
                after = self.write_bitflag(spec.bit_id, spec.enabled)
                if after != spec.enabled:
                    raise MemoryEngineError(
                        f"Flag {spec.bit_id} did not verify (wanted {int(spec.enabled)}, got {int(after)})."
                    )
                changes.append(
                    PalaceFlagChange(
                        bit_id=spec.bit_id,
                        description=spec.description,
                        desired=spec.enabled,
                        before=before,
                        after=after,
                    )
                )
        except Exception:
            try:
                self.memory.write_bytes(save_base, original)
            except Exception:
                pass
            raise
        return PalaceCompletionResult(
            palace_index=bundle.index,
            palace_label=bundle.label,
            confidence=bundle.confidence,
            notes=bundle.notes,
            changes=tuple(changes),
            save_data_base=save_base,
            backup_bin_path=backup.bin_path,
            backup_meta_path=backup.meta_path,
        )

    # ------------------------------------------------------------------
    # Party unlock (all playable Phantom Thieves)
    # ------------------------------------------------------------------
    @staticmethod
    def _party_mask_from_bytes(raw: bytes) -> int:
        if len(raw) < SAVE_DATA_PARTY_MASK_SIZE:
            raise ValueError("Party mask bytes are incomplete.")
        return (raw[0] & 0xFF) | ((raw[1] & 0x01) << 8)

    def party_member_states(
        self,
    ) -> List[Tuple[PartyMemberSpec, bool, bool, bool, Optional[bool]]]:
        """
        Read-only summary for each playable member:
        `(spec, in_party_mask, availability_flag, full_member_flag, group_chat_flag)`.
        """
        live = self.require_valid_save_data()
        raw_mask = self.memory.read_bytes(
            live.save_data_base + SAVE_DATA_PARTY_MASK_OFFSET, SAVE_DATA_PARTY_MASK_SIZE
        )
        mask = self._party_mask_from_bytes(raw_mask)
        states: List[Tuple[PartyMemberSpec, bool, bool, bool, Optional[bool]]] = []
        for spec in PARTY_MEMBER_SPECS:
            chat: Optional[bool] = None
            if spec.group_chat_flag is not None:
                chat = self.read_bitflag(spec.group_chat_flag)
            states.append(
                (
                    spec,
                    bool((mask >> spec.mask_bit) & 1),
                    self.read_bitflag(spec.availability_flag),
                    self.read_bitflag(spec.full_member_flag),
                    chat,
                )
            )
        return states

    def add_all_party_members(
        self,
        include_group_chat: bool = True,
        snapshot_dir: Optional[Path] = None,
    ) -> PartyUnlockResult:
        """
        Make every playable Phantom Thief available in the live party:
          - Sets the 9-bit party mask at SaveData + 0x5CA/0x5CB (bits 0..8).
          - Sets availability flags 11824..11832 (real in-game unlock flags).
          - Sets full-member flags 11972..11980 (stats + battle codename).
          - Optionally adds the 8 party members to the Phantom Thieves group chat.
        Does NOT alter the active 4-slot line-up at SaveData - 0x1A8C.

        A pre-edit SaveData quicksave is written first; on any failed readback the
        original SaveData bytes are restored automatically. Late-game members
        unlocked this early may appear in story scenes out of sequence, so make an
        in-game save after checking the party menu.
        """
        self.require_valid_save_data()
        backup = self.quicksave(
            label="pre-all-party",
            directory=Path(snapshot_dir) if snapshot_dir is not None else None,
        )
        original = backup.bin_path.read_bytes()
        save_base = backup.save_data_base
        mask_before = self._party_mask_from_bytes(
            original[SAVE_DATA_PARTY_MASK_OFFSET : SAVE_DATA_PARTY_MASK_OFFSET + SAVE_DATA_PARTY_MASK_SIZE]
        )

        targets: List[Tuple[int, str]] = []
        for spec in PARTY_MEMBER_SPECS:
            targets.append(
                (spec.availability_flag, f"{spec.name} ({spec.codename}): available as party member")
            )
            targets.append(
                (spec.full_member_flag, f"{spec.name} ({spec.codename}): full party member stats/battle codename")
            )
            if include_group_chat and spec.group_chat_flag is not None:
                targets.append(
                    (spec.group_chat_flag, f"{spec.name} ({spec.codename}): in Phantom Thieves group chat")
                )

        changes: List[PalaceFlagChange] = []
        try:
            for bit_id, description in targets:
                before = self.read_bitflag(bit_id)
                after = self.write_bitflag(bit_id, True)
                if not after:
                    raise MemoryEngineError(
                        f"Party flag {bit_id} did not verify as ON after writing."
                    )
                changes.append(
                    PalaceFlagChange(
                        bit_id=bit_id,
                        description=description,
                        desired=True,
                        before=before,
                        after=after,
                    )
                )

            # Set all 9 mask bits while preserving unrelated bits in byte 1.
            mask_addr = save_base + SAVE_DATA_PARTY_MASK_OFFSET
            cur_raw = self.memory.read_bytes(mask_addr, SAVE_DATA_PARTY_MASK_SIZE)
            new_raw = bytes((0xFF, cur_raw[1] | 0x01))
            self.memory.write_bytes(mask_addr, new_raw)
            verify_raw = self.memory.read_bytes(mask_addr, SAVE_DATA_PARTY_MASK_SIZE)
            mask_after = self._party_mask_from_bytes(verify_raw)
            if mask_after != SAVE_DATA_PARTY_MASK_ALL:
                raise MemoryEngineError(
                    f"Party mask did not verify (wanted 0x{SAVE_DATA_PARTY_MASK_ALL:X}, "
                    f"got 0x{mask_after:X})."
                )
            # The whole SaveData must still pass validation after the edits.
            self.require_valid_save_data()
        except Exception:
            try:
                self.memory.write_bytes(save_base, original)
            except Exception:
                pass
            raise

        return PartyUnlockResult(
            unlocked_members=tuple(spec.name for spec in PARTY_MEMBER_SPECS),
            flag_changes=tuple(changes),
            mask_before=mask_before,
            mask_after=mask_after,
            group_chat_added=include_group_chat,
            save_data_base=save_base,
            backup_bin_path=backup.bin_path,
            backup_meta_path=backup.meta_path,
        )

    # ------------------------------------------------------------------
    # Character levels ("Stats / Personas" live block -> Give Level 99)
    # ------------------------------------------------------------------
    @staticmethod
    def _teammate_group_offset(slot: int) -> int:
        """Return a teammate group's byte offset relative to the Stats/Personas root."""
        if not 0 <= slot < TEAMMATE_GROUP_COUNT:
            raise ValueError(f"Teammate slot must be between 0 and {TEAMMATE_GROUP_COUNT - 1}.")
        return TEAMMATE_GROUP_BASE_OFFSET + slot * TEAMMATE_GROUP_STRIDE

    @staticmethod
    def _decode_level_group(group_slice: bytes) -> Tuple[int, int, int]:
        """Decode `(persona_id, level, exp)` from 8+ bytes starting at a group's +0."""
        if len(group_slice) < CHARACTER_EXP_OFFSET + 4:
            raise ValueError("Character level group slice is too short.")
        persona_id = struct.unpack_from("<H", group_slice, 0)[0]
        level = group_slice[CHARACTER_LEVEL_OFFSET]
        exp = struct.unpack_from("<I", group_slice, CHARACTER_EXP_OFFSET)[0]
        return persona_id, level, exp

    def character_level_states(self) -> List[CharacterLevelState]:
        """
        Read-only view of Joker and all 9 teammate groups from the live
        Stats/Personas block (Game Pass v30.2 / SaveData - 0x34B6 layout).

        `in_party` is Joker (always True) or the SaveData +0x5CA party-mask bit.
        `initialized` requires a person id and level 1..99 for teammates, and
        level 1..99 for Joker.
        """
        live = self.require_valid_save_data()
        save_base = live.save_data_base
        stats_base = save_base + STATS_PERSONAS_REL_OFFSET
        if stats_base <= 0:
            raise MemoryEngineError(
                f"Invalid Stats/Personas base 0x{stats_base:X} for SaveData 0x{save_base:X}."
            )
        region = self.memory.read_bytes(stats_base, STATS_PERSONAS_REGION_SIZE)
        if len(region) != STATS_PERSONAS_REGION_SIZE:
            raise MemoryEngineError(
                f"Short Stats/Personas read at 0x{stats_base:X} ({len(region)} of "
                f"{STATS_PERSONAS_REGION_SIZE} bytes)."
            )
        mask_raw = self.memory.read_bytes(
            save_base + SAVE_DATA_PARTY_MASK_OFFSET, SAVE_DATA_PARTY_MASK_SIZE
        )
        mask = self._party_mask_from_bytes(mask_raw)

        joker_pid, joker_level, joker_exp = self._decode_level_group(
            region[0:CHARACTER_EXP_OFFSET + 4]
        )
        states: List[CharacterLevelState] = [
            CharacterLevelState(
                key="joker",
                name="Joker",
                slot=None,
                group_address=stats_base,
                persona_id=joker_pid,
                level=joker_level,
                exp=joker_exp,
                in_party=True,
                initialized=1 <= joker_level <= LEVEL_CAP,
            )
        ]
        for spec in PARTY_MEMBER_SPECS:
            off = self._teammate_group_offset(spec.slot)
            pid, level, exp = self._decode_level_group(
                region[off : off + CHARACTER_EXP_OFFSET + 4]
            )
            states.append(
                CharacterLevelState(
                    key=spec.codename.lower(),
                    name=spec.name,
                    slot=spec.slot,
                    group_address=stats_base + off,
                    persona_id=pid,
                    level=level,
                    exp=exp,
                    in_party=bool((mask >> spec.mask_bit) & 1),
                    initialized=pid != 0 and 1 <= level <= LEVEL_CAP,
                )
            )
        return states

    def give_level_99(self, snapshot_dir: Optional[Path] = None) -> Level99Result:
        """
        Raise Joker and every joined Phantom Thief to Level 99 with valid Lv99 EXP.

        - Targets Joker plus teammates whose party-mask bit (SaveData +0x5CA) is set
          and whose Stats/Personas group is initialized (persona id != 0, level 1..99).
        - Raise-only: Level becomes 99, and EXP becomes max(current EXP, 1,358,428).
          EXP already above the Lv99 threshold is preserved; nothing is lowered.
          Lv99 characters with low EXP only get their EXP topped up.
        - Unjoined or blank groups are skipped without writing anything.
        - Writes only the 8-byte Level/EXP window (group +2..+9), preserving the
          trait/padding bytes in between, and verifies every write by readback.
        - A pre-edit quicksave (v2: Stats/Personas region + SaveData) is written
          before the first write; on any failure the Stats/Personas region is
          restored to its original bytes.
        - Teammate Level/EXP fields are shared with their equipped Persona, so those
          Personas reach Lv99 too. Joker's Persona stock is not modified.
        """
        live = self.require_valid_save_data()
        save_base = live.save_data_base
        stats_base = save_base + STATS_PERSONAS_REL_OFFSET
        if stats_base <= 0:
            raise MemoryEngineError(
                f"Invalid Stats/Personas base 0x{stats_base:X} for SaveData 0x{save_base:X}."
            )
        region = self.memory.read_bytes(stats_base, STATS_PERSONAS_REGION_SIZE)
        if len(region) != STATS_PERSONAS_REGION_SIZE:
            raise MemoryEngineError(
                f"Short Stats/Personas read at 0x{stats_base:X} ({len(region)} of "
                f"{STATS_PERSONAS_REGION_SIZE} bytes)."
            )
        mask_raw = self.memory.read_bytes(
            save_base + SAVE_DATA_PARTY_MASK_OFFSET, SAVE_DATA_PARTY_MASK_SIZE
        )
        mask = self._party_mask_from_bytes(mask_raw)

        # Layout sanity check before any backup/write: Joker's level must be plausible.
        joker_level = region[CHARACTER_LEVEL_OFFSET]
        if not 1 <= joker_level <= LEVEL_CAP:
            raise MemoryEngineError(
                f"Stats/Personas block at 0x{stats_base:X} failed its sanity check "
                f"(Joker level {joker_level}, expected 1..{LEVEL_CAP}); refusing to edit levels."
            )

        targets: List[Tuple[str, str, Optional[int], int]] = [("joker", "Joker", None, 0)]
        skipped: List[Tuple[str, str]] = []
        for spec in PARTY_MEMBER_SPECS:
            off = self._teammate_group_offset(spec.slot)
            pid = struct.unpack_from("<H", region, off)[0]
            level = region[off + CHARACTER_LEVEL_OFFSET]
            if not ((mask >> spec.mask_bit) & 1):
                skipped.append((spec.name, "not joined (party mask bit off)"))
                continue
            if pid == 0 or not 1 <= level <= LEVEL_CAP:
                skipped.append(
                    (
                        spec.name,
                        f"uninitialized Stats/Personas group (persona id 0x{pid:X}, level {level})",
                    )
                )
                continue
            targets.append((spec.codename.lower(), spec.name, spec.slot, off))

        # Plan raise-only target values from the pre-edit region.
        planned: List[Tuple[str, str, Optional[int], int, int, int, int]] = []
        for key, name, slot, off in targets:
            level = region[off + CHARACTER_LEVEL_OFFSET]
            exp = struct.unpack_from("<I", region, off + CHARACTER_EXP_OFFSET)[0]
            planned.append((key, name, slot, off, level, exp, max(exp, LEVEL_99_EXP)))
        needs_write = any(level != LEVEL_CAP or exp != new_exp for _k, _n, _s, _o, level, exp, new_exp in planned)

        backup: Optional[SaveDataSnapshot] = None
        if needs_write:
            backup = self.quicksave(
                label="pre-level-99",
                directory=Path(snapshot_dir) if snapshot_dir is not None else None,
            )

        edits: List[CharacterLevelEdit] = []
        wrote = False
        try:
            for key, name, slot, off, _plan_level, _plan_exp, _plan_new_exp in planned:
                group_addr = stats_base + off
                edit_addr = group_addr + CHARACTER_LEVEL_OFFSET
                raw = bytearray(self.memory.read_bytes(edit_addr, 8))
                if len(raw) != 8:
                    raise MemoryEngineError(
                        f"Short Level/EXP read for {name} at 0x{edit_addr:X}."
                    )
                level_before = raw[0]
                exp_before = struct.unpack_from("<I", raw, 4)[0]
                if not 1 <= level_before <= LEVEL_CAP:
                    raise MemoryEngineError(
                        f"{name} level changed unexpectedly to {level_before} at 0x{edit_addr:X}; aborting."
                    )
                level_after = LEVEL_CAP
                exp_after = max(exp_before, LEVEL_99_EXP)
                changed = (level_before, exp_before) != (level_after, exp_after)
                if changed:
                    new_raw = bytearray(raw)
                    new_raw[0] = level_after
                    struct.pack_into("<I", new_raw, 4, exp_after)
                    self.memory.write_bytes(edit_addr, bytes(new_raw))
                    verify = self.memory.read_bytes(edit_addr, 8)
                    if (
                        len(verify) != 8
                        or verify[0] != level_after
                        or struct.unpack_from("<I", verify, 4)[0] != exp_after
                        or verify[1:4] != bytes(raw[1:4])
                    ):
                        raise MemoryEngineError(
                            f"Level/EXP write for {name} did not verify at 0x{edit_addr:X} "
                            f"(read back level {verify[0] if verify else '?'})."
                        )
                    wrote = True
                edits.append(
                    CharacterLevelEdit(
                        key=key,
                        name=name,
                        slot=slot,
                        group_address=group_addr,
                        level_before=level_before,
                        exp_before=exp_before,
                        level_after=level_after,
                        exp_after=exp_after,
                        changed=changed,
                    )
                )
        except Exception:
            # Roll the whole Stats/Personas region back to its pre-edit bytes.
            try:
                self.memory.write_bytes(stats_base, region)
            except Exception:
                pass
            raise

        return Level99Result(
            edits=tuple(edits),
            skipped=tuple(skipped),
            backup_bin_path=backup.bin_path if backup is not None else None,
            backup_meta_path=backup.meta_path if backup is not None else None,
            save_data_base=save_base,
            stats_personas_base=stats_base,
            party_mask=mask,
            wrote=wrote,
        )
