"""Automated verification tests for Persona 5 Royal Mod Menu."""

from __future__ import annotations

import ctypes
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from memory_engine import MemoryEngineError, ModuleInfo, ProcessMemory
from p5r_features import (
    CHARACTER_EXP_OFFSET,
    CHARACTER_LEVEL_OFFSET,
    GAMEPASS_STATIC_SAVE_DATA_RVA,
    KNOWN_STATIC_SAVE_DATA_RVAS,
    LEVEL_99_EXP,
    LEVEL_CAP,
    MAX_YEN,
    PARTY_MEMBER_SPECS,
    SAVE_DATA_DATE_OFFSET,
    SAVE_DATA_DIFFICULTY_OFFSET,
    SAVE_DATA_FIRST_NAME_OFFSET,
    SAVE_DATA_FLAGS_OFFSET,
    SAVE_DATA_FULL_NAME_OFFSET,
    SAVE_DATA_GROUP_NAME_OFFSET,
    SAVE_DATA_LAST_NAME_OFFSET,
    SAVE_DATA_PARTY_MASK_ALL,
    SAVE_DATA_PARTY_MASK_OFFSET,
    SAVE_DATA_PLAYTIME_OFFSET,
    SAVE_DATA_SECURITY_OFFSET,
    SAVE_DATA_SNAPSHOT_SIZE,
    SAVE_DATA_SOCIAL_STAT_OFFSETS,
    SAVE_DATA_SOCIAL_STATS_OFFSET,
    SAVE_DATA_WEATHER_OFFSET,
    SNAPSHOT_BLOB_SIZE,
    SOCIAL_STAT_KEYS,
    STATS_PERSONAS_REGION_SIZE,
    STATS_PERSONAS_REL_OFFSET,
    STEAM_STATIC_SAVE_DATA_RVA,
    TEAMMATE_GROUP_BASE_OFFSET,
    TEAMMATE_GROUP_STRIDE,
    CharacterLevelEdit,
    CharacterLevelState,
    Level99Result,
    P5RTrainerState,
    SaveDataValidationError,
    bitflag_offset_from_id,
    decode_atlus_name,
    encode_atlus_name,
    generate_p5rpc_palace_cs,
    get_palace_bundle,
    get_palace_bundles,
    get_social_max_points,
    get_social_rank,
    validate_atlus_name,
)
from p5r_mod_menu import (
    DEFAULT_OPACITY,
    MIN_OPACITY,
    WindowSettings,
    clamp_opacity,
    load_window_settings,
    save_window_settings,
)


FIXTURE_SAVE_DATA_OFFSET = 0x4000
FIXTURE_FLAGS_BASE_OFFSET = FIXTURE_SAVE_DATA_OFFSET + SAVE_DATA_FLAGS_OFFSET
FIXTURE_BUFFER_SIZE = 0x1A000

# Live-like Stats / Personas fixture data (relative to the Stats/Personas root).
# Joker: Lv31, EXP 43,453. Teammates: equipped persona id, level, trait, EXP.
FIXTURE_TEAMMATES = (
    (0x00CA, 29, 0x0084, 37220),   # Skull / Ryuji
    (0x00CB, 31, 0x0087, 42668),   # Mona / Morgana
    (0x00CC, 31, 0x008A, 42483),   # Panther / Ann
    (0x00CD, 30, 0x008D, 37944),   # Fox / Yusuke
    (0x00CE, 31, 0x0090, 44071),   # Queen / Makoto
    (0x00CF, 36, 0x0093, 65328),   # Noir / Haru
    (0x00D0, 30, 0x0096, 37810),   # Oracle / Futaba
    (0x00D1, 45, 0x0099, 127585),  # Crow / Akechi
    (0x00F0, 43, 0x009C, 111319),  # Violet / Kasumi
)

CHILD_P5R_TARGET = r"""
import ctypes
import struct
import sys

buf = (ctypes.c_ubyte * 0x1A000)()
base = ctypes.addressof(buf)

def enc(text):
    out = bytearray()
    for ch in text:
        if ch == " ":
            out.append(0x20)
        else:
            out.extend((0x80, ord(ch) + 0x60))
    return bytes(out)

# Legacy manual-test fields
# 0x100: Yen = 45000
# 0x110: Knowledge = 20 (hidden points)
# 0x120: Joker HP = 210, 0x124: Joker SP = 45
# 0x130: Palace Security = 35
struct.pack_into("<i", buf, 0x100, 45000)
struct.pack_into("<i", buf, 0x110, 20)
struct.pack_into("<i", buf, 0x120, 210)
struct.pack_into("<i", buf, 0x124, 45)
struct.pack_into("<i", buf, 0x130, 35)

# SaveData block at 0x4000 (bitflag array base = 0x4004)
SAVE = 0x4000
# Stats / Personas region (SaveData - 0x34B6): Joker group at +0, teammates at
# 0x2D0 + 0x2A0*slot; level u8 at +2, trait u16 at +4, EXP u32 at +6.
STATS_ROOT = SAVE - 0x34B6
buf[STATS_ROOT + 2] = 31                                 # Joker Lv31
struct.pack_into("<I", buf, STATS_ROOT + 6, 43453)       # Joker EXP
for _slot, (_pid, _lvl, _trait, _exp) in enumerate((
    (0x00CA, 29, 0x0084, 37220),   # Skull / Ryuji
    (0x00CB, 31, 0x0087, 42668),   # Mona / Morgana
    (0x00CC, 31, 0x008A, 42483),   # Panther / Ann
    (0x00CD, 30, 0x008D, 37944),   # Fox / Yusuke
    (0x00CE, 31, 0x0090, 44071),   # Queen / Makoto
    (0x00CF, 36, 0x0093, 65328),   # Noir / Haru
    (0x00D0, 30, 0x0096, 37810),   # Oracle / Futaba
    (0x00D1, 45, 0x0099, 127585),  # Crow / Akechi
    (0x00F0, 43, 0x009C, 111319),  # Violet / Kasumi
)):
    _off = STATS_ROOT + 0x2D0 + 0x2A0 * _slot
    struct.pack_into("<H", buf, _off, _pid)
    buf[_off + 2] = _lvl
    struct.pack_into("<H", buf, _off + 4, _trait)
    struct.pack_into("<I", buf, _off + 6, _exp)

# SaveData block at 0x4000 (bitflag array base = 0x4004)
struct.pack_into("<I", buf, SAVE, 45000)                 # money (+0)
buf[SAVE + 0x5C6] = 0                                    # weather override (+0x5C6)
buf[SAVE + 0x5D0] = 4                                    # difficulty NORMAL (+0x5D0)
buf[SAVE + 0x850] = 35                                   # palace security (+0x850)
struct.pack_into("<H", buf, SAVE + 0x7050, 74)           # day index 74 (in 8..371)
buf[SAVE + 0x7052] = 4                                   # After School
buf[SAVE + 0x7053] = 0                                   # next disabled
struct.pack_into("<H", buf, SAVE + 0x7054, 0)
buf[SAVE + 0x7056] = 0
# Names (Atlus encoding): Last, First, Full, Group
for off, text in (
    (0x102BA, "Amamiya"),
    (0x102CE, "Ren"),
    (0x102E2, "Ren Amamiya"),
    (0x1030A, "Phantom"),
):
    raw = enc(text)
    buf[SAVE + off : SAVE + off + len(raw)] = raw
struct.pack_into("<I", buf, SAVE + 0x13C04, 43200)       # playtime 12h (multiple of 1800)
# A few already-set story flags so the flag block looks alive
for fid in (1168, 1170, 1184):
    buf[SAVE + 4 + fid // 8] |= 1 << (fid % 8)

print(f"{base}", flush=True)

for line in sys.stdin:
    cmd = line.strip()
    if cmd == "spend_yen":
        struct.pack_into("<i", buf, 0x100, 44500)
        print("ok", flush=True)
    elif cmd == "study":
        cur = struct.unpack_from("<i", buf, 0x110)[0]
        struct.pack_into("<i", buf, 0x110, cur + 3)
        print("ok", flush=True)
    elif cmd == "read_yen":
        print(struct.unpack_from("<i", buf, 0x100)[0], flush=True)
    elif cmd == "read_bitbyte":
        print(struct.unpack_from("<B", buf, 0x4004 + 1)[0], flush=True)
    elif cmd == "quit":
        break
"""


class TestP5RModMenu(unittest.TestCase):
    def setUp(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-c", CHILD_P5R_TARGET],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self.proc.stdout is not None
        self.base = int(self.proc.stdout.readline().strip())
        self.mem = ProcessMemory()
        self.mem.attach(self.proc.pid, "python.exe")

    def tearDown(self) -> None:
        self.mem.detach()
        if self.proc.stdin and not self.proc.stdin.closed:
            try:
                self.proc.stdin.write("quit\n")
                self.proc.stdin.flush()
            except Exception:
                pass
        self.proc.terminate()
        self.proc.wait(timeout=5)
        for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if pipe and not pipe.closed:
                pipe.close()

    def test_inf_yen_scan_and_freeze(self) -> None:
        assert self.proc.stdin and self.proc.stdout
        yen_addr = self.base + 0x100
        hits = self.mem.scan_exact(45000, "int32")
        self.assertIn(yen_addr, hits)

        self.proc.stdin.write("spend_yen\n")
        self.proc.stdin.flush()
        self.assertEqual(self.proc.stdout.readline().strip(), "ok")

        narrowed = self.mem.filter_addresses(hits, 44500, "int32")
        self.assertIn(yen_addr, narrowed)

        state = P5RTrainerState(self.mem)
        state.yen.address = yen_addr
        self.assertEqual(state.give_inf_yen(), MAX_YEN)
        self.assertTrue(state.yen.frozen)

        # Spend yen in game, then freeze tick restores 9,999,999
        self.proc.stdin.write("spend_yen\n")
        self.proc.stdin.flush()
        self.proc.stdout.readline()
        self.assertEqual(state.tick_freezes(), [])

        self.proc.stdin.write("read_yen\n")
        self.proc.stdin.flush()
        self.assertEqual(int(self.proc.stdout.readline().strip()), MAX_YEN)

    def test_snapshot_diff_finds_hidden_social_stat_and_maxes_all(self) -> None:
        assert self.proc.stdin and self.proc.stdout
        knowledge_addr = self.base + 0x110

        snap = self.mem.capture_snapshot(include_image=False)
        self.proc.stdin.write("study\n")
        self.proc.stdin.flush()
        self.proc.stdout.readline()

        inc = self.mem.diff_snapshot(snap, mode="increased", value_type="int32")
        addrs = [a for a, _ in inc]
        self.assertIn(knowledge_addr, addrs)

        # Unchanged filter preserves knowledge_addr when nothing changed
        unchanged = self.mem.filter_candidates_by_diff(
            [(knowledge_addr, 23)], mode="unchanged", value_type="int32"
        )
        self.assertEqual(unchanged, [(knowledge_addr, 23)])

        # Verify social thresholds & max_all_social_stats
        self.assertEqual(get_social_rank("knowledge", 191), 4)
        self.assertEqual(get_social_rank("knowledge", 192), 5)
        self.assertEqual(get_social_max_points("charm"), 132)
        self.assertEqual(get_social_max_points("proficiency"), 87)
        self.assertEqual(get_social_max_points("guts"), 113)
        self.assertEqual(get_social_max_points("kindness"), 136)

        state = P5RTrainerState(self.mem)
        state.social_stats["knowledge"].address = knowledge_addr
        res = state.max_all_social_stats()
        self.assertEqual(res, {"knowledge": 192})
        self.assertEqual(state.read_slot(state.social_stats["knowledge"]), 192)

    def test_sequential_social_stat_max_and_block_write(self) -> None:
        state = P5RTrainerState(self.mem)
        save = self.base + FIXTURE_SAVE_DATA_OFFSET
        # Charm is intentionally above its Rank 5 default cap (live saves can exceed it).
        initial = {
            "knowledge": 10,
            "charm": 200,
            "proficiency": 5,
            "guts": 5,
            "kindness": 0,
        }
        self.assertEqual(SAVE_DATA_SOCIAL_STAT_OFFSETS["knowledge"], SAVE_DATA_SOCIAL_STATS_OFFSET)
        for key in SOCIAL_STAT_KEYS:
            addr = save + SAVE_DATA_SOCIAL_STAT_OFFSETS[key]
            self.mem.write_value(addr, initial[key], "uint16")
            state.social_stats[key].address = addr

        # Per-stat buttons used one after another must all stick and never lower a stat.
        expected = {
            key: max(initial[key], get_social_max_points(key)) for key in SOCIAL_STAT_KEYS
        }
        for key in SOCIAL_STAT_KEYS:
            self.assertEqual(state.max_social_stat(key), expected[key])
            self.assertEqual(int(state.read_slot(state.social_stats[key])), expected[key])

        # Combined "Max All" uses one contiguous 10-byte write when every slot is bound.
        for key in SOCIAL_STAT_KEYS:
            addr = save + SAVE_DATA_SOCIAL_STAT_OFFSETS[key]
            self.mem.write_value(addr, initial[key], "uint16")
        self.assertIsNotNone(state._contiguous_social_stats_base())
        result = state.max_all_social_stats()
        self.assertEqual(result, expected)
        for key in SOCIAL_STAT_KEYS:
            self.assertEqual(int(state.read_slot(state.social_stats[key])), expected[key])

    def test_window_settings_roundtrip_and_clamp(self) -> None:
        self.assertEqual(clamp_opacity(10), MIN_OPACITY)
        self.assertEqual(clamp_opacity(150), 100.0)
        self.assertEqual(clamp_opacity("not-a-number"), DEFAULT_OPACITY)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p5r_ui_settings.json"
            self.assertEqual(load_window_settings(path), WindowSettings())
            save_window_settings(WindowSettings(topmost=True, opacity=82.0), path)
            loaded = load_window_settings(path)
            self.assertTrue(loaded.topmost)
            self.assertEqual(loaded.opacity, 82.0)
            # Corrupt or out-of-range files fall back safely.
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_window_settings(path), WindowSettings())
            save_window_settings(WindowSettings(topmost=False, opacity=1.0), path)
            self.assertEqual(load_window_settings(path).opacity, MIN_OPACITY)

    def test_bitflag_read_write_and_profile(self) -> None:
        assert self.proc.stdin and self.proc.stdout
        self.assertEqual(bitflag_offset_from_id(10), (1, 2))

        state = P5RTrainerState(self.mem)
        state.bitflag_array_base = self.base + FIXTURE_FLAGS_BASE_OFFSET
        self.assertFalse(state.read_bitflag(10))
        self.assertTrue(state.write_bitflag(10, True))
        self.assertTrue(state.read_bitflag(10))

        self.proc.stdin.write("read_bitbyte\n")
        self.proc.stdin.flush()
        self.assertEqual(int(self.proc.stdout.readline().strip()), 0b00000100)

        self.assertFalse(state.write_bitflag(10, False))
        cs = generate_p5rpc_palace_cs(10, "1. Kamoshida's Palace")
        self.assertIn("flow.BIT_ON(10);", cs)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "p5r_profile.json"
            state.yen.address = self.base + 0x100
            state.joker_hp.address = self.base + 0x120
            state.joker_sp.address = self.base + 0x124
            state.palace_security.address = self.base + 0x130
            state.save_profile(p)

            loaded = P5RTrainerState(self.mem, profile_path=p)
            loaded.load_profile()
            self.assertEqual(loaded.bitflag_array_base, self.base + FIXTURE_FLAGS_BASE_OFFSET)
            self.assertEqual(loaded.joker_hp.address, self.base + 0x120)
            self.assertEqual(loaded.palace_security.address, self.base + 0x130)

    def test_atlus_name_encoding_and_validation(self) -> None:
        # 'R' = 0x52 -> bytes 80 B2, 'e' = 0x65 -> bytes 80 C5
        self.assertEqual(encode_atlus_name("Ren"), bytes([0x80, 0xB2, 0x80, 0xC5, 0x80, 0xCE]))
        raw = encode_atlus_name("Ren Amamiya")
        self.assertIn(b"\x20", raw)
        padded = raw.ljust(40, b"\x00")
        ok, text = validate_atlus_name(padded)
        self.assertTrue(ok)
        self.assertEqual(text, "Ren Amamiya")
        self.assertEqual(decode_atlus_name(padded), "Ren Amamiya")

        # Reject bad glyph bytes, non-zero padding and blank names.
        self.assertFalse(validate_atlus_name(b"\x80\x00" + b"\x00" * 18)[0])
        self.assertFalse(validate_atlus_name(b"\x00garbage")[0])
        self.assertFalse(validate_atlus_name(b" " * 20)[0])
        self.assertTrue(validate_atlus_name(b"\x00" * 24, allow_empty=True)[0])
        # Exact field fill without NUL terminator is accepted.
        ok, text = validate_atlus_name(encode_atlus_name("ABCDEFGHIJ"))
        self.assertTrue(ok)
        self.assertEqual(text, "ABCDEFGHIJ")
        # Special glyph round trip.
        ok, text = validate_atlus_name(encode_atlus_name("A★B").ljust(20, b"\x00"))
        self.assertTrue(ok)
        self.assertEqual(text, "A★B")

    def test_auto_find_bitflag_base_heuristic(self) -> None:
        expected_flags_base = self.base + FIXTURE_SAVE_DATA_OFFSET + SAVE_DATA_FLAGS_OFFSET
        expected_save_base = self.base + FIXTURE_SAVE_DATA_OFFSET
        self.assertEqual(expected_flags_base, self.base + FIXTURE_FLAGS_BASE_OFFSET)

        state = P5RTrainerState(self.mem)
        self.assertIsNone(state.bitflag_array_base)
        result = state.auto_find_bitflag_base()

        self.assertTrue(result.found, result.message)
        self.assertEqual(result.source, "heuristic")
        self.assertEqual(result.bitflag_base, expected_flags_base)
        self.assertEqual(result.save_data_base, expected_save_base)
        self.assertEqual(state.bitflag_array_base, expected_flags_base)
        self.assertGreater(result.score, 60)
        self.assertTrue(result.evidence)

        cand = result.candidate
        assert cand is not None
        self.assertEqual(cand.first_name, "Ren")
        self.assertEqual(cand.last_name, "Amamiya")
        self.assertEqual(cand.full_name, "Ren Amamiya")
        self.assertEqual(cand.group_name, "Phantom")
        self.assertEqual(cand.money, 45000)
        self.assertEqual(cand.day, 74)
        self.assertEqual(cand.time_index, 4)
        self.assertEqual(cand.difficulty_name, "NORMAL")
        self.assertEqual(cand.security, 35)
        self.assertEqual(cand.playtime, 43200)
        self.assertEqual(cand.bitflag_base, expected_flags_base)

        # The bound base validates against the live SaveData.
        valid = state.require_valid_save_data()
        self.assertEqual(valid.save_data_base, expected_save_base)
        # Already-set fixture flags are visible through the found base.
        self.assertTrue(state.read_bitflag(1168))
        self.assertTrue(state.read_bitflag(1184))
        self.assertFalse(state.read_bitflag(6344))

    def test_complete_palace_and_snapshot_restore(self) -> None:
        state = P5RTrainerState(self.mem)
        state.auto_find_bitflag_base()
        save_base = self.base + FIXTURE_SAVE_DATA_OFFSET
        money_addr = save_base
        self.assertEqual(int(self.mem.read_value(money_addr, "int32")), 45000)

        self.assertEqual(len(get_palace_bundles()), 9)
        self.assertEqual(get_palace_bundle(0).confidence, "verified")

        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "quicksaves"

            # Binding a bogus base must be rejected before any write/snapshot.
            good_base = state.bitflag_array_base
            state.bitflag_array_base = self.base + 0x100
            with self.assertRaises(SaveDataValidationError):
                state.quicksave(directory=snapdir)
            with self.assertRaises(SaveDataValidationError):
                state.complete_palace(0, snapshot_dir=snapdir)
            state.bitflag_array_base = good_base
            self.assertFalse(snapdir.exists())

            # Auto-complete Kamoshida -> writes bundle flags + automatic backup.
            result = state.complete_palace(0, snapshot_dir=snapdir)
            self.assertEqual(result.palace_index, 0)
            self.assertEqual(result.confidence, "verified")
            self.assertTrue(state.read_bitflag(6344))
            self.assertTrue(state.read_bitflag(113))
            # Flags outside the bundle are untouched.
            self.assertFalse(state.read_bitflag(114))
            self.assertTrue(state.read_bitflag(1168))
            changed_ids = {c.bit_id: c for c in result.changes}
            self.assertTrue(changed_ids[6344].after)
            self.assertFalse(changed_ids[6344].before)
            self.assertTrue(result.backup_bin_path.is_file())
            self.assertTrue(result.backup_meta_path.is_file())
            self.assertEqual(result.backup_bin_path.stat().st_size, SNAPSHOT_BLOB_SIZE)

            snaps = state.list_quicksaves(snapdir)
            self.assertEqual(len(snaps), 1)
            self.assertEqual(snaps[0].label, "pre-palace-1")
            self.assertEqual(snaps[0].summary.get("money"), 45000)
            self.assertEqual(snaps[0].summary.get("first_name"), "Ren")

            # Manual quicksave after changing money, then mutate flags + money.
            self.mem.write_value(money_addr, 123456, "int32")
            snap = state.quicksave(label="my-checkpoint", directory=snapdir)
            self.assertEqual(snap.summary.get("money"), 123456)
            self.mem.write_value(money_addr, 1, "int32")
            state.write_bitflag(8344, True)
            self.assertTrue(state.read_bitflag(8344))

            restore = state.restore_quicksave(snap.bin_path)
            self.assertTrue(restore.verified)
            self.assertEqual(restore.bytes_written, SNAPSHOT_BLOB_SIZE)
            self.assertGreater(restore.changed_bytes, 0)
            self.assertEqual(int(self.mem.read_value(money_addr, "int32")), 123456)
            self.assertFalse(state.read_bitflag(8344))
            self.assertTrue(state.read_bitflag(6344))  # snapshot was after Kamoshida completion
            self.assertTrue(restore.backup_bin_path.is_file())
            # Pre-restore backup captured the mutated state (money = 1, flag 8344 on).
            pre_meta = __import__("json").loads(restore.backup_meta_path.read_text(encoding="utf-8"))
            self.assertEqual(pre_meta["label"], "pre-restore")
            self.assertEqual(pre_meta["summary"]["money"], 1)
            self.assertEqual(len(state.list_quicksaves(snapdir)), 3)

            # Restoring the pre-palace auto backup rolls Kamoshida flags back to OFF.
            rollback = state.restore_quicksave(result.backup_bin_path)
            self.assertFalse(state.read_bitflag(6344))
            self.assertFalse(state.read_bitflag(113))
            self.assertEqual(int(self.mem.read_value(money_addr, "int32")), 45000)
            self.assertTrue(rollback.verified)

            # Corrupt snapshot file must be refused via sha256 check.
            corrupt = snapdir / "corrupt.bin"
            corrupt.write_bytes(b"\x00" * SAVE_DATA_SNAPSHOT_SIZE)
            corrupt.with_suffix(".json").write_text(
                __import__("json").dumps(
                    {"file": "corrupt.bin", "sha256": "0" * 64, "save_data_base": "0x1", "bitflag_array_base": "0x5"}
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                state.restore_quicksave(corrupt)

    def test_savedata_field_autobind_uint16_and_scoped_diff(self) -> None:
        state = P5RTrainerState(self.mem)
        res = state.auto_find_bitflag_base()
        self.assertTrue(res.found, res.message)
        save_base = self.base + FIXTURE_SAVE_DATA_OFFSET

        self.assertEqual(state.yen.address, save_base)
        self.assertEqual(state.yen.value_type, "int32")
        self.assertEqual(int(state.read_slot(state.yen)), 45000)
        for key, off in SAVE_DATA_SOCIAL_STAT_OFFSETS.items():
            slot = state.social_stats[key]
            self.assertEqual(slot.address, save_base + off)
            self.assertEqual(slot.value_type, "uint16")
        self.assertEqual(state.palace_security.address, save_base + SAVE_DATA_SECURITY_OFFSET)
        self.assertEqual(state.palace_security.value_type, "uint8")

        # Writing one 2-byte social stat must not clobber its neighbor.
        state.write_social_stat("charm", 106)
        self.assertEqual(state.write_social_stat("knowledge", 191), 191)
        self.assertEqual(int(state.read_slot(state.social_stats["knowledge"])), 191)
        self.assertEqual(int(state.read_slot(state.social_stats["charm"])), 106)
        self.assertEqual(
            self.mem.read_bytes(save_base + SAVE_DATA_SOCIAL_STAT_OFFSETS["knowledge"], 2),
            b"\xBF\x00",
        )

        # SaveData-scoped diff snapshot (~84 KB) catches uint16 social increases.
        snap = state.capture_diff_snapshot()
        self.assertEqual(list(snap.keys()), [save_base])
        self.assertEqual(len(snap[save_base]), SAVE_DATA_SNAPSHOT_SIZE)
        self.assertEqual(state.write_social_stat("knowledge", 192), 192)
        increased = self.mem.diff_snapshot(snap, "increased", "uint16")
        self.assertIn(
            (save_base + SAVE_DATA_SOCIAL_STAT_OFFSETS["knowledge"], 192), increased
        )
        # Capping still applies at the verified Rank 5 max.
        self.assertEqual(state.write_social_stat("knowledge", 9999), 192)

    def test_gamepass_static_auto_find_order(self) -> None:
        self.assertEqual(KNOWN_STATIC_SAVE_DATA_RVAS[0][1], GAMEPASS_STATIC_SAVE_DATA_RVA)
        save_addr = self.base + FIXTURE_SAVE_DATA_OFFSET
        fake_main_base = save_addr - GAMEPASS_STATIC_SAVE_DATA_RVA
        # The fixture's SaveData must sit at fake_main_base + the real Game Pass RVA.
        self.assertEqual(fake_main_base + GAMEPASS_STATIC_SAVE_DATA_RVA, save_addr)
        real_read = self.mem.read_bytes
        seen_static = []

        def fake_read(address: int, size: int) -> bytes:
            if address == fake_main_base + GAMEPASS_STATIC_SAVE_DATA_RVA:
                seen_static.append("gamepass")
                return real_read(save_addr, size)
            if address == fake_main_base + STEAM_STATIC_SAVE_DATA_RVA:
                seen_static.append("steam")
                raise MemoryEngineError("Steam static address is unmapped on this fake Game Pass build")
            return real_read(address, size)

        state = P5RTrainerState(self.mem)
        with mock.patch.object(self.mem, "read_bytes", side_effect=fake_read):
            self.mem.modules = [
                ModuleInfo(name="P5R.exe", base_address=fake_main_base, size=0x179B3000, path="P5R.exe")
            ]
            res = state.auto_find_bitflag_base()

        self.assertTrue(res.found, res.message)
        self.assertEqual(res.source, "static")
        self.assertEqual(res.save_data_base, save_addr)
        self.assertEqual(res.bitflag_base, save_addr + SAVE_DATA_FLAGS_OFFSET)
        self.assertEqual(state.bitflag_array_base, save_addr + SAVE_DATA_FLAGS_OFFSET)
        self.assertEqual(seen_static, ["gamepass"])
        self.assertIn("Game Pass", res.message)
        self.assertIn("1ECD4DC", res.message)

    def test_auto_find_chunked_heuristic_crosses_chunks(self) -> None:
        state = P5RTrainerState(self.mem)
        # Tiny chunks force name anchors/validation fields across chunk boundaries.
        res = state.auto_find_bitflag_base(chunk_size=1024)
        self.assertTrue(res.found, res.message)
        self.assertEqual(res.source, "heuristic")
        self.assertEqual(res.save_data_base, self.base + FIXTURE_SAVE_DATA_OFFSET)
        self.assertEqual(res.bitflag_base, self.base + FIXTURE_SAVE_DATA_OFFSET + SAVE_DATA_FLAGS_OFFSET)
        self.assertGreater(res.bytes_scanned, 0)

    def test_chunked_exact_scan_and_batched_filters(self) -> None:
        yen_addr = self.base + 0x100
        knowledge_addr = self.base + 0x110
        float_addr = self.base + 0x140
        self.mem.write_value(float_addr, 4321.25, "float")

        hits = self.mem.scan_exact(45000, "int32", chunk_size=64)
        self.assertIn(yen_addr, hits)
        batch = self.mem.read_values_batch(
            [yen_addr, knowledge_addr, float_addr, 0], "int32"
        )
        self.assertEqual(batch[yen_addr], 45000)
        self.assertEqual(batch[knowledge_addr], 20)
        self.assertNotIn(0, batch)
        self.assertEqual(
            self.mem.filter_addresses([yen_addr, knowledge_addr], 45000, "int32"),
            [yen_addr],
        )

        float_hits = self.mem.scan_exact(
            4321.25, "float", chunk_size=128, include_image=False
        )
        self.assertIn(float_addr, float_hits)
        self.assertEqual(
            self.mem.filter_addresses([float_addr, yen_addr], 4321.25, "float"),
            [float_addr],
        )

        # Diff filter also uses batched reads and still respects increased/unchanged.
        changed = self.mem.filter_candidates_by_diff(
            [(yen_addr, 44000), (knowledge_addr, 20)], "increased", "int32"
        )
        self.assertEqual(changed, [(yen_addr, 45000)])
        unchanged = self.mem.filter_candidates_by_diff(
            [(yen_addr, 45000), (knowledge_addr, 19)], "unchanged", "int32"
        )
        self.assertEqual(unchanged, [(yen_addr, 45000)])

    def test_add_all_party_members(self) -> None:
        state = P5RTrainerState(self.mem)
        state.auto_find_bitflag_base()
        save_base = self.base + FIXTURE_SAVE_DATA_OFFSET

        before = state.party_member_states()
        self.assertEqual(len(before), 9)
        for spec, in_mask, available, full, _chat in before:
            self.assertFalse(in_mask, spec.name)
            self.assertFalse(available, spec.name)
            self.assertFalse(full, spec.name)

        # Verify unrelated bits in the second mask byte are preserved.
        self.mem.write_value(save_base + SAVE_DATA_PARTY_MASK_OFFSET + 1, 0xA0, "uint8")
        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "quicksaves"
            res = state.add_all_party_members(include_group_chat=True, snapshot_dir=snapdir)
            self.assertEqual(res.mask_before, 0)
            self.assertEqual(res.mask_after, SAVE_DATA_PARTY_MASK_ALL)
            self.assertEqual(res.unlocked_members, tuple(s.name for s in PARTY_MEMBER_SPECS))
            # 9 availability + 9 full-member + 8 group-chat flags.
            self.assertEqual(len(res.flag_changes), 26)
            self.assertTrue(res.backup_bin_path.is_file())
            self.assertTrue(res.backup_meta_path.is_file())
            self.assertEqual(res.backup_bin_path.stat().st_size, SNAPSHOT_BLOB_SIZE)

            raw_mask = self.mem.read_bytes(
                save_base + SAVE_DATA_PARTY_MASK_OFFSET, 2
            )
            self.assertEqual(raw_mask, bytes((0xFF, 0xA1)))
            after = state.party_member_states()
            for spec, in_mask, available, full, chat in after:
                self.assertTrue(in_mask, spec.name)
                self.assertTrue(available, spec.name)
                self.assertTrue(full, spec.name)
                if spec.group_chat_flag is not None:
                    self.assertTrue(chat, spec.name)
                else:
                    self.assertIsNone(chat, spec.name)
            self.assertTrue(state.require_valid_save_data())
            # Unrelated palace flag untouched; fixture flags still visible.
            self.assertFalse(state.read_bitflag(6344))
            self.assertTrue(state.read_bitflag(1184))
            self.assertEqual(len(state.list_quicksaves(snapdir)), 1)

    # ------------------------------------------------------------------
    # Give Level 99 (Stats / Personas live block) + v2 quicksave coverage
    # ------------------------------------------------------------------
    def _stats_root(self) -> int:
        return self.base + FIXTURE_SAVE_DATA_OFFSET + STATS_PERSONAS_REL_OFFSET

    def _group_addr(self, slot: int | None) -> int:
        if slot is None:
            return self._stats_root()
        return self._stats_root() + TEAMMATE_GROUP_BASE_OFFSET + TEAMMATE_GROUP_STRIDE * slot

    def _set_group_level_exp(self, slot: int | None, level: int, exp: int) -> None:
        addr = self._group_addr(slot)
        self.mem.write_value(addr + CHARACTER_LEVEL_OFFSET, level, "uint8")
        self.mem.write_value(addr + CHARACTER_EXP_OFFSET, exp, "uint32")

    def test_give_level_99_joined_party_raise_only_and_backup(self) -> None:
        state = P5RTrainerState(self.mem)
        state.auto_find_bitflag_base()
        save_base = self.base + FIXTURE_SAVE_DATA_OFFSET
        stats_root = self._stats_root()
        self.assertEqual(stats_root, save_base + STATS_PERSONAS_REL_OFFSET)
        self.assertEqual(LEVEL_CAP, 99)
        self.assertEqual(LEVEL_99_EXP, 1_358_428)
        self.assertEqual(STATS_PERSONAS_REGION_SIZE, 0x1A70)
        self.assertEqual(CHARACTER_LEVEL_OFFSET, 0x2)
        self.assertEqual(CHARACTER_EXP_OFFSET, 0x6)
        self.assertEqual(TEAMMATE_GROUP_BASE_OFFSET, 0x2D0)
        self.assertEqual(TEAMMATE_GROUP_STRIDE, 0x2A0)
        self.assertEqual(self._group_addr(0) - stats_root, 0x2D0)
        self.assertEqual(self._group_addr(1) - self._group_addr(0), 0x2A0)
        self.assertEqual(SNAPSHOT_BLOB_SIZE, STATS_PERSONAS_REGION_SIZE + SAVE_DATA_SNAPSHOT_SIZE)

        # Fixture matches the live layout read-only inspection: Joker + 9 teammates.
        before_states = state.character_level_states()
        self.assertEqual(len(before_states), 10)
        self.assertEqual(
            (before_states[0].key, before_states[0].slot, before_states[0].level, before_states[0].exp),
            ("joker", None, 31, 43453),
        )
        self.assertEqual(before_states[0].persona_id, 0)
        self.assertTrue(before_states[0].in_party and before_states[0].initialized)
        for st in before_states[1:]:
            self.assertTrue(st.initialized, st.name)
            self.assertFalse(st.in_party, st.name)

        # Party mask: Skull (0), Panther (2), Noir (5), Violet (8); high byte bits kept.
        self.mem.write_bytes(save_base + SAVE_DATA_PARTY_MASK_OFFSET, bytes((0x25, 0xA1)))

        # Edge cases:
        #  - Skull is already Lv99 with EXP above the threshold -> untouched.
        #  - Panther has EXP above Lv99 threshold at Lv31 -> level raised, high EXP kept.
        #  - Noir is already Lv99 but EXP below the threshold -> only EXP topped up.
        #  - Violet is a normal live-like Lv43 -> both raised.
        self._set_group_level_exp(0, 99, 1_500_000)
        self._set_group_level_exp(2, 31, 1_400_000)
        self._set_group_level_exp(5, 99, 900_000)
        self.mem.write_value(self._group_addr(8) + 2, 43, "uint8")
        self.mem.write_value(self._group_addr(8) + 6, 111_319, "uint32")

        region_before = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
        group_raw_before = {
            slot: self.mem.read_bytes(self._group_addr(slot), 0x20)
            for slot in range(9)
        }
        joker_raw_before = self.mem.read_bytes(self._group_addr(None), 0x20)
        save_before = self.mem.read_bytes(save_base, SAVE_DATA_SNAPSHOT_SIZE)

        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "quicksaves"
            res = state.give_level_99(snapshot_dir=snapdir)
            self.assertTrue(res.wrote)
            self.assertEqual(res.party_mask, 0x125)
            self.assertEqual(res.save_data_base, save_base)
            self.assertEqual(res.stats_personas_base, stats_root)
            self.assertIsNotNone(res.backup_bin_path)
            self.assertIsNotNone(res.backup_meta_path)
            assert res.backup_bin_path is not None and res.backup_meta_path is not None
            self.assertEqual(res.backup_bin_path.stat().st_size, SNAPSHOT_BLOB_SIZE)
            meta = json.loads(res.backup_meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], 2)
            self.assertEqual(meta["label"], "pre-level-99")
            self.assertEqual(meta["stats_personas_base"], f"0x{stats_root:X}")
            self.assertEqual(meta["stats_personas_rel_offset"], "-0x34B6")
            self.assertEqual(meta["stats_personas_size"], STATS_PERSONAS_REGION_SIZE)
            self.assertEqual(meta["size"], SNAPSHOT_BLOB_SIZE)
            backup_blob = res.backup_bin_path.read_bytes()
            self.assertEqual(backup_blob[:STATS_PERSONAS_REGION_SIZE], region_before)
            self.assertEqual(backup_blob[STATS_PERSONAS_REGION_SIZE:], save_before)

            edits = {e.key: e for e in res.edits}
            self.assertEqual(set(edits), {"joker", "skull", "panther", "noir", "violet"})
            self.assertEqual(
                (edits["joker"].level_before, edits["joker"].exp_before,
                 edits["joker"].level_after, edits["joker"].exp_after, edits["joker"].changed),
                (31, 43_453, 99, LEVEL_99_EXP, True),
            )
            self.assertEqual(
                (edits["skull"].level_before, edits["skull"].exp_before,
                 edits["skull"].level_after, edits["skull"].exp_after, edits["skull"].changed),
                (99, 1_500_000, 99, 1_500_000, False),
            )
            self.assertEqual(
                (edits["panther"].level_before, edits["panther"].exp_before,
                 edits["panther"].level_after, edits["panther"].exp_after, edits["panther"].changed),
                (31, 1_400_000, 99, 1_400_000, True),
            )
            self.assertEqual(
                (edits["noir"].level_before, edits["noir"].exp_before,
                 edits["noir"].level_after, edits["noir"].exp_after, edits["noir"].changed),
                (99, 900_000, 99, LEVEL_99_EXP, True),
            )
            self.assertEqual(
                (edits["violet"].level_before, edits["violet"].exp_before,
                 edits["violet"].level_after, edits["violet"].exp_after, edits["violet"].changed),
                (43, 111_319, 99, LEVEL_99_EXP, True),
            )
            skipped_names = {name for name, _reason in res.skipped}
            self.assertEqual(
                skipped_names,
                {PARTY_MEMBER_SPECS[i].name for i in (1, 3, 4, 6, 7)},
            )
            for _name, reason in res.skipped:
                self.assertIn("not joined", reason)

            # Readback through the public helper.
            after_states = {st.key: st for st in state.character_level_states()}
            self.assertEqual((after_states["joker"].level, after_states["joker"].exp), (99, LEVEL_99_EXP))
            self.assertEqual((after_states["skull"].level, after_states["skull"].exp), (99, 1_500_000))
            self.assertEqual((after_states["panther"].level, after_states["panther"].exp), (99, 1_400_000))
            self.assertEqual((after_states["noir"].level, after_states["noir"].exp), (99, LEVEL_99_EXP))
            self.assertEqual((after_states["violet"].level, after_states["violet"].exp), (99, LEVEL_99_EXP))
            # Unjoined members were not touched.
            for slot, spec in enumerate(PARTY_MEMBER_SPECS):
                if slot not in (0, 2, 5, 8):
                    st = after_states[spec.codename.lower()]
                    self.assertEqual(
                        (st.level, st.exp),
                        (before_states[slot + 1].level, before_states[slot + 1].exp),
                        spec.name,
                    )

            # Only bytes inside targeted groups' +2..+9 window changed; persona id,
            # trait, padding, skills/stats and neighbouring bytes stay intact.
            region_after = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
            changed_positions = {
                i for i, (a, b) in enumerate(zip(region_before, region_after)) if a != b
            }
            allowed = set()
            for slot in (None, 0, 2, 5, 8):
                off = 0 if slot is None else TEAMMATE_GROUP_BASE_OFFSET + TEAMMATE_GROUP_STRIDE * slot
                allowed.update(range(off + CHARACTER_LEVEL_OFFSET, off + CHARACTER_LEVEL_OFFSET + 8))
            self.assertTrue(changed_positions)
            self.assertTrue(changed_positions <= allowed, changed_positions - allowed)
            for slot in range(9):
                raw_after = self.mem.read_bytes(self._group_addr(slot), 0x20)
                raw_before = group_raw_before[slot]
                self.assertEqual(raw_after[0:2], raw_before[0:2])  # persona id
                self.assertEqual(raw_after[3:6], raw_before[3:6])  # padding + trait
                self.assertEqual(raw_after[0xA:], raw_before[0xA:])  # skills/stats/etc.
            joker_raw_after = self.mem.read_bytes(self._group_addr(None), 0x20)
            self.assertEqual(joker_raw_after[0:2], b"\x00\x00")
            self.assertEqual(joker_raw_after[3:6], joker_raw_before[3:6])
            self.assertEqual(joker_raw_after[0xA:], joker_raw_before[0xA:])
            # SaveData untouched by the level edit.
            self.assertEqual(self.mem.read_bytes(save_base, SAVE_DATA_SNAPSHOT_SIZE), save_before)

            # Restoring the auto pre-edit quicksave rolls levels/EXP back too.
            self.mem.write_value(save_base, 1234, "int32")
            restore = state.restore_quicksave(res.backup_bin_path)
            self.assertTrue(restore.verified)
            self.assertEqual(restore.bytes_written, SNAPSHOT_BLOB_SIZE)
            self.assertEqual(self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE), region_before)
            self.assertEqual(int(self.mem.read_value(save_base, "int32")), 45000)

    def test_give_level_99_skips_blank_joined_and_noop(self) -> None:
        state = P5RTrainerState(self.mem)
        state.auto_find_bitflag_base()
        save_base = self.base + FIXTURE_SAVE_DATA_OFFSET
        stats_root = self._stats_root()

        # Joker already maxed; Skull (not joined) is also maxed; Mona (mask bit ON)
        # has a blank/uninitialized group and must be skipped without writing.
        self._set_group_level_exp(None, 99, LEVEL_99_EXP)
        self._set_group_level_exp(0, 99, 1_500_000)
        self.mem.write_bytes(self._group_addr(1), b"\x00" * 0x20)
        self.mem.write_bytes(save_base + SAVE_DATA_PARTY_MASK_OFFSET, bytes((0b00000010, 0x00)))

        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "quicksaves"
            res = state.give_level_99(snapshot_dir=snapdir)
            self.assertFalse(res.wrote)
            self.assertIsNone(res.backup_bin_path)
            self.assertIsNone(res.backup_meta_path)
            self.assertFalse(snapdir.exists())
            edits = {e.key: e for e in res.edits}
            self.assertEqual(set(edits), {"joker"})
            self.assertFalse(edits["joker"].changed)
            skipped = dict(res.skipped)
            self.assertIn("not joined", skipped[PARTY_MEMBER_SPECS[0].name])
            self.assertIn("uninitialized", skipped[PARTY_MEMBER_SPECS[1].name])
            self.assertEqual(
                self.mem.read_bytes(self._group_addr(1), 0x20), b"\x00" * 0x20
            )

        # Stats/Personas layout sanity check: bogus Joker level refuses before any backup/write.
        self._set_group_level_exp(None, 0, 0)
        self.mem.write_bytes(save_base + SAVE_DATA_PARTY_MASK_OFFSET, bytes((0b00000100, 0x00)))
        ann_before = self.mem.read_bytes(self._group_addr(2), 0x20)
        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "quicksaves"
            with self.assertRaises(MemoryEngineError):
                state.give_level_99(snapshot_dir=snapdir)
            self.assertFalse(snapdir.exists())
            self.assertEqual(self.mem.read_bytes(self._group_addr(2), 0x20), ann_before)

        # Empty party mask: only Joker is edited; no teammate groups are written.
        self._set_group_level_exp(None, 31, 43_453)
        self.mem.write_bytes(save_base + SAVE_DATA_PARTY_MASK_OFFSET, bytes((0, 0)))
        region_before = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "quicksaves"
            res = state.give_level_99(snapshot_dir=snapdir)
            self.assertTrue(res.wrote)
            self.assertEqual([e.key for e in res.edits], ["joker"])
            self.assertEqual(len(res.skipped), 9)
            self.assertTrue(all("not joined" in reason for _n, reason in res.skipped))
            region_after = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
            # Only Joker's group +2..+9 window differs from the pre-edit region.
            changed_positions = {
                i for i, (a, b) in enumerate(zip(region_before, region_after)) if a != b
            }
            self.assertTrue(changed_positions)
            self.assertTrue(
                changed_positions <= set(range(CHARACTER_LEVEL_OFFSET, CHARACTER_LEVEL_OFFSET + 8))
            )
            # Every teammate group is byte-identical (no unsafe edits before members join).
            self.assertEqual(
                region_after[TEAMMATE_GROUP_BASE_OFFSET:],
                region_before[TEAMMATE_GROUP_BASE_OFFSET:],
            )

    def test_quicksave_v2_restores_stats_personas_and_legacy_v1(self) -> None:
        state = P5RTrainerState(self.mem)
        state.auto_find_bitflag_base()
        save_base = self.base + FIXTURE_SAVE_DATA_OFFSET
        stats_root = self._stats_root()

        with tempfile.TemporaryDirectory() as tmp:
            snapdir = Path(tmp) / "snaps"
            snap = state.quicksave(label="v2-check", directory=snapdir)
            stats_before = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
            save_before = self.mem.read_bytes(save_base, SAVE_DATA_SNAPSHOT_SIZE)
            self.assertEqual(snap.size, SNAPSHOT_BLOB_SIZE)
            blob = snap.bin_path.read_bytes()
            self.assertEqual(len(blob), SNAPSHOT_BLOB_SIZE)
            self.assertEqual(blob[:STATS_PERSONAS_REGION_SIZE], stats_before)
            self.assertEqual(blob[STATS_PERSONAS_REGION_SIZE:], save_before)
            meta = json.loads(snap.meta_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], 2)
            self.assertEqual(meta["size"], SNAPSHOT_BLOB_SIZE)
            self.assertEqual(meta["stats_personas_size"], STATS_PERSONAS_REGION_SIZE)
            self.assertEqual(meta["summary"]["money"], 45000)

            # Mutate both the SaveData block and the Stats/Personas region.
            self.mem.write_value(save_base, 777, "int32")
            self.mem.write_value(stats_root + CHARACTER_LEVEL_OFFSET, 55, "uint8")
            self.mem.write_value(
                self._group_addr(0) + CHARACTER_EXP_OFFSET, 1234, "uint32"
            )
            stats_mutated = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
            res = state.restore_quicksave(snap.bin_path)
            self.assertTrue(res.verified)
            self.assertEqual(res.bytes_written, SNAPSHOT_BLOB_SIZE)
            self.assertGreaterEqual(res.changed_bytes, 3)
            self.assertEqual(self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE), stats_before)
            self.assertEqual(int(self.mem.read_value(save_base, "int32")), 45000)
            pre_meta = json.loads(res.backup_meta_path.read_text(encoding="utf-8"))
            self.assertEqual(pre_meta["version"], 2)
            self.assertEqual(pre_meta["label"], "pre-restore")
            pre_blob = res.backup_bin_path.read_bytes()
            self.assertEqual(len(pre_blob), SNAPSHOT_BLOB_SIZE)
            self.assertEqual(pre_blob[:STATS_PERSONAS_REGION_SIZE], stats_mutated)
            self.assertEqual(
                pre_blob[STATS_PERSONAS_REGION_SIZE:STATS_PERSONAS_REGION_SIZE + 4], struct.pack("<i", 777)
            )

            # Legacy v1 SaveData-only snapshot (like the file already in p5r_quicksaves)
            # must still restore SaveData while leaving Stats/Personas untouched.
            legacy_bin = snapdir / "legacy_v1.bin"
            legacy_meta_path = legacy_bin.with_suffix(".json")
            legacy_bin.write_bytes(save_before)
            legacy_meta_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "created_at": "2026-12-19T19:47:40+00:00",
                        "label": "legacy-v1",
                        "file": legacy_bin.name,
                        "size": len(save_before),
                        "sha256": hashlib.sha256(save_before).hexdigest(),
                        "save_data_base": f"0x{save_base:X}",
                        "bitflag_array_base": f"0x{save_base + SAVE_DATA_FLAGS_OFFSET:X}",
                        "summary": {"money": 45000},
                    }
                ),
                encoding="utf-8",
            )
            self.mem.write_value(save_base, 888, "int32")
            self.mem.write_value(stats_root + CHARACTER_LEVEL_OFFSET, 44, "uint8")
            stats_mutated2 = self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE)
            legacy_res = state.restore_quicksave(legacy_bin)
            self.assertTrue(legacy_res.verified)
            self.assertEqual(legacy_res.bytes_written, SAVE_DATA_SNAPSHOT_SIZE)
            self.assertEqual(int(self.mem.read_value(save_base, "int32")), 45000)
            self.assertEqual(
                self.mem.read_bytes(stats_root, STATS_PERSONAS_REGION_SIZE), stats_mutated2
            )
            self.assertEqual(int(self.mem.read_value(stats_root + CHARACTER_LEVEL_OFFSET, "uint8")), 44)
            pre2_meta = json.loads(legacy_res.backup_meta_path.read_text(encoding="utf-8"))
            self.assertEqual(pre2_meta["version"], 2)
            pre2_blob = legacy_res.backup_bin_path.read_bytes()
            self.assertEqual(len(pre2_blob), SNAPSHOT_BLOB_SIZE)
            self.assertEqual(pre2_blob[:STATS_PERSONAS_REGION_SIZE], stats_mutated2)
            self.assertEqual(
                struct.unpack_from("<i", pre2_blob, STATS_PERSONAS_REGION_SIZE)[0], 888
            )

            # A wrong-sized snapshot file with a valid checksum is refused.
            bogus_bin = snapdir / "bogus.bin"
            bogus_data = b"\x00" * 123
            bogus_bin.write_bytes(bogus_data)
            bogus_bin.with_suffix(".json").write_text(
                json.dumps(
                    {
                        "file": bogus_bin.name,
                        "sha256": hashlib.sha256(bogus_data).hexdigest(),
                        "save_data_base": f"0x{save_base:X}",
                        "bitflag_array_base": f"0x{save_base + SAVE_DATA_FLAGS_OFFSET:X}",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                state.restore_quicksave(bogus_bin)

    def test_admin_elevation_helpers(self) -> None:
        import p5r_mod_menu as ui

        calls = []

        def relaunch(argv):
            calls.append(("relaunch", argv))
            return True

        self.assertTrue(
            ui.ensure_admin(
                ["--x"],
                is_admin_fn=lambda: True,
                relaunch_fn=relaunch,
                notify_fn=lambda msg: calls.append(("notify", msg)),
            )
        )
        self.assertEqual(calls, [])

        self.assertFalse(
            ui.ensure_admin(
                ["--x"],
                is_admin_fn=lambda: False,
                relaunch_fn=relaunch,
                notify_fn=lambda msg: calls.append(("notify", msg)),
            )
        )
        self.assertEqual(calls, [("relaunch", ["--x"])])

        calls.clear()
        self.assertFalse(
            ui.ensure_admin(
                [],
                is_admin_fn=lambda: False,
                relaunch_fn=lambda argv: False,
                notify_fn=lambda msg: calls.append(("notify", msg)),
            )
        )
        self.assertEqual(calls[0][0], "notify")
        self.assertIn("Administrator", calls[0][1])

        captured = {}
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "p5r mod menu.py"

            def fake_runas(exe: str, params: str, cwd: str) -> bool:
                captured.update(exe=exe, params=params, cwd=cwd)
                return True

            with mock.patch.object(ui, "_shell_execute_runas", side_effect=fake_runas):
                with mock.patch.object(ui.sys, "executable", r"C:\Python311\python.exe"):
                    self.assertTrue(ui.relaunch_as_admin(argv=["--flag"], script_path=script))
        self.assertEqual(captured["exe"], r"C:\Python311\python.exe")
        self.assertIn("p5r mod menu.py", captured["params"])
        self.assertIn("--flag", captured["params"])

    def test_gui_smoke(self) -> None:
        import p5r_mod_menu

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "p5r_ui_settings.json"
            with mock.patch.object(p5r_mod_menu, "UI_SETTINGS_PATH", settings_path):
                root = tk.Tk()
                root.withdraw()
                try:
                    app = p5r_mod_menu.P5RModMenuApp(root)
                    root.update_idletasks()
                    # New auto-palace / quicksave widgets exist.
                    self.assertTrue(hasattr(app, "auto_palace_box"))
                    self.assertTrue(hasattr(app, "quicksave_listbox"))
                    self.assertTrue(hasattr(app, "party_listbox"))
                    self.assertTrue(app.party_chat_var.get())
                    self.assertEqual(len(app.auto_palace_box["values"]), 9)

                    # Dedicated Level 99 tab with a prominent button and level list.
                    self.assertTrue(hasattr(app, "level_listbox"))
                    self.assertTrue(hasattr(app, "level_info_var"))
                    self.assertEqual(app.notebook.tab(app.level_tab, "text"), "Give Level 99")

                    def find_button(widget: tk.Widget, label: str):
                        for child in widget.winfo_children():
                            if isinstance(child, tk.Button) and child.cget("text") == label:
                                return child
                            found = find_button(child, label)
                            if found is not None:
                                return found
                        return None

                    self.assertIsNotNone(find_button(app.level_tab, "GIVE LEVEL 99"))
                    sample = CharacterLevelState(
                        key="violet",
                        name="Kasumi/Sumire Yoshizawa",
                        slot=8,
                        group_address=0x1000,
                        persona_id=0x00F0,
                        level=43,
                        exp=111_319,
                        in_party=True,
                        initialized=True,
                    )
                    line = app._format_level_state_line(sample)
                    self.assertIn("Slot 9", line)
                    self.assertIn("Lv  43", line)
                    self.assertIn("EXP below Lv99 by", line)
                    self.assertIn("joined", line)
                    result_lines = app._format_level_result_lines(
                        Level99Result(
                            edits=(
                                CharacterLevelEdit(
                                    key="violet",
                                    name="Kasumi/Sumire Yoshizawa",
                                    slot=8,
                                    group_address=0x1000,
                                    level_before=43,
                                    exp_before=111_319,
                                    level_after=99,
                                    exp_after=LEVEL_99_EXP,
                                    changed=True,
                                ),
                            ),
                            skipped=(("Morgana", "not joined (party mask bit off)"),),
                            backup_bin_path=None,
                            backup_meta_path=None,
                            save_data_base=0x2000,
                            stats_personas_base=0x1000,
                            party_mask=0x101,
                            wrote=True,
                        )
                    )
                    self.assertIn("CHANGED", result_lines[0])
                    self.assertIn("skipped: not joined", result_lines[1])
                    app.auto_palace_box.current(0)
                    app._update_palace_bundle_info()

                    # Window transparency + always-on-top controls apply and persist.
                    self.assertAlmostEqual(
                        float(root.attributes("-alpha")), 0.94, places=2
                    )
                    app.topmost_var.set(True)
                    app._on_topmost_toggle()
                    self.assertTrue(bool(root.attributes("-topmost")))
                    app.opacity_var.set(80)
                    app._apply_opacity(80)
                    self.assertEqual(app.opacity_label_var.get(), "80%")
                    self.assertAlmostEqual(
                        float(root.attributes("-alpha")), 0.80, places=2
                    )
                    app._on_close()

                    saved = load_window_settings(settings_path)
                    self.assertTrue(saved.topmost)
                    self.assertEqual(saved.opacity, 80.0)
                finally:
                    try:
                        root.destroy()
                    except tk.TclError:
                        pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
