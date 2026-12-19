"""Persona 5 Royal External Mod Menu (Phantom Thieves Theme, Win32 Memory Engine)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable, Dict, List, Optional, Tuple

from memory_engine import (
    MemoryEngineError,
    ProcessInfo,
    ProcessMemory,
    is_key_just_pressed,
    list_processes,
)
from p5r_features import (
    LEVEL_99_EXP,
    LEVEL_CAP,
    MAX_YEN,
    P5R_PROCESS_NAMES,
    PALACE_PRESETS,
    SOCIAL_STAT_LABELS,
    SOCIAL_STAT_THRESHOLDS,
    AutoFindResult,
    CharacterLevelState,
    CheatSlot,
    Level99Result,
    PalaceCompletionResult,
    PartyUnlockResult,
    P5RTrainerState,
    SaveDataSnapshot,
    generate_p5rpc_palace_cs,
    get_palace_bundle,
    get_social_max_points,
    get_social_rank,
    parse_hex_or_int,
)

# Phantom Thieves Crimson & Obsidian Palette
BG_DARK = "#0A090D"
BG_PANEL = "#141118"
BG_CARD = "#1D1722"
BG_INPUT = "#0E0B12"
ACCENT_RED = "#E60012"
ACCENT_CRIMSON = "#B91C1C"
ACCENT_GOLD = "#FACC15"
ACCENT_CYAN = "#38BDF8"
ACCENT_GREEN = "#22C55E"
TEXT_PRIMARY = "#F8FAFC"
TEXT_MUTED = "#A1A1AA"

VK_F1 = 0x70
VK_F2 = 0x71
VK_F3 = 0x72

IS_WINDOWS = os.name == "nt"
SW_SHOWNORMAL = 1

UI_SETTINGS_PATH = Path(__file__).parent / "p5r_ui_settings.json"
DEFAULT_OPACITY = 94.0
MIN_OPACITY = 55.0


@dataclass
class WindowSettings:
    """Persisted window preferences (always-on-top + whole-window opacity)."""

    topmost: bool = False
    opacity: float = DEFAULT_OPACITY


def clamp_opacity(value: object) -> float:
    """Clamp any user/profile opacity value to the supported 55-100% range."""
    try:
        pct = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        pct = DEFAULT_OPACITY
    return max(MIN_OPACITY, min(100.0, pct))


def load_window_settings(path: Optional[Path] = None) -> WindowSettings:
    """Load window preferences, falling back to defaults if the file is missing or invalid."""
    target = Path(path) if path is not None else UI_SETTINGS_PATH
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return WindowSettings()
    if not isinstance(payload, dict):
        return WindowSettings()
    return WindowSettings(
        topmost=bool(payload.get("topmost", False)),
        opacity=clamp_opacity(payload.get("opacity", DEFAULT_OPACITY)),
    )


def save_window_settings(settings: WindowSettings, path: Optional[Path] = None) -> Path:
    """Persist window preferences and return the written path."""
    target = Path(path) if path is not None else UI_SETTINGS_PATH
    payload = {
        "topmost": bool(settings.topmost),
        "opacity": round(clamp_opacity(settings.opacity), 1),
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def is_user_admin() -> bool:
    """Return True when the current process token is elevated (Windows UAC)."""
    if not IS_WINDOWS:
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _shell_execute_runas(executable: str, params: str, cwd: str) -> bool:
    """Invoke ShellExecuteW(..., 'runas', ...) and report whether the elevated copy started."""
    if not IS_WINDOWS:
        return False
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        result = shell32.ShellExecuteW(None, "runas", executable, params, cwd, SW_SHOWNORMAL)
        return bool(result and int(result) > 32)
    except Exception:
        return False


def relaunch_as_admin(
    argv: Optional[List[str]] = None,
    script_path: Optional[Path] = None,
) -> bool:
    """Relaunch this Python script elevated via the UAC prompt. Returns True if launched."""
    script = Path(script_path).resolve() if script_path else Path(__file__).resolve()
    extra_args = list(sys.argv[1:] if argv is None else argv)
    params = subprocess.list2cmdline([str(script)] + extra_args)
    return _shell_execute_runas(sys.executable, params, str(script.parent))


def ensure_admin(
    argv: Optional[List[str]] = None,
    *,
    is_admin_fn: Optional[Callable[[], bool]] = None,
    relaunch_fn: Optional[Callable[[Optional[List[str]]], bool]] = None,
    notify_fn: Optional[Callable[[str], None]] = None,
) -> bool:
    """
    Return True if the app may keep running, False if an elevated copy was started
    (the caller should exit) or elevation was declined/failed.
    """
    admin_check = is_admin_fn or is_user_admin
    if admin_check():
        return True
    if not IS_WINDOWS:
        return True
    launcher = relaunch_fn or relaunch_as_admin
    if launcher(argv):
        return False
    if notify_fn is not None:
        notify_fn(
            "Administrator rights are required for P5R Mod Menu.\n"
            "The UAC elevation prompt was cancelled or failed; please relaunch as Administrator."
        )
    else:
        try:
            ctypes.windll.user32.MessageBoxW(
                None,
                "Administrator rights are required for P5R Mod Menu.\n"
                "The UAC elevation prompt was cancelled or failed; please relaunch as Administrator.",
                "P5R Mod Menu - Administrator Required",
                0x10,
            )
        except Exception:
            pass
    return False


class P5RModMenuApp:
    """Tkinter desktop Mod Menu for Persona 5 Royal (P5R.exe)."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Persona 5 Royal // Phantom Thieves Mod Menu")
        self.root.geometry("1000x820")
        self.root.minsize(900, 720)
        self.root.configure(bg=BG_DARK)

        self.is_admin = is_user_admin()
        self.memory = ProcessMemory()
        self.state = P5RTrainerState(self.memory)

        self.exact_candidates: Dict[str, List[int]] = {
            "yen": [],
            "social": [],
            "hp": [],
            "sp": [],
            "security": [],
            "custom": [],
        }
        self.diff_snapshots: Dict[str, Optional[Dict[int, bytes]]] = {
            "social": None,
            "palace": None,
        }
        self.diff_candidates: Dict[str, List[Tuple[int, float | int]]] = {
            "social": [],
            "palace": [],
        }

        self._scanning = False
        self._window_hidden = False
        self._auto_finding = False
        self._auto_busy = False
        self._quicksave_entries: List[SaveDataSnapshot] = []
        self._last_auto_find: Optional[AutoFindResult] = None

        admin_tag = "Administrator" if self.is_admin else "Standard user (restart as Admin for UAC)"
        self.status_var = tk.StringVar(
            value=f"Not attached — launch Persona 5 Royal and click Auto-Attach P5R [{admin_tag}]"
        )
        self.proc_var = tk.StringVar(value="")
        self.topmost_var = tk.BooleanVar(value=False)
        self.opacity_var = tk.DoubleVar(value=DEFAULT_OPACITY)
        self.opacity_label_var = tk.StringVar(value=f"{DEFAULT_OPACITY:.0f}%")
        self.hotkeys_var = tk.BooleanVar(value=True)

        self._configure_styles()
        self._build_header()
        self._build_tabs()
        self._build_footer()

        saved_window = load_window_settings()
        self.topmost_var.set(saved_window.topmost)
        self.opacity_var.set(saved_window.opacity)
        self._apply_topmost()
        self._apply_opacity(saved_window.opacity)

        self._load_saved_profile_silently()
        self.try_auto_attach(silent=True)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._schedule_refresh()
        self._schedule_hotkey_poll()

    def _configure_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TNotebook", background=BG_DARK, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=BG_PANEL,
            foreground=TEXT_MUTED,
            padding=(14, 8),
            font=("Segoe UI", 10, "bold"),
            borderwidth=0,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", BG_CARD)],
            foreground=[("selected", ACCENT_RED)],
        )

    def _make_button(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None],
        bg: str = ACCENT_RED,
        fg: str = TEXT_PRIMARY,
        font: tuple = ("Segoe UI", 10, "bold"),
        padx: int = 12,
        pady: int = 6,
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=ACCENT_GOLD,
            activeforeground=BG_DARK,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=font,
            padx=padx,
            pady=pady,
        )

    def _make_card(self, parent: tk.Widget, title: str, compact: bool = False) -> tk.Frame:
        outer = tk.Frame(parent, bg=BG_CARD, highlightbackground="#3F1D28", highlightthickness=1)
        outer.pack(fill="x", padx=12, pady=5 if compact else 8)
        tk.Label(
            outer,
            text=title,
            bg=BG_CARD,
            fg=ACCENT_GOLD,
            font=("Segoe UI", 10 if compact else 11, "bold"),
            anchor="w",
        ).pack(fill="x", padx=14, pady=(6, 2) if compact else (10, 4))
        body = tk.Frame(outer, bg=BG_CARD)
        body.pack(fill="x", padx=14, pady=(1, 6) if compact else (2, 12))
        return body

    # ------------------------------------------------------------------
    # Header & Footer
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=BG_PANEL, pady=10, padx=14)
        header.pack(fill="x")

        top_row = tk.Frame(header, bg=BG_PANEL)
        top_row.pack(fill="x")

        left = tk.Frame(top_row, bg=BG_PANEL)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(
            left,
            text="PERSONA 5 ROYAL // PHANTOM THIEVES MOD MENU",
            bg=BG_PANEL,
            fg=ACCENT_RED,
            font=("Segoe UI", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            textvariable=self.status_var,
            bg=BG_PANEL,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 0))

        right = tk.Frame(top_row, bg=BG_PANEL)
        right.pack(side="right")
        self.proc_combo = ttk.Combobox(right, textvariable=self.proc_var, width=25, state="readonly")
        self.proc_combo.pack(side="left", padx=(0, 6))
        self._make_button(right, "Refresh", self.refresh_process_list, bg=BG_CARD).pack(side="left", padx=2)
        self._make_button(right, "Attach", self.attach_selected_process, bg=BG_CARD).pack(side="left", padx=2)
        self._make_button(
            right,
            "Auto-Attach P5R",
            lambda: self.try_auto_attach(silent=False),
            bg=ACCENT_RED,
            fg=TEXT_PRIMARY,
        ).pack(side="left", padx=(3, 0))

        window_row = tk.Frame(header, bg=BG_PANEL)
        window_row.pack(fill="x", pady=(7, 0))
        tk.Label(
            window_row,
            text="WINDOW",
            bg=BG_PANEL,
            fg=ACCENT_GOLD,
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left", padx=(0, 8))
        tk.Checkbutton(
            window_row,
            text="Always on Top",
            variable=self.topmost_var,
            command=self._on_topmost_toggle,
            bg=BG_PANEL,
            fg=TEXT_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
            activeforeground=ACCENT_GOLD,
        ).pack(side="left", padx=(0, 18))
        tk.Label(
            window_row,
            text="Opacity",
            bg=BG_PANEL,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left")
        self.opacity_scale = tk.Scale(
            window_row,
            from_=MIN_OPACITY,
            to=100,
            orient="horizontal",
            variable=self.opacity_var,
            command=self._on_opacity_scale,
            showvalue=False,
            resolution=1,
            length=150,
            bg=BG_PANEL,
            fg=TEXT_MUTED,
            troughcolor=BG_INPUT,
            activebackground=ACCENT_RED,
            highlightthickness=0,
            bd=0,
            sliderrelief="flat",
        )
        self.opacity_scale.pack(side="left", padx=(6, 4))
        self.opacity_scale.bind("<ButtonRelease-1>", lambda _e: self._save_window_settings_ui())
        tk.Label(
            window_row,
            textvariable=self.opacity_label_var,
            bg=BG_PANEL,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            width=4,
            anchor="w",
        ).pack(side="left")
        tk.Label(
            window_row,
            text="(applies to this mod menu window; settings are remembered)",
            bg=BG_PANEL,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        ).pack(side="left", padx=(14, 0))

        self.refresh_process_list()

    def _apply_topmost(self) -> None:
        try:
            self.root.attributes("-topmost", bool(self.topmost_var.get()))
        except tk.TclError:
            pass

    def _apply_opacity(self, value: float | str | None = None) -> None:
        pct = clamp_opacity(value if value is not None else self.opacity_var.get())
        self.opacity_label_var.set(f"{pct:.0f}%")
        try:
            self.root.attributes("-alpha", pct / 100.0)
        except tk.TclError:
            pass

    def _on_topmost_toggle(self) -> None:
        self._apply_topmost()
        self._save_window_settings_ui()

    def _on_opacity_scale(self, value: str) -> None:
        self._apply_opacity(value)

    def _save_window_settings_ui(self) -> None:
        try:
            save_window_settings(
                WindowSettings(
                    topmost=bool(self.topmost_var.get()),
                    opacity=clamp_opacity(self.opacity_var.get()),
                )
            )
        except OSError:
            pass


    def _build_tabs(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=(6, 4))

        self.yen_tab = tk.Frame(self.notebook, bg=BG_DARK)
        self.social_tab = tk.Frame(self.notebook, bg=BG_DARK)
        self.level_tab = tk.Frame(self.notebook, bg=BG_DARK)
        self.battle_tab = tk.Frame(self.notebook, bg=BG_DARK)
        self.auto_tab = tk.Frame(self.notebook, bg=BG_DARK)
        self.palace_tab = tk.Frame(self.notebook, bg=BG_DARK)
        self.info_tab = tk.Frame(self.notebook, bg=BG_DARK)

        self.notebook.add(self.yen_tab, text="Inf Yen (¥)")
        self.notebook.add(self.social_tab, text="Max Social Stats")
        self.notebook.add(self.level_tab, text="Give Level 99")
        self.notebook.add(self.battle_tab, text="HP & SP / Party")
        self.notebook.add(self.auto_tab, text="Auto Palace & Save")
        self.notebook.add(self.palace_tab, text="Palace & Task Tools")
        self.notebook.add(self.info_tab, text="Offsets & Mod Info")

        self._build_yen_tab()
        self._build_social_tab()
        self._build_level_tab()
        self._build_battle_tab()
        self._build_auto_tab()
        self._build_palace_tab()
        self._build_info_tab()

    def _build_footer(self) -> None:
        footer = tk.Frame(self.root, bg=BG_PANEL, padx=14, pady=6)
        footer.pack(fill="x")

        tk.Checkbutton(
            footer,
            text="Hotkeys (F1: Hide/Show | F2: Inf Yen | F3: Full Heal HP/SP)",
            variable=self.hotkeys_var,
            bg=BG_PANEL,
            fg=TEXT_MUTED,
            selectcolor=BG_INPUT,
            activebackground=BG_PANEL,
        ).pack(side="left")

        self._make_button(footer, "Save Profile", self._save_profile_ui, bg=BG_CARD, pady=4).pack(
            side="right", padx=4
        )
        self._make_button(footer, "Load Profile", self._load_profile_ui, bg=BG_CARD, pady=4).pack(
            side="right", padx=4
        )

    # ------------------------------------------------------------------
    # Tab 1: Inf Yen
    # ------------------------------------------------------------------
    def _build_yen_tab(self) -> None:
        card = self._make_card(self.yen_tab, "Phantom Thieves Wallet Controls")
        self.yen_display_var = tk.StringVar(value="Current Yen: -- (Unbound)")
        self.yen_addr_var = tk.StringVar(value="Address: Unbound")

        info = tk.Frame(card, bg=BG_CARD)
        info.pack(fill="x", pady=(0, 10))
        tk.Label(
            info, textvariable=self.yen_display_var, bg=BG_CARD, fg=ACCENT_GOLD, font=("Segoe UI", 16, "bold")
        ).pack(side="left")
        tk.Label(
            info, textvariable=self.yen_addr_var, bg=BG_CARD, fg=TEXT_MUTED, font=("Consolas", 9)
        ).pack(side="right")

        btns = tk.Frame(card, bg=BG_CARD)
        btns.pack(fill="x", pady=4)
        self._make_button(
            btns,
            "GIVE INF YEN (9,999,999 ¥ + Freeze)",
            self._on_give_inf_yen,
            bg=ACCENT_GOLD,
            fg=BG_DARK,
            font=("Segoe UI", 11, "bold"),
            padx=16,
            pady=10,
        ).pack(side="left", padx=(0, 8))
        self._make_button(
            btns,
            "+ 100,000 ¥",
            lambda: self._add_slot_delta(self.state.yen, 100_000),
            bg=ACCENT_RED,
            pady=10,
        ).pack(side="left", padx=4)
        self._make_button(
            btns,
            "+ 1,000,000 ¥",
            lambda: self._add_slot_delta(self.state.yen, 1_000_000),
            bg=ACCENT_CRIMSON,
            pady=10,
        ).pack(side="left", padx=4)

        self.freeze_yen_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            btns,
            text="Freeze Yen",
            variable=self.freeze_yen_var,
            command=lambda: self._toggle_freeze(self.state.yen, self.freeze_yen_var),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
            font=("Segoe UI", 10, "bold"),
        ).pack(side="right")

        scan = self._make_card(self.yen_tab, "Find Yen Address in P5R.exe")
        row = tk.Frame(scan, bg=BG_CARD)
        row.pack(fill="x", pady=(0, 6))
        tk.Label(row, text="Current Yen:", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left")
        self.yen_scan_entry = tk.Entry(
            row, bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, width=14
        )
        self.yen_scan_entry.pack(side="left", padx=8)
        self._make_button(
            row,
            "First Scan",
            lambda: self._run_exact_scan("yen", self.yen_scan_entry.get(), "int32", first=True),
            bg=ACCENT_CYAN,
            fg=BG_DARK,
            pady=4,
        ).pack(side="left", padx=3)
        self._make_button(
            row,
            "Next Scan",
            lambda: self._run_exact_scan("yen", self.yen_scan_entry.get(), "int32", first=False),
            bg=ACCENT_RED,
            pady=4,
        ).pack(side="left", padx=3)

        tk.Label(row, text="Manual Hex:", bg=BG_CARD, fg=TEXT_MUTED).pack(side="left", padx=(14, 4))
        self.yen_manual_entry = tk.Entry(
            row, bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, width=15
        )
        self.yen_manual_entry.pack(side="left", padx=4)
        self._make_button(
            row,
            "Bind",
            lambda: self._bind_manual_slot(self.state.yen, self.yen_manual_entry.get()),
            bg=BG_PANEL,
            pady=4,
        ).pack(side="left")

        self.yen_scan_info = tk.StringVar(value="Enter current Yen -> First Scan -> buy/sell -> Next Scan.")
        tk.Label(scan, textvariable=self.yen_scan_info, bg=BG_CARD, fg=TEXT_MUTED).pack(anchor="w")
        self.yen_listbox = tk.Listbox(
            scan, bg=BG_INPUT, fg=TEXT_PRIMARY, height=8, font=("Consolas", 9), selectbackground=ACCENT_RED
        )
        self.yen_listbox.pack(fill="x", pady=(4, 0))
        self.yen_listbox.bind(
            "<Double-Button-1>",
            lambda _e: self._bind_exact_from_listbox("yen", self.yen_listbox, self.state.yen),
        )

    # ------------------------------------------------------------------
    # Tab 2: Max All 5 Social Stats (with Unknown->Increased Diff Scanner)
    # ------------------------------------------------------------------
    def _build_social_tab(self) -> None:
        stats_card = self._make_card(
            self.social_tab,
            "All 5 Social Stats (Points & Rank 1-5 Thresholds)",
        )
        self.social_vars: Dict[str, tk.StringVar] = {}
        for key in SOCIAL_STAT_THRESHOLDS:
            slot = self.state.social_stats[key]
            max_pts = get_social_max_points(key)
            row = tk.Frame(stats_card, bg=BG_CARD)
            row.pack(fill="x", pady=3)
            var = tk.StringVar(value=f"{SOCIAL_STAT_LABELS[key]}: -- (Max Rank 5 = {max_pts} pts)")
            self.social_vars[key] = var
            tk.Label(
                row,
                textvariable=var,
                bg=BG_CARD,
                fg=TEXT_PRIMARY,
                font=("Segoe UI", 10, "bold"),
                width=42,
                anchor="w",
            ).pack(side="left")

            self._make_button(
                row, "+25", lambda s=slot: self._add_slot_delta(s, 25), bg=BG_PANEL, pady=3
            ).pack(side="left", padx=2)
            self._make_button(
                row,
                f"Max ({max_pts})",
                lambda k=key: self._on_max_social_stat(k),
                bg=ACCENT_GREEN,
                fg=BG_DARK,
                pady=3,
            ).pack(side="left", padx=2)

        top_btn = tk.Frame(stats_card, bg=BG_CARD)
        top_btn.pack(fill="x", pady=(8, 0))
        self._make_button(
            top_btn,
            "MAX ALL BOUND SOCIAL STATS (Rank 5)",
            self._on_max_all_social,
            bg=ACCENT_GOLD,
            fg=BG_DARK,
        ).pack(side="left")
        tk.Label(
            top_btn,
            text="Tip: P5R refreshes Social Stats only when the Stats screen opens — close and reopen it after editing.",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        ).pack(side="right")

        scan_card = self._make_card(
            self.social_tab,
            "Find Hidden Social Stat Points (Unknown Initial -> Increased/Unchanged Diff Scanner)",
        )
        row = tk.Frame(scan_card, bg=BG_CARD)
        row.pack(fill="x", pady=(0, 6))
        tk.Label(row, text="Bind To:", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left")
        self.social_target_box = ttk.Combobox(
            row, values=list(SOCIAL_STAT_THRESHOLDS.keys()), width=12, state="readonly"
        )
        self.social_target_box.set("knowledge")
        self.social_target_box.pack(side="left", padx=6)

        self._make_button(
            row,
            "1. Snapshot Unknown",
            lambda: self._capture_diff_snapshot("social"),
            bg=ACCENT_CYAN,
            fg=BG_DARK,
            pady=4,
        ).pack(side="left", padx=3)
        self._make_button(
            row,
            "Increased",
            lambda: self._run_diff_filter("social", "increased", "uint16"),
            bg=ACCENT_GREEN,
            fg=BG_DARK,
            pady=4,
        ).pack(side="left", padx=3)
        self._make_button(
            row,
            "Unchanged",
            lambda: self._run_diff_filter("social", "unchanged", "uint16"),
            bg=BG_PANEL,
            pady=4,
        ).pack(side="left", padx=3)
        self._make_button(
            row,
            "Bind Selected",
            self._bind_selected_social_diff,
            bg=ACCENT_GOLD,
            fg=BG_DARK,
            pady=4,
        ).pack(side="left", padx=6)

        self.social_scan_info = tk.StringVar(
            value="Click 'Snapshot Unknown', study/answer in class/craft to raise stat, then click 'Increased'!"
        )
        tk.Label(scan_card, textvariable=self.social_scan_info, bg=BG_CARD, fg=TEXT_MUTED).pack(anchor="w")
        self.social_listbox = tk.Listbox(
            scan_card, bg=BG_INPUT, fg=TEXT_PRIMARY, height=6, font=("Consolas", 9), selectbackground=ACCENT_RED
        )
        self.social_listbox.pack(fill="x", pady=(4, 0))
        self.social_listbox.bind("<Double-Button-1>", lambda _e: self._bind_selected_social_diff())

    # ------------------------------------------------------------------
    # Tab 3: Give Level 99 (Joker + joined Phantom Thieves)
    # ------------------------------------------------------------------
    def _build_level_tab(self) -> None:
        card = self._make_card(
            self.level_tab, "Give Level 99 — Joker + Joined Phantom Thieves"
        )
        row = tk.Frame(card, bg=BG_CARD)
        row.pack(fill="x", pady=(0, 8))
        self._make_button(
            row,
            "GIVE LEVEL 99",
            self._on_give_level_99,
            bg=ACCENT_GOLD,
            fg=BG_DARK,
            padx=24,
            pady=11,
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")
        self._make_button(
            row,
            "Check Levels",
            self._on_check_levels,
            bg=ACCENT_CYAN,
            fg=BG_DARK,
            pady=8,
        ).pack(side="left", padx=10)
        tk.Label(
            row,
            text="Raise-only • Joined party only • Pre-edit quicksave • Verified readback",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=4)

        notes = (
            "Raises Joker and every joined Phantom Thief to Lv 99 (level 1-98 -> 99). "
            "EXP is raised only to the Lv 99 threshold (1,358,428) when lower; higher EXP is never lowered.\n"
            "Teammates' Level/EXP fields are shared with their equipped Persona, so those Personas reach Lv 99 too. "
            "Joker's Persona stock is not modified.\n"
            "Teammates who have not joined (party mask bit off) or whose Stats/Personas group is blank are skipped safely.\n"
            "A v2 pre-edit quicksave (Stats/Personas region + SaveData) is written first; every write is read back and "
            "the region is rolled back automatically if anything fails. Reopen the in-game menu / reload the area or "
            "make an in-game save so the game refreshes displayed levels and derived HP/SP."
        )
        tk.Label(
            card,
            text=notes,
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
            wraplength=900,
        ).pack(fill="x")
        self.level_info_var = tk.StringVar(
            value="No level check yet. Click 'Check Levels' to read the live party, or 'GIVE LEVEL 99'."
        )
        tk.Label(
            card,
            textvariable=self.level_info_var,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            justify="left",
            anchor="w",
            wraplength=900,
        ).pack(fill="x", pady=(8, 2))
        self.level_listbox = tk.Listbox(
            card,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            height=10,
            font=("Consolas", 9),
            highlightthickness=0,
            activestyle="none",
            exportselection=False,
        )
        self.level_listbox.pack(fill="both", expand=True, pady=(4, 0))
        self.level_listbox.bind("<Double-Button-1>", lambda _e: self._on_check_levels())

    # ------------------------------------------------------------------
    # Tab 4: HP & SP / Party Slots
    # ------------------------------------------------------------------
    def _build_battle_tab(self) -> None:
        card = self._make_card(self.battle_tab, "Joker HP & SP Controls")
        self.hp_var = tk.StringVar(value="Joker HP: -- (Unbound)")
        self.sp_var = tk.StringVar(value="Joker SP: -- (Unbound)")
        self.freeze_hp_var = tk.BooleanVar(value=False)
        self.freeze_sp_var = tk.BooleanVar(value=False)

        for var, slot, frz in (
            (self.hp_var, self.state.joker_hp, self.freeze_hp_var),
            (self.sp_var, self.state.joker_sp, self.freeze_sp_var),
        ):
            row = tk.Frame(card, bg=BG_CARD)
            row.pack(fill="x", pady=4)
            tk.Label(
                row, textvariable=var, bg=BG_CARD, fg=TEXT_PRIMARY, font=("Segoe UI", 11, "bold"), width=30, anchor="w"
            ).pack(side="left")
            self._make_button(
                row, "+100", lambda s=slot: self._add_slot_delta(s, 100), bg=ACCENT_RED, pady=4
            ).pack(side="left", padx=3)
            self._make_button(
                row, "Set 999", lambda s=slot: self._write_slot_value(s, 999), bg=ACCENT_GREEN, fg=BG_DARK, pady=4
            ).pack(side="left", padx=3)
            tk.Checkbutton(
                row,
                text="Inf / God Freeze",
                variable=frz,
                command=lambda s=slot, fv=frz: self._toggle_freeze(s, fv),
                bg=BG_CARD,
                fg=ACCENT_GOLD,
                selectcolor=BG_INPUT,
                activebackground=BG_CARD,
            ).pack(side="right")

        self._make_button(
            card, "Full Heal Joker (999 HP & 999 SP)", self._on_full_heal, bg=ACCENT_CYAN, fg=BG_DARK
        ).pack(anchor="w", pady=(8, 0))

        for bucket, title, slot in (
            ("hp", "HP Scanner (4-Byte Exact)", self.state.joker_hp),
            ("sp", "SP Scanner (4-Byte Exact)", self.state.joker_sp),
        ):
            sc = self._make_card(self.battle_tab, title)
            r = tk.Frame(sc, bg=BG_CARD)
            r.pack(fill="x", pady=(0, 4))
            ent = tk.Entry(r, bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, width=12)
            ent.pack(side="left", padx=(0, 6))
            info = tk.StringVar(value="Double-click a match to bind.")
            lb = tk.Listbox(
                sc, bg=BG_INPUT, fg=TEXT_PRIMARY, height=4, font=("Consolas", 9), selectbackground=ACCENT_RED
            )
            if bucket == "hp":
                self.hp_scan_info, self.hp_listbox = info, lb
            else:
                self.sp_scan_info, self.sp_listbox = info, lb

            self._make_button(
                r,
                "First Scan",
                lambda b=bucket, e=ent: self._run_exact_scan(b, e.get(), "int32", first=True),
                bg=ACCENT_CYAN,
                fg=BG_DARK,
                pady=4,
            ).pack(side="left", padx=3)
            self._make_button(
                r,
                "Next Scan",
                lambda b=bucket, e=ent: self._run_exact_scan(b, e.get(), "int32", first=False),
                bg=ACCENT_RED,
                pady=4,
            ).pack(side="left", padx=3)
            tk.Label(sc, textvariable=info, bg=BG_CARD, fg=TEXT_MUTED).pack(anchor="w")
            lb.pack(fill="x", pady=(4, 0))
            lb.bind(
                "<Double-Button-1>",
                lambda _e, b=bucket, box=lb, s=slot: self._bind_exact_from_listbox(b, box, s),
            )

        party_card = self._make_card(
            self.battle_tab,
            "All Party Members — Unlock Skull, Mona, Panther, Fox, Queen, Noir, Oracle, Crow & Violet",
            compact=True,
        )
        prow = tk.Frame(party_card, bg=BG_CARD)
        prow.pack(fill="x", pady=(0, 3))
        self._make_button(
            prow,
            "ADD ALL PARTY MEMBERS",
            self._on_add_all_party,
            bg=ACCENT_RED,
            pady=5,
        ).pack(side="left")
        self._make_button(
            prow,
            "Check Party Status",
            self._on_check_party_status,
            bg=ACCENT_CYAN,
            fg=BG_DARK,
            pady=5,
        ).pack(side="left", padx=(6, 0))
        self.party_chat_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            prow,
            text="Also join Phantom Thieves group chat",
            variable=self.party_chat_var,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
        ).pack(side="right")
        self.party_info_var = tk.StringVar(
            value="Unlock all 9 playable party members via the live SaveData party mask + real story flags. "
            "A pre-edit quicksave is written first."
        )
        tk.Label(
            party_card,
            textvariable=self.party_info_var,
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
            wraplength=860,
        ).pack(fill="x")
        self.party_listbox = tk.Listbox(
            party_card,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            height=9,
            font=("Consolas", 8),
            highlightthickness=0,
            activestyle="none",
            exportselection=False,
        )
        self.party_listbox.pack(fill="x", pady=(3, 0))

    # ------------------------------------------------------------------
    # Tab 4: Auto Palace & Save (auto-find base, auto-complete, quicksave)
    # ------------------------------------------------------------------
    def _build_auto_tab(self) -> None:
        # Card 1: Auto-find SaveData / bitflag base
        find_card = self._make_card(
            self.auto_tab,
            "1. Auto-Find Bitflag / SaveData Base (Steam + Game Pass / MS Store)",
            compact=True,
        )
        frow = tk.Frame(find_card, bg=BG_CARD)
        frow.pack(fill="x")
        self._make_button(
            frow,
            "AUTO-FIND BITFLAG BASE",
            self._on_auto_find_clicked,
            bg=ACCENT_GOLD,
            fg=BG_DARK,
            padx=14,
            pady=7,
        ).pack(side="left")
        self.auto_find_status_var = tk.StringVar(
            value="Not run yet — attach to P5R with a save loaded in-game."
        )
        tk.Label(
            frow,
            textvariable=self.auto_find_status_var,
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            justify="left",
            anchor="w",
            wraplength=600,
        ).pack(side="left", padx=10)
        self.auto_find_detail_listbox = tk.Listbox(
            find_card,
            bg=BG_INPUT,
            fg=TEXT_MUTED,
            height=4,
            font=("Consolas", 8),
            highlightthickness=0,
            activestyle="none",
            exportselection=False,
        )
        self.auto_find_detail_listbox.pack(fill="x", pady=(4, 0))

        # Card 2: Auto-complete palace
        pal_card = self._make_card(
            self.auto_tab,
            "2. Auto-Complete Palace (Live SaveData Story Flags)",
            compact=True,
        )
        prow = tk.Frame(pal_card, bg=BG_CARD)
        prow.pack(fill="x", pady=(0, 4))
        tk.Label(prow, text="Palace:", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left")
        self.auto_palace_box = ttk.Combobox(
            prow, values=list(PALACE_PRESETS), width=36, state="readonly"
        )
        self.auto_palace_box.current(0)
        self.auto_palace_box.pack(side="left", padx=6)
        self.auto_palace_box.bind("<<ComboboxSelected>>", lambda _e: self._update_palace_bundle_info())
        self._make_button(
            prow,
            "AUTO-COMPLETE SELECTED PALACE",
            self._on_auto_complete_palace,
            bg=ACCENT_RED,
            pady=5,
        ).pack(side="left", padx=6)
        self._make_button(
            prow, "Check Flags", self._on_check_palace_flags, bg=BG_PANEL, pady=5
        ).pack(side="left", padx=2)
        self.palace_bundle_info_var = tk.StringVar(value="")
        self.palace_bundle_info_listbox = tk.Listbox(
            pal_card,
            bg=BG_INPUT,
            fg=TEXT_MUTED,
            height=4,
            font=("Consolas", 8),
            highlightthickness=0,
            activestyle="none",
            exportselection=False,
        )
        self.palace_bundle_info_listbox.pack(fill="x", pady=(2, 2))
        self.palace_auto_result_listbox = tk.Listbox(
            pal_card,
            bg=BG_INPUT,
            fg=ACCENT_GOLD,
            height=5,
            font=("Consolas", 8),
            highlightthickness=0,
            activestyle="none",
            exportselection=False,
        )
        self.palace_auto_result_listbox.pack(fill="x", pady=(2, 0))
        self._update_palace_bundle_info()

        # Card 3: SaveData quicksave / restore
        save_card = self._make_card(
            self.auto_tab,
            "3. Save Anytime — In-Memory SaveData Checkpoint (Quicksave / Restore)",
            compact=True,
        )
        tk.Label(
            save_card,
            text="HONEST LABEL: an in-memory checkpoint, not the native save screen. Copies the live SaveData block "
            "plus the Stats/Personas region (character levels, EXP, personas) to disk and writes both back on "
            "restore. It does NOT include scene/position or persist to your save slot — make an in-game save afterwards.",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            justify="left",
            font=("Segoe UI", 8),
            wraplength=870,
        ).pack(anchor="w", pady=(0, 4))
        srow = tk.Frame(save_card, bg=BG_CARD)
        srow.pack(fill="x", pady=(0, 4))
        self._make_button(
            srow, "QUICK-SAVE NOW", self._on_quicksave_ui, bg=ACCENT_GREEN, fg=BG_DARK, pady=5
        ).pack(side="left", padx=(0, 6))
        self._make_button(
            srow, "RESTORE SELECTED SNAPSHOT", self._on_restore_quicksave_ui, bg=ACCENT_RED, pady=5
        ).pack(side="left", padx=6)
        self._make_button(
            srow, "Refresh List", self._refresh_quicksave_list, bg=BG_PANEL, pady=5
        ).pack(side="left", padx=6)
        tk.Label(
            srow,
            text=f"Folder: {self.state.snapshot_dir}",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Consolas", 8),
        ).pack(side="right")
        self.quicksave_info_var = tk.StringVar(
            value="No snapshot selected. QUICK-SAVE writes a .bin + .json pair; RESTORE backs up the current SaveData first."
        )
        tk.Label(
            save_card,
            textvariable=self.quicksave_info_var,
            bg=BG_CARD,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            justify="left",
            anchor="w",
            wraplength=860,
        ).pack(fill="x")
        self.quicksave_listbox = tk.Listbox(
            save_card,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            height=3,
            font=("Consolas", 9),
            selectbackground=ACCENT_RED,
        )
        self.quicksave_listbox.pack(fill="x", pady=(4, 0))
        self.quicksave_listbox.bind("<Double-Button-1>", lambda _e: self._on_restore_quicksave_ui())
        self._refresh_quicksave_list()

    # ------------------------------------------------------------------
    # Tab 5: Palace & Task Tools
    # ------------------------------------------------------------------
    def _build_palace_tab(self) -> None:
        sec_card = self._make_card(self.palace_tab, "Palace Security Level (Stealth / Never Expelled)")
        self.sec_var = tk.StringVar(value="Palace Security: -- (Unbound)")
        self.freeze_sec_var = tk.BooleanVar(value=False)

        top = tk.Frame(sec_card, bg=BG_CARD)
        top.pack(fill="x", pady=(0, 6))
        tk.Label(
            top, textvariable=self.sec_var, bg=BG_CARD, fg=TEXT_PRIMARY, font=("Segoe UI", 11, "bold")
        ).pack(side="left")
        tk.Checkbutton(
            top,
            text="Freeze Security at 0%",
            variable=self.freeze_sec_var,
            command=lambda: self._toggle_freeze(self.state.palace_security, self.freeze_sec_var),
            bg=BG_CARD,
            fg=ACCENT_GOLD,
            selectcolor=BG_INPUT,
            activebackground=BG_CARD,
        ).pack(side="right")
        self._make_button(
            top,
            "Set 0% Security",
            lambda: self._write_slot_value(self.state.palace_security, 0),
            bg=ACCENT_GREEN,
            fg=BG_DARK,
            pady=4,
        ).pack(side="right", padx=8)

        srow = tk.Frame(sec_card, bg=BG_CARD)
        srow.pack(fill="x", pady=(0, 4))
        tk.Label(srow, text="Exact %:", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left")
        self.sec_entry = tk.Entry(
            srow, bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, width=10
        )
        self.sec_entry.pack(side="left", padx=6)
        self._make_button(
            srow,
            "First Scan",
            lambda: self._run_exact_scan("security", self.sec_entry.get(), "int32", first=True),
            bg=ACCENT_CYAN,
            fg=BG_DARK,
            pady=3,
        ).pack(side="left", padx=3)
        self._make_button(
            srow,
            "Next Scan",
            lambda: self._run_exact_scan("security", self.sec_entry.get(), "int32", first=False),
            bg=ACCENT_RED,
            pady=3,
        ).pack(side="left", padx=3)

        self.sec_scan_info = tk.StringVar(value="Scan your current Security % -> double-click result to bind.")
        tk.Label(sec_card, textvariable=self.sec_scan_info, bg=BG_CARD, fg=TEXT_MUTED).pack(anchor="w")
        self.sec_listbox = tk.Listbox(
            sec_card, bg=BG_INPUT, fg=TEXT_PRIMARY, height=3, font=("Consolas", 9), selectbackground=ACCENT_RED
        )
        self.sec_listbox.pack(fill="x")
        self.sec_listbox.bind(
            "<Double-Button-1>",
            lambda _e: self._bind_exact_from_listbox("security", self.sec_listbox, self.state.palace_security),
        )

        # Palace Bitflag / Task State Scanner & Reloaded-II Helper
        task_card = self._make_card(
            self.palace_tab,
            "Palace Task / Bitflag Helper (Live Bit-Toggle & Reloaded-II p5rpc.lib Generator)",
        )
        tk.Label(
            task_card,
            text="P5R Palace tasks (doors, puzzles, route secured, calling card) are governed by bitflags (0..12799) + .bf scripts.\n"
            "Back up your save before flipping story flags! Use Snapshot -> Changed to locate a live door/puzzle flag,\n"
            "or generate a Reloaded-II (AnimatedSwine37/p5rpc.lib) C# BIT_ON helper for native flowscript calls.",
            bg=BG_CARD,
            fg=TEXT_MUTED,
            justify="left",
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(0, 6))

        prow = tk.Frame(task_card, bg=BG_CARD)
        prow.pack(fill="x", pady=3)
        tk.Label(prow, text="Palace:", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left")
        self.palace_box = ttk.Combobox(prow, values=list(PALACE_PRESETS), width=34, state="readonly")
        self.palace_box.current(0)
        self.palace_box.pack(side="left", padx=6)

        tk.Label(prow, text="Bitflag Base (Hex):", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left", padx=(8, 4))
        self.bitbase_entry = tk.Entry(
            prow, bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, width=14
        )
        self.bitbase_entry.pack(side="left", padx=4)
        self._make_button(prow, "Bind Base", self._bind_bitbase, bg=BG_PANEL, pady=3).pack(side="left", padx=3)

        brow = tk.Frame(task_card, bg=BG_CARD)
        brow.pack(fill="x", pady=4)
        tk.Label(brow, text="Bitflag ID:", bg=BG_CARD, fg=TEXT_PRIMARY).pack(side="left")
        self.bitid_entry = tk.Entry(
            brow, bg=BG_INPUT, fg=TEXT_PRIMARY, insertbackground=TEXT_PRIMARY, width=8
        )
        self.bitid_entry.insert(0, "0")
        self.bitid_entry.pack(side="left", padx=6)
        self._make_button(brow, "Check Bit", lambda: self._bitflag_action("check"), bg=BG_PANEL, pady=3).pack(
            side="left", padx=2
        )
        self._make_button(brow, "BIT_ON (1)", lambda: self._bitflag_action("on"), bg=ACCENT_GREEN, fg=BG_DARK, pady=3).pack(
            side="left", padx=2
        )
        self._make_button(brow, "BIT_OFF (0)", lambda: self._bitflag_action("off"), bg=ACCENT_RED, pady=3).pack(
            side="left", padx=2
        )
        self._make_button(
            brow,
            "Generate p5rpc.lib C# Snippet",
            self._show_p5rpc_snippet,
            bg=ACCENT_GOLD,
            fg=BG_DARK,
            pady=3,
        ).pack(side="right")

        diff_row = tk.Frame(task_card, bg=BG_CARD)
        diff_row.pack(fill="x", pady=(6, 4))
        self._make_button(
            diff_row,
            "Snapshot Palace State",
            lambda: self._capture_diff_snapshot("palace"),
            bg=ACCENT_CYAN,
            fg=BG_DARK,
            pady=3,
        ).pack(side="left", padx=3)
        self._make_button(
            diff_row,
            "Changed",
            lambda: self._run_diff_filter("palace", "changed", "uint8"),
            bg=ACCENT_RED,
            pady=3,
        ).pack(side="left", padx=3)
        self._make_button(
            diff_row,
            "Unchanged",
            lambda: self._run_diff_filter("palace", "unchanged", "uint8"),
            bg=BG_PANEL,
            pady=3,
        ).pack(side="left", padx=3)

        self.palace_scan_info = tk.StringVar(value="Snapshot -> trigger puzzle/switch/door -> Changed.")
        tk.Label(task_card, textvariable=self.palace_scan_info, bg=BG_CARD, fg=TEXT_MUTED).pack(anchor="w")
        self.palace_listbox = tk.Listbox(
            task_card, bg=BG_INPUT, fg=TEXT_PRIMARY, height=4, font=("Consolas", 9), selectbackground=ACCENT_RED
        )
        self.palace_listbox.pack(fill="x", pady=(3, 0))
        self.palace_listbox.bind("<Double-Button-1>", self._toggle_selected_palace_byte)

    # ------------------------------------------------------------------
    # Tab 5: Offsets & Info
    # ------------------------------------------------------------------
    def _build_info_tab(self) -> None:
        card = self._make_card(self.info_tab, "Web-Verified Persona 5 Royal Data & Mod Ecosystem")
        info = (
            "1. Auto-Find Bitflag / SaveData Base (Auto Palace & Save tab):\n"
            "   - SaveData layout: Money +0, flags +4..+0x644, party mask +0x5CA..+0x5CB, weather +0x5C6,\n"
            "     difficulty +0x5D0, security +0x850, date/time +0x7050, Atlus names +0x102BA..+0x10322,\n"
            "     playtime +0x13C04, snapshot size 0x149B0. Bitflag base = SaveData base + 4.\n"
            "   - Game Pass / MS Store 1.10.x: SaveData = P5R.exe + 0x1ECD4DC (verified live on 1.10.27.0).\n"
            "   - Steam 1.04: SaveData = P5R.exe + 0x28551FC.\n"
            "   - Both known static offsets are validated first (Game Pass, then Steam). If neither matches a\n"
            "     future build, a chunked image-first heuristic scan finds Atlus-glyph name fields and validates\n"
            "     date/time, difficulty, weather, money, security, playtime and all Atlus name fields.\n"
            "   - On success the menu auto-binds Yen (+0), palace security (+0x850, uint8) and the five 2-byte\n"
            "     social stats (Knowledge/Charm/Proficiency/Guts/Kindness at +0x101E0/+2/+4/+6/+8).\n\n"
            "2. Auto-Complete Palace (Auto Palace & Save tab):\n"
            "   - Uses documented P5R story flags: defeated flags 6344/6744/7144/7544/7944/8344/8844 plus\n"
            "     deadline-disable flags and supporting route/engine-room flags. A SaveData quicksave is\n"
            "     written before every edit. Story flags can skip scenes/softlock if used out of sequence;\n"
            "     leave the Palace or advance the day for the story to react. Mementos Depths and Maruki's\n"
            "     Palace bundles are marked EXPERIMENTAL (no verified 'defeated' flag is publicly documented).\n\n"
            "3. Save Anytime = In-Memory SaveData Checkpoint (NOT a native save screen):\n"
            "   - QUICK-SAVE copies the 0x149B0-byte SaveData block to a timestamped .bin + .json in\n"
            "     p5r_quicksaves/ (money, flags, date, social stats, etc.). RESTORE writes it back into live\n"
            "     memory after backing up the current SaveData; sha256 is verified before restoring.\n"
            "   - Scene/position and save-slot persistence are NOT included. Reload/leave the area or make\n"
            "     an in-game save after restoring. There is no PC memory toggle for the native save screen.\n\n"
            "4. All Party Members (HP & SP / Party tab):\n"
            "   - Sets the 9-bit party mask at SaveData +0x5CA/0x5CB (Skull..Crow byte 0, Violet bit 0 of\n"
            "     byte 1), availability flags 11824..11832, full-member flags 11972..11980 and optionally\n"
            "     Phantom Thieves group-chat flags (1168..1174, 527). Pre-edit quicksave + readback verified.\n\n"
            "5. Web-Verified Social Stat Internal Point Thresholds (Ranks 2 -> 3 -> 4 -> 5):\n"
            f"   - Knowledge   : {SOCIAL_STAT_THRESHOLDS['knowledge']}\n"
            f"   - Charm       : {SOCIAL_STAT_THRESHOLDS['charm']}\n"
            f"   - Proficiency : {SOCIAL_STAT_THRESHOLDS['proficiency']}\n"
            f"   - Guts        : {SOCIAL_STAT_THRESHOLDS['guts']}\n"
            f"   - Kindness    : {SOCIAL_STAT_THRESHOLDS['kindness']}\n\n"
            "6. Palace Progression & In-Game Mod Menu Options:\n"
            "   - Palace tasks & Calling Cards rely on P5R's bitflag block (12,800 flags, 0..12799) + .bf flowscripts.\n"
            "   - For native in-game menus on PC: Nexus Mods 'Plus Menu' (dinput8.dll ASI loader)\n"
            "     or Reloaded-II with AnimatedSwine37/p5rpc.lib (BIT_ON / FlowCaller)."
        )
        tk.Label(card, text=info, bg=BG_CARD, fg=TEXT_PRIMARY, justify="left", font=("Consolas", 9)).pack(
            anchor="w"
        )

    # ------------------------------------------------------------------
    # Process & Scanning Logic
    # ------------------------------------------------------------------
    def refresh_process_list(self) -> None:
        try:
            procs = sorted(list_processes(), key=lambda p: p.name.lower())
        except Exception:
            return
        self._proc_map: Dict[str, ProcessInfo] = {}
        items: List[str] = []
        for proc in procs:
            label = f"{proc.name} (PID {proc.pid})"
            self._proc_map[label] = proc
            items.append(label)
        self.proc_combo["values"] = items
        for proc in procs:
            if proc.name.lower() in {n.lower() for n in P5R_PROCESS_NAMES}:
                self.proc_var.set(f"{proc.name} (PID {proc.pid})")
                break

    def attach_selected_process(self) -> None:
        proc = self._proc_map.get(self.proc_var.get())
        if not proc:
            messagebox.showwarning("No Process", "Choose a process first.")
            return
        try:
            self.memory.attach(proc.pid, proc.name)
            base_str = f"0x{self.memory.base_address:X}" if self.memory.base_address else "N/A"
            self.status_var.set(f"Attached to {proc.name} (PID {proc.pid} | Base {base_str})")
            self._maybe_auto_find_after_attach()
        except MemoryEngineError as exc:
            messagebox.showerror("Attach Failed", str(exc))

    def try_auto_attach(self, silent: bool = False) -> None:
        try:
            proc = self.memory.attach_by_names(P5R_PROCESS_NAMES)
            base_str = f"0x{self.memory.base_address:X}" if self.memory.base_address else "N/A"
            self.status_var.set(f"Attached to {proc.name} (PID {proc.pid} | Base {base_str})")
            self.proc_var.set(f"{proc.name} (PID {proc.pid})")
            self._maybe_auto_find_after_attach()
        except MemoryEngineError as exc:
            if not silent:
                messagebox.showinfo("P5R Not Found", str(exc))

    def _maybe_auto_find_after_attach(self) -> None:
        if not self.memory.is_attached:
            return
        wanted = {n.lower() for n in P5R_PROCESS_NAMES}
        if self.memory.process_name.lower() in wanted:
            self._start_auto_find(manual=False)

    # ------------------------------------------------------------------
    # Auto-Find, Auto-Complete Palace & Quicksave handlers
    # ------------------------------------------------------------------
    def _set_listbox_lines(
        self, lb: tk.Listbox, lines: List[str], width: int = 128, max_lines: Optional[int] = None
    ) -> None:
        lb.delete(0, tk.END)
        wrapped: List[str] = []
        for line in lines:
            for part in (line.splitlines() or [""]):
                wrapped.extend(
                    textwrap.wrap(part, width=width, replace_whitespace=False, drop_whitespace=False)
                    or [""]
                )
        if max_lines is not None and len(wrapped) > max_lines:
            wrapped = wrapped[:max_lines]
            if wrapped:
                wrapped[-1] = wrapped[-1][: max(0, width - 3)] + "..."
        for item in wrapped:
            lb.insert(tk.END, item)

    def _on_auto_find_clicked(self) -> None:
        self._start_auto_find(manual=True)

    def _start_auto_find(self, manual: bool = False) -> None:
        if not self.memory.is_attached:
            if manual:
                messagebox.showwarning(
                    "Not Attached", "Attach to P5R.exe first and load a save file in-game."
                )
            return
        if self._auto_finding:
            return
        self._auto_finding = True
        self.auto_find_status_var.set("Scanning P5R.exe memory for SaveData (this can take a few seconds)...")
        self._set_listbox_lines(self.auto_find_detail_listbox, [])

        def progress(msg: str) -> None:
            try:
                self.root.after(0, lambda m=msg: self.auto_find_status_var.set(m))
            except Exception:
                pass

        def worker() -> None:
            try:
                res = self.state.auto_find_bitflag_base(progress_callback=progress)
                self.root.after(0, lambda r=res: self._on_auto_find_done(r, manual))
            except Exception as exc:
                err = str(exc)
                self.root.after(0, lambda e=err: self._on_auto_find_error(e, manual))

        threading.Thread(target=worker, daemon=True).start()

    def _on_auto_find_done(self, res: AutoFindResult, manual: bool) -> None:
        self._auto_finding = False
        self._last_auto_find = res
        if not res.found:
            self.auto_find_status_var.set("Auto-find failed — see details below.")
            self._set_listbox_lines(self.auto_find_detail_listbox, [res.message], max_lines=4)
            if manual:
                messagebox.showwarning("Auto-Find Failed", res.message)
            return
        base = res.bitflag_base or 0
        save_base = res.save_data_base or 0
        self.bitbase_entry.delete(0, tk.END)
        self.bitbase_entry.insert(0, f"0x{base:X}")
        self.palace_scan_info.set(
            f"Auto-found bitflag base 0x{base:X} (SaveData base 0x{save_base:X})."
        )
        if res.source == "static":
            source_text = res.evidence[0] if res.evidence else "known static offset"
        else:
            source_text = "chunked heuristic scan"
        self.auto_find_status_var.set(
            f"Bound bitflag base 0x{base:X} (SaveData 0x{save_base:X}) via {source_text}, score {res.score}. "
            "Yen, social stats and palace security auto-bound."
        )
        lines: List[str] = [res.message]
        cand = res.candidate
        if cand is not None:
            lines.append(
                f"Data: {cand.summary_text()} | group '{cand.group_name or '-'}' | "
                f"region: {cand.region}{' (main module)' if cand.in_main_module else ''}"
            )
        if res.evidence:
            lines.append("Evidence: " + " | ".join(res.evidence))
        if len(res.top_candidates) > 1:
            alt = ", ".join(
                f"0x{c.save_data_base:X} (score {c.score})" for c in res.top_candidates[1:5]
            )
            lines.append(f"Other validated candidates: {alt}")
        self._set_listbox_lines(self.auto_find_detail_listbox, lines, max_lines=4)
        self._refresh_party_status(silent=True)

    def _on_auto_find_error(self, err: str, manual: bool) -> None:
        self._auto_finding = False
        self.auto_find_status_var.set("Auto-find error — see details below.")
        self._set_listbox_lines(
            self.auto_find_detail_listbox, [f"Auto-find error: {err}"], max_lines=4
        )
        if manual:
            messagebox.showerror("Auto-Find Error", err)

    # ------------------------------------------------------------------
    # Party unlock handlers
    # ------------------------------------------------------------------
    def _refresh_party_status(self, silent: bool = False) -> None:
        if not self.memory.is_attached:
            if not silent:
                messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if not self.state.bitflag_array_base:
            if not silent:
                messagebox.showinfo("Auto-Find First", "Run AUTO-FIND BITFLAG BASE first.")
            return
        try:
            states = self.state.party_member_states()
        except Exception as exc:
            self.party_info_var.set(f"Party status unavailable: {exc}")
            if not silent:
                messagebox.showerror("Party Status Failed", str(exc))
            return

        lines: List[str] = []
        mask = 0
        fully_unlocked = 0
        for spec, in_mask, available, full, chat in states:
            if in_mask:
                mask |= 1 << spec.mask_bit
            chat_text = "n/a" if chat is None else ("ON" if chat else "off")
            if in_mask and available and full and chat is not False:
                fully_unlocked += 1
            lines.append(
                f"{spec.codename:<7} {spec.name:<25}  mask={'ON ' if in_mask else 'off'} "
                f"avail={'ON ' if available else 'off'} full={'ON ' if full else 'off'} "
                f"chat={chat_text:<3}  [flag {spec.availability_flag}/{spec.full_member_flag}]"
            )
        self._set_listbox_lines(self.party_listbox, lines, width=130)
        self.party_info_var.set(
            f"Party mask 0x{mask:03X} — {fully_unlocked}/9 members fully unlocked "
            f"(mask + availability + full-member flags). Click ADD ALL PARTY MEMBERS to set all bits/flags."
        )

    def _on_check_party_status(self) -> None:
        self._refresh_party_status(silent=False)

    def _on_add_all_party(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if not self.state.bitflag_array_base:
            messagebox.showinfo("Auto-Find First", "Run AUTO-FIND BITFLAG BASE first.")
            return
        if self._auto_busy:
            return
        include_chat = bool(self.party_chat_var.get())
        prompt = (
            "Add all 9 playable Phantom Thieves to the live party?\n\n"
            "  - Sets the 9-bit party-availability mask (SaveData +0x5CA/0x5CB).\n"
            "  - Sets availability flags 11824..11832 and full-member flags 11972..11980.\n"
            + (
                "  - Adds the 8 chat members (1168..1174, 527) to the Phantom Thieves group chat.\n"
                if include_chat
                else "  - Leaves group-chat flags untouched.\n"
            )
            + "\nA pre-edit SaveData quicksave is written first; readback is verified and the original "
            "SaveData is restored automatically if any write fails.\n\n"
            "Early/late-game members unlocked out of sequence can appear in story scenes early. "
            "After checking the in-game party menu, make an in-game save (or leave/reload the area).\n\n"
            "Continue?"
        )
        if not messagebox.askyesno("Add All Party Members", prompt):
            return
        self._auto_busy = True
        self.party_info_var.set("Adding all party members to live SaveData (writing pre-edit quicksave)...")

        def worker() -> None:
            try:
                res = self.state.add_all_party_members(include_group_chat=include_chat)
                self.root.after(0, lambda r=res: self._on_add_all_party_done(r))
            except Exception as exc:
                err = str(exc)
                self.root.after(0, lambda e=err: self._on_add_all_party_error(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_add_all_party_done(self, res: PartyUnlockResult) -> None:
        self._auto_busy = False
        self._refresh_quicksave_list()
        self._refresh_party_status(silent=True)
        self._refresh_readouts()
        self.party_info_var.set(
            f"Unlocked all 9 party members: mask 0x{res.mask_before:03X} -> 0x{res.mask_after:03X}, "
            f"{len(res.flag_changes)} story flag(s) applied. Backup: {res.backup_bin_path.name}"
        )
        messagebox.showinfo(
            "All Party Members Added",
            "All 9 playable Phantom Thieves are now set in the live SaveData.\n\n"
            f"Party mask: 0x{res.mask_before:03X} -> 0x{res.mask_after:03X}\n"
            f"Flags written: {len(res.flag_changes)}"
            f" | Group chat: {'yes' if res.group_chat_added else 'left untouched'}\n"
            f"Pre-edit backup: {res.backup_bin_path}\n\n"
            "Make an in-game save (or leave/reload the area) and check the party menu / Thieves Den. "
            "If anything looks wrong, restore the pre-edit quicksave from the list.",
        )

    def _on_add_all_party_error(self, err: str) -> None:
        self._auto_busy = False
        self._refresh_party_status(silent=True)
        self.party_info_var.set(f"Add-all-party failed (original SaveData restored): {err}")
        messagebox.showerror("Add Party Failed", err)

    # ------------------------------------------------------------------
    # Give Level 99 handlers (Stats / Personas live block)
    # ------------------------------------------------------------------
    @staticmethod
    def _format_level_state_line(st: CharacterLevelState) -> str:
        role = "Joker" if st.slot is None else f"Slot {st.slot + 1}"
        if st.slot is None:
            status = "ready" if st.initialized else "INVALID (expected Lv 1-99)"
        elif not st.in_party:
            status = "not joined - skip"
        elif not st.initialized:
            status = "blank/uninitialized - skip"
        else:
            status = "joined"
        if status in ("ready", "joined"):
            exp_tag = (
                "EXP >= Lv99 threshold"
                if st.exp >= LEVEL_99_EXP
                else f"EXP below Lv99 by {LEVEL_99_EXP - st.exp:,}"
            )
        else:
            exp_tag = "untouched"
        pid = f"  persona=0x{st.persona_id:04X}" if st.slot is not None else ""
        return (
            f"{st.name:<26} {role:<7} Lv {st.level:>3}  EXP {st.exp:>10,}"
            f"{pid}  [{status}; {exp_tag}]"
        )

    @staticmethod
    def _format_level_result_lines(res: Level99Result) -> List[str]:
        lines: List[str] = []
        for e in res.edits:
            tag = "CHANGED" if e.changed else "already max"
            lines.append(
                f"{e.name:<26} Lv {e.level_before:>3} -> Lv {e.level_after:>3}   "
                f"EXP {e.exp_before:>10,} -> {e.exp_after:>10,}   [{tag}]"
            )
        for name, reason in res.skipped:
            lines.append(f"{name:<26} skipped: {reason}")
        return lines

    def _on_check_levels(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first and load a save in-game.")
            return
        if not self.state.bitflag_array_base:
            messagebox.showinfo(
                "Auto-Find First", "Run AUTO-FIND BITFLAG BASE first (Auto Palace & Save tab)."
            )
            return
        try:
            states = self.state.character_level_states()
        except Exception as exc:
            err = str(exc)
            self.level_info_var.set(f"Level check failed: {err}")
            messagebox.showerror("Level Check Failed", err)
            return
        lines = [self._format_level_state_line(st) for st in states]
        self._set_listbox_lines(self.level_listbox, lines, width=150)
        joined = sum(1 for st in states if st.in_party)
        ready = sum(1 for st in states if st.in_party and st.initialized)
        self.level_info_var.set(
            f"Live Stats/Personas base 0x{states[0].group_address:X}: {ready}/{joined} joined "
            f"character(s) editable; {sum(1 for st in states if st.level == LEVEL_CAP)} already Lv {LEVEL_CAP}."
        )

    def _on_give_level_99(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first and load a save in-game.")
            return
        if not self.state.bitflag_array_base:
            messagebox.showinfo(
                "Auto-Find First", "Run AUTO-FIND BITFLAG BASE first (Auto Palace & Save tab)."
            )
            return
        if self._auto_busy:
            return
        prompt = (
            "Give Level 99 to Joker and every joined Phantom Thief?\n\n"
            "  - Raises Level to 99 for Joker + party members whose party-mask bit is ON\n"
            "    and whose Stats/Personas group is initialized (level 1-98 -> 99).\n"
            "  - Raises EXP only up to the Lv 99 threshold (1,358,428) when lower;\n"
            "    any higher EXP is preserved. Nothing is ever lowered.\n"
            "  - Teammates' Level/EXP fields are shared with their equipped Persona,\n"
            "    so those Personas reach Lv 99 too. Joker's Persona stock is untouched.\n"
            "  - Unjoined or blank teammate groups are skipped without writing.\n\n"
            "A pre-edit quicksave (Stats/Personas region + SaveData) is written first. "
            "Every write is verified by readback, and the Stats/Personas region is restored "
            "automatically if anything fails.\n\n"
            "Afterwards, reopen the in-game menu / leave and reload the area or make an in-game "
            "save so the game refreshes displayed levels and derived HP/SP.\n\n"
            "Continue?"
        )
        if not messagebox.askyesno("Give Level 99", prompt):
            return
        self._auto_busy = True
        self.level_info_var.set(
            "Give Level 99: validating Stats/Personas, writing pre-edit quicksave, then raising levels..."
        )
        self.status_var.set("Give Level 99: writing pre-edit quicksave and editing Stats/Personas...")

        def worker() -> None:
            try:
                res = self.state.give_level_99()
                self.root.after(0, lambda r=res: self._on_give_level_99_done(r))
            except Exception as exc:
                err = str(exc)
                self.root.after(0, lambda e=err: self._on_give_level_99_error(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_give_level_99_done(self, res: Level99Result) -> None:
        self._auto_busy = False
        self._refresh_quicksave_list()
        lines = self._format_level_result_lines(res)
        self._set_listbox_lines(self.level_listbox, lines, width=150)
        changed = sum(1 for e in res.edits if e.changed)
        already = len(res.edits) - changed
        if res.backup_bin_path is not None:
            backup_text = str(res.backup_bin_path)
            info_backup = res.backup_bin_path.name
        else:
            backup_text = "none (no write was needed)"
            info_backup = "not needed"
        self.level_info_var.set(
            f"Give Level 99: {changed} changed, {already} already Lv{LEVEL_CAP}/EXP ok, "
            f"{len(res.skipped)} skipped. Backup: {info_backup}"
        )
        self.status_var.set(
            f"Give Level 99 complete: {changed} character(s) raised, {already} already max, "
            f"{len(res.skipped)} skipped."
        )
        preview = "\n".join(lines[:14])
        if len(lines) > 14:
            preview += f"\n... and {len(lines) - 14} more (see the Level 99 tab list)."
        if res.wrote:
            title = "Level 99 Applied"
            reminder = (
                "Open the in-game menu / leave and reload the area or make an in-game save so the "
                "game refreshes displayed levels and derived HP/SP.\n\n"
                f"If anything looks wrong, restore the pre-edit quicksave from the Auto Palace & Save tab:\n{backup_text}"
            )
        else:
            title = "Already Level 99"
            reminder = (
                "No character needed a level or EXP change; nothing was written and no backup was needed.\n\n"
                "If the in-game menu still shows old levels, leave/reload the area or reopen the menu."
            )
        messagebox.showinfo(
            title,
            f"{changed} character(s) changed | {already} already max | {len(res.skipped)} skipped\n\n"
            f"{preview}\n\n{reminder}",
        )

    def _on_give_level_99_error(self, err: str) -> None:
        self._auto_busy = False
        self.level_info_var.set(f"Give Level 99 failed (Stats/Personas region restored): {err}")
        self.status_var.set(f"Give Level 99 failed: {err}")
        try:
            states = self.state.character_level_states()
            lines = [self._format_level_state_line(st) for st in states]
            self._set_listbox_lines(self.level_listbox, lines, width=150)
        except Exception:
            pass
        messagebox.showerror(
            "Give Level 99 Failed",
            f"{err}\n\nNo level changes were kept; the original Stats/Personas bytes were restored.",
        )

    def _update_palace_bundle_info(self) -> None:
        idx = self.auto_palace_box.current()
        if idx < 0:
            idx = 0
        bundle = get_palace_bundle(idx)
        tag = "VERIFIED FLAGS" if bundle.confidence == "verified" else "EXPERIMENTAL"
        flag_lines = "; ".join(
            f"{spec.bit_id} {'ON' if spec.enabled else 'OFF'} ({spec.description})"
            for spec in bundle.flags
        )
        text = f"[{tag}] {flag_lines}\n{bundle.notes}"
        self.palace_bundle_info_var.set(text)
        self._set_listbox_lines(self.palace_bundle_info_listbox, text.splitlines(), max_lines=4)

    def _on_check_palace_flags(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if not self.state.bitflag_array_base:
            messagebox.showinfo("Auto-Find First", "Run AUTO-FIND BITFLAG BASE first.")
            return
        idx = max(0, self.auto_palace_box.current())
        try:
            states = self.state.palace_bundle_states(idx)
        except Exception as exc:
            messagebox.showerror("Flag Check Failed", str(exc))
            return
        parts = "; ".join(
            f"BIT {spec.bit_id}={'ON' if cur else 'OFF'} (want {'ON' if spec.enabled else 'OFF'})"
            for spec, cur in states
        )
        self._set_listbox_lines(
            self.palace_auto_result_listbox, [f"Current flags: {parts}"], max_lines=5
        )

    def _on_auto_complete_palace(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if self._auto_busy:
            return
        idx = max(0, self.auto_palace_box.current())
        bundle = get_palace_bundle(idx)
        tag = "VERIFIED" if bundle.confidence == "verified" else "EXPERIMENTAL"
        lines = "\n".join(
            f"  - BIT {spec.bit_id} = {'ON' if spec.enabled else 'OFF'}: {spec.description}"
            for spec in bundle.flags
        )
        prompt = (
            f"Auto-complete {bundle.label} [{tag}]?\n\n"
            f"Flags to apply to live SaveData:\n{lines}\n\n"
            f"Notes: {bundle.notes}\n\n"
            "A SaveData quicksave backup is written before editing. Story flags out of sequence "
            "can skip scenes or softlock; best used from the real world / after leaving the Palace.\n\n"
            "Continue?"
        )
        if not messagebox.askyesno("Auto-Complete Palace", prompt):
            return
        self._auto_busy = True
        self._set_listbox_lines(
            self.palace_auto_result_listbox, ["Applying palace flags and writing pre-edit backup..."]
        )

        def worker() -> None:
            try:
                res = self.state.complete_palace(idx)
                self.root.after(0, lambda r=res: self._on_auto_complete_done(r))
            except Exception as exc:
                err = str(exc)
                self.root.after(0, lambda e=err: self._on_auto_complete_error(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_auto_complete_done(self, res: PalaceCompletionResult) -> None:
        self._auto_busy = False
        self._refresh_readouts()
        self._refresh_quicksave_list()
        lines = [
            f"{'ON' if c.after else 'OFF'} (was {'ON' if c.before else 'OFF'}, "
            f"{'changed' if c.before != c.after else 'already set'})  BIT {c.bit_id}: {c.description}"
            for c in res.changes
        ]
        header = (
            f"Applied {len(res.changes)} flag(s) for {res.palace_label} [{res.confidence}]. "
            f"Backup: {res.backup_bin_path.name}"
        )
        self._set_listbox_lines(self.palace_auto_result_listbox, [header] + lines, max_lines=7)

    def _on_auto_complete_error(self, err: str) -> None:
        self._auto_busy = False
        self._set_listbox_lines(
            self.palace_auto_result_listbox, [f"Auto-complete failed: {err}"], max_lines=5
        )
        messagebox.showerror("Auto-Complete Failed", err)

    def _format_quicksave_line(self, snap: SaveDataSnapshot) -> str:
        s = snap.summary or {}
        try:
            when = datetime.fromisoformat(snap.created_at).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            when = snap.created_at or "?"
        parts = [f"{when} | {snap.label}"]
        money = s.get("money")
        if isinstance(money, int):
            parts.append(f"¥{money:,}")
        if "day" in s:
            parts.append(f"Day {s.get('day')}")
        if s.get("difficulty_name"):
            parts.append(str(s.get("difficulty_name")))
        playtime = s.get("playtime_seconds")
        if isinstance(playtime, int):
            parts.append(f"playtime {playtime // 3600}h {(playtime % 3600) // 60:02d}m")
        parts.append(f"({snap.bin_path.name})")
        return " | ".join(parts)

    def _refresh_quicksave_list(self) -> None:
        self.quicksave_listbox.delete(0, tk.END)
        try:
            entries = self.state.list_quicksaves()
        except Exception:
            entries = []
        self._quicksave_entries = entries
        for snap in entries:
            self.quicksave_listbox.insert(tk.END, self._format_quicksave_line(snap))
        if not entries:
            self.quicksave_info_var.set(
                "No snapshots yet. QUICK-SAVE writes a .bin + .json pair into the folder shown on the right."
            )
        else:
            self.quicksave_info_var.set(
                f"{len(entries)} snapshot(s). Select one and click RESTORE (double-click also restores, with confirmation)."
            )

    def _on_quicksave_ui(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if self._auto_busy:
            return
        try:
            snap = self.state.quicksave(label="manual")
        except Exception as exc:
            messagebox.showerror("Quick-Save Failed", str(exc))
            return
        self._refresh_quicksave_list()
        s = snap.summary or {}
        summary = ""
        if s:
            summary = (
                f"\n\nCaptured: ¥{s.get('money', 0):,} | Day {s.get('day')} | "
                f"{s.get('difficulty_name')} | {s.get('first_name')} {s.get('last_name')}"
            )
        self.quicksave_info_var.set(f"Saved snapshot: {snap.bin_path.name}")
        messagebox.showinfo(
            "SaveData Checkpoint Saved",
            f"Saved live SaveData snapshot:\n{snap.bin_path}{summary}\n\n"
            "This is an in-memory checkpoint, not a native save slot. Use the in-game save to persist.",
        )

    def _on_restore_quicksave_ui(self) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if self._auto_busy:
            return
        sel = self.quicksave_listbox.curselection()
        if not sel:
            messagebox.showinfo("Select Snapshot", "Select a snapshot in the list first.")
            return
        idx = sel[0]
        if idx >= len(self._quicksave_entries):
            return
        snap = self._quicksave_entries[idx]
        if not messagebox.askyesno(
            "Restore SaveData Snapshot",
            f"Restore SaveData from snapshot?\n\n{self._format_quicksave_line(snap)}\n\n"
            "What happens:\n"
            "  - The live SaveData block (money, flags, date, social stats, etc.) is overwritten with the snapshot.\n"
            "  - v2 snapshots also restore the Stats/Personas region (character levels, EXP, personas).\n"
            "  - The current state is backed up automatically first.\n"
            "  - Your character's current scene/position is NOT rolled back.\n"
            "  - Nothing is written to your save slot until you make an in-game save.\n\n"
            "After restoring, reload/leave the area or return to the title screen for a clean state.\n\n"
            "Continue?",
        ):
            return
        try:
            res = self.state.restore_quicksave(snap)
        except Exception as exc:
            messagebox.showerror("Restore Failed", str(exc))
            return
        self._refresh_quicksave_list()
        self._refresh_readouts()
        self.quicksave_info_var.set(
            f"Restored {snap.bin_path.name} ({res.changed_bytes:,} bytes changed); "
            f"pre-restore backup: {res.backup_bin_path.name}"
        )
        messagebox.showinfo(
            "Snapshot Restored",
            f"Restored {snap.bin_path.name}\n"
            f"Bytes written: {res.bytes_written:,} | Changed: {res.changed_bytes:,} | Verified: {res.verified}\n"
            f"Pre-restore backup:\n{res.backup_bin_path}\n\n"
            "Reload/leave the area or make an in-game save to persist.",
        )

    def _run_exact_scan(self, bucket: str, raw_val: str, vtype: str, first: bool) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if self._scanning:
            return
        try:
            target: float | int = (
                float(raw_val.strip()) if vtype in ("float", "double") else int(raw_val.strip().replace(",", ""))
            )
        except ValueError:
            messagebox.showerror("Invalid Value", f"Cannot parse {raw_val!r} as {vtype}.")
            return
        if not first and not self.exact_candidates[bucket]:
            messagebox.showinfo("No Candidates", "Run First Scan first.")
            return

        self._scanning = True
        self._set_scan_info(bucket, "Scanning P5R.exe memory...")

        def worker() -> None:
            try:
                if first:
                    hits = self.memory.scan_exact(target, value_type=vtype)
                else:
                    hits = self.memory.filter_addresses(self.exact_candidates[bucket], target, value_type=vtype)
                self.root.after(0, lambda: self._on_exact_done(bucket, vtype, hits))
            except Exception as exc:
                self.root.after(0, lambda: self._on_scan_err(bucket, str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_exact_done(self, bucket: str, vtype: str, hits: List[int]) -> None:
        self._scanning = False
        self.exact_candidates[bucket] = hits
        lb = self._get_exact_listbox(bucket)
        lb.delete(0, tk.END)
        for addr in hits[:200]:
            try:
                val = self.memory.read_value(addr, vtype)
                lb.insert(tk.END, f"0x{addr:012X}  ->  {val}")
            except Exception:
                lb.insert(tk.END, f"0x{addr:012X}")

        msg = f"Found {len(hits):,} match(es)."
        if len(hits) == 1:
            slot = {
                "yen": self.state.yen,
                "hp": self.state.joker_hp,
                "sp": self.state.joker_sp,
                "security": self.state.palace_security,
            }.get(bucket)
            if slot:
                slot.address = hits[0]
                msg += f" Auto-bound {slot.name} to 0x{hits[0]:X}!"
        self._set_scan_info(bucket, msg)

    def _on_scan_err(self, bucket: str, err: str) -> None:
        self._scanning = False
        self._set_scan_info(bucket, f"Scan error: {err}")

    def _get_exact_listbox(self, bucket: str) -> tk.Listbox:
        return {
            "yen": self.yen_listbox,
            "hp": self.hp_listbox,
            "sp": self.sp_listbox,
            "security": self.sec_listbox,
        }[bucket]

    def _set_scan_info(self, bucket: str, msg: str) -> None:
        var = {
            "yen": self.yen_scan_info,
            "hp": self.hp_scan_info,
            "sp": self.sp_scan_info,
            "security": self.sec_scan_info,
            "social": self.social_scan_info,
            "palace": self.palace_scan_info,
        }[bucket]
        var.set(msg)

    def _capture_diff_snapshot(self, bucket: str) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if self._scanning:
            return
        self._scanning = True
        self._set_scan_info(bucket, "Capturing memory snapshot...")

        def worker() -> None:
            try:
                scoped = bool(self.state.bitflag_array_base)
                snap = self.state.capture_diff_snapshot()
                self.diff_snapshots[bucket] = snap
                self.diff_candidates[bucket] = []
                total_mb = sum(len(b) for b in snap.values()) / (1024 * 1024)
                scope = "SaveData block" if scoped else "writable memory (images first)"
                self.root.after(
                    0,
                    lambda: self._on_snap_done(
                        bucket,
                        f"Snapshot ready from {scope} ({total_mb:.2f} MB, {len(snap)} region(s)). "
                        "Now trigger the change in-game.",
                    ),
                )
            except Exception as exc:
                self.root.after(0, lambda: self._on_scan_err(bucket, str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_snap_done(self, bucket: str, msg: str) -> None:
        self._scanning = False
        self._set_scan_info(bucket, msg)

    def _run_diff_filter(self, bucket: str, mode: str, vtype: str) -> None:
        if not self.memory.is_attached:
            messagebox.showwarning("Not Attached", "Attach to P5R.exe first.")
            return
        if self._scanning:
            return
        snap = self.diff_snapshots[bucket]
        cands = self.diff_candidates[bucket]
        if snap is None and not cands:
            messagebox.showinfo("Snapshot Required", "Click Snapshot first.")
            return

        self._scanning = True
        self._set_scan_info(bucket, f"Filtering ({mode})...")

        def worker() -> None:
            try:
                if snap is not None:
                    res = self.memory.diff_snapshot(snap, mode=mode, value_type=vtype)
                    self.diff_snapshots[bucket] = None
                else:
                    res = self.memory.filter_candidates_by_diff(cands, mode=mode, value_type=vtype)
                self.diff_candidates[bucket] = res
                self.root.after(0, lambda: self._on_diff_done(bucket, res))
            except Exception as exc:
                self.root.after(0, lambda: self._on_scan_err(bucket, str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_diff_done(self, bucket: str, res: List[Tuple[int, float | int]]) -> None:
        self._scanning = False
        lb = self.social_listbox if bucket == "social" else self.palace_listbox
        lb.delete(0, tk.END)
        for addr, val in res[:200]:
            lb.insert(tk.END, f"0x{addr:012X}  ->  {val}")
        self._set_scan_info(bucket, f"Found {len(res):,} {bucket} candidate(s).")

    # ------------------------------------------------------------------
    # Bindings & Actions
    # ------------------------------------------------------------------
    def _bind_exact_from_listbox(self, bucket: str, lb: tk.Listbox, slot: CheatSlot) -> None:
        sel = lb.curselection()
        if not sel:
            return
        slot.address = self.exact_candidates[bucket][sel[0]]
        self._refresh_readouts()

    def _bind_manual_slot(self, slot: CheatSlot, raw: str) -> None:
        try:
            slot.address = parse_hex_or_int(raw)
            self._refresh_readouts()
        except ValueError as exc:
            messagebox.showerror("Invalid Address", str(exc))

    def _bind_selected_social_diff(self) -> None:
        sel = self.social_listbox.curselection()
        if not sel:
            messagebox.showinfo("Select Address", "Select a social stat candidate first.")
            return
        addr, _ = self.diff_candidates["social"][sel[0]]
        key = self.social_target_box.get()
        slot = self.state.social_stats[key]
        slot.address = addr
        slot.frozen = False
        self.social_scan_info.set(f"Bound {SOCIAL_STAT_LABELS[key]} -> 0x{addr:X}")
        self._refresh_readouts()

    def _toggle_selected_palace_byte(self, _evt=None) -> None:
        sel = self.palace_listbox.curselection()
        if not sel:
            return
        addr, val = self.diff_candidates["palace"][sel[0]]
        new_val = 0 if int(val) else 1
        try:
            self.memory.write_value(addr, new_val, "uint8")
            self.diff_candidates["palace"][sel[0]] = (addr, new_val)
            self.palace_scan_info.set(f"Toggled 0x{addr:X} -> {new_val}")
        except Exception as exc:
            messagebox.showerror("Write Failed", str(exc))

    def _bind_bitbase(self) -> None:
        try:
            self.state.bitflag_array_base = parse_hex_or_int(self.bitbase_entry.get())
            self.palace_scan_info.set(f"Bitflag Base set to 0x{self.state.bitflag_array_base:X}")
        except ValueError as exc:
            messagebox.showerror("Invalid Base", str(exc))

    def _bitflag_action(self, action: str) -> None:
        try:
            bit_id = int(self.bitid_entry.get().strip())
            if action == "check":
                val = self.state.read_bitflag(bit_id)
                self.palace_scan_info.set(f"BIT_CHK({bit_id}) = {int(val)}")
            elif action == "on":
                self.state.write_bitflag(bit_id, True)
                self.palace_scan_info.set(f"BIT_ON({bit_id}) applied.")
            else:
                self.state.write_bitflag(bit_id, False)
                self.palace_scan_info.set(f"BIT_OFF({bit_id}) applied.")
        except Exception as exc:
            messagebox.showerror("Bitflag Error", str(exc))

    def _show_p5rpc_snippet(self) -> None:
        try:
            bit_id = int(self.bitid_entry.get().strip() or "0")
        except ValueError:
            bit_id = 0
        code = generate_p5rpc_palace_cs(bit_id, self.palace_box.get())
        win = tk.Toplevel(self.root)
        win.title("Reloaded-II (p5rpc.lib) Palace Helper C#")
        win.geometry("640x360")
        txt = tk.Text(win, bg=BG_INPUT, fg=TEXT_PRIMARY, font=("Consolas", 9))
        txt.pack(fill="both", expand=True)
        txt.insert("1.0", code)

    def _on_give_inf_yen(self) -> None:
        if not self.memory.is_attached or not self.state.yen.is_bound():
            messagebox.showinfo("Bind Yen First", "Attach to P5R.exe and scan/bind your Yen address first.")
            return
        try:
            val = self.state.give_inf_yen()
            self.freeze_yen_var.set(True)
            self.yen_display_var.set(f"Current Yen: {val:,} ¥ (INF FROZEN)")
        except Exception as exc:
            messagebox.showerror("Inf Yen Error", str(exc))

    def _social_stat_readback(
        self, expected: Dict[str, int]
    ) -> Tuple[Dict[str, int], List[str]]:
        """Read each edited social stat back and list any that did not reach the target."""
        actual: Dict[str, int] = {}
        mismatched: List[str] = []
        for key, target in expected.items():
            slot = self.state.social_stats[key]
            try:
                value = int(self.state.read_slot(slot))
            except Exception:
                value = -1
            actual[key] = value
            if value < target:
                mismatched.append(key)
        return actual, mismatched

    def _report_social_result(self, expected: Dict[str, int], prefix: str) -> None:
        actual, mismatched = self._social_stat_readback(expected)
        summary = ", ".join(
            f"{SOCIAL_STAT_LABELS[key]}={actual[key]}" for key in expected
        )
        if mismatched:
            names = ", ".join(SOCIAL_STAT_LABELS[key] for key in mismatched)
            self.status_var.set(f"{prefix}: verification FAILED for {names} (read back {summary})")
            messagebox.showwarning(
                "Social Stats",
                f"Write verification failed for: {names}\nRead back: {summary}\n\n"
                "Try Auto-Attach again, then close and reopen the in-game Stats screen.",
            )
            return
        self.status_var.set(
            f"{prefix}: {summary}. Close/reopen the in-game Stats screen to refresh ranks."
        )

    def _on_max_social_stat(self, stat_key: str) -> None:
        try:
            value = self.state.max_social_stat(stat_key)
            self._refresh_readouts()
            self._report_social_result(
                {stat_key: value}, f"{SOCIAL_STAT_LABELS[stat_key]} max"
            )
        except Exception as exc:
            messagebox.showerror(SOCIAL_STAT_LABELS.get(stat_key, stat_key), str(exc))

    def _on_max_all_social(self) -> None:
        try:
            result = self.state.max_all_social_stats()
            self._refresh_readouts()
            self._report_social_result(result, "Max all social stats")
        except Exception as exc:
            messagebox.showerror("Social Stats", str(exc))

    def _on_full_heal(self) -> None:
        healed = False
        for slot in (self.state.joker_hp, self.state.joker_sp):
            if slot.is_bound():
                self._write_slot_value(slot, 999)
                healed = True
        if not healed:
            messagebox.showinfo("Bind HP/SP", "Scan and bind Joker HP and/or SP first.")

    def _add_slot_delta(self, slot: CheatSlot, delta: float | int) -> None:
        try:
            self.state.add_to_slot(slot, delta)
            self._refresh_readouts()
        except Exception as exc:
            messagebox.showerror(slot.name, str(exc))

    def _write_slot_value(self, slot: CheatSlot, value: float | int) -> None:
        try:
            self.state.write_slot(slot, value)
            self._refresh_readouts()
        except Exception as exc:
            messagebox.showerror(slot.name, str(exc))

    def _toggle_freeze(self, slot: CheatSlot, var: tk.BooleanVar) -> None:
        try:
            self.state.set_freeze(slot, var.get())
        except Exception as exc:
            var.set(False)
            messagebox.showerror(slot.name, str(exc))

    # ------------------------------------------------------------------
    # Refresh, Hotkeys, Profiles
    # ------------------------------------------------------------------
    def _refresh_readouts(self) -> None:
        if not self.memory.is_attached:
            return
        if self.state.yen.is_bound():
            try:
                v = int(self.state.read_slot(self.state.yen))
                suffix = " (FROZEN)" if self.state.yen.frozen else ""
                self.yen_display_var.set(f"Current Yen: {v:,} ¥{suffix}")
                self.yen_addr_var.set(f"Address: 0x{self.state.yen.address:X}")
            except Exception:
                self.yen_display_var.set("Current Yen: <Read Error>")

        for key, slot in self.state.social_stats.items():
            max_pts = get_social_max_points(key)
            if slot.is_bound():
                try:
                    pts = int(self.state.read_slot(slot))
                    rank = get_social_rank(key, pts)
                    self.social_vars[key].set(
                        f"{SOCIAL_STAT_LABELS[key]}: {pts} pts (Rank {rank}/5)  [0x{slot.address:X}]"
                    )
                except Exception:
                    self.social_vars[key].set(f"{SOCIAL_STAT_LABELS[key]}: <Read Error>")
            else:
                self.social_vars[key].set(f"{SOCIAL_STAT_LABELS[key]}: -- (Max Rank 5 = {max_pts} pts)")

        for prefix, var, slot in (
            ("Joker HP", self.hp_var, self.state.joker_hp),
            ("Joker SP", self.sp_var, self.state.joker_sp),
            ("Palace Security", self.sec_var, self.state.palace_security),
        ):
            if slot.is_bound():
                try:
                    val = int(self.state.read_slot(slot))
                    unit = "%" if prefix == "Palace Security" else ""
                    var.set(f"{prefix}: {val}{unit}  (0x{slot.address:X})")
                except Exception:
                    var.set(f"{prefix}: <Read Error>")

    def _schedule_refresh(self) -> None:
        self.state.tick_freezes()
        self._refresh_readouts()
        self.root.after(250, self._schedule_refresh)

    def _schedule_hotkey_poll(self) -> None:
        if self.hotkeys_var.get():
            if is_key_just_pressed(VK_F1):
                if self._window_hidden:
                    self.root.deiconify()
                    self._window_hidden = False
                else:
                    self.root.withdraw()
                    self._window_hidden = True
            if is_key_just_pressed(VK_F2) and self.memory.is_attached and self.state.yen.is_bound():
                self._on_give_inf_yen()
            if is_key_just_pressed(VK_F3) and self.memory.is_attached:
                for slot in (self.state.joker_hp, self.state.joker_sp):
                    if slot.is_bound():
                        try:
                            self.state.write_slot(slot, 999)
                        except Exception:
                            pass
                self._refresh_readouts()
        self.root.after(120, self._schedule_hotkey_poll)

    def _save_profile_ui(self) -> None:
        path = self.state.save_profile()
        messagebox.showinfo("Saved", f"Saved P5R addresses to:\n{path}")

    def _load_profile_ui(self) -> None:
        try:
            self.state.load_profile()
            self.freeze_yen_var.set(self.state.yen.frozen)
            self.freeze_hp_var.set(self.state.joker_hp.frozen)
            self.freeze_sp_var.set(self.state.joker_sp.frozen)
            self.freeze_sec_var.set(self.state.palace_security.frozen)
            self._refresh_readouts()
        except FileNotFoundError:
            messagebox.showinfo("No Profile", "No saved P5R profile found yet.")
        except Exception as exc:
            messagebox.showerror("Load Error", str(exc))

    def _load_saved_profile_silently(self) -> None:
        if self.state.profile_path.exists():
            try:
                self.state.load_profile()
            except Exception:
                pass

    def _on_close(self) -> None:
        self._save_window_settings_ui()
        self.memory.detach()
        self.root.destroy()


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not ensure_admin(argv=args):
        return 0
    root = tk.Tk()
    P5RModMenuApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
