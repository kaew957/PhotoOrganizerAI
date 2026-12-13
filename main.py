"""PhotoOrganizerAI Desktop Application (CustomTkinter 2-Tab UI: Real-time Gallery Review + 30-Day Trash + Scan History)."""

from __future__ import annotations

from collections import OrderedDict
import math
import threading
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

import config
from core.platform_utils import open_path, reveal_in_file_manager
from core.ui_backend import ctk, filedialog, messagebox, ttk
from core.cache_manager import CacheManager, normalize_path_key
from core.models import (
    PhotoRecord,
    PipelineResult,
    ResumeSummary,
    ScanSession,
    SessionFileRecord,
    TaskSelection,
)
from core.pipeline import PhotoPipeline
from core.trash_manager import TrashManager, estimate_records_total_bytes, format_bytes
from core.ui_dialogs import ImageZoomDialog, TrashDialog

ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")

TAB_ORGANIZER = "คัดแยกรูปภาพ (Organizer)"
TAB_HISTORY = "ประวัติการสแกน & ค้นหา (Scan History)"

# Gallery category tabs in requested display order
GALLERY_CATEGORIES: list[tuple[str, str, str, bool]] = [
    # (category_key, short_label, accent_color, default_checked)
    (config.FOLDER_BLURRY_OR_CLOSED_EYES, "Blurry / Closed Eyes", "#dc2626", True),
    (config.FOLDER_DUPLICATES, "Duplicates", "#d97706", True),
    (config.FOLDER_REVIEW_SETS, "Review Sets", "#2563eb", False),
    (config.FOLDER_BEST_PICKS, "Best Picks", "#16a34a", False),
]

AUTO_CHECK_CATEGORIES = {
    config.FOLDER_BLURRY_OR_CLOSED_EYES,
    config.FOLDER_DUPLICATES,
}

GALLERY_PAGE_SIZE = 48
GALLERY_COLUMNS = 4
THUMB_CACHE_MAX_SIZE = 200
SEARCH_DEBOUNCE_MS = 250

HISTORY_CATEGORY_OPTIONS: dict[str, str] = {
    "ทั้งหมด (All)": "ALL",
    "Best Picks": config.FOLDER_BEST_PICKS,
    "Review Sets": config.FOLDER_REVIEW_SETS,
    "Duplicates": config.FOLDER_DUPLICATES,
    "Blurry / Closed Eyes": config.FOLDER_BLURRY_OR_CLOSED_EYES,
}

CATEGORY_DISPLAY_MAP: dict[str, str] = {
    config.FOLDER_BEST_PICKS: "Best Pick",
    config.FOLDER_REVIEW_SETS: "Review Set",
    config.FOLDER_DUPLICATES: "Duplicate",
    config.FOLDER_BLURRY_OR_CLOSED_EYES: "Blurry / Closed Eyes",
    "Passed": "Passed (ไม่ถูกคัดออก)",
    "Trashed": "อยู่ในถังขยะ 30 วัน",
    "Deleted": "ลบถาวรแล้ว",
}

STATUS_COLOR_MAP: dict[str, str] = {
    "Completed": "#16a34a",
    "Paused": "#d97706",
    "Stopped": "#dc2626",
    "Running": "#2563eb",
}


class PhotoOrganizerApp(ctk.CTk):
    """Two-tab Desktop UI: Tab 1 Organizer (Real-time Gallery + 30-Day Trash) & Tab 2 Scan History."""

    def __init__(
        self,
        cache_db_path: Path | str = config.CACHE_DB_PATH,
        trash_dir: Path | str = config.TRASH_DIR,
    ) -> None:
        super().__init__()

        self.title("PhotoOrganizerAI — Real-time Gallery Review, 30-Day Trash & Scan History")
        self.geometry("1380x860")
        self.minsize(1160, 720)

        # Cache, Trash & Pipeline
        self._cache_manager = CacheManager(db_path=cache_db_path)
        self._trash_manager = TrashManager(self._cache_manager, trash_dir=trash_dir)
        self._pipeline = PhotoPipeline(cache_manager=self._cache_manager)

        # Auto-purge expired (>30 days) files in _Trash_30Days on every startup
        startup_purge = self._trash_manager.purge_expired()

        # Organizer settings vars
        self._input_var = ctk.StringVar(value="")
        self._output_var = ctk.StringVar(value="")
        self._blur_var = ctk.DoubleVar(value=config.DEFAULT_BLUR_THRESHOLD)
        self._mode_var = ctk.StringVar(value="Copy")
        initial_status = "Ready — เลือกโฟลเดอร์ Input/Output และขั้นตอนที่ต้องการแล้วกด Start"
        if startup_purge.succeeded_count > 0:
            initial_status = (
                f"ล้างไฟล์ในถังขยะที่ครบ {config.TRASH_RETENTION_DAYS} วันอัตโนมัติแล้ว "
                f"{startup_purge.succeeded_count:,} ไฟล์ (คืนพื้นที่ {format_bytes(startup_purge.bytes_affected)})"
            )
        self._status_var = ctk.StringVar(value=initial_status)
        self._resume_banner_var = ctk.StringVar(value="")

        # Modular Task Checkboxes (all checked by default)
        self._task_blur_var = ctk.BooleanVar(value=True)
        self._task_dup_var = ctk.BooleanVar(value=True)
        self._task_group_var = ctk.BooleanVar(value=True)

        self._run_state: str = "idle"  # "idle" | "running" | "paused"
        self._resume_summary: ResumeSummary = ResumeSummary()
        self._worker_thread: Optional[threading.Thread] = None
        self._last_result: Optional[PipelineResult] = None

        # Real-time Gallery state
        self._active_gallery_cat: str = config.FOLDER_BLURRY_OR_CLOSED_EYES
        self._gallery_items: dict[str, list[PhotoRecord]] = {cat: [] for cat, _, _, _ in GALLERY_CATEGORIES}
        self._gallery_index_by_key: dict[str, tuple[str, PhotoRecord]] = {}
        self._selected_map: dict[str, bool] = {}  # record_key -> checked bool
        self._gallery_check_vars: dict[str, ctk.BooleanVar] = {}
        self._gallery_card_frames: dict[str, ctk.CTkFrame] = {}
        self._focused_record_key: Optional[str] = None
        self._gallery_page: int = 0
        self._thumb_cache: OrderedDict[str, ctk.CTkImage] = OrderedDict()
        self._thumb_cache_max_size: int = THUMB_CACHE_MAX_SIZE
        self._cat_tab_buttons: dict[str, ctk.CTkButton] = {}

        # Scan History tab state
        self._history_search_var = ctk.StringVar(value="")
        self._history_search_after_id: Optional[str] = None
        self._history_category_var = ctk.StringVar(value="ทั้งหมด (All)")
        self._history_sessions: list[ScanSession] = []
        self._session_cards: dict[int, ctk.CTkFrame] = {}
        self._selected_session: Optional[ScanSession] = None
        self._history_files: list[SessionFileRecord] = []
        self._history_files_by_iid: dict[str, SessionFileRecord] = {}
        self._selected_history_file: Optional[SessionFileRecord] = None
        self._history_thumb_img: Optional[ctk.CTkImage] = None

        # Top layout: Header Bar (with 30-Day Trash button) + 2-Tab View
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        self._build_top_header_bar()

        self._tabview = ctk.CTkTabview(self, corner_radius=12, command=self._on_tab_changed)
        self._tabview.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))

        self._tab_organizer = self._tabview.add(TAB_ORGANIZER)
        self._tab_history = self._tabview.add(TAB_HISTORY)

        self._build_organizer_tab(self._tab_organizer)
        self._build_history_tab(self._tab_history)

        self._refresh_trash_button()

        # Live reactive bindings
        self._input_var.trace_add("write", lambda *_: self._refresh_resume_banner())
        self._history_search_var.trace_add("write", lambda *_: self._schedule_history_search_refresh())
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ==================================================================
    # TOP HEADER BAR (App Title + 30-Day Trash Button)
    # ==================================================================
    def _build_top_header_bar(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 0))
        header.grid_columnconfigure(0, weight=0)
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text=f"PhotoOrganizerAI v{config.APP_VERSION_NAME}",
            font=ctk.CTkFont(size=18, weight="bold"),
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))

        edition_color = ("#d97706", "#f59e0b") if config.IS_32BIT else ("#16a34a", "#22c55e")
        edition_icon = "🪶" if config.IS_32BIT else "⚡"
        self._arch_badge_label = ctk.CTkLabel(
            header,
            text=f"{edition_icon} {config.RUNTIME_EDITION_LABEL}",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=edition_color,
            anchor="w",
        )
        self._arch_badge_label.grid(row=0, column=1, sticky="w")

        self._btn_open_trash = ctk.CTkButton(
            header,
            text="🗑 ถังขยะ (Trash: 0 ไฟล์)",
            height=32,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("#ea580c", "#c2410c"),
            hover_color=("#c2410c", "#9a3412"),
            command=self.open_trash_dialog,
        )
        self._btn_open_trash.grid(row=0, column=2, sticky="e")

    def _refresh_trash_button(self) -> None:
        summary = self._trash_manager.get_trash_summary()
        if summary.item_count == 0:
            self._btn_open_trash.configure(text="🗑 ถังขยะ (Trash: ว่าง)")
        else:
            days = summary.min_days_remaining if summary.min_days_remaining is not None else config.TRASH_RETENTION_DAYS
            self._btn_open_trash.configure(
                text=f"🗑 ถังขยะ (Trash: {summary.item_count:,} ไฟล์ • เหลือ {days} วัน)"
            )

    def open_trash_dialog(self) -> TrashDialog:
        dlg = TrashDialog(
            master=self,
            trash_manager=self._trash_manager,
            on_changed_callback=self._on_trash_changed,
        )
        dlg.focus()
        return dlg

    def _on_trash_changed(self) -> None:
        self._refresh_trash_button()
        if self._tabview.get() == TAB_HISTORY:
            self.refresh_history_view()

    # ==================================================================
    # TAB 1: ORGANIZER (LEFT CONTROLS + RIGHT REAL-TIME GALLERY)
    # ==================================================================
    def _build_organizer_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=0, minsize=395)
        parent.grid_columnconfigure(1, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        self._build_left_panel(parent)
        self._build_right_panel(parent)

    def _build_left_panel(self, parent: ctk.CTkFrame) -> None:
        left = ctk.CTkFrame(parent, corner_radius=12)
        left.grid(row=0, column=0, sticky="nsew", padx=(4, 7), pady=6)
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            left,
            text="ตั้งค่าการคัดแยก (Controls)",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 4))

        scroll = ctk.CTkScrollableFrame(left, fg_color="transparent")
        scroll.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 6))
        scroll.grid_columnconfigure(0, weight=1)

        # 1. Input folder
        ctk.CTkLabel(
            scroll,
            text="1. โฟลเดอร์รูปภาพต้นทาง (Input)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=8, pady=(4, 4))

        in_row = ctk.CTkFrame(scroll, fg_color="transparent")
        in_row.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 10))
        in_row.grid_columnconfigure(0, weight=1)

        self._input_entry = ctk.CTkEntry(
            in_row,
            textvariable=self._input_var,
            placeholder_text="เลือกโฟลเดอร์รูปภาพ...",
        )
        self._input_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn_input = ctk.CTkButton(in_row, text="เลือก...", width=72, command=self._choose_input_dir)
        self._btn_input.grid(row=0, column=1)

        # 2. Output folder
        ctk.CTkLabel(
            scroll,
            text="2. โฟลเดอร์ปลายทาง (Output)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=2, column=0, sticky="w", padx=8, pady=(4, 4))

        out_row = ctk.CTkFrame(scroll, fg_color="transparent")
        out_row.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 12))
        out_row.grid_columnconfigure(0, weight=1)

        self._output_entry = ctk.CTkEntry(
            out_row,
            textvariable=self._output_var,
            placeholder_text="เลือกโฟลเดอร์ปลายทาง...",
        )
        self._output_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn_output = ctk.CTkButton(out_row, text="เลือก...", width=72, command=self._choose_output_dir)
        self._btn_output.grid(row=0, column=1)

        # 3. Modular Task Selection
        task_card = ctk.CTkFrame(scroll, corner_radius=10)
        task_card.grid(row=4, column=0, sticky="ew", padx=8, pady=(2, 12))
        task_card.grid_columnconfigure(0, weight=1)

        task_header = ctk.CTkFrame(task_card, fg_color="transparent")
        task_header.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        task_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            task_header,
            text="เลือกขั้นตอนการทำงาน (Select Tasks)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        shortcut_frame = ctk.CTkFrame(task_header, fg_color="transparent")
        shortcut_frame.grid(row=0, column=1, sticky="e")

        self._btn_tasks_all = ctk.CTkButton(
            shortcut_frame,
            text="เลือกทั้งหมด (All)",
            width=100,
            height=24,
            font=ctk.CTkFont(size=11),
            command=self.select_all_tasks,
        )
        self._btn_tasks_all.grid(row=0, column=0, padx=(0, 4))

        self._btn_tasks_clear = ctk.CTkButton(
            shortcut_frame,
            text="ล้าง (Clear)",
            width=74,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray85"),
            command=self.clear_task_selection,
        )
        self._btn_tasks_clear.grid(row=0, column=1)

        self._chk_task_blur = ctk.CTkCheckBox(
            task_card,
            text="1. คัดแยกรูปเบลอและหลับตา (Blur & Closed-Eye)",
            variable=self._task_blur_var,
            font=ctk.CTkFont(size=12),
            command=self._on_task_selection_change,
        )
        self._chk_task_blur.grid(row=1, column=0, sticky="w", padx=12, pady=(2, 6))

        self._chk_task_dup = ctk.CTkCheckBox(
            task_card,
            text="2. คัดแยกรูปซ้ำเป๊ะ (Exact Duplicate - pHash)",
            variable=self._task_dup_var,
            font=ctk.CTkFont(size=12),
            command=self._on_task_selection_change,
        )
        self._chk_task_dup.grid(row=2, column=0, sticky="w", padx=12, pady=(0, 6))

        task3_label = (
            "3. จัดกลุ่มเซ็ตและเลือกใบที่ดีที่สุด (Fast Visual - 32-bit Lite)"
            if config.IS_32BIT
            else "3. จัดกลุ่มเซ็ตและเลือกใบที่ดีที่สุด (SigLIP + MUSIQ)"
        )
        self._chk_task_group = ctk.CTkCheckBox(
            task_card,
            text=task3_label,
            variable=self._task_group_var,
            font=ctk.CTkFont(size=12),
            command=self._on_task_selection_change,
        )
        self._chk_task_group.grid(row=3, column=0, sticky="w", padx=12, pady=(0, 8))

        self._task_hint_label = ctk.CTkLabel(
            task_card,
            text="โหมด All-in-One: รันครบ 1 → 2 → 3 ตามลำดับ",
            font=ctk.CTkFont(size=11),
            text_color=("gray40", "gray70"),
        )
        self._task_hint_label.grid(row=4, column=0, sticky="w", padx=12, pady=(0, 10))

        # 4. Blur slider
        blur_header = ctk.CTkFrame(scroll, fg_color="transparent")
        blur_header.grid(row=5, column=0, sticky="ew", padx=8, pady=(2, 2))
        blur_header.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            blur_header,
            text="4. เกณฑ์ความเบลอ (Blur Threshold)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w")

        self._blur_value_label = ctk.CTkLabel(
            blur_header,
            text=f"{self._blur_var.get():.0f}",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=("#1f6aa5", "#60a5fa"),
        )
        self._blur_value_label.grid(row=0, column=1, sticky="e")

        self._blur_slider = ctk.CTkSlider(
            scroll,
            from_=config.BLUR_THRESHOLD_MIN,
            to=config.BLUR_THRESHOLD_MAX,
            number_of_steps=int((config.BLUR_THRESHOLD_MAX - config.BLUR_THRESHOLD_MIN) / 5),
            variable=self._blur_var,
            command=self._on_blur_slider_change,
        )
        self._blur_slider.grid(row=6, column=0, sticky="ew", padx=8, pady=(4, 2))

        ctk.CTkLabel(
            scroll,
            text="ค่าน้อย = คัดเฉพาะภาพเบลอมาก | ค่ามาก = เข้มงวดขึ้น",
            font=ctk.CTkFont(size=11),
            text_color=("gray45", "gray65"),
        ).grid(row=7, column=0, sticky="w", padx=8, pady=(0, 12))

        # 5. Copy / Move mode
        ctk.CTkLabel(
            scroll,
            text="5. โหมดจัดการไฟล์ (Copy / Move)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=8, column=0, sticky="w", padx=8, pady=(2, 6))

        self._mode_selector = ctk.CTkSegmentedButton(
            scroll,
            values=["Copy", "Move"],
            variable=self._mode_var,
        )
        self._mode_selector.grid(row=9, column=0, sticky="ew", padx=8, pady=(0, 10))

        # Info box
        info_box = ctk.CTkFrame(scroll, corner_radius=8)
        info_box.grid(row=10, column=0, sticky="ew", padx=8, pady=(2, 6))
        ctk.CTkLabel(
            info_box,
            text=(
                f"ค่าตั้งต้น (config.py)\n"
                f"• SigLIP ≥ {int(config.SIMILARITY_THRESHOLD * 100)}% | ช่วงเวลา ≤ {int(config.MAX_TIME_GAP_SECONDS)} วิ | pHash ≤ {config.PHASH_MAX_DISTANCE}\n"
                f"• พักไฟล์ถังขยะ: {config.TRASH_RETENTION_DAYS} วัน ({self._trash_manager.trash_dir.name})"
            ),
            justify="left",
            font=ctk.CTkFont(size=11),
            text_color=("gray30", "gray80"),
        ).pack(anchor="w", padx=10, pady=8)

        # Pinned action buttons
        btn_grid = ctk.CTkFrame(left, fg_color="transparent")
        btn_grid.grid(row=2, column=0, sticky="ew", padx=16, pady=(6, 6))
        btn_grid.grid_columnconfigure(0, weight=1, uniform="act")
        btn_grid.grid_columnconfigure(1, weight=1, uniform="act")

        self._btn_start = ctk.CTkButton(
            btn_grid,
            text="▶ Start",
            height=40,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._start_processing,
        )
        self._btn_start.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 6))

        self._btn_pause = ctk.CTkButton(
            btn_grid,
            text="⏸ หยุดชั่วคราว (Pause)",
            height=40,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color=("#d97706", "#b45309"),
            hover_color=("#b45309", "#92400e"),
            state="disabled",
            command=self._pause_processing,
        )
        self._btn_pause.grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 6))

        self._btn_resume = ctk.CTkButton(
            btn_grid,
            text="▶ ทำต่อ (Resume)",
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color=("#16a34a", "#15803d"),
            hover_color=("#15803d", "#166534"),
            state="disabled",
            command=self._resume_processing,
        )
        self._btn_resume.grid(row=1, column=0, sticky="ew", padx=(0, 4), pady=(0, 4))

        self._btn_cancel = ctk.CTkButton(
            btn_grid,
            text="■ หยุด/ยกเลิก (Stop)",
            height=36,
            fg_color=("gray65", "gray30"),
            hover_color=("#b91c1c", "#991b1b"),
            state="disabled",
            command=self._cancel_processing,
        )
        self._btn_cancel.grid(row=1, column=1, sticky="ew", padx=(4, 0), pady=(0, 4))

        util_grid = ctk.CTkFrame(left, fg_color="transparent")
        util_grid.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 12))
        util_grid.grid_columnconfigure(0, weight=1, uniform="util")
        util_grid.grid_columnconfigure(1, weight=1, uniform="util")

        self._btn_clear_cache = ctk.CTkButton(
            util_grid,
            text="🗑 ล้างแคช (Clear Cache)",
            height=34,
            fg_color="transparent",
            border_width=1,
            border_color=("#dc2626", "#ef4444"),
            text_color=("#b91c1c", "#fca5a5"),
            hover_color=("#fee2e2", "#450a0a"),
            command=self._clear_cache_action,
        )
        self._btn_clear_cache.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self._btn_open_output = ctk.CTkButton(
            util_grid,
            text="เปิดโฟลเดอร์ Output",
            height=34,
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray90"),
            state="disabled",
            command=self._open_output_folder,
        )
        self._btn_open_output.grid(row=0, column=1, sticky="ew", padx=(4, 0))

    def _build_right_panel(self, parent: ctk.CTkFrame) -> None:
        right = ctk.CTkFrame(parent, corner_radius=12)
        right.grid(row=0, column=1, sticky="nsew", padx=(7, 4), pady=6)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(3, weight=1)

        # Row 0: Resume Banner
        self._resume_banner_frame = ctk.CTkFrame(
            right,
            corner_radius=10,
            fg_color=("#fef3c7", "#422006"),
            border_width=1,
            border_color=("#f59e0b", "#d97706"),
        )
        self._resume_banner_label = ctk.CTkLabel(
            self._resume_banner_frame,
            textvariable=self._resume_banner_var,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("#92400e", "#fde68a"),
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self._resume_banner_label.pack(fill="x", padx=14, pady=8)
        self._resume_banner_frame.grid_remove()

        # Row 1: Progress Bar + Status
        prog_frame = ctk.CTkFrame(right, corner_radius=10)
        prog_frame.grid(row=1, column=0, sticky="ew", padx=12, pady=(10, 8))
        prog_frame.grid_columnconfigure(0, weight=1)

        self._status_label = ctk.CTkLabel(
            prog_frame,
            textvariable=self._status_var,
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w",
        )
        self._status_label.grid(row=0, column=0, sticky="ew", padx=14, pady=(8, 4))

        self._progress_bar = ctk.CTkProgressBar(prog_frame, height=12)
        self._progress_bar.set(0.0)
        self._progress_bar.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Row 2: 4 Compact Summary Cards
        cards_frame = ctk.CTkFrame(right, fg_color="transparent")
        cards_frame.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        for col in range(4):
            cards_frame.grid_columnconfigure(col, weight=1, uniform="cards")

        self._count_vars = {
            config.FOLDER_BEST_PICKS: ctk.StringVar(value="0"),
            config.FOLDER_REVIEW_SETS: ctk.StringVar(value="0"),
            config.FOLDER_DUPLICATES: ctk.StringVar(value="0"),
            config.FOLDER_BLURRY_OR_CLOSED_EYES: ctk.StringVar(value="0"),
        }
        card_specs = [
            (config.FOLDER_BLURRY_OR_CLOSED_EYES, "Blurry / Closed Eyes", "#dc2626"),
            (config.FOLDER_DUPLICATES, "Duplicates", "#d97706"),
            (config.FOLDER_REVIEW_SETS, "Review Sets", "#2563eb"),
            (config.FOLDER_BEST_PICKS, "Best Picks", "#16a34a"),
        ]
        for idx, (key, title, accent) in enumerate(card_specs):
            card = ctk.CTkFrame(cards_frame, corner_radius=8)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 6, 0))
            ctk.CTkLabel(
                card,
                text=title,
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=accent,
            ).pack(anchor="w", padx=10, pady=(6, 0))
            ctk.CTkLabel(
                card,
                textvariable=self._count_vars[key],
                font=ctk.CTkFont(size=22, weight="bold"),
            ).pack(anchor="w", padx=10, pady=(0, 6))

        # Row 3: Real-time Gallery Review Container
        gallery_box = ctk.CTkFrame(right, corner_radius=10)
        gallery_box.grid(row=3, column=0, sticky="nsew", padx=12, pady=(0, 10))
        gallery_box.grid_columnconfigure(0, weight=1)
        gallery_box.grid_rowconfigure(2, weight=1)

        # 3a. 4 Category Filter Tabs
        tabs_bar = ctk.CTkFrame(gallery_box, fg_color="transparent")
        tabs_bar.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 6))
        for col in range(4):
            tabs_bar.grid_columnconfigure(col, weight=1, uniform="gtabs")

        for idx, (cat_key, label, accent, _def_chk) in enumerate(GALLERY_CATEGORIES):
            btn = ctk.CTkButton(
                tabs_bar,
                text=f"{label} (0)",
                height=34,
                font=ctk.CTkFont(size=12, weight="bold"),
                corner_radius=8,
                command=lambda c=cat_key: self.switch_gallery_category(c),
            )
            btn.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 5, 0))
            self._cat_tab_buttons[cat_key] = btn

        # 3b. Gallery Toolbar: Select All / Deselect All / Zoom Quick View / Pagination
        toolbar = ctk.CTkFrame(gallery_box, fg_color="transparent")
        toolbar.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 6))
        toolbar.grid_columnconfigure(3, weight=1)

        self._btn_gal_select_all = ctk.CTkButton(
            toolbar,
            text="☑ ติ๊กเลือกทั้งหมด (Select All)",
            height=30,
            width=180,
            font=ctk.CTkFont(size=11),
            command=self.gallery_select_all,
        )
        self._btn_gal_select_all.grid(row=0, column=0, padx=(0, 6))

        self._btn_gal_deselect_all = ctk.CTkButton(
            toolbar,
            text="☐ ยกเลิกทั้งหมด (Deselect All)",
            height=30,
            width=180,
            font=ctk.CTkFont(size=11),
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray90"),
            command=self.gallery_deselect_all,
        )
        self._btn_gal_deselect_all.grid(row=0, column=1, padx=(0, 6))

        self._btn_gal_zoom = ctk.CTkButton(
            toolbar,
            text="🔍 ขยายดูรูปเต็ม (Zoom / Quick View)",
            height=30,
            width=210,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=("#2563eb", "#1d4ed8"),
            command=self.open_zoom_quick_view,
        )
        self._btn_gal_zoom.grid(row=0, column=2, padx=(0, 6))

        # Pagination controls on far right
        page_box = ctk.CTkFrame(toolbar, fg_color="transparent")
        page_box.grid(row=0, column=3, sticky="e")

        self._btn_page_prev = ctk.CTkButton(
            page_box, text="◀", width=30, height=28, state="disabled", command=self._gallery_prev_page
        )
        self._btn_page_prev.grid(row=0, column=0, padx=(0, 4))

        self._page_label = ctk.CTkLabel(page_box, text="หน้า 1/1", font=ctk.CTkFont(size=11))
        self._page_label.grid(row=0, column=1, padx=4)

        self._btn_page_next = ctk.CTkButton(
            page_box, text="▶", width=30, height=28, state="disabled", command=self._gallery_next_page
        )
        self._btn_page_next.grid(row=0, column=2, padx=(4, 0))

        # 3c. Scrollable Thumbnail Grid
        self._gallery_scroll = ctk.CTkScrollableFrame(gallery_box, corner_radius=8)
        self._gallery_scroll.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 8))
        for col in range(GALLERY_COLUMNS):
            self._gallery_scroll.grid_columnconfigure(col, weight=1, uniform="gcol")

        # 3d. Bottom Action Bar (Selection count + Orange 30-Day Trash + Red Permanent Delete)
        action_bar = ctk.CTkFrame(gallery_box, corner_radius=8)
        action_bar.grid(row=3, column=0, sticky="ew", padx=10, pady=(0, 10))
        action_bar.grid_columnconfigure(0, weight=1)

        self._selection_summary_label = ctk.CTkLabel(
            action_bar,
            text="เลือกแล้ว 0 รูป (0 B) — ดับเบิลคลิกที่รูปเพื่อขยายดูรายละเอียด",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        )
        self._selection_summary_label.grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        self._btn_move_trash = ctk.CTkButton(
            action_bar,
            text="🗑 ย้ายลงถังขยะ 30 วัน (Move to 30-Day Trash)",
            height=36,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("#ea580c", "#c2410c"),
            hover_color=("#c2410c", "#9a3412"),
            state="disabled",
            command=self.action_move_selected_to_trash,
        )
        self._btn_move_trash.grid(row=0, column=1, padx=(6, 6), pady=8)

        self._btn_delete_perm = ctk.CTkButton(
            action_bar,
            text="✖ ลบถาวรทันที (Delete Permanently)",
            height=36,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("#dc2626", "#b91c1c"),
            hover_color=("#b91c1c", "#991b1b"),
            state="disabled",
            command=self.action_delete_selected_permanently,
        )
        self._btn_delete_perm.grid(row=0, column=2, padx=(0, 10), pady=8)

        self._update_gallery_tab_styles()
        self._render_gallery_page()

    # ==================================================================
    # REAL-TIME GALLERY LOGIC (LIVE STREAMING, CHECKBOXES, ZOOM, TRASH/DELETE)
    # ==================================================================
    @staticmethod
    def _record_key(record: PhotoRecord) -> str:
        return normalize_path_key(record.path)

    def _reset_gallery(self) -> None:
        self._gallery_items = {cat: [] for cat, _, _, _ in GALLERY_CATEGORIES}
        self._gallery_index_by_key.clear()
        self._selected_map.clear()
        self._gallery_check_vars.clear()
        self._gallery_card_frames.clear()
        self._thumb_cache.clear()
        self._focused_record_key = None
        self._gallery_page = 0
        self._update_gallery_tab_styles()
        self._render_gallery_page()
        self._update_selection_action_bar()

    def add_or_update_gallery_item(self, record: PhotoRecord) -> None:
        """Stream a newly classified PhotoRecord into the real-time gallery immediately."""
        cat = record.category
        if cat not in self._gallery_items:
            return

        key = self._record_key(record)
        existing = self._gallery_index_by_key.get(key)

        if existing is not None:
            old_cat, _old_rec = existing
            if old_cat == cat:
                # Update record reference in-place (e.g. destination_path updated after organize_files)
                items = self._gallery_items[cat]
                for i, r in enumerate(items):
                    if self._record_key(r) == key:
                        items[i] = record
                        break
                self._gallery_index_by_key[key] = (cat, record)
                return
            else:
                # Category changed: remove from old bucket
                self._gallery_items[old_cat] = [r for r in self._gallery_items[old_cat] if self._record_key(r) != key]

        self._gallery_items[cat].append(record)
        self._gallery_index_by_key[key] = (cat, record)

        # Auto-check Blurry / Closed Eyes and Duplicates by default!
        if key not in self._selected_map:
            self._selected_map[key] = cat in AUTO_CHECK_CATEGORIES

        # Update counts live
        self._count_vars[cat].set(str(len(self._gallery_items[cat])))
        self._update_gallery_tab_styles()

        # Append card live if item belongs to currently visible category & page
        if cat == self._active_gallery_cat:
            items = self._gallery_items[cat]
            new_idx = len(items) - 1
            page_start = self._gallery_page * GALLERY_PAGE_SIZE
            page_end = page_start + GALLERY_PAGE_SIZE
            if new_idx == 0 and self._gallery_page == 0:
                # Clear empty placeholder before rendering first live card
                for child in self._gallery_scroll.winfo_children():
                    child.destroy()
            if page_start <= new_idx < page_end:
                self._create_thumbnail_card(record, new_idx - page_start)
            self._update_pagination_controls()
            self._update_selection_action_bar()

    def switch_gallery_category(self, category_key: str) -> None:
        if category_key not in self._gallery_items:
            return
        self._active_gallery_cat = category_key
        self._gallery_page = 0
        self._focused_record_key = None
        self._update_gallery_tab_styles()
        self._render_gallery_page()
        self._update_selection_action_bar()

    def _update_gallery_tab_styles(self) -> None:
        for cat_key, label, accent, _def_chk in GALLERY_CATEGORIES:
            btn = self._cat_tab_buttons.get(cat_key)
            if btn is None:
                continue
            cnt = len(self._gallery_items[cat_key])
            btn.configure(text=f"{label} ({cnt:,})")
            if cat_key == self._active_gallery_cat:
                btn.configure(fg_color=accent, text_color="#ffffff", border_width=0)
            else:
                btn.configure(
                    fg_color=("gray85", "gray25"),
                    text_color=("gray15", "gray90"),
                    border_width=1,
                    border_color=accent,
                )

    def _get_thumbnail(self, record: PhotoRecord) -> Optional[ctk.CTkImage]:
        key = self._record_key(record)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            self._thumb_cache.move_to_end(key)
            return cached

        img_path = record.destination_path if (record.destination_path and record.destination_path.exists()) else record.path
        if not img_path or not img_path.exists():
            return None
        try:
            with Image.open(img_path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((168, 118), Image.Resampling.LANCZOS)
                cimg = ctk.CTkImage(light_image=im.copy(), dark_image=im.copy(), size=im.size)
                self._thumb_cache[key] = cimg
                self._thumb_cache.move_to_end(key)
                max_size = max(1, self._thumb_cache_max_size)
                while len(self._thumb_cache) > max_size:
                    self._thumb_cache.popitem(last=False)
                return cimg
        except Exception:
            return None

    def _create_thumbnail_card(self, record: PhotoRecord, slot_idx: int) -> None:
        row_i = slot_idx // GALLERY_COLUMNS
        col_i = slot_idx % GALLERY_COLUMNS
        key = self._record_key(record)
        is_checked = self._selected_map.get(key, record.category in AUTO_CHECK_CATEGORIES)
        is_focused = key == self._focused_record_key

        card = ctk.CTkFrame(
            self._gallery_scroll,
            corner_radius=8,
            border_width=2 if is_focused else 1,
            border_color=("#2563eb", "#60a5fa") if is_focused else ("gray78", "gray30"),
        )
        card.grid(row=row_i, column=col_i, sticky="nsew", padx=5, pady=5)
        card.grid_columnconfigure(0, weight=1)
        self._gallery_card_frames[key] = card

        # Top overlay row: Checkbox in top-left corner + metric badge
        top_row = ctk.CTkFrame(card, fg_color="transparent")
        top_row.grid(row=0, column=0, sticky="ew", padx=6, pady=(6, 2))
        top_row.grid_columnconfigure(1, weight=1)

        var = ctk.BooleanVar(value=is_checked)
        self._gallery_check_vars[key] = var
        chk = ctk.CTkCheckBox(
            top_row,
            text="",
            variable=var,
            width=22,
            height=22,
            checkbox_width=18,
            checkbox_height=18,
            command=lambda k=key, v=var: self._on_card_checkbox_toggle(k, bool(v.get())),
        )
        chk.grid(row=0, column=0, sticky="w")

        badge_text = self._card_badge_text(record)
        lbl_badge = ctk.CTkLabel(
            top_row,
            text=badge_text,
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=("gray35", "gray75"),
            anchor="e",
        )
        lbl_badge.grid(row=0, column=1, sticky="e")

        # Thumbnail image
        thumb = self._get_thumbnail(record)
        img_lbl = ctk.CTkLabel(
            card,
            text="" if thumb is not None else "ไม่พบภาพ",
            image=thumb,
            height=120,
            cursor="hand2",
        )
        img_lbl.grid(row=1, column=0, sticky="nsew", padx=6, pady=2)

        # Filename caption
        short_name = record.path.name
        if len(short_name) > 22:
            short_name = short_name[:12] + "..." + short_name[-7:]
        lbl_name = ctk.CTkLabel(
            card,
            text=short_name,
            font=ctk.CTkFont(size=11),
            anchor="center",
        )
        lbl_name.grid(row=2, column=0, sticky="ew", padx=6, pady=(2, 6))

        # Bind single-click to focus card, double-click to Zoom / Quick View!
        for w in (card, img_lbl, lbl_name, lbl_badge):
            w.bind("<Button-1>", lambda _e, k=key: self._focus_gallery_card(k))
            w.bind("<Double-Button-1>", lambda _e, k=key: self._open_zoom_for_key(k))

    @staticmethod
    def _card_badge_text(record: PhotoRecord) -> str:
        if record.category == config.FOLDER_BLURRY_OR_CLOSED_EYES:
            return "หลับตา" if record.eyes_closed else f"Sharp {record.effective_sharpness:.0f}"
        if record.category == config.FOLDER_DUPLICATES:
            return f"pHash Δ{record.phash_distance if record.phash_distance is not None else 0}"
        if record.set_id is not None:
            return f"Set #{record.set_id:03d} • {record.quality_score:.0f}"
        return f"Score {record.quality_score:.0f}"

    def _render_gallery_page(self) -> None:
        for child in self._gallery_scroll.winfo_children():
            child.destroy()
        self._gallery_check_vars.clear()
        self._gallery_card_frames.clear()

        items = self._gallery_items.get(self._active_gallery_cat, [])
        if not items:
            ctk.CTkLabel(
                self._gallery_scroll,
                text="ยังไม่มีรูปภาพในหมวดหมู่นี้ — รูปภาพจะแสดงขึ้นมาแบบเรียลไทม์ทันทีที่สแกนเจอ",
                font=ctk.CTkFont(size=12),
                text_color=("gray50", "gray65"),
            ).grid(row=0, column=0, columnspan=GALLERY_COLUMNS, pady=60)
            self._update_pagination_controls()
            return

        total_pages = max(1, math.ceil(len(items) / GALLERY_PAGE_SIZE))
        self._gallery_page = max(0, min(self._gallery_page, total_pages - 1))
        start = self._gallery_page * GALLERY_PAGE_SIZE
        page_items = items[start : start + GALLERY_PAGE_SIZE]

        for slot_idx, rec in enumerate(page_items):
            self._create_thumbnail_card(rec, slot_idx)

        self._update_pagination_controls()

    def _update_pagination_controls(self) -> None:
        items = self._gallery_items.get(self._active_gallery_cat, [])
        total_pages = max(1, math.ceil(len(items) / GALLERY_PAGE_SIZE))
        self._page_label.configure(text=f"หน้า {self._gallery_page + 1}/{total_pages}")
        self._btn_page_prev.configure(state="normal" if self._gallery_page > 0 else "disabled")
        self._btn_page_next.configure(state="normal" if self._gallery_page < total_pages - 1 else "disabled")

    def _gallery_prev_page(self) -> None:
        if self._gallery_page > 0:
            self._gallery_page -= 1
            self._render_gallery_page()

    def _gallery_next_page(self) -> None:
        items = self._gallery_items.get(self._active_gallery_cat, [])
        total_pages = max(1, math.ceil(len(items) / GALLERY_PAGE_SIZE))
        if self._gallery_page < total_pages - 1:
            self._gallery_page += 1
            self._render_gallery_page()

    def _focus_gallery_card(self, key: str) -> None:
        prev = self._focused_record_key
        self._focused_record_key = key
        if prev and prev in self._gallery_card_frames:
            self._gallery_card_frames[prev].configure(border_width=1, border_color=("gray78", "gray30"))
        if key in self._gallery_card_frames:
            self._gallery_card_frames[key].configure(border_width=2, border_color=("#2563eb", "#60a5fa"))

    def _on_card_checkbox_toggle(self, key: str, checked: bool) -> None:
        self._selected_map[key] = checked
        self._update_selection_action_bar()

    def gallery_select_all(self) -> None:
        """Check all photos in the currently active category tab."""
        for rec in self._gallery_items.get(self._active_gallery_cat, []):
            key = self._record_key(rec)
            self._selected_map[key] = True
            if key in self._gallery_check_vars:
                self._gallery_check_vars[key].set(True)
        self._update_selection_action_bar()

    def gallery_deselect_all(self) -> None:
        """Uncheck all photos in the currently active category tab."""
        for rec in self._gallery_items.get(self._active_gallery_cat, []):
            key = self._record_key(rec)
            self._selected_map[key] = False
            if key in self._gallery_check_vars:
                self._gallery_check_vars[key].set(False)
        self._update_selection_action_bar()

    def get_checked_records_in_active_category(self) -> list[PhotoRecord]:
        return [
            rec
            for rec in self._gallery_items.get(self._active_gallery_cat, [])
            if self._selected_map.get(self._record_key(rec), False)
        ]

    def _update_selection_action_bar(self) -> None:
        selected = self.get_checked_records_in_active_category()
        count = len(selected)
        total_bytes = estimate_records_total_bytes(selected) if count > 0 else 0
        self._selection_summary_label.configure(
            text=f"เลือกแล้วในหมวดนี้: {count:,} รูป ({format_bytes(total_bytes)}) — ดับเบิลคลิกที่รูปเพื่อขยาย"
        )
        btn_state = "normal" if count > 0 else "disabled"
        self._btn_move_trash.configure(state=btn_state)
        self._btn_delete_perm.configure(state=btn_state)

    def _open_zoom_for_key(self, key: str) -> None:
        self._focus_gallery_card(key)
        self.open_zoom_quick_view()

    def open_zoom_quick_view(self) -> Optional[ImageZoomDialog]:
        items = self._gallery_items.get(self._active_gallery_cat, [])
        if not items:
            messagebox.showinfo("ไม่มีรูปภาพ", "ยังไม่มีรูปภาพในหมวดหมู่นี้สำหรับขยายดู")
            return None

        start_idx = 0
        if self._focused_record_key is not None:
            for idx, r in enumerate(items):
                if self._record_key(r) == self._focused_record_key:
                    start_idx = idx
                    break

        def _is_sel(rec: PhotoRecord) -> bool:
            return bool(self._selected_map.get(self._record_key(rec), False))

        def _toggle_sel(rec: PhotoRecord, checked: bool) -> None:
            k = self._record_key(rec)
            self._selected_map[k] = checked
            if k in self._gallery_check_vars:
                self._gallery_check_vars[k].set(checked)
            self._update_selection_action_bar()

        dlg = ImageZoomDialog(
            master=self,
            records=items,
            start_index=start_idx,
            is_selected_fn=_is_sel,
            toggle_select_fn=_toggle_sel,
        )
        dlg.focus()
        return dlg

    def _remove_records_from_gallery(self, removed_paths: list[str]) -> None:
        removed_keys = {normalize_path_key(p) for p in removed_paths}
        for cat in self._gallery_items:
            self._gallery_items[cat] = [
                r for r in self._gallery_items[cat] if self._record_key(r) not in removed_keys
            ]
            self._count_vars[cat].set(str(len(self._gallery_items[cat])))
        for k in removed_keys:
            self._gallery_index_by_key.pop(k, None)
            self._selected_map.pop(k, None)
            self._thumb_cache.pop(k, None)
        self._update_gallery_tab_styles()
        self._render_gallery_page()
        self._update_selection_action_bar()

    def action_move_selected_to_trash(self) -> None:
        selected = self.get_checked_records_in_active_category()
        if not selected:
            return
        res = self._trash_manager.move_to_trash(selected)
        if res.processed_paths:
            self._remove_records_from_gallery(res.processed_paths)
        self._refresh_trash_button()
        self._status_var.set(
            f"ย้ายลงถังขยะพัก 30 วันแล้ว {res.succeeded_count:,} รูป ({format_bytes(res.bytes_affected)})"
        )
        if res.errors:
            messagebox.showwarning("แจ้งเตือนบางรายการ", "\n".join(res.errors[:5]))

    def action_delete_selected_permanently(self, skip_confirm: bool = False) -> None:
        selected = self.get_checked_records_in_active_category()
        if not selected:
            return
        total_bytes = estimate_records_total_bytes(selected)
        if not skip_confirm:
            confirm = messagebox.askyesno(
                "ยืนยันการลบถาวรทันที",
                f"คุณกำลังจะลบไฟล์รูปภาพถาวรจำนวน {len(selected):,} ไฟล์\n"
                f"พื้นที่ดิสก์ที่จะได้คืน: {format_bytes(total_bytes)}\n\n"
                "การลบนี้ไม่สามารถกู้คืนได้ ต้องการดำเนินการต่อหรือไม่?",
            )
            if not confirm:
                return

        res = self._trash_manager.delete_permanently(selected)
        if res.processed_paths:
            self._remove_records_from_gallery(res.processed_paths)
        self._status_var.set(
            f"ลบถาวรเรียบร้อยแล้ว {res.succeeded_count:,} รูป (คืนพื้นที่ {format_bytes(res.bytes_affected)})"
        )
        if res.errors:
            messagebox.showwarning("แจ้งเตือนบางรายการ", "\n".join(res.errors[:5]))

    # ==================================================================
    # TAB 2: SCAN HISTORY & SEARCH
    # ==================================================================
    def _build_history_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=0, minsize=390)
        parent.grid_columnconfigure(1, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        top_bar = ctk.CTkFrame(parent, corner_radius=10)
        top_bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=4, pady=(6, 8))
        top_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(top_bar, text="🔍 ค้นหา:", font=ctk.CTkFont(size=13, weight="bold")).grid(
            row=0, column=0, padx=(14, 8), pady=10
        )

        self._history_search_entry = ctk.CTkEntry(
            top_bar,
            textvariable=self._history_search_var,
            placeholder_text="พิมพ์ชื่อไฟล์รูปภาพ หรือชื่อโฟลเดอร์เพื่อค้นหาแบบเรียลไทม์...",
            height=34,
        )
        self._history_search_entry.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=10)

        ctk.CTkLabel(top_bar, text="หมวดหมู่:", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=0, column=2, padx=(4, 6), pady=10
        )

        self._history_category_menu = ctk.CTkOptionMenu(
            top_bar,
            values=list(HISTORY_CATEGORY_OPTIONS.keys()),
            variable=self._history_category_var,
            width=190,
            height=34,
            command=lambda _: self._refresh_history_files_table(),
        )
        self._history_category_menu.grid(row=0, column=3, padx=(0, 8), pady=10)

        self._btn_history_all_sessions = ctk.CTkButton(
            top_bar,
            text="ดูทุกรอบ",
            width=84,
            height=34,
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray90"),
            command=self._clear_selected_session,
        )
        self._btn_history_all_sessions.grid(row=0, column=4, padx=(0, 6), pady=10)

        self._btn_history_refresh = ctk.CTkButton(
            top_bar, text="รีเฟรช", width=76, height=34, command=self.refresh_history_view
        )
        self._btn_history_refresh.grid(row=0, column=5, padx=(0, 12), pady=10)

        # Left Pane: Session List
        sess_panel = ctk.CTkFrame(parent, corner_radius=12)
        sess_panel.grid(row=1, column=0, sticky="nsew", padx=(4, 7), pady=(0, 6))
        sess_panel.grid_columnconfigure(0, weight=1)
        sess_panel.grid_rowconfigure(1, weight=1)

        self._session_list_header = ctk.CTkLabel(
            sess_panel, text="ประวัติรอบการสแกน (0 รอบ)", font=ctk.CTkFont(size=14, weight="bold"), anchor="w"
        )
        self._session_list_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))

        self._session_scroll = ctk.CTkScrollableFrame(sess_panel, fg_color="transparent")
        self._session_scroll.grid(row=1, column=0, sticky="nsew", padx=6, pady=(0, 8))
        self._session_scroll.grid_columnconfigure(0, weight=1)

        sess_actions = ctk.CTkFrame(sess_panel, fg_color="transparent")
        sess_actions.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 12))
        sess_actions.grid_columnconfigure(0, weight=1)

        self._btn_history_load_resume = ctk.CTkButton(
            sess_actions,
            text="▶ ทำต่อจากรอบนี้ (Load & Resume)",
            height=38,
            font=ctk.CTkFont(size=13, weight="bold"),
            fg_color=("#16a34a", "#15803d"),
            hover_color=("#15803d", "#166534"),
            state="disabled",
            command=self.load_and_resume_selected_session,
        )
        self._btn_history_load_resume.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        self._btn_history_open_output = ctk.CTkButton(
            sess_actions,
            text="📂 เปิดโฟลเดอร์ปลายทาง (Open Output Folder)",
            height=34,
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray90"),
            state="disabled",
            command=self._open_selected_session_output,
        )
        self._btn_history_open_output.grid(row=1, column=0, sticky="ew")

        # Right Pane: File Results Treeview + Thumbnail Preview
        files_panel = ctk.CTkFrame(parent, corner_radius=12)
        files_panel.grid(row=1, column=1, sticky="nsew", padx=(7, 4), pady=(0, 6))
        files_panel.grid_columnconfigure(0, weight=1)
        files_panel.grid_rowconfigure(1, weight=1)

        self._files_table_header = ctk.CTkLabel(
            files_panel, text="รายชื่อไฟล์ผลลัพธ์ (0 รายการ)", font=ctk.CTkFont(size=14, weight="bold"), anchor="w"
        )
        self._files_table_header.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))

        tree_wrap = ctk.CTkFrame(files_panel, corner_radius=8)
        tree_wrap.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))
        tree_wrap.grid_columnconfigure(0, weight=1)
        tree_wrap.grid_rowconfigure(0, weight=1)

        self._configure_treeview_style()

        columns = ("filename", "category", "blur_score", "set_group", "destination")
        self._history_tree = ttk.Treeview(
            tree_wrap, columns=columns, show="headings", selectmode="browse", style="History.Treeview"
        )
        self._history_tree.heading("filename", text="ชื่อไฟล์ (Filename)")
        self._history_tree.heading("category", text="หมวดหมู่ (Category)")
        self._history_tree.heading("blur_score", text="ค่าความเบลอ")
        self._history_tree.heading("set_group", text="เซ็ต")
        self._history_tree.heading("destination", text="ที่อยู่ไฟล์ปลายทาง (Destination Path)")

        self._history_tree.column("filename", width=210, minwidth=140, anchor="w")
        self._history_tree.column("category", width=150, minwidth=110, anchor="center")
        self._history_tree.column("blur_score", width=95, minwidth=75, anchor="e")
        self._history_tree.column("set_group", width=70, minwidth=55, anchor="center")
        self._history_tree.column("destination", width=360, minwidth=180, anchor="w")

        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self._history_tree.yview)
        hsb = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self._history_tree.xview)
        self._history_tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self._history_tree.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=(4, 0))
        vsb.grid(row=0, column=1, sticky="ns", pady=(4, 0))
        hsb.grid(row=1, column=0, sticky="ew", padx=(4, 0))
        self._history_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_history_file_selected())

        detail_card = ctk.CTkFrame(files_panel, corner_radius=10, height=185)
        detail_card.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 12))
        detail_card.grid_columnconfigure(1, weight=1)
        detail_card.grid_propagate(False)

        thumb_box = ctk.CTkFrame(detail_card, width=200, height=160, corner_radius=8)
        thumb_box.grid(row=0, column=0, rowspan=2, padx=(12, 12), pady=12, sticky="ns")
        thumb_box.grid_propagate(False)
        thumb_box.grid_columnconfigure(0, weight=1)
        thumb_box.grid_rowconfigure(0, weight=1)

        self._history_thumb_label = ctk.CTkLabel(
            thumb_box, text="คลิกเลือกไฟล์\nเพื่อดูภาพตัวอย่าง", font=ctk.CTkFont(size=11), text_color=("gray50", "gray65")
        )
        self._history_thumb_label.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)

        self._history_file_meta_label = ctk.CTkLabel(
            detail_card,
            text="เลือกไฟล์จากตารางด้านบนเพื่อดูรายละเอียดและเปิดตำแหน่งไฟล์",
            font=ctk.CTkFont(size=12),
            anchor="nw",
            justify="left",
            wraplength=560,
        )
        self._history_file_meta_label.grid(row=0, column=1, sticky="nsew", padx=(0, 12), pady=(14, 4))

        self._btn_show_in_explorer = ctk.CTkButton(
            detail_card,
            text="📂 เปิดตำแหน่งไฟล์ (Show in Explorer)",
            height=34,
            width=240,
            state="disabled",
            command=self._show_selected_file_in_explorer,
        )
        self._btn_show_in_explorer.grid(row=1, column=1, sticky="sw", padx=(0, 12), pady=(4, 14))

    def _configure_treeview_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        is_dark = ctk.get_appearance_mode().lower() == "dark"
        bg = "#1f2937" if is_dark else "#ffffff"
        fg = "#f3f4f6" if is_dark else "#111827"
        head_bg = "#374151" if is_dark else "#e5e7eb"
        style.configure("History.Treeview", background=bg, foreground=fg, fieldbackground=bg, rowheight=28, font=("Segoe UI", 10))
        style.configure("History.Treeview.Heading", background=head_bg, foreground=fg, font=("Segoe UI", 10, "bold"), relief="flat")
        style.map("History.Treeview", background=[("selected", "#2563eb")], foreground=[("selected", "#ffffff")])

    # ------------------------------------------------------------------
    # Scan History Tab Logic
    # ------------------------------------------------------------------
    def _on_tab_changed(self) -> None:
        if self._tabview.get() == TAB_HISTORY:
            self.refresh_history_view()

    def _schedule_history_search_refresh(self) -> None:
        """Debounce history search input so rapid typing does not query SQLite on every keystroke."""
        if self._history_search_after_id is not None:
            try:
                self.after_cancel(self._history_search_after_id)
            except Exception:
                pass
            self._history_search_after_id = None
        self._history_search_after_id = self.after(
            SEARCH_DEBOUNCE_MS,
            self._execute_debounced_history_search,
        )

    def _execute_debounced_history_search(self) -> None:
        self._history_search_after_id = None
        self.refresh_history_view()

    def refresh_history_view(self) -> None:
        query = self._history_search_var.get().strip()
        sessions = self._cache_manager.list_scan_sessions(search_query=query)
        self._history_sessions = sessions

        if self._selected_session is not None:
            still_present = next((s for s in sessions if s.session_id == self._selected_session.session_id), None)
            self._selected_session = still_present

        self._render_session_cards()
        self._refresh_history_files_table()

    def _render_session_cards(self) -> None:
        for child in self._session_scroll.winfo_children():
            child.destroy()
        self._session_cards.clear()

        self._session_list_header.configure(text=f"ประวัติรอบการสแกน ({len(self._history_sessions):,} รอบ)")

        if not self._history_sessions:
            ctk.CTkLabel(
                self._session_scroll,
                text="ยังไม่มีประวัติการสแกนที่ตรงกับเงื่อนไข",
                text_color=("gray50", "gray65"),
                font=ctk.CTkFont(size=12),
            ).grid(row=0, column=0, pady=24, padx=10)
            self._btn_history_load_resume.configure(state="disabled")
            self._btn_history_open_output.configure(state="disabled")
            return

        for idx, sess in enumerate(self._history_sessions):
            is_selected = self._selected_session is not None and self._selected_session.session_id == sess.session_id
            card = ctk.CTkFrame(
                self._session_scroll,
                corner_radius=10,
                border_width=2 if is_selected else 1,
                border_color=("#2563eb", "#60a5fa") if is_selected else ("gray80", "gray30"),
                cursor="hand2",
            )
            card.grid(row=idx, column=0, sticky="ew", padx=4, pady=(0, 8))
            card.grid_columnconfigure(0, weight=1)
            self._session_cards[sess.session_id] = card

            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 2))
            top_row.grid_columnconfigure(0, weight=1)

            ts_display = sess.timestamp.replace("T", " ")[:19]
            lbl_ts = ctk.CTkLabel(top_row, text=f"#{sess.session_id}  •  {ts_display}", font=ctk.CTkFont(size=11, weight="bold"), anchor="w")
            lbl_ts.grid(row=0, column=0, sticky="w")

            status_color = STATUS_COLOR_MAP.get(sess.status, "#6b7280")
            lbl_status = ctk.CTkLabel(top_row, text=sess.status, font=ctk.CTkFont(size=11, weight="bold"), text_color=status_color)
            lbl_status.grid(row=0, column=1, sticky="e")

            folder_name = Path(sess.input_folder).name if sess.input_folder else "(ไม่ระบุ)"
            lbl_folder = ctk.CTkLabel(card, text=f"📁 {folder_name}", font=ctk.CTkFont(size=13, weight="bold"), anchor="w")
            lbl_folder.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 2))

            lbl_summary = ctk.CTkLabel(
                card,
                text=(
                    f"ทั้งหมด {sess.total_files:,} รูป ({sess.mode}) • {sess.tasks_run}\n"
                    f"Best: {sess.best_count} | Sets: {sess.set_count} | Dup: {sess.duplicate_count} | Blur: {sess.blurry_count}"
                ),
                font=ctk.CTkFont(size=11),
                text_color=("gray35", "gray75"),
                anchor="w",
                justify="left",
            )
            lbl_summary.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 8))

            for widget in (card, top_row, lbl_ts, lbl_status, lbl_folder, lbl_summary):
                widget.bind("<Button-1>", lambda _e, s=sess: self.select_history_session(s))

        has_sel = self._selected_session is not None
        self._btn_history_load_resume.configure(state="normal" if has_sel else "disabled")
        self._btn_history_open_output.configure(state="normal" if has_sel else "disabled")

    def select_history_session(self, session: ScanSession) -> None:
        self._selected_session = session
        for sid, card in self._session_cards.items():
            if sid == session.session_id:
                card.configure(border_width=2, border_color=("#2563eb", "#60a5fa"))
            else:
                card.configure(border_width=1, border_color=("gray80", "gray30"))
        self._btn_history_load_resume.configure(state="normal")
        self._btn_history_open_output.configure(state="normal")
        self._refresh_history_files_table()

    def _clear_selected_session(self) -> None:
        self._selected_session = None
        for card in self._session_cards.values():
            card.configure(border_width=1, border_color=("gray80", "gray30"))
        self._btn_history_load_resume.configure(state="disabled")
        self._btn_history_open_output.configure(state="disabled")
        self._refresh_history_files_table()

    def _refresh_history_files_table(self) -> None:
        query = self._history_search_var.get().strip()
        cat_label = self._history_category_var.get()
        cat_code = HISTORY_CATEGORY_OPTIONS.get(cat_label, "ALL")
        session_id = self._selected_session.session_id if self._selected_session is not None else None

        files = self._cache_manager.search_session_files(
            session_id=session_id, search_query=query, category_filter=cat_code
        )
        self._history_files = files
        self._history_files_by_iid.clear()

        for item in self._history_tree.get_children():
            self._history_tree.delete(item)

        for rec in files:
            cat_display = CATEGORY_DISPLAY_MAP.get(rec.category, rec.category)
            set_display = f"Set #{rec.set_group_id:03d}" if rec.set_group_id is not None else "-"
            dest_display = rec.destination_path if rec.destination_path else rec.original_path
            iid = self._history_tree.insert(
                "",
                "end",
                values=(rec.original_filename, cat_display, f"{rec.blur_score:.1f}", set_display, dest_display),
            )
            self._history_files_by_iid[iid] = rec

        if session_id is not None:
            self._files_table_header.configure(text=f"รายชื่อไฟล์ — รอบ #{session_id} ({len(files):,} รายการ)")
        else:
            self._files_table_header.configure(text=f"รายชื่อไฟล์ทั้งหมดทุกประวัติ ({len(files):,} รายการ)")

        self._selected_history_file = None
        self._history_thumb_img = None
        self._history_thumb_label.configure(image=None, text="คลิกเลือกไฟล์\nเพื่อดูภาพตัวอย่าง")
        self._history_file_meta_label.configure(text="เลือกไฟล์จากตารางด้านบนเพื่อดูรายละเอียดและเปิดตำแหน่งไฟล์")
        self._btn_show_in_explorer.configure(state="disabled")

    def _on_history_file_selected(self) -> None:
        sel = self._history_tree.selection()
        if not sel:
            return
        rec = self._history_files_by_iid.get(sel[0])
        if rec is None:
            return
        self._selected_history_file = rec

        target_path: Optional[Path] = None
        if rec.destination_path and Path(rec.destination_path).exists():
            target_path = Path(rec.destination_path)
        elif rec.original_path and Path(rec.original_path).exists():
            target_path = Path(rec.original_path)

        if target_path is not None:
            try:
                with Image.open(target_path) as img:
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    img.thumbnail((184, 146), Image.Resampling.LANCZOS)
                    self._history_thumb_img = ctk.CTkImage(light_image=img.copy(), dark_image=img.copy(), size=img.size)
                    self._history_thumb_label.configure(image=self._history_thumb_img, text="")
            except Exception:
                self._history_thumb_img = None
                self._history_thumb_label.configure(image=None, text="โหลดภาพไม่สำเร็จ")
            self._btn_show_in_explorer.configure(state="normal")
        else:
            self._history_thumb_img = None
            self._history_thumb_label.configure(image=None, text="ไม่พบไฟล์บนดิสก์")
            self._btn_show_in_explorer.configure(state="disabled")

        cat_display = CATEGORY_DISPLAY_MAP.get(rec.category, rec.category)
        set_text = f"Set #{rec.set_group_id:03d}" if rec.set_group_id is not None else "-"
        ts_display = rec.scanned_at.replace("T", " ")[:19]
        self._history_file_meta_label.configure(
            text=(
                f"ไฟล์: {rec.original_filename}  |  หมวดหมู่: {cat_display}  |  ความคมชัด: {rec.blur_score:.1f}  |  {set_text}\n"
                f"ต้นทาง: {rec.original_path}\n"
                f"ปลายทาง: {rec.destination_path or '(คงไว้ที่โฟลเดอร์ต้นทาง)'}\n"
                f"สแกนเมื่อ: {ts_display} (รอบ #{rec.session_id})"
            )
        )

    def load_and_resume_selected_session(self) -> None:
        if self._selected_session is None:
            return
        if self._run_state != "idle":
            messagebox.showwarning("กำลังทำงาน", "กรุณาหยุดงานที่กำลังรันอยู่ในแท็บ Organizer ก่อนโหลดรอบอื่น")
            return

        sess = self._selected_session
        self._input_var.set(sess.input_folder)
        self._output_var.set(sess.output_folder)
        self._mode_var.set("Move" if sess.mode.lower() == "move" else "Copy")
        self._refresh_resume_banner()
        self._tabview.set(TAB_ORGANIZER)
        self._status_var.set(
            f"โหลดรอบ #{sess.session_id} ({Path(sess.input_folder).name}) เรียบร้อย — กด Start/Resume เพื่อทำต่อได้ทันที"
        )

    def _open_selected_session_output(self) -> None:
        if self._selected_session is None:
            return
        out = self._selected_session.output_folder
        if out and Path(out).exists():
            open_path(out)
        else:
            messagebox.showwarning("ไม่พบโฟลเดอร์", f"ไม่พบโฟลเดอร์ปลายทาง:\n{out}")

    def _show_selected_file_in_explorer(self) -> None:
        rec = self._selected_history_file
        if rec is None:
            return
        target = None
        if rec.destination_path and Path(rec.destination_path).exists():
            target = Path(rec.destination_path)
        elif rec.original_path and Path(rec.original_path).exists():
            target = Path(rec.original_path)

        if target is None:
            messagebox.showwarning("ไม่พบไฟล์", "ไม่พบไฟล์นี้บนเครื่องแล้ว (อาจถูกย้ายหรือลบออกไป)")
            return
        reveal_in_file_manager(target)

    # ==================================================================
    # ORGANIZER TASK SELECTION & STATE HELPERS
    # ==================================================================
    def get_selected_tasks(self) -> TaskSelection:
        return TaskSelection(
            run_blur=bool(self._task_blur_var.get()),
            run_duplicates=bool(self._task_dup_var.get()),
            run_grouping=bool(self._task_group_var.get()),
        )

    def select_all_tasks(self) -> None:
        self._task_blur_var.set(True)
        self._task_dup_var.set(True)
        self._task_group_var.set(True)
        self._on_task_selection_change()

    def clear_task_selection(self) -> None:
        self._task_blur_var.set(False)
        self._task_dup_var.set(False)
        self._task_group_var.set(False)
        self._on_task_selection_change()

    def _on_task_selection_change(self) -> None:
        tasks = self.get_selected_tasks()
        if not tasks.any_selected():
            self._task_hint_label.configure(
                text="⚠ กรุณาติ๊กเลือกอย่างน้อย 1 ขั้นตอนการทำงาน",
                text_color=("#dc2626", "#f87171"),
            )
        elif tasks.run_blur and tasks.run_duplicates and tasks.run_grouping:
            self._task_hint_label.configure(
                text="โหมด All-in-One: รันครบ 1 → 2 → 3 ตามลำดับ",
                text_color=("gray40", "gray70"),
            )
        else:
            skipped_note = " (ข้ามการโหลด SigLIP — เปิดงานทันที)" if not tasks.run_grouping else ""
            self._task_hint_label.configure(
                text=f"โหมดแยกขั้น: {tasks.summary_label()}{skipped_note}",
                text_color=("#1d4ed8", "#93c5fd"),
            )

        if self._run_state == "idle":
            self._blur_slider.configure(state="normal" if tasks.run_blur else "disabled")

    def _refresh_resume_banner(self) -> None:
        input_dir = self._input_var.get().strip()
        if not input_dir or not Path(input_dir).is_dir():
            self._resume_summary = ResumeSummary()
            self._resume_banner_frame.grid_remove()
            if self._run_state == "idle":
                self._apply_ui_state("idle")
            return

        summary = self._cache_manager.get_resume_summary(input_dir)
        self._resume_summary = summary

        if summary.has_cache and summary.cached_count > 0:
            if summary.is_unfinished:
                self._resume_banner_frame.configure(
                    fg_color=("#fef3c7", "#422006"), border_color=("#f59e0b", "#d97706")
                )
                self._resume_banner_label.configure(text_color=("#92400e", "#fde68a"))
                self._resume_banner_var.set(
                    f"พบข้อมูลที่สแกนค้างไว้ {summary.cached_count:,} รูป "
                    f"(Blur: {summary.blur_done_count:,} | pHash: {summary.phash_done_count:,} | "
                    f"SigLIP: {summary.embedding_done_count:,}) — กด Start/Resume เพื่อทำต่อจากจุดเดิม"
                )
            else:
                self._resume_banner_frame.configure(
                    fg_color=("#dbeafe", "#172554"), border_color=("#3b82f6", "#2563eb")
                )
                self._resume_banner_label.configure(text_color=("#1e40af", "#bfdbfe"))
                self._resume_banner_var.set(
                    f"พบแคชเดิมของโฟลเดอร์นี้ {summary.cached_count:,} รูป "
                    f"(Blur: {summary.blur_done_count:,} | pHash: {summary.phash_done_count:,} | "
                    f"SigLIP: {summary.embedding_done_count:,}) — กด Start เพื่อใช้แคชเดิม หรือล้างแคชเพื่อเริ่มใหม่"
                )
            self._resume_banner_frame.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 0))
        else:
            self._resume_banner_frame.grid_remove()

        if self._run_state == "idle":
            self._apply_ui_state("idle")

    def _apply_ui_state(self, state: str) -> None:
        self._run_state = state
        is_idle = state == "idle"
        is_running = state == "running"
        is_paused = state == "paused"

        input_state = "normal" if is_idle else "disabled"
        self._input_entry.configure(state=input_state)
        self._output_entry.configure(state=input_state)
        self._btn_input.configure(state=input_state)
        self._btn_output.configure(state=input_state)
        self._mode_selector.configure(state=input_state)
        self._btn_clear_cache.configure(state=input_state)

        self._chk_task_blur.configure(state=input_state)
        self._chk_task_dup.configure(state=input_state)
        self._chk_task_group.configure(state=input_state)
        self._btn_tasks_all.configure(state=input_state)
        self._btn_tasks_clear.configure(state=input_state)

        blur_slider_state = "normal" if (is_idle and bool(self._task_blur_var.get())) else "disabled"
        self._blur_slider.configure(state=blur_slider_state)

        self._btn_start.configure(state="normal" if is_idle else "disabled")
        self._btn_pause.configure(state="normal" if is_running else "disabled")

        can_resume = is_paused or (is_idle and self._resume_summary.is_unfinished)
        self._btn_resume.configure(state="normal" if can_resume else "disabled")
        self._btn_cancel.configure(state="normal" if (is_running or is_paused) else "disabled")

    # ------------------------------------------------------------------
    # Organizer Callbacks & Pipeline Runner
    # ------------------------------------------------------------------
    def _choose_input_dir(self) -> None:
        folder = filedialog.askdirectory(title="เลือกโฟลเดอร์รูปภาพต้นทาง (Input)")
        if folder:
            self._input_var.set(folder)
            summary = self._cache_manager.get_resume_summary(folder)
            if summary.has_cache and summary.output_dir:
                self._output_var.set(summary.output_dir)
            elif not self._output_var.get().strip():
                self._output_var.set(str(Path(folder) / "Organized_Output"))
            self._refresh_resume_banner()

    def _choose_output_dir(self) -> None:
        folder = filedialog.askdirectory(title="เลือกโฟลเดอร์ปลายทาง (Output)")
        if folder:
            self._output_var.set(folder)

    def _on_blur_slider_change(self, value: float) -> None:
        self._blur_value_label.configure(text=f"{float(value):.0f}")

    def _open_output_folder(self) -> None:
        out = self._output_var.get().strip()
        if out and Path(out).exists():
            open_path(out)

    def _clear_cache_action(self) -> None:
        if self._run_state != "idle":
            messagebox.showwarning("กำลังทำงาน", "กรุณาหยุดการทำงานก่อนล้างแคช")
            return

        input_dir = self._input_var.get().strip()
        if input_dir and Path(input_dir).is_dir():
            confirm = messagebox.askyesno(
                "ยืนยันการล้างแคช",
                f"ต้องการล้างข้อมูลแคชและความคืบหน้าทั้งหมดของโฟลเดอร์:\n{input_dir}\nเพื่อสแกนใหม่ทั้งหมดหรือไม่?",
            )
            if not confirm:
                return
            deleted = self._cache_manager.clear_cache(input_dir)
            self._refresh_resume_banner()
            self._status_var.set(f"ล้างแคชเรียบร้อยแล้ว ({deleted:,} รายการ) — พร้อมสแกนใหม่ทั้งหมด")
        else:
            confirm = messagebox.askyesno(
                "ยืนยันการล้างแคชทั้งหมด",
                "ยังไม่ได้เลือกโฟลเดอร์ Input\nต้องการล้างข้อมูลแคชทั้งหมดใน cache.db หรือไม่?",
            )
            if not confirm:
                return
            deleted = self._cache_manager.clear_cache(None)
            self._refresh_resume_banner()
            self._status_var.set(f"ล้างแคชทั้งหมดเรียบร้อยแล้ว ({deleted:,} รายการ)")

    def _update_progress_ui(self, fraction: float, message: str) -> None:
        self._progress_bar.set(max(0.0, min(1.0, fraction)))
        self._status_var.set(message)

    def _update_counts_ui(self, best: int, review: int, dup: int, blurry: int) -> None:
        self._count_vars[config.FOLDER_BEST_PICKS].set(str(best))
        self._count_vars[config.FOLDER_REVIEW_SETS].set(str(review))
        self._count_vars[config.FOLDER_DUPLICATES].set(str(dup))
        self._count_vars[config.FOLDER_BLURRY_OR_CLOSED_EYES].set(str(blurry))

    def _start_processing(self) -> None:
        if self._run_state == "paused":
            self._resume_processing()
            return

        tasks = self.get_selected_tasks()
        if not tasks.any_selected():
            messagebox.showwarning("Select Tasks", "กรุณาติ๊กเลือกอย่างน้อย 1 ขั้นตอนการทำงานก่อนกด Start")
            return

        input_dir = self._input_var.get().strip()
        output_dir = self._output_var.get().strip()

        if not input_dir or not Path(input_dir).is_dir():
            messagebox.showwarning("Input Folder", "กรุณาเลือกโฟลเดอร์รูปภาพต้นทาง (Input) ที่ถูกต้อง")
            return
        if not output_dir:
            messagebox.showwarning("Output Folder", "กรุณาเลือกโฟลเดอร์ปลายทาง (Output)")
            return

        mode = self._mode_var.get().strip().lower()
        if mode == "move":
            confirm = messagebox.askyesno(
                "ยืนยันโหมด Move",
                "โหมด Move จะย้ายไฟล์ต้นฉบับไปยังโฟลเดอร์ปลายทาง\nต้องการดำเนินการต่อหรือไม่?",
            )
            if not confirm:
                return

        # Default active gallery tab to the first enabled task's category
        if tasks.run_blur:
            self._active_gallery_cat = config.FOLDER_BLURRY_OR_CLOSED_EYES
        elif tasks.run_duplicates:
            self._active_gallery_cat = config.FOLDER_DUPLICATES
        else:
            self._active_gallery_cat = config.FOLDER_BEST_PICKS

        self._apply_ui_state("running")
        self._btn_open_output.configure(state="disabled")
        self._update_counts_ui(0, 0, 0, 0)
        self._reset_gallery()
        self._update_progress_ui(0.0, f"กำลังเริ่มต้น ({tasks.summary_label()})...")

        blur_threshold = float(self._blur_var.get())
        self._worker_thread = threading.Thread(
            target=self._run_pipeline_worker,
            args=(Path(input_dir), Path(output_dir), blur_threshold, mode, tasks),
            daemon=True,
        )
        self._worker_thread.start()

    def _pause_processing(self) -> None:
        if self._run_state != "running":
            return
        self._pipeline.pause()
        self._btn_pause.configure(state="disabled")
        self._status_var.set("กำลังหยุดชั่วคราวหลังจบไฟล์ปัจจุบันและบันทึกแคช...")

    def _resume_processing(self) -> None:
        if self._run_state == "paused":
            self._pipeline.resume()
            self._apply_ui_state("running")
            self._status_var.set("กำลังทำงานต่อจากจุดที่หยุดชั่วคราว...")
        elif self._run_state == "idle" and self._resume_summary.has_cache:
            self._start_processing()

    def _cancel_processing(self) -> None:
        if self._run_state not in ("running", "paused"):
            return
        self._pipeline.stop()
        self._status_var.set("กำลังหยุดการทำงานและบันทึกความคืบหน้าลง cache.db...")
        self._btn_cancel.configure(state="disabled")
        self._btn_pause.configure(state="disabled")
        self._btn_resume.configure(state="disabled")

    def _run_pipeline_worker(
        self,
        input_dir: Path,
        output_dir: Path,
        blur_threshold: float,
        mode: str,
        tasks: TaskSelection,
    ) -> None:
        def on_progress(frac: float, msg: str) -> None:
            self.after(0, lambda: self._update_progress_ui(frac, msg))

        def on_counts(best: int, review: int, dup: int, blurry: int) -> None:
            self.after(0, lambda: self._update_counts_ui(best, review, dup, blurry))

        def on_state(state: str, msg: str) -> None:
            def _apply() -> None:
                if state in ("running", "paused"):
                    self._apply_ui_state(state)
                self._status_var.set(msg)
                if state == "paused":
                    self._refresh_resume_banner()

            self.after(0, _apply)

        def on_item(rec: PhotoRecord) -> None:
            self.after(0, lambda r=rec: self.add_or_update_gallery_item(r))

        try:
            result = self._pipeline.run(
                input_dir=input_dir,
                output_dir=output_dir,
                blur_threshold=blur_threshold,
                mode=mode,
                tasks=tasks,
                progress_callback=on_progress,
                counts_callback=on_counts,
                state_callback=on_state,
                item_callback=on_item,
            )
            self.after(0, lambda: self._finish_run(result))
        except Exception as exc:
            err_msg = str(exc)
            self.after(0, lambda: self._handle_worker_error(err_msg))

    def _finish_run(self, result: PipelineResult) -> None:
        self._last_result = result
        self._apply_ui_state("idle")
        self._refresh_resume_banner()

        if result.cancelled:
            self._status_var.set(
                "หยุดการทำงานแล้ว — บันทึกความคืบหน้าและประวัติลง cache.db เรียบร้อย (กด Start/Resume เพื่อทำต่อได้)"
            )
            return

        if result.total_scanned == 0:
            self._update_progress_ui(0.0, "ไม่พบไฟล์รูปภาพ (.jpg, .png, .webp) ในโฟลเดอร์ที่เลือก")
            messagebox.showinfo("ไม่พบรูปภาพ", "ไม่พบไฟล์รูปภาพที่รองรับในโฟลเดอร์ Input")
            return

        self._update_counts_ui(
            len(result.best_picks),
            len(result.review_sets),
            len(result.duplicates),
            len(result.blurry_or_closed_eyes),
        )
        # Ensure all final items are synced into gallery
        for rec in result.blurry_or_closed_eyes + result.duplicates + result.review_sets + result.best_picks:
            self.add_or_update_gallery_item(rec)

        task_label = result.tasks_executed.summary_label() if result.tasks_executed else "All"
        cache_note = ""
        if result.cache_hits_blur or result.cache_hits_phash or result.cache_hits_embedding:
            cache_note = (
                f" | ใช้แคชเดิม Blur: {result.cache_hits_blur}, "
                f"pHash: {result.cache_hits_phash}, SigLIP: {result.cache_hits_embedding}"
            )

        self._update_progress_ui(
            1.0,
            f"เสร็จสิ้น [{task_label}]! สแกนทั้งหมด {result.total_scanned:,} รูป{cache_note}",
        )
        self._btn_open_output.configure(state="normal")
        self._update_selection_action_bar()

        if result.errors:
            messagebox.showwarning(
                "เสร็จสิ้นพร้อมข้อผิดพลาดบางส่วน",
                f"พบข้อผิดพลาด {len(result.errors)} รายการ:\n" + "\n".join(result.errors[:5]),
            )

    def _handle_worker_error(self, error_message: str) -> None:
        self._apply_ui_state("idle")
        self._refresh_resume_banner()
        self._update_progress_ui(0.0, f"เกิดข้อผิดพลาด: {error_message}")
        messagebox.showerror("เกิดข้อผิดพลาด", f"ไม่สามารถประมวลผลได้:\n{error_message}")

    def _on_close(self) -> None:
        if self._history_search_after_id is not None:
            try:
                self.after_cancel(self._history_search_after_id)
            except Exception:
                pass
            self._history_search_after_id = None
        if self._run_state in ("running", "paused"):
            self._pipeline.stop()
            if self._worker_thread is not None and self._worker_thread.is_alive():
                self._worker_thread.join(timeout=2.0)
        self._cache_manager.flush()
        self._cache_manager.close()
        self.destroy()


def main() -> None:
    app = PhotoOrganizerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
