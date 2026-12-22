"""PhotoOrganizerAI Desktop Application (Modern Studio Dark 2-Column Layout)."""

from __future__ import annotations

from collections import OrderedDict
import gc
import math
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

import config
from core.blur_detector import format_blur_metrics_tooltip
from core.cache_manager import CacheManager, normalize_path_key
from core.smart_organizer import build_finalize_plan, execute_finalize_plan
from core.telemetry import format_duration_short
from core.image_loader import open_pil_image
from core.models import (
    ComparisonPair,
    PhotoRecord,
    PipelineResult,
    ResumeSummary,
    ScanSession,
    SessionFileRecord,
    TaskSelection,
)
from core.pipeline import PhotoPipeline
from core.platform_utils import open_path, reveal_in_file_manager
from core.trash_manager import (
    TrashManager,
    estimate_records_total_bytes,
    finalize_outputs_to_source,
    format_bytes,
)
from core.ui_backend import ctk, filedialog, messagebox, ttk
from core.ui_dialogs import ImageZoomDialog, TrashDialog
from core.ui_theme import (
    PALETTE,
    apply_studio_theme,
    create_badge,
    create_card,
    font,
    primary_button_style,
    secondary_button_style,
)

TAB_COMPARE = "1. เปรียบเทียบ (Compare)"
TAB_GALLERY = "2. แกลเลอรี (Gallery)"
TAB_HISTORY = "3. ประวัติการสแกน (Scan History)"
TAB_ORGANIZER = TAB_GALLERY  # Backwards-compatible alias for tests & external callers

# Gallery category tabs in display order
GALLERY_CATEGORIES: list[tuple[str, str, str, bool]] = [
    # (category_key, short_label, accent_color, default_checked)
    (config.FOLDER_BEST_PICKS, "Best Picks", PALETTE["best_picks"], False),
    (config.FOLDER_REVIEW_SETS, "Review Sets", PALETTE["review_sets"], False),
    (config.FOLDER_DUPLICATES, "Duplicates", PALETTE["duplicates"], True),
    (config.FOLDER_BLURRY_OR_CLOSED_EYES, "Blurry / Closed Eyes", PALETTE["blurry"], True),
]

AUTO_CHECK_CATEGORIES = {
    config.FOLDER_BLURRY_OR_CLOSED_EYES,
    config.FOLDER_DUPLICATES,
}

GALLERY_PAGE_SIZE = 48
GALLERY_COLUMNS = 4
THUMB_CACHE_MAX_SIZE = 200
SEARCH_DEBOUNCE_MS = 250

FILE_MODES = ["copy", "move", "inplace"]
BLUR_MODES = ["protect_bokeh", "strict", "shake_only"]

BLUR_MODE_HINTS: dict[str, str] = {
    "protect_bokeh": "protect_bokeh: รักษาภาพหน้าชัดหลังเบลอ (Bokeh/Portrait)",
    "strict": "strict: เข้มงวด — คัดภาพที่ขอบหรือฉากหลังเบลอออกด้วย",
    "shake_only": "shake_only: คัดออกเฉพาะภาพสั่นไหว/เบลอทั้งเฟรม",
}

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
    "Completed": PALETTE["best_picks"],
    "Paused": PALETTE["duplicates"],
    "Stopped": PALETTE["blurry"],
    "Running": PALETTE["review_sets"],
}


class PhotoOrganizerApp(ctk.CTk):
    """Modern Studio Dark 2-column Desktop UI for PhotoOrganizerAI."""

    def __init__(
        self,
        cache_db_path: Path | str = config.CACHE_DB_PATH,
        trash_dir: Path | str = config.TRASH_DIR,
    ) -> None:
        super().__init__()
        apply_studio_theme(self)

        self.title(f"PhotoOrganizerAI v{config.APP_VERSION_NAME} — Modern Studio Dark")
        self.geometry("1420x880")
        self.minsize(1160, 740)

        # Cache, Trash & Pipeline
        self._cache_manager = CacheManager(db_path=cache_db_path)
        self._trash_manager = TrashManager(self._cache_manager, trash_dir=trash_dir)
        self._pipeline = PhotoPipeline(cache_manager=self._cache_manager)

        # Auto-purge expired (>30 days) files in _Trash_30Days on startup
        startup_purge = self._trash_manager.purge_expired()

        # Sidebar settings vars
        self._input_var = ctk.StringVar(value="")
        self._output_var = ctk.StringVar(value="")
        self._blur_var = ctk.DoubleVar(value=config.DEFAULT_BLUR_THRESHOLD)
        self._mode_var = ctk.StringVar(value=config.DEFAULT_FILE_MODE)
        self._blur_mode_var = ctk.StringVar(value="protect_bokeh")
        self._bokeh_sens_var = ctk.StringVar(value=config.BOKEH_SENSITIVITY)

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
        self._closing: bool = False
        self._telemetry_after_id: Optional[str] = None
        self._telemetry_var = ctk.StringVar(value="")
        self._resume_summary: ResumeSummary = ResumeSummary()
        self._worker_thread: Optional[threading.Thread] = None
        self._last_result: Optional[PipelineResult] = None

        # Comparison Tab state
        self._comparison_pairs: list[ComparisonPair] = []
        self._compare_index: int = 0
        self._compare_left_img: Optional[ctk.CTkImage] = None
        self._compare_right_img: Optional[ctk.CTkImage] = None

        # Real-time Gallery state
        self._active_gallery_cat: str = config.FOLDER_BLURRY_OR_CLOSED_EYES
        self._gallery_items: dict[str, list[PhotoRecord]] = {cat: [] for cat, _, _, _ in GALLERY_CATEGORIES}
        self._gallery_index_by_key: dict[str, tuple[str, PhotoRecord]] = {}
        self._selected_map: dict[str, bool] = {}
        self._gallery_check_vars: dict[str, ctk.BooleanVar] = {}
        self._gallery_card_frames: dict[str, ctk.CTkFrame] = {}
        self._focused_record_key: Optional[str] = None
        self._gallery_page: int = 0
        self._thumb_cache: OrderedDict[str, ctk.CTkImage] = OrderedDict()
        self._thumb_cache_max_size: int = THUMB_CACHE_MAX_SIZE
        self._cat_tab_buttons: dict[str, ctk.CTkButton] = {}

        # Scan History Tab state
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

        # Root Layout: Row 0 Top Bar + Row 1 (Left Sidebar ~330px + Right Workspace)
        self.grid_columnconfigure(0, weight=0, minsize=336)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=0)
        self.grid_rowconfigure(1, weight=1)

        self._build_top_bar()
        self._build_sidebar()
        self._build_workspace()

        self._refresh_trash_button()
        self._sync_open_output_buttons()
        self._render_comparison_pair()

        # Live reactive bindings
        self._input_var.trace_add("write", lambda *_: self._on_input_dir_changed())
        self._output_var.trace_add("write", lambda *_: self._sync_open_output_buttons())
        self._history_search_var.trace_add("write", lambda *_: self._schedule_history_search_refresh())
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ==================================================================
    # TOP BAR (Brand + Edition Badge + Open Output Folder Button)
    # ==================================================================
    def _build_top_bar(self) -> None:
        top_bar = create_card(self, corner_radius=12, alt=False, border=True)
        top_bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(12, 0))
        top_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            top_bar,
            text=f"PhotoOrganizerAI v{config.APP_VERSION_NAME}",
            font=font(18, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=(14, 10), pady=10)

        edition_tone = "duplicates" if config.IS_32BIT else "best_picks"
        edition_text = "32-bit Lite" if config.IS_32BIT else "64-bit Full AI"
        create_badge(top_bar, text=edition_text, tone=edition_tone).grid(
            row=0, column=1, sticky="w", pady=10
        )

        self._btn_top_open_output = ctk.CTkButton(
            top_bar,
            text="📂 เปิดโฟลเดอร์ Output",
            height=34,
            width=190,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._open_output_folder,
        )
        self._btn_top_open_output.grid(row=0, column=2, sticky="e", padx=(8, 12), pady=8)

    # ==================================================================
    # LEFT SIDEBAR (~324px)
    # ==================================================================
    def _build_sidebar(self) -> None:
        sidebar = create_card(self, corner_radius=12, alt=False, border=True, width=324)
        sidebar.grid(row=1, column=0, sticky="nsew", padx=(12, 8), pady=12)
        sidebar.grid_propagate(False)
        sidebar.grid_columnconfigure(0, weight=1)
        sidebar.grid_rowconfigure(1, weight=1)

        # Sidebar Section Header
        brand_box = ctk.CTkFrame(sidebar, fg_color="transparent")
        brand_box.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        brand_box.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            brand_box,
            text="ตั้งค่าการคัดแยก (Controls)",
            font=font(16, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        # Scrollable Sidebar Controls
        scroll = ctk.CTkScrollableFrame(sidebar, fg_color="transparent")
        scroll.grid(row=1, column=0, sticky="nsew", padx=4, pady=(0, 6))
        scroll.grid_columnconfigure(0, weight=1)

        # 1. Input & Output folders
        ctk.CTkLabel(
            scroll,
            text="1. โฟลเดอร์รูปภาพ (Input / Output)",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=0, column=0, sticky="w", padx=8, pady=(4, 4))

        in_row = ctk.CTkFrame(scroll, fg_color="transparent")
        in_row.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 6))
        in_row.grid_columnconfigure(0, weight=1)

        self._input_entry = ctk.CTkEntry(
            in_row,
            textvariable=self._input_var,
            placeholder_text="โฟลเดอร์ต้นทาง (Input)...",
            fg_color=PALETTE["bg_elevated"],
            border_color=PALETTE["border"],
            text_color=PALETTE["text"],
            font=font(13),
            height=30,
        )
        self._input_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self._btn_input = ctk.CTkButton(
            in_row,
            text="เลือก",
            width=56,
            height=30,
            **secondary_button_style(font=font(13, bold=True)),
            command=self._choose_input_dir,
        )
        self._btn_input.grid(row=0, column=1)

        out_row = ctk.CTkFrame(scroll, fg_color="transparent")
        out_row.grid(row=2, column=0, sticky="ew", padx=8, pady=(0, 10))
        out_row.grid_columnconfigure(0, weight=1)

        self._output_entry = ctk.CTkEntry(
            out_row,
            textvariable=self._output_var,
            placeholder_text="โฟลเดอร์ปลายทาง (Output)...",
            fg_color=PALETTE["bg_elevated"],
            border_color=PALETTE["border"],
            text_color=PALETTE["text"],
            font=font(13),
            height=30,
        )
        self._output_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self._btn_output = ctk.CTkButton(
            out_row,
            text="เลือก",
            width=56,
            height=30,
            **secondary_button_style(font=font(13, bold=True)),
            command=self._choose_output_dir,
        )
        self._btn_output.grid(row=0, column=1)

        # 2. Modular Task Selection
        task_card = create_card(scroll, corner_radius=10, alt=True, border=True)
        task_card.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 10))
        task_card.grid_columnconfigure(0, weight=1)

        task_hdr = ctk.CTkFrame(task_card, fg_color="transparent")
        task_hdr.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 4))
        task_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            task_hdr,
            text="2. ขั้นตอน (Tasks)",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=0, column=0, sticky="w")

        btn_wrap = ctk.CTkFrame(task_hdr, fg_color="transparent")
        btn_wrap.grid(row=0, column=1, sticky="e")

        self._btn_tasks_all = ctk.CTkButton(
            btn_wrap,
            text="All",
            width=40,
            height=22,
            **primary_button_style(font=font(12, bold=True), corner_radius=6),
            command=self.select_all_tasks,
        )
        self._btn_tasks_all.grid(row=0, column=0, padx=(0, 4))

        self._btn_tasks_clear = ctk.CTkButton(
            btn_wrap,
            text="Clear",
            width=46,
            height=22,
            **secondary_button_style(font=font(12), corner_radius=6),
            command=self.clear_task_selection,
        )
        self._btn_tasks_clear.grid(row=0, column=1)

        self._chk_task_blur = ctk.CTkCheckBox(
            task_card,
            text="1. Blur & Closed-Eye",
            variable=self._task_blur_var,
            font=font(13),
            text_color=PALETTE["text_secondary"],
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            border_color=PALETTE["border"],
            command=self._on_task_selection_change,
        )
        self._chk_task_blur.grid(row=1, column=0, sticky="w", padx=10, pady=(2, 4))

        self._chk_task_dup = ctk.CTkCheckBox(
            task_card,
            text="2. Exact Duplicates (pHash)",
            variable=self._task_dup_var,
            font=font(13),
            text_color=PALETTE["text_secondary"],
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            border_color=PALETTE["border"],
            command=self._on_task_selection_change,
        )
        self._chk_task_dup.grid(row=2, column=0, sticky="w", padx=10, pady=(0, 4))

        task3_label = (
            "3. Set & Best Pick (Lite)"
            if config.IS_32BIT
            else "3. Set & Best Pick (SigLIP)"
        )
        self._chk_task_group = ctk.CTkCheckBox(
            task_card,
            text=task3_label,
            variable=self._task_group_var,
            font=font(13),
            text_color=PALETTE["text_secondary"],
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            border_color=PALETTE["border"],
            command=self._on_task_selection_change,
        )
        self._chk_task_group.grid(row=3, column=0, sticky="w", padx=10, pady=(0, 6))

        self._task_hint_label = ctk.CTkLabel(
            task_card,
            text="โหมด All-in-One: รันครบ 1 → 2 → 3",
            font=font(12),
            text_color=PALETTE["text_muted"],
            wraplength=280,
            justify="left",
        )
        self._task_hint_label.grid(row=4, column=0, sticky="w", padx=10, pady=(0, 8))

        # 3. File Mode (copy / move / inplace)
        ctk.CTkLabel(
            scroll,
            text="3. โหมดไฟล์ (File Mode)",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=4, column=0, sticky="w", padx=8, pady=(0, 4))

        self._mode_selector = ctk.CTkSegmentedButton(
            scroll,
            values=FILE_MODES,
            variable=self._mode_var,
            fg_color=PALETTE["bg_elevated"],
            selected_color=PALETTE["primary"],
            selected_hover_color=PALETTE["primary_hover"],
            unselected_color=PALETTE["card_alt"],
            unselected_hover_color=PALETTE["control_hover"],
            text_color=PALETTE["text"],
            font=font(13, bold=True),
        )
        self._mode_selector.grid(row=5, column=0, sticky="ew", padx=8, pady=(0, 10))

        # 4. Blur Mode (protect_bokeh / strict / shake_only)
        ctk.CTkLabel(
            scroll,
            text="4. โหมดเบลอ (Blur Mode)",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=6, column=0, sticky="w", padx=8, pady=(0, 4))

        self._blur_mode_selector = ctk.CTkSegmentedButton(
            scroll,
            values=BLUR_MODES,
            variable=self._blur_mode_var,
            fg_color=PALETTE["bg_elevated"],
            selected_color=PALETTE["primary"],
            selected_hover_color=PALETTE["primary_hover"],
            unselected_color=PALETTE["card_alt"],
            unselected_hover_color=PALETTE["control_hover"],
            text_color=PALETTE["text"],
            font=font(12, bold=True),
            command=self._on_blur_mode_change,
        )
        self._blur_mode_selector.grid(row=7, column=0, sticky="ew", padx=8, pady=(0, 3))

        blur_hint_box = ctk.CTkFrame(scroll, fg_color="transparent")
        blur_hint_box.grid(row=8, column=0, sticky="ew", padx=0, pady=(0, 10))
        blur_hint_box.grid_columnconfigure(0, weight=1)
        self._blur_mode_hint_label = ctk.CTkLabel(
            blur_hint_box,
            text=BLUR_MODE_HINTS["protect_bokeh"],
            font=font(12),
            text_color=PALETTE["text_muted"],
            wraplength=280,
            justify="left",
        )
        self._blur_mode_hint_label.grid(row=0, column=0, sticky="w", padx=8, pady=(0, 4))

        bokeh_box = ctk.CTkFrame(blur_hint_box, fg_color="transparent")
        bokeh_box.grid(row=1, column=0, sticky="ew", padx=0, pady=(0, 0))
        bokeh_box.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            bokeh_box,
            text="ความไวคัดแยกโบเก้ (Bokeh Sensitivity)",
            font=font(12, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=0, column=0, sticky="w", padx=8, pady=(0, 2))
        self._bokeh_sens_selector = ctk.CTkSegmentedButton(
            bokeh_box,
            values=list(config.BOKEH_SENSITIVITY_LEVELS),
            variable=self._bokeh_sens_var,
            fg_color=PALETTE["bg_elevated"],
            selected_color=PALETTE["primary"],
            selected_hover_color=PALETTE["primary_hover"],
            unselected_color=PALETTE["card_alt"],
            unselected_hover_color=PALETTE["control_hover"],
            text_color=PALETTE["text"],
            font=font(12, bold=True),
        )
        self._bokeh_sens_selector.grid(row=1, column=0, sticky="ew", padx=8)

        # 5. Sharpness Threshold Slider
        blur_hdr = ctk.CTkFrame(scroll, fg_color="transparent")
        blur_hdr.grid(row=9, column=0, sticky="ew", padx=8, pady=(0, 2))
        blur_hdr.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            blur_hdr,
            text="5. เกณฑ์ความคมชัด (Blur Threshold)",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=0, column=0, sticky="w")

        self._blur_value_label = ctk.CTkLabel(
            blur_hdr,
            text=f"{self._blur_var.get():.0f}",
            font=font(14, bold=True),
            text_color=PALETTE["primary"],
        )
        self._blur_value_label.grid(row=0, column=1, sticky="e")

        self._blur_slider = ctk.CTkSlider(
            scroll,
            from_=config.BLUR_THRESHOLD_MIN,
            to=config.BLUR_THRESHOLD_MAX,
            number_of_steps=int((config.BLUR_THRESHOLD_MAX - config.BLUR_THRESHOLD_MIN) / 5),
            variable=self._blur_var,
            fg_color=PALETTE["bg_elevated"],
            progress_color=PALETTE["primary"],
            button_color=PALETTE["primary"],
            button_hover_color=PALETTE["primary_hover"],
            command=self._on_blur_slider_change,
        )
        self._blur_slider.grid(row=10, column=0, sticky="ew", padx=8, pady=(2, 10))

        # Pinned Sidebar Footer: TrashDialog button + Utilities
        footer = ctk.CTkFrame(sidebar, fg_color="transparent")
        footer.grid(row=2, column=0, sticky="ew", padx=12, pady=(4, 12))
        footer.grid_columnconfigure(0, weight=1)

        self._btn_open_trash = ctk.CTkButton(
            footer,
            text="🗑 ถังขยะ (0 ไฟล์ • 0 B)",
            height=36,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["card_alt"],
            hover_color=PALETTE["control_hover"],
            border_width=1,
            border_color=PALETTE["duplicates"],
            text_color=PALETTE["duplicates"],
            command=self.open_trash_dialog,
        )
        self._btn_open_trash.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        util_row = ctk.CTkFrame(footer, fg_color="transparent")
        util_row.grid(row=1, column=0, sticky="ew")
        util_row.grid_columnconfigure(0, weight=1, uniform="sutil")
        util_row.grid_columnconfigure(1, weight=1, uniform="sutil")

        self._btn_clear_cache = ctk.CTkButton(
            util_row,
            text="🗑 ล้างแคช",
            height=32,
            corner_radius=8,
            font=font(13, bold=True),
            fg_color="transparent",
            hover_color="#2B1418",
            border_width=1,
            border_color=PALETTE["blurry"],
            text_color=PALETTE["blurry"],
            command=self._clear_cache_action,
        )
        self._btn_clear_cache.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self._btn_open_output = ctk.CTkButton(
            util_row,
            text="📂 เปิด Output",
            height=32,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._open_output_folder,
        )
        self._btn_open_output.grid(row=0, column=1, sticky="ew", padx=(4, 0))

    # ==================================================================
    # RIGHT WORKSPACE
    # ==================================================================
    def _build_workspace(self) -> None:
        workspace = ctk.CTkFrame(self, fg_color="transparent")
        workspace.grid(row=1, column=1, sticky="nsew", padx=(0, 12), pady=12)
        workspace.grid_columnconfigure(0, weight=1)
        workspace.grid_rowconfigure(2, weight=1)

        # Row 0: Resume Banner (shown automatically when is_unfinished == True or cache exists)
        self._resume_banner_frame = ctk.CTkFrame(
            workspace,
            corner_radius=10,
            fg_color="#291F0D",
            border_width=1,
            border_color=PALETTE["duplicates"],
        )
        self._resume_banner_frame.grid_columnconfigure(0, weight=1)

        self._resume_banner_label = ctk.CTkLabel(
            self._resume_banner_frame,
            textvariable=self._resume_banner_var,
            font=font(14, bold=True),
            text_color="#FDE68A",
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self._resume_banner_label.grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        self._btn_banner_clear_cache = ctk.CTkButton(
            self._resume_banner_frame,
            text="ล้างแคช (Clear Cache)",
            width=140,
            height=28,
            corner_radius=8,
            font=font(13, bold=True),
            fg_color="transparent",
            hover_color="#451A1A",
            border_width=1,
            border_color=PALETTE["blurry"],
            text_color=PALETTE["blurry"],
            command=self._clear_cache_action,
        )
        self._btn_banner_clear_cache.grid(row=0, column=1, padx=(6, 12), pady=8)
        self._resume_banner_frame.grid_remove()

        # Row 1: 4 Real-Time Summary Cards
        cards_row = ctk.CTkFrame(workspace, fg_color="transparent")
        cards_row.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        for col in range(4):
            cards_row.grid_columnconfigure(col, weight=1, uniform="summary_cards")

        self._count_vars = {
            config.FOLDER_BEST_PICKS: ctk.StringVar(value="0"),
            config.FOLDER_REVIEW_SETS: ctk.StringVar(value="0"),
            config.FOLDER_DUPLICATES: ctk.StringVar(value="0"),
            config.FOLDER_BLURRY_OR_CLOSED_EYES: ctk.StringVar(value="0"),
        }
        card_specs = [
            (config.FOLDER_BEST_PICKS, "1_Best_Picks", "Best Picks", PALETTE["best_picks"]),
            (config.FOLDER_REVIEW_SETS, "2_Review_Sets", "Review Sets", PALETTE["review_sets"]),
            (config.FOLDER_DUPLICATES, "3_Duplicates", "Duplicates", PALETTE["duplicates"]),
            (config.FOLDER_BLURRY_OR_CLOSED_EYES, "4_Blurry_or_ClosedEyes", "Blurry / Eyes", PALETTE["blurry"]),
        ]
        for idx, (key, badge_text, title, accent) in enumerate(card_specs):
            card = create_card(cards_row, corner_radius=12, alt=False, border=True)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 8, 0))
            card.grid_columnconfigure(0, weight=1)

            hdr = ctk.CTkFrame(card, fg_color="transparent")
            hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 2))
            hdr.grid_columnconfigure(0, weight=1)

            ctk.CTkLabel(
                hdr,
                text=title,
                font=font(14, bold=True),
                text_color=accent,
                anchor="w",
            ).grid(row=0, column=0, sticky="w")

            create_badge(hdr, text=badge_text, tone=key).grid(row=0, column=1, sticky="e")

            ctk.CTkLabel(
                card,
                textvariable=self._count_vars[key],
                font=font(26, bold=True),
                text_color=PALETTE["text"],
                anchor="w",
            ).grid(row=1, column=0, sticky="w", padx=12, pady=(0, 10))

        # Row 2: 3-Tab Workspace Tabview
        self._tabview = ctk.CTkTabview(
            workspace,
            corner_radius=12,
            fg_color=PALETTE["card"],
            border_width=1,
            border_color=PALETTE["border"],
            segmented_button_fg_color=PALETTE["bg_elevated"],
            segmented_button_selected_color=PALETTE["primary"],
            segmented_button_selected_hover_color=PALETTE["primary_hover"],
            segmented_button_unselected_color=PALETTE["bg_elevated"],
            segmented_button_unselected_hover_color=PALETTE["control_hover"],
            segmented_button_font=font(15, bold=True),
            text_color=PALETTE["text"],
            command=self._on_tab_changed,
        )
        self._tabview.grid(row=2, column=0, sticky="nsew", pady=(0, 10))

        self._tab_compare = self._tabview.add(TAB_COMPARE)
        self._tab_gallery = self._tabview.add(TAB_GALLERY)
        self._tab_history = self._tabview.add(TAB_HISTORY)

        self._build_compare_tab(self._tab_compare)
        self._build_gallery_tab(self._tab_gallery)
        self._build_history_tab(self._tab_history)
        self._tabview.set(TAB_GALLERY)

        # Row 3: Bottom Control Bar (Start, Pause/Resume, Stop & ProgressBar)
        ctrl_bar = create_card(workspace, corner_radius=12, alt=False, border=True)
        ctrl_bar.grid(row=3, column=0, sticky="ew")
        ctrl_bar.grid_columnconfigure(0, weight=1)

        prog_wrap = ctk.CTkFrame(ctrl_bar, fg_color="transparent")
        prog_wrap.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        prog_wrap.grid_columnconfigure(0, weight=1)

        self._status_label = ctk.CTkLabel(
            prog_wrap,
            textvariable=self._status_var,
            font=font(14, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        )
        self._status_label.grid(row=0, column=0, sticky="ew", pady=(0, 4))

        self._progress_bar = ctk.CTkProgressBar(
            prog_wrap,
            height=10,
            fg_color=PALETTE["bg_elevated"],
            progress_color=PALETTE["primary"],
        )
        self._progress_bar.set(0.0)
        self._progress_bar.grid(row=1, column=0, sticky="ew")

        self._telemetry_label = ctk.CTkLabel(
            prog_wrap,
            textvariable=self._telemetry_var,
            font=font(12),
            text_color=PALETTE["text_secondary"],
            anchor="w",
        )
        self._telemetry_label.grid(row=2, column=0, sticky="ew", pady=(4, 0))

        btns_wrap = ctk.CTkFrame(ctrl_bar, fg_color="transparent")
        btns_wrap.grid(row=0, column=1, sticky="e", padx=(0, 14), pady=10)

        self._btn_start = ctk.CTkButton(
            btns_wrap,
            text="▶ Start",
            width=108,
            height=38,
            **primary_button_style(font=font(15, bold=True)),
            command=self._start_processing,
        )
        self._btn_start.grid(row=0, column=0, padx=(0, 6))

        self._btn_pause = ctk.CTkButton(
            btns_wrap,
            text="⏸ Pause",
            width=102,
            height=38,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["duplicates"],
            hover_color="#D97706",
            text_color="#111827",
            state="disabled",
            command=self._pause_processing,
        )
        self._btn_pause.grid(row=0, column=1, padx=(0, 6))

        self._btn_resume = ctk.CTkButton(
            btns_wrap,
            text="▶ Resume",
            width=106,
            height=38,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["best_picks"],
            hover_color=PALETTE["best_picks_hover"],
            text_color=PALETTE["primary_text"],
            state="disabled",
            command=self._resume_processing,
        )
        self._btn_resume.grid(row=0, column=2, padx=(0, 6))

        self._btn_cancel = ctk.CTkButton(
            btns_wrap,
            text="■ Stop",
            width=92,
            height=38,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["blurry"],
            hover_color=PALETTE["blurry_hover"],
            text_color=PALETTE["primary_text"],
            state="disabled",
            command=self._cancel_processing,
        )
        self._btn_cancel.grid(row=0, column=3)

    # ==================================================================
    # TAB 1: SIDE-BY-SIDE COMPARISON (ComparisonPair)
    # ==================================================================
    def _build_compare_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1, uniform="cmp")
        parent.grid_columnconfigure(1, weight=1, uniform="cmp")
        parent.grid_rowconfigure(1, weight=1)

        top = create_card(parent, corner_radius=10, alt=True, border=True)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", padx=6, pady=(6, 8))
        top.grid_columnconfigure(0, weight=1)

        self._compare_title_label = ctk.CTkLabel(
            top,
            text="ยังไม่มีคู่เปรียบเทียบ — กด Start เพื่อสแกนและสร้างคู่เปรียบเทียบอัตโนมัติ",
            font=font(15, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        )
        self._compare_title_label.grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        self._compare_sim_badge = create_badge(top, text="0 / 0", tone="indigo")
        self._compare_sim_badge.grid(row=0, column=1, padx=6, pady=8)

        self._btn_cmp_prev = ctk.CTkButton(
            top,
            text="◀ คู่ก่อนหน้า",
            width=104,
            height=30,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._compare_prev,
        )
        self._btn_cmp_prev.grid(row=0, column=2, padx=(4, 4), pady=8)

        self._btn_cmp_next = ctk.CTkButton(
            top,
            text="คู่ถัดไป ▶",
            width=104,
            height=30,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._compare_next,
        )
        self._btn_cmp_next.grid(row=0, column=3, padx=(0, 10), pady=8)

        # Left & Right comparison cards
        left_card = create_card(parent, corner_radius=12, alt=True, border=True)
        left_card.grid(row=1, column=0, sticky="nsew", padx=(6, 5), pady=(0, 8))
        left_card.grid_columnconfigure(0, weight=1)
        left_card.grid_rowconfigure(1, weight=1)

        self._cmp_left_badge = create_badge(left_card, text="Left", tone="best_picks")
        self._cmp_left_badge.grid(row=0, column=0, sticky="w", padx=12, pady=(10, 4))

        self._cmp_left_img_lbl = ctk.CTkLabel(
            left_card,
            text="ไม่มีภาพด้านซ้าย",
            font=font(14),
            text_color=PALETTE["text_muted"],
        )
        self._cmp_left_img_lbl.grid(row=1, column=0, sticky="nsew", padx=12, pady=6)

        self._cmp_left_meta_lbl = ctk.CTkLabel(
            left_card,
            text="-",
            font=font(13),
            text_color=PALETTE["text_secondary"],
            justify="left",
            anchor="w",
        )
        self._cmp_left_meta_lbl.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))

        self._btn_cmp_zoom_left = ctk.CTkButton(
            left_card,
            text="🔍 ขยายดูรูปซ้าย",
            height=30,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=lambda: self._open_compare_zoom(side="left"),
        )
        self._btn_cmp_zoom_left.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 10))

        right_card = create_card(parent, corner_radius=12, alt=True, border=True)
        right_card.grid(row=1, column=1, sticky="nsew", padx=(5, 6), pady=(0, 8))
        right_card.grid_columnconfigure(0, weight=1)
        right_card.grid_rowconfigure(1, weight=1)

        self._cmp_right_badge = create_badge(right_card, text="Right", tone="review_sets")
        self._cmp_right_badge.grid(row=0, column=0, sticky="w", padx=12, pady=(10, 4))

        self._cmp_right_img_lbl = ctk.CTkLabel(
            right_card,
            text="ไม่มีภาพด้านขวา",
            font=font(14),
            text_color=PALETTE["text_muted"],
        )
        self._cmp_right_img_lbl.grid(row=1, column=0, sticky="nsew", padx=12, pady=6)

        self._cmp_right_meta_lbl = ctk.CTkLabel(
            right_card,
            text="-",
            font=font(13),
            text_color=PALETTE["text_secondary"],
            justify="left",
            anchor="w",
        )
        self._cmp_right_meta_lbl.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))

        self._btn_cmp_zoom_right = ctk.CTkButton(
            right_card,
            text="🔍 ขยายดูรูปขวา",
            height=30,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=lambda: self._open_compare_zoom(side="right"),
        )
        self._btn_cmp_zoom_right.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 10))

        # Note bar
        note_card = create_card(parent, corner_radius=10, alt=True, border=True)
        note_card.grid(row=2, column=0, columnspan=2, sticky="ew", padx=6, pady=(0, 6))
        self._cmp_note_label = ctk.CTkLabel(
            note_card,
            text="หมายเหตุ: -",
            font=font(14),
            text_color=PALETTE["text_secondary"],
            anchor="w",
        )
        self._cmp_note_label.pack(fill="x", padx=12, pady=8)

    def set_comparison_pairs(self, pairs: list[ComparisonPair]) -> None:
        self._comparison_pairs = list(pairs)
        self._compare_index = 0
        self._render_comparison_pair()

    def _compare_prev(self) -> None:
        if self._compare_index > 0:
            self._compare_index -= 1
            self._render_comparison_pair()

    def _compare_next(self) -> None:
        if self._compare_index < len(self._comparison_pairs) - 1:
            self._compare_index += 1
            self._render_comparison_pair()

    @staticmethod
    def _tone_for_compare_label(label: str, category: str) -> str:
        low = (label or "").lower()
        if "best" in low or category == config.FOLDER_BEST_PICKS:
            return "best_picks"
        if "blur" in low or "eye" in low or category == config.FOLDER_BLURRY_OR_CLOSED_EYES:
            return "blurry"
        if "dup" in low or category == config.FOLDER_DUPLICATES:
            return "duplicates"
        if "review" in low or "alt" in low or category == config.FOLDER_REVIEW_SETS:
            return "review_sets"
        return "neutral"

    def _load_preview_image(self, record: PhotoRecord, max_size: tuple[int, int]) -> Optional[ctk.CTkImage]:
        img_path = (
            record.destination_path
            if (record.destination_path and record.destination_path.exists())
            else record.path
        )
        if not img_path or not img_path.exists():
            return None
        try:
            with open_pil_image(img_path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail(max_size, Image.Resampling.LANCZOS)
                return ctk.CTkImage(light_image=im.copy(), dark_image=im.copy(), size=im.size)
        except Exception:
            return None

    def _render_comparison_pair(self) -> None:
        if not self._comparison_pairs:
            self._compare_title_label.configure(
                text="ยังไม่มีคู่เปรียบเทียบ — กด Start เพื่อสแกนและสร้างคู่เปรียบเทียบอัตโนมัติ"
            )
            self._compare_sim_badge.configure(text="0 / 0", tone="neutral")
            self._btn_cmp_prev.configure(state="disabled")
            self._btn_cmp_next.configure(state="disabled")
            self._btn_cmp_zoom_left.configure(state="disabled")
            self._btn_cmp_zoom_right.configure(state="disabled")
            self._compare_left_img = None
            self._compare_right_img = None
            self._cmp_left_img_lbl.configure(image=None, text="ไม่มีภาพด้านซ้าย")
            self._cmp_right_img_lbl.configure(image=None, text="ไม่มีภาพด้านขวา")
            self._cmp_left_meta_lbl.configure(text="-")
            self._cmp_right_meta_lbl.configure(text="-")
            self._cmp_note_label.configure(text="หมายเหตุ: -")
            return

        pair = self._comparison_pairs[self._compare_index]
        self._compare_title_label.configure(text=pair.title)
        sim_txt = (
            f"คู่ที่ {self._compare_index + 1}/{len(self._comparison_pairs)} • คล้าย {pair.similarity * 100:.1f}%"
            if pair.similarity is not None
            else f"คู่ที่ {self._compare_index + 1}/{len(self._comparison_pairs)}"
        )
        self._compare_sim_badge.configure(text=sim_txt, tone="indigo")
        self._btn_cmp_prev.configure(state="normal" if self._compare_index > 0 else "disabled")
        self._btn_cmp_next.configure(
            state="normal" if self._compare_index < len(self._comparison_pairs) - 1 else "disabled"
        )

        # Left photo
        self._cmp_left_badge.configure(
            text=pair.left_label,
            tone=self._tone_for_compare_label(pair.left_label, pair.left_photo.category),
        )
        self._compare_left_img = self._load_preview_image(pair.left_photo, (380, 290))
        self._cmp_left_img_lbl.configure(
            image=self._compare_left_img,
            text="" if self._compare_left_img is not None else "ไม่พบภาพ",
        )
        self._cmp_left_meta_lbl.configure(
            text=(
                f"{pair.left_photo.path.name}  |  Sharp: {pair.left_photo.effective_sharpness:.1f}  |  "
                f"Quality: {pair.left_photo.quality_score:.1f}\n"
                f"{format_blur_metrics_tooltip(pair.left_photo)}"
            )
        )
        self._btn_cmp_zoom_left.configure(state="normal")

        # Right photo
        self._cmp_right_badge.configure(
            text=pair.right_label,
            tone=self._tone_for_compare_label(pair.right_label, pair.right_photo.category),
        )
        self._compare_right_img = self._load_preview_image(pair.right_photo, (380, 290))
        self._cmp_right_img_lbl.configure(
            image=self._compare_right_img,
            text="" if self._compare_right_img is not None else "ไม่พบภาพ",
        )
        self._cmp_right_meta_lbl.configure(
            text=(
                f"{pair.right_photo.path.name}  |  Sharp: {pair.right_photo.effective_sharpness:.1f}  |  "
                f"Quality: {pair.right_photo.quality_score:.1f}\n"
                f"{format_blur_metrics_tooltip(pair.right_photo)}"
            )
        )
        self._btn_cmp_zoom_right.configure(state="normal")
        self._cmp_note_label.configure(text=f"หมายเหตุ: {pair.note or '-'}")

    def _open_compare_zoom(self, side: str) -> Optional[ImageZoomDialog]:
        if not self._comparison_pairs:
            return None
        pair = self._comparison_pairs[self._compare_index]
        records = [pair.left_photo, pair.right_photo]
        start_idx = 0 if side == "left" else 1
        dlg = ImageZoomDialog(
            master=self,
            records=records,
            start_index=start_idx,
            is_selected_fn=lambda r: bool(self._selected_map.get(self._record_key(r), False)),
            toggle_select_fn=lambda r, chk: self._on_card_checkbox_toggle(self._record_key(r), chk),
        )
        dlg.focus()
        return dlg

    # ==================================================================
    # TAB 2: REAL-TIME 4-CATEGORY GALLERY + TRASH MANAGER
    # ==================================================================
    def _build_gallery_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(2, weight=1)

        # 4 Category Filter Tabs
        tabs_bar = ctk.CTkFrame(parent, fg_color="transparent")
        tabs_bar.grid(row=0, column=0, sticky="ew", padx=6, pady=(6, 6))
        for col in range(4):
            tabs_bar.grid_columnconfigure(col, weight=1, uniform="gtabs")

        for idx, (cat_key, label, _accent, _def_chk) in enumerate(GALLERY_CATEGORIES):
            btn = ctk.CTkButton(
                tabs_bar,
                text=f"{label} (0)",
                height=34,
                font=font(14, bold=True),
                corner_radius=8,
                command=lambda c=cat_key: self.switch_gallery_category(c),
            )
            btn.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 6, 0))
            self._cat_tab_buttons[cat_key] = btn

        # Gallery Toolbar
        toolbar = ctk.CTkFrame(parent, fg_color="transparent")
        toolbar.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 6))
        toolbar.grid_columnconfigure(3, weight=1)

        self._btn_gal_select_all = ctk.CTkButton(
            toolbar,
            text="☑ เลือกทั้งหมด",
            height=30,
            width=126,
            **secondary_button_style(font=font(13, bold=True)),
            command=self.gallery_select_all,
        )
        self._btn_gal_select_all.grid(row=0, column=0, padx=(0, 6))

        self._btn_gal_deselect_all = ctk.CTkButton(
            toolbar,
            text="☐ ยกเลิกทั้งหมด",
            height=30,
            width=130,
            **secondary_button_style(font=font(13)),
            command=self.gallery_deselect_all,
        )
        self._btn_gal_deselect_all.grid(row=0, column=1, padx=(0, 6))

        self._btn_gal_zoom = ctk.CTkButton(
            toolbar,
            text="🔍 ขยายดูรูปเต็ม (Zoom)",
            height=30,
            width=176,
            **primary_button_style(font=font(13, bold=True)),
            command=self.open_zoom_quick_view,
        )
        self._btn_gal_zoom.grid(row=0, column=2, padx=(0, 6))

        page_box = ctk.CTkFrame(toolbar, fg_color="transparent")
        page_box.grid(row=0, column=3, sticky="e")

        self._btn_page_prev = ctk.CTkButton(
            page_box,
            text="◀",
            width=30,
            height=28,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._gallery_prev_page,
        )
        self._btn_page_prev.grid(row=0, column=0, padx=(0, 4))

        self._page_label = ctk.CTkLabel(
            page_box,
            text="หน้า 1/1",
            font=font(13),
            text_color=PALETTE["text_secondary"],
        )
        self._page_label.grid(row=0, column=1, padx=4)

        self._btn_page_next = ctk.CTkButton(
            page_box,
            text="▶",
            width=30,
            height=28,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._gallery_next_page,
        )
        self._btn_page_next.grid(row=0, column=2, padx=(4, 0))

        # Scrollable Thumbnail Grid
        self._gallery_scroll = ctk.CTkScrollableFrame(
            parent,
            corner_radius=10,
            fg_color=PALETTE["bg_elevated"],
            border_width=1,
            border_color=PALETTE["border"],
        )
        self._gallery_scroll.grid(row=2, column=0, sticky="nsew", padx=6, pady=(0, 8))
        for col in range(GALLERY_COLUMNS):
            self._gallery_scroll.grid_columnconfigure(col, weight=1, uniform="gcol")

        # Bottom Action Bar
        action_bar = create_card(parent, corner_radius=10, alt=True, border=True)
        action_bar.grid(row=3, column=0, sticky="ew", padx=6, pady=(0, 6))
        action_bar.grid_columnconfigure(0, weight=1)

        self._selection_summary_label = ctk.CTkLabel(
            action_bar,
            text="เลือกแล้ว 0 รูป (0 B) — ดับเบิลคลิกที่รูปเพื่อขยายดูรายละเอียด",
            font=font(14, bold=True),
            text_color=PALETTE["text_secondary"],
            anchor="w",
        )
        self._selection_summary_label.grid(row=0, column=0, sticky="ew", padx=12, pady=8)

        self._btn_move_trash = ctk.CTkButton(
            action_bar,
            text="🗑 ย้ายลงถังขยะ 30 วัน",
            height=34,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["duplicates"],
            hover_color="#D97706",
            text_color="#111827",
            state="disabled",
            command=self.action_move_selected_to_trash,
        )
        self._btn_move_trash.grid(row=0, column=1, padx=(6, 6), pady=8)

        self._btn_delete_perm = ctk.CTkButton(
            action_bar,
            text="✖ ลบถาวรทันที",
            height=34,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["blurry"],
            hover_color=PALETTE["blurry_hover"],
            text_color=PALETTE["primary_text"],
            state="disabled",
            command=self.action_delete_selected_permanently,
        )
        self._btn_delete_perm.grid(row=0, column=2, padx=(0, 6), pady=8)

        self._btn_finalize = ctk.CTkButton(
            action_bar,
            text="🧹 เก็บงาน / ส่งคืนไฟล์กลับต้นทาง",
            height=34,
            **secondary_button_style(font=font(14, bold=True)),
            command=self.action_finalize_output_to_source,
        )
        self._btn_finalize.grid(row=0, column=3, padx=(0, 10), pady=8)

        self._update_gallery_tab_styles()
        self._render_gallery_page()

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
                items = self._gallery_items[cat]
                for i, r in enumerate(items):
                    if self._record_key(r) == key:
                        items[i] = record
                        break
                self._gallery_index_by_key[key] = (cat, record)
                return
            self._gallery_items[old_cat] = [
                r for r in self._gallery_items[old_cat] if self._record_key(r) != key
            ]

        self._gallery_items[cat].append(record)
        self._gallery_index_by_key[key] = (cat, record)

        if key not in self._selected_map:
            self._selected_map[key] = cat in AUTO_CHECK_CATEGORIES

        self._count_vars[cat].set(str(len(self._gallery_items[cat])))
        self._update_gallery_tab_styles()

        if cat == self._active_gallery_cat:
            items = self._gallery_items[cat]
            new_idx = len(items) - 1
            page_start = self._gallery_page * GALLERY_PAGE_SIZE
            page_end = page_start + GALLERY_PAGE_SIZE
            if new_idx == 0 and self._gallery_page == 0:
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
                btn.configure(
                    fg_color=accent,
                    hover_color=accent,
                    text_color="#FFFFFF",
                    border_width=0,
                )
            else:
                btn.configure(
                    fg_color=PALETTE["card_alt"],
                    hover_color=PALETTE["control_hover"],
                    text_color=PALETTE["text_secondary"],
                    border_width=1,
                    border_color=accent,
                )

    def _get_thumbnail(self, record: PhotoRecord) -> Optional[ctk.CTkImage]:
        key = self._record_key(record)
        cached = self._thumb_cache.get(key)
        if cached is not None:
            self._thumb_cache.move_to_end(key)
            return cached

        img_path = (
            record.destination_path
            if (record.destination_path and record.destination_path.exists())
            else record.path
        )
        if not img_path or not img_path.exists():
            return None
        try:
            with open_pil_image(img_path) as im:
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

        card = create_card(
            self._gallery_scroll,
            corner_radius=10,
            alt=False,
            border=True,
            border_width=2 if is_focused else 1,
            border_color=PALETTE["primary"] if is_focused else PALETTE["border"],
        )
        card.grid(row=row_i, column=col_i, sticky="nsew", padx=5, pady=5)
        card.grid_columnconfigure(0, weight=1)
        self._gallery_card_frames[key] = card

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
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            border_color=PALETTE["border"],
            command=lambda k=key, v=var: self._on_card_checkbox_toggle(k, bool(v.get())),
        )
        chk.grid(row=0, column=0, sticky="w")

        badge_text = self._card_badge_text(record)
        lbl_badge = ctk.CTkLabel(
            top_row,
            text=badge_text,
            font=font(12, bold=True),
            text_color=PALETTE["text_muted"],
            anchor="e",
        )
        lbl_badge.grid(row=0, column=1, sticky="e")

        thumb = self._get_thumbnail(record)
        img_lbl = ctk.CTkLabel(
            card,
            text="" if thumb is not None else "ไม่พบภาพ",
            image=thumb,
            height=120,
            text_color=PALETTE["text_dim"],
            cursor="hand2",
        )
        img_lbl.grid(row=1, column=0, sticky="nsew", padx=6, pady=2)

        short_name = record.path.name
        if len(short_name) > 22:
            short_name = short_name[:12] + "..." + short_name[-7:]
        lbl_name = ctk.CTkLabel(
            card,
            text=short_name,
            font=font(13),
            text_color=PALETTE["text_secondary"],
            anchor="center",
        )
        lbl_name.grid(row=2, column=0, sticky="ew", padx=6, pady=(2, 6))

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
                font=font(14),
                text_color=PALETTE["text_muted"],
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
            self._gallery_card_frames[prev].configure(border_width=1, border_color=PALETTE["border"])
        if key in self._gallery_card_frames:
            self._gallery_card_frames[key].configure(border_width=2, border_color=PALETTE["primary"])

    def _on_card_checkbox_toggle(self, key: str, checked: bool) -> None:
        self._selected_map[key] = checked
        if key in self._gallery_check_vars:
            self._gallery_check_vars[key].set(checked)
        self._update_selection_action_bar()

    def gallery_select_all(self) -> None:
        for rec in self._gallery_items.get(self._active_gallery_cat, []):
            key = self._record_key(rec)
            self._selected_map[key] = True
            if key in self._gallery_check_vars:
                self._gallery_check_vars[key].set(True)
        self._update_selection_action_bar()

    def gallery_deselect_all(self) -> None:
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
            self._on_card_checkbox_toggle(self._record_key(rec), checked)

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

    def _collect_output_roots(self) -> list[Path]:
        """Current Output dir plus derived input/Output and all Output folders from scan history (deduplicated)."""
        roots: list[Path] = []
        seen: set[str] = set()
        out_txt = self._output_var.get().strip()
        in_txt = self._input_var.get().strip()
        candidates = [out_txt]
        if in_txt:
            candidates.append(str(Path(in_txt) / config.OUTPUT_SUBDIR_NAME))
        try:
            candidates.extend(self._cache_manager.get_output_folder_history(limit=50))
        except Exception:
            pass
        for raw in candidates:
            if not raw:
                continue
            p = Path(raw)
            k = os.path.normcase(str(p))
            if k not in seen:
                seen.add(k)
                roots.append(p)
        return roots

    def _release_thumbnail_handles(self, records: list[PhotoRecord]) -> None:
        """Drop cached thumbnails/previews of these records so Windows does not keep files locked."""
        for r in records:
            self._thumb_cache.pop(self._record_key(r), None)
        self._compare_left_img = None
        self._compare_right_img = None
        self._history_thumb_img = None
        gc.collect()

    def action_move_selected_to_trash(self) -> None:
        selected = self.get_checked_records_in_active_category()
        if not selected:
            return
        self._release_thumbnail_handles(selected)
        res = self._trash_manager.move_to_trash(selected, extra_search_roots=self._collect_output_roots())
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

        self._release_thumbnail_handles(selected)
        res = self._trash_manager.delete_permanently(selected, extra_search_roots=self._collect_output_roots())
        if res.processed_paths:
            self._remove_records_from_gallery(res.processed_paths)
        self._status_var.set(
            f"ลบถาวรเรียบร้อยแล้ว {res.succeeded_count:,} รูป (คืนพื้นที่ {format_bytes(res.bytes_affected)})"
        )
        if res.errors:
            messagebox.showwarning("แจ้งเตือนบางรายการ", "\n".join(res.errors[:5]))

    def _prompt_finalize_options(self) -> Optional[dict]:
        """Ask user whether to return all files to source or split selected groups into new folders."""
        if IS_HEADLESS:
            if not messagebox.askyesno(
                "เลือกวิธีเก็บงาน / ส่งรูปคืนโฟลเดอร์",
                "ต้องการส่งรูปทั้งหมดคืนโฟลเดอร์เดิม (ใช่) หรือยกเลิก (ไม่)?",
            ):
                return None
            return {"strategy": "return_all"}

        result_holder: dict = {"opts": None}
        dlg = ctk.CTkToplevel(self)
        dlg.title("เลือกวิธีเก็บงาน / จัดระเบียบโฟลเดอร์ (v1.8.0.88)")
        dlg.geometry("560x560")
        dlg.transient(self)
        dlg.grab_set()

        strategy_var = ctk.StringVar(value="return_all")
        cat_vars = {cat: ctk.BooleanVar(value=(cat == config.FOLDER_BEST_PICKS)) for cat in config.OUTPUT_FOLDERS}
        use_date_var = ctk.BooleanVar(value=True)
        use_loc_var = ctk.BooleanVar(value=False)
        use_person_var = ctk.BooleanVar(value=False)
        multi_face_var = ctk.StringVar(value="family_group")
        action_var = ctk.StringVar(value="move")
        in_txt = self._input_var.get().strip()
        default_new = str(Path(in_txt) / "Organized_Export") if in_txt else "Organized_Export"
        target_var = ctk.StringVar(value=default_new)

        ctk.CTkLabel(
            dlg,
            text="🧹 กรุณาเลือกรูปแบบการส่งรูปคืน / แยกโฟลเดอร์ใหม่ก่อนดำเนินการ",
            font=font(15, bold=True),
            text_color=PALETTE["text"],
        ).pack(anchor="w", padx=16, pady=(14, 8))

        ctk.CTkRadioButton(
            dlg,
            text="1. ส่งคืนโฟลเดอร์เดิมทั้งหมด (พร้อมจัดเรียงและลบสำเนาซ้ำซ้อน)",
            variable=strategy_var,
            value="return_all",
            font=font(13, bold=True),
        ).pack(anchor="w", padx=18, pady=4)

        ctk.CTkRadioButton(
            dlg,
            text="2. แยกรูปกลุ่มที่เลือกออกไปสร้างโฟลเดอร์ใหม่ ([ปี-เดือน-วัน] / [สถานที่] / [บุคคล])",
            variable=strategy_var,
            value="split_new_folder",
            font=font(13, bold=True),
        ).pack(anchor="w", padx=18, pady=(6, 4))

        opt_frame = create_card(dlg, corner_radius=10, alt=True, border=True)
        opt_frame.pack(fill="x", padx=16, pady=6)

        ctk.CTkLabel(opt_frame, text="เลือกกลุ่มผลสแกนที่ต้องการแยกออก:", font=font(12, bold=True)).pack(anchor="w", padx=12, pady=(8, 2))
        cat_row = ctk.CTkFrame(opt_frame, fg_color="transparent")
        cat_row.pack(fill="x", padx=12, pady=2)
        for cat in config.OUTPUT_FOLDERS:
            ctk.CTkCheckBox(cat_row, text=cat, variable=cat_vars[cat], font=font(11)).pack(anchor="w", pady=1)

        ctk.CTkLabel(opt_frame, text="โครงสร้างโฟลเดอร์ย่อยอัตโนมัติ (Metadata):", font=font(12, bold=True)).pack(anchor="w", padx=12, pady=(8, 2))
        ctk.CTkCheckBox(opt_frame, text="📅 แยกตามวัน (EXIF DateTimeOriginal -> fallback mtime)", variable=use_date_var, font=font(11)).pack(anchor="w", padx=16, pady=1)
        ctk.CTkCheckBox(opt_frame, text="📍 แยกตามสถานที่ (EXIF GPS -> แคชใน cache.db / ไม่ระบุสถานที่)", variable=use_loc_var, font=font(11)).pack(anchor="w", padx=16, pady=1)
        ctk.CTkCheckBox(opt_frame, text="👤 แยกตามบุคคล / หน้าคน (Face Clustering / วิวและสิ่งของ)", variable=use_person_var, font=font(11)).pack(anchor="w", padx=16, pady=1)

        face_row = ctk.CTkFrame(opt_frame, fg_color="transparent")
        face_row.pack(fill="x", padx=16, pady=(4, 4))
        ctk.CTkRadioButton(face_row, text="หลายคน -> กลุ่มครอบครัว", variable=multi_face_var, value="family_group", font=font(11)).pack(side="left", padx=(0, 12))
        ctk.CTkRadioButton(face_row, text="หลายคน -> Copy แยกทุกชื่อ", variable=multi_face_var, value="copy_per_person", font=font(11)).pack(side="left")

        ctk.CTkLabel(opt_frame, text="โฟลเดอร์ปลายทางใหม่:", font=font(12, bold=True)).pack(anchor="w", padx=12, pady=(6, 2))
        ctk.CTkEntry(opt_frame, textvariable=target_var, font=font(11)).pack(fill="x", padx=12, pady=(0, 10))

        btn_row = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(10, 14))

        def _on_ok() -> None:
            result_holder["opts"] = {
                "strategy": strategy_var.get(),
                "split_categories": [c for c, v in cat_vars.items() if v.get()],
                "target_new_folder": target_var.get().strip(),
                "use_date": bool(use_date_var.get()),
                "use_location": bool(use_loc_var.get()),
                "use_person": bool(use_person_var.get()),
                "multi_face_mode": multi_face_var.get(),
                "file_action": action_var.get(),
            }
            dlg.destroy()

        ctk.CTkButton(btn_row, text="ยกเลิก", fg_color="gray35", command=dlg.destroy).pack(side="right", padx=(8, 0))
        ctk.CTkButton(btn_row, text="ดูสรุป Preview ก่อนทำจริง →", command=_on_ok).pack(side="right")

        self.wait_window(dlg)
        return result_holder["opts"]

    def action_finalize_output_to_source(self, finalize_options: Optional[dict] = None) -> None:
        """Ask user how to finalize (return all or split into new metadata folders), preview, confirm, then execute."""
        if self._run_state in ("running", "paused"):
            messagebox.showwarning("ยังทำงานอยู่", "กรุณาหยุดการสแกนก่อนเก็บงาน")
            return

        opts = finalize_options if finalize_options is not None else self._prompt_finalize_options()
        if not opts:
            return

        roots = self._collect_output_roots()
        dest_to_orig: dict[str, Path] = {}
        record_lookup: dict[str, dict] = {}
        all_records: list[PhotoRecord] = []
        for items in self._gallery_items.values():
            for rec in items:
                all_records.append(rec)
                info = {
                    "faces_detected": rec.faces_detected,
                    "person_labels": list(getattr(rec, "person_labels", []) or []),
                    "location_name": getattr(rec, "location_name", "") or "",
                    "gps_lat": getattr(rec, "gps_lat", None),
                    "gps_lon": getattr(rec, "gps_lon", None),
                }
                record_lookup[os.path.normcase(os.path.abspath(str(rec.path)))] = info
                if rec.destination_path:
                    dnorm = os.path.normcase(os.path.abspath(str(rec.destination_path)))
                    dest_to_orig[dnorm] = rec.path
                    record_lookup[dnorm] = info

        in_txt = self._input_var.get().strip()
        fallback_in = Path(in_txt) if in_txt else None
        strategy = str(opts.get("strategy") or "return_all")

        plan = build_finalize_plan(
            output_roots=roots,
            dest_to_orig=dest_to_orig,
            fallback_input=fallback_in,
            strategy=strategy,
            split_categories=opts.get("split_categories"),
            target_new_folder=opts.get("target_new_folder"),
            use_date=bool(opts.get("use_date", False)),
            use_location=bool(opts.get("use_location", False)),
            use_person=bool(opts.get("use_person", False)),
            multi_face_mode=str(opts.get("multi_face_mode") or "family_group"),
            file_action=str(opts.get("file_action") or "move"),
            record_lookup=record_lookup,
            cache_manager=self._cache_manager,
        )

        # Always display Preview Summary and ask for explicit confirmation before moving/copying files
        preview_lines = [plan["message"], ""]
        for fb in plan.get("target_folders_summary", [])[:8]:
            preview_lines.append(f"• {fb['folder']} ({fb['count']:,} ไฟล์)")
        if plan.get("target_folder_count", 0) > 8:
            preview_lines.append(f"... และอีก {plan['target_folder_count'] - 8} โฟลเดอร์")
        preview_lines.append("\nต้องการยืนยันดำเนินการตามแผนนี้หรือไม่?")

        if not messagebox.askyesno("สรุป Preview ก่อนดำเนินการจริง", "\n".join(preview_lines)):
            return

        self._release_thumbnail_handles(all_records)

        if strategy == "return_all":
            moved, deleted, freed = finalize_outputs_to_source(roots, dest_to_orig, fallback_in)
            copied = 0
            try:
                self._cache_manager.mark_outputs_finalized([str(r) for r in roots])
                self._cache_manager.flush()
            except Exception:
                pass
        else:
            exec_res = execute_finalize_plan(plan, cache_manager=self._cache_manager)
            moved = int(exec_res.get("moved", 0))
            copied = int(exec_res.get("copied", 0))
            deleted = int(exec_res.get("redundant_deleted", 0))
            freed = int(exec_res.get("bytes_freed", 0))

        self._reset_gallery()
        for cat in self._count_vars:
            self._count_vars[cat].set("0")
        self._update_counts_ui(0, 0, 0, 0)
        self.set_comparison_pairs([])
        self._update_gallery_tab_styles()
        self._render_gallery_page()
        self._update_selection_action_bar()
        self._refresh_trash_button()
        self._status_var.set(
            f"เก็บงานเสร็จแล้ว! ย้าย {moved:,} ไฟล์"
            + (f" • คัดลอก {copied:,} ไฟล์" if copied else "")
            + f" • ลบสำเนาซ้ำซ้อน {deleted:,} ไฟล์ (ประหยัดพื้นที่ {format_bytes(freed)})"
        )

    # ==================================================================
    # TAB 3: SCAN HISTORY & SEARCH
    # ==================================================================
    def _build_history_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=0, minsize=310)
        parent.grid_columnconfigure(1, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        top_bar = create_card(parent, corner_radius=10, alt=True, border=True)
        top_bar.grid(row=0, column=0, columnspan=2, sticky="ew", padx=6, pady=(6, 8))
        top_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            top_bar,
            text="🔍 ค้นหา:",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=0, column=0, padx=(12, 8), pady=10)

        self._history_search_entry = ctk.CTkEntry(
            top_bar,
            textvariable=self._history_search_var,
            placeholder_text="พิมพ์ชื่อไฟล์รูปภาพ หรือชื่อโฟลเดอร์เพื่อค้นหาแบบเรียลไทม์...",
            fg_color=PALETTE["bg_elevated"],
            border_color=PALETTE["border"],
            text_color=PALETTE["text"],
            height=32,
        )
        self._history_search_entry.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=10)

        ctk.CTkLabel(
            top_bar,
            text="หมวดหมู่:",
            font=font(14, bold=True),
            text_color=PALETTE["text"],
        ).grid(row=0, column=2, padx=(4, 6), pady=10)

        self._history_category_menu = ctk.CTkOptionMenu(
            top_bar,
            values=list(HISTORY_CATEGORY_OPTIONS.keys()),
            variable=self._history_category_var,
            fg_color=PALETTE["bg_elevated"],
            button_color=PALETTE["control_bg"],
            button_hover_color=PALETTE["control_hover"],
            text_color=PALETTE["text"],
            width=175,
            height=32,
            command=lambda _: self._refresh_history_files_table(),
        )
        self._history_category_menu.grid(row=0, column=3, padx=(0, 8), pady=10)

        self._btn_history_all_sessions = ctk.CTkButton(
            top_bar,
            text="ดูทุกรอบ",
            width=78,
            height=32,
            **secondary_button_style(font=font(13, bold=True)),
            command=self._clear_selected_session,
        )
        self._btn_history_all_sessions.grid(row=0, column=4, padx=(0, 6), pady=10)

        self._btn_history_refresh = ctk.CTkButton(
            top_bar,
            text="รีเฟรช",
            width=72,
            height=32,
            **primary_button_style(font=font(13, bold=True)),
            command=self.refresh_history_view,
        )
        self._btn_history_refresh.grid(row=0, column=5, padx=(0, 12), pady=10)

        # Left Pane: Session List
        sess_panel = create_card(parent, corner_radius=10, alt=True, border=True)
        sess_panel.grid(row=1, column=0, sticky="nsew", padx=(6, 6), pady=(0, 6))
        sess_panel.grid_columnconfigure(0, weight=1)
        sess_panel.grid_rowconfigure(1, weight=1)

        self._session_list_header = ctk.CTkLabel(
            sess_panel,
            text="ประวัติรอบการสแกน (0 รอบ)",
            font=font(15, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        )
        self._session_list_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))

        self._session_scroll = ctk.CTkScrollableFrame(sess_panel, fg_color="transparent")
        self._session_scroll.grid(row=1, column=0, sticky="nsew", padx=4, pady=(0, 8))
        self._session_scroll.grid_columnconfigure(0, weight=1)

        sess_actions = ctk.CTkFrame(sess_panel, fg_color="transparent")
        sess_actions.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))
        sess_actions.grid_columnconfigure(0, weight=1)

        self._btn_history_load_resume = ctk.CTkButton(
            sess_actions,
            text="▶ ทำต่อจากรอบนี้ (Load & Resume)",
            height=34,
            corner_radius=8,
            font=font(14, bold=True),
            fg_color=PALETTE["best_picks"],
            hover_color=PALETTE["best_picks_hover"],
            text_color=PALETTE["primary_text"],
            state="disabled",
            command=self.load_and_resume_selected_session,
        )
        self._btn_history_load_resume.grid(row=0, column=0, sticky="ew", pady=(0, 6))

        self._btn_history_open_output = ctk.CTkButton(
            sess_actions,
            text="📂 เปิดโฟลเดอร์ปลายทาง",
            height=32,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._open_selected_session_output,
        )
        self._btn_history_open_output.grid(row=1, column=0, sticky="ew")

        # Right Pane: File Results Treeview + Thumbnail Preview
        files_panel = create_card(parent, corner_radius=10, alt=True, border=True)
        files_panel.grid(row=1, column=1, sticky="nsew", padx=(4, 6), pady=(0, 6))
        files_panel.grid_columnconfigure(0, weight=1)
        files_panel.grid_rowconfigure(1, weight=1)

        self._files_table_header = ctk.CTkLabel(
            files_panel,
            text="รายชื่อไฟล์ผลลัพธ์ (0 รายการ)",
            font=font(15, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        )
        self._files_table_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 6))

        tree_wrap = create_card(files_panel, corner_radius=8, alt=False, border=True)
        tree_wrap.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 8))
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

        self._history_tree.column("filename", width=190, minwidth=120, anchor="w")
        self._history_tree.column("category", width=135, minwidth=100, anchor="center")
        self._history_tree.column("blur_score", width=85, minwidth=70, anchor="e")
        self._history_tree.column("set_group", width=65, minwidth=50, anchor="center")
        self._history_tree.column("destination", width=320, minwidth=160, anchor="w")

        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self._history_tree.yview)
        hsb = ttk.Scrollbar(tree_wrap, orient="horizontal", command=self._history_tree.xview)
        self._history_tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self._history_tree.grid(row=0, column=0, sticky="nsew", padx=(4, 0), pady=(4, 0))
        vsb.grid(row=0, column=1, sticky="ns", pady=(4, 0))
        hsb.grid(row=1, column=0, sticky="ew", padx=(4, 0))
        self._history_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_history_file_selected())

        detail_card = create_card(files_panel, corner_radius=10, alt=False, border=True, height=170)
        detail_card.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))
        detail_card.grid_columnconfigure(1, weight=1)
        detail_card.grid_propagate(False)

        thumb_box = create_card(detail_card, corner_radius=8, alt=True, border=True, width=185, height=146)
        thumb_box.grid(row=0, column=0, rowspan=2, padx=(10, 12), pady=12, sticky="ns")
        thumb_box.grid_propagate(False)
        thumb_box.grid_columnconfigure(0, weight=1)
        thumb_box.grid_rowconfigure(0, weight=1)

        self._history_thumb_label = ctk.CTkLabel(
            thumb_box,
            text="คลิกเลือกไฟล์\nเพื่อดูภาพตัวอย่าง",
            font=font(13),
            text_color=PALETTE["text_muted"],
        )
        self._history_thumb_label.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)

        self._history_file_meta_label = ctk.CTkLabel(
            detail_card,
            text="เลือกไฟล์จากตารางด้านบนเพื่อดูรายละเอียดและเปิดตำแหน่งไฟล์",
            font=font(13),
            text_color=PALETTE["text_secondary"],
            anchor="nw",
            justify="left",
            wraplength=480,
        )
        self._history_file_meta_label.grid(row=0, column=1, sticky="nsew", padx=(0, 12), pady=(12, 4))

        self._btn_show_in_explorer = ctk.CTkButton(
            detail_card,
            text="📂 เปิดตำแหน่งไฟล์ (Show in Explorer)",
            height=32,
            width=230,
            **secondary_button_style(font=font(13, bold=True)),
            state="disabled",
            command=self._show_selected_file_in_explorer,
        )
        self._btn_show_in_explorer.grid(row=1, column=1, sticky="sw", padx=(0, 12), pady=(4, 12))

    def _configure_treeview_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        bg = PALETTE["bg_elevated"]
        fg = PALETTE["text"]
        head_bg = PALETTE["card_alt"]
        style.configure(
            "History.Treeview",
            background=bg,
            foreground=fg,
            fieldbackground=bg,
            rowheight=32,
            font=("Segoe UI", 12),
        )
        style.configure(
            "History.Treeview.Heading",
            background=head_bg,
            foreground=fg,
            font=("Segoe UI", 12, "bold"),
            relief="flat",
        )
        style.map(
            "History.Treeview",
            background=[("selected", PALETTE["primary"])],
            foreground=[("selected", "#ffffff")],
        )

    def _on_tab_changed(self) -> None:
        if self._tabview.get() == TAB_HISTORY:
            self.refresh_history_view()

    def _schedule_history_search_refresh(self) -> None:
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
        if self._history_search_after_id is not None:
            try:
                self.after_cancel(self._history_search_after_id)
            except Exception:
                pass
            self._history_search_after_id = None
        if not self._is_ui_alive():
            return
        try:
            self.refresh_history_view()
        except Exception:
            pass

    def refresh_history_view(self) -> None:
        query = self._history_search_var.get().strip()
        sessions = self._cache_manager.list_scan_sessions(search_query=query)
        self._history_sessions = sessions

        if self._selected_session is not None:
            still_present = next(
                (s for s in sessions if s.session_id == self._selected_session.session_id),
                None,
            )
            self._selected_session = still_present

        self._render_session_cards()
        self._refresh_history_files_table()

    def _render_session_cards(self) -> None:
        for child in self._session_scroll.winfo_children():
            child.destroy()
        self._session_cards.clear()

        self._session_list_header.configure(
            text=f"ประวัติรอบการสแกน ({len(self._history_sessions):,} รอบ)"
        )

        if not self._history_sessions:
            ctk.CTkLabel(
                self._session_scroll,
                text="ยังไม่มีประวัติการสแกนที่ตรงกับเงื่อนไข",
                text_color=PALETTE["text_muted"],
                font=font(14),
            ).grid(row=0, column=0, pady=24, padx=10)
            self._btn_history_load_resume.configure(state="disabled")
            self._btn_history_open_output.configure(state="disabled")
            return

        for idx, sess in enumerate(self._history_sessions):
            is_selected = (
                self._selected_session is not None
                and self._selected_session.session_id == sess.session_id
            )
            card = create_card(
                self._session_scroll,
                corner_radius=10,
                alt=False,
                border=True,
                border_width=2 if is_selected else 1,
                border_color=PALETTE["primary"] if is_selected else PALETTE["border"],
                cursor="hand2",
            )
            card.grid(row=idx, column=0, sticky="ew", padx=4, pady=(0, 8))
            card.grid_columnconfigure(0, weight=1)
            self._session_cards[sess.session_id] = card

            top_row = ctk.CTkFrame(card, fg_color="transparent")
            top_row.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 2))
            top_row.grid_columnconfigure(0, weight=1)

            ts_display = sess.timestamp.replace("T", " ")[:19]
            lbl_ts = ctk.CTkLabel(
                top_row,
                text=f"#{sess.session_id}  •  {ts_display}",
                font=font(13, bold=True),
                text_color=PALETTE["text_secondary"],
                anchor="w",
            )
            lbl_ts.grid(row=0, column=0, sticky="w")

            status_color = STATUS_COLOR_MAP.get(sess.status, PALETTE["text_muted"])
            lbl_status = ctk.CTkLabel(
                top_row,
                text=sess.status,
                font=font(13, bold=True),
                text_color=status_color,
            )
            lbl_status.grid(row=0, column=1, sticky="e")

            folder_name = Path(sess.input_folder).name if sess.input_folder else "(ไม่ระบุ)"
            lbl_folder = ctk.CTkLabel(
                card,
                text=f"📁 {folder_name}",
                font=font(15, bold=True),
                text_color=PALETTE["text"],
                anchor="w",
            )
            lbl_folder.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 2))

            lbl_summary = ctk.CTkLabel(
                card,
                text=(
                    f"ทั้งหมด {sess.total_files:,} รูป ({sess.mode}) • {sess.tasks_run}\n"
                    f"Best: {sess.best_count} | Sets: {sess.set_count} | Dup: {sess.duplicate_count} | Blur: {sess.blurry_count}"
                ),
                font=font(13),
                text_color=PALETTE["text_muted"],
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
                card.configure(border_width=2, border_color=PALETTE["primary"])
            else:
                card.configure(border_width=1, border_color=PALETTE["border"])
        self._btn_history_load_resume.configure(state="normal")
        self._btn_history_open_output.configure(state="normal")
        self._refresh_history_files_table()

    def _clear_selected_session(self) -> None:
        self._selected_session = None
        for card in self._session_cards.values():
            card.configure(border_width=1, border_color=PALETTE["border"])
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
                with open_pil_image(target_path) as img:
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    img.thumbnail((176, 138), Image.Resampling.LANCZOS)
                    self._history_thumb_img = ctk.CTkImage(
                        light_image=img.copy(), dark_image=img.copy(), size=img.size
                    )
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
            messagebox.showwarning("กำลังทำงาน", "กรุณาหยุดงานที่กำลังรันอยู่ก่อนโหลดรอบอื่น")
            return

        sess = self._selected_session
        self._input_var.set(sess.input_folder)
        self._output_var.set(sess.output_folder)
        mode_norm = sess.mode.strip().lower()
        self._mode_var.set(mode_norm if mode_norm in FILE_MODES else "copy")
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
    # TRASH DIALOG & TRASH SUMMARY
    # ==================================================================
    def _refresh_trash_button(self) -> None:
        summary = self._trash_manager.get_trash_summary()
        if summary.item_count == 0:
            self._btn_open_trash.configure(
                text=f"🗑 ถังขยะ (0 ไฟล์ • {format_bytes(0)})"
            )
        else:
            days = (
                summary.min_days_remaining
                if summary.min_days_remaining is not None
                else config.TRASH_RETENTION_DAYS
            )
            self._btn_open_trash.configure(
                text=(
                    f"🗑 ถังขยะ ({summary.item_count:,} ไฟล์ • "
                    f"{format_bytes(summary.total_bytes)} • เหลือ {days} วัน)"
                )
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
    # TASK SELECTION, RESUME BANNER & UI STATE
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
                text_color=PALETTE["blurry"],
            )
        elif tasks.run_blur and tasks.run_duplicates and tasks.run_grouping:
            self._task_hint_label.configure(
                text="โหมด All-in-One: รันครบ 1 → 2 → 3",
                text_color=PALETTE["text_muted"],
            )
        else:
            skipped_note = " (ข้าม SigLIP)" if not tasks.run_grouping else ""
            self._task_hint_label.configure(
                text=f"โหมดแยกขั้น: {tasks.summary_label()}{skipped_note}",
                text_color=PALETTE["review_sets"],
            )

        if self._run_state == "idle":
            blur_state = "normal" if tasks.run_blur else "disabled"
            self._blur_slider.configure(state=blur_state)
            self._blur_mode_selector.configure(state=blur_state)

    def _on_blur_mode_change(self, value: str) -> None:
        self._blur_mode_hint_label.configure(
            text=BLUR_MODE_HINTS.get(value, "")
        )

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
                    fg_color="#291F0D",
                    border_color=PALETTE["duplicates"],
                )
                self._resume_banner_label.configure(text_color="#FDE68A")
                self._resume_banner_var.set(
                    f"พบข้อมูลที่สแกนค้างไว้ {summary.cached_count:,} รูป "
                    f"(Blur: {summary.blur_done_count:,} | pHash: {summary.phash_done_count:,} | "
                    f"SigLIP: {summary.embedding_done_count:,}) — กด Start/Resume เพื่อทำต่อจากจุดเดิม"
                )
            else:
                self._resume_banner_frame.configure(
                    fg_color="#111F38",
                    border_color=PALETTE["review_sets"],
                )
                self._resume_banner_label.configure(text_color="#BFDBFE")
                self._resume_banner_var.set(
                    f"พบแคชเดิมของโฟลเดอร์นี้ {summary.cached_count:,} รูป "
                    f"(Blur: {summary.blur_done_count:,} | pHash: {summary.phash_done_count:,} | "
                    f"SigLIP: {summary.embedding_done_count:,}) — กด Start เพื่อใช้แคชเดิม หรือล้างแคชเพื่อเริ่มใหม่"
                )
            self._resume_banner_frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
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
        self._btn_banner_clear_cache.configure(state=input_state)

        self._chk_task_blur.configure(state=input_state)
        self._chk_task_dup.configure(state=input_state)
        self._chk_task_group.configure(state=input_state)
        self._btn_tasks_all.configure(state=input_state)
        self._btn_tasks_clear.configure(state=input_state)

        blur_state = "normal" if (is_idle and bool(self._task_blur_var.get())) else "disabled"
        self._blur_slider.configure(state=blur_state)
        self._blur_mode_selector.configure(state=blur_state)

        self._btn_start.configure(state="normal" if is_idle else "disabled")
        self._btn_pause.configure(state="normal" if is_running else "disabled")

        can_resume = is_paused or (is_idle and self._resume_summary.is_unfinished)
        self._btn_resume.configure(state="normal" if can_resume else "disabled")
        self._btn_cancel.configure(state="normal" if (is_running or is_paused) else "disabled")

    # ==================================================================
    # PIPELINE EXECUTION (BACKGROUND THREAD + self.after(0, ...))
    # ==================================================================
    def _on_input_dir_changed(self) -> None:
        """Auto-bind Output folder to <Input>/_PhotoOrganizer_Output whenever Input changes."""
        folder = self._input_var.get().strip()
        if folder:
            self._output_var.set(str(Path(folder) / config.OUTPUT_SUBDIR_NAME))
        else:
            self._output_var.set("")
        self._refresh_resume_banner()

    def _choose_input_dir(self) -> None:
        folder = filedialog.askdirectory(title="เลือกโฟลเดอร์รูปภาพต้นทาง (Input)")
        if folder:
            self._input_var.set(folder)

    def _choose_output_dir(self) -> None:
        folder = filedialog.askdirectory(title="เลือกโฟลเดอร์ปลายทาง (Output)")
        if folder:
            self._output_var.set(folder)

    def _on_blur_slider_change(self, value: float) -> None:
        self._blur_value_label.configure(text=f"{float(value):.0f}")

    def _sync_open_output_buttons(self) -> None:
        out = self._output_var.get().strip()
        can_open = bool(out and Path(out).exists()) and self._run_state != "running"
        state = "normal" if can_open else "disabled"
        self._btn_open_output.configure(state=state)
        self._btn_top_open_output.configure(state=state)

    def _open_output_folder(self) -> None:
        out = self._output_var.get().strip()
        if out and Path(out).exists():
            open_path(out)
        else:
            messagebox.showwarning("ไม่พบโฟลเดอร์", "กรุณาเลือกโฟลเดอร์ Output ที่สร้างแล้วก่อนเปิด")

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

    def _is_ui_alive(self) -> bool:
        """Return True if the root window is not closing and still exists."""
        if getattr(self, "_closing", False):
            return False
        try:
            return bool(self.winfo_exists())
        except Exception:
            return False

    def _update_progress_ui(self, fraction: float, message: str) -> None:
        if not self._is_ui_alive():
            return
        try:
            self._progress_bar.set(max(0.0, min(1.0, fraction)))
            self._status_var.set(message)
            self._render_telemetry_ui()
        except Exception:
            pass

    def _render_telemetry_ui(self) -> None:
        if not self._is_ui_alive():
            return
        try:
            tele = self._pipeline.telemetry.snapshot()
            if not tele.get("has_data"):
                self._telemetry_var.set("")
                return
            elapsed_str = format_duration_short(tele.get("elapsed_sec"), lang="th")
            if tele.get("completed") and self._run_state == "idle":
                avg_spd = tele.get("avg_speed_pps") or tele.get("speed_pps") or 0.0
                fin_ts = tele.get("finish_timestamp")
                fin_str = datetime.fromtimestamp(fin_ts).strftime("%H:%M") if fin_ts else "--:--"
                self._telemetry_var.set(
                    f"✅ สแกนเสร็จสิ้น • เวลารวม {elapsed_str} • ความเร็วเฉลี่ย {avg_spd:.1f} รูป/วิ • เสร็จเวลา {fin_str}"
                )
                return
            paused_tag = " (หยุดชั่วคราว)" if (tele.get("paused") or self._run_state == "paused") else ""
            rem_sec = tele.get("remaining_sec")
            rem_str = f"~{format_duration_short(rem_sec, lang='th')}" if rem_sec is not None else "--"
            est_sec = tele.get("est_total_sec")
            fin_ts = tele.get("finish_timestamp")
            if est_sec is not None and fin_ts:
                fin_str = datetime.fromtimestamp(fin_ts).strftime("%H:%M")
                tot_str = f"รวม ~{format_duration_short(est_sec, lang='th')} • เสร็จเวลา {fin_str}"
            else:
                tot_str = "รวม --"
            spd = tele.get("speed_pps") or 0.0
            spd_str = f"{spd:.1f} รูป/วิ" if spd > 0 else "--"
            self._telemetry_var.set(
                f"⏱ ใช้ไป {elapsed_str}{paused_tag}  |  ⏳ เหลืออีก {rem_str}  |  🕒 {tot_str}  |  ⚡ {spd_str}"
            )
        except Exception:
            pass

    def _schedule_telemetry_tick(self) -> None:
        if not self._is_ui_alive():
            return
        if self._telemetry_after_id is not None:
            try:
                self.after_cancel(self._telemetry_after_id)
            except Exception:
                pass
            self._telemetry_after_id = None
        self._render_telemetry_ui()
        if self._run_state in ("running", "paused") and self._is_ui_alive():
            try:
                self._telemetry_after_id = self.after(500, self._schedule_telemetry_tick)
            except Exception:
                pass

    def _update_counts_ui(self, best: int, review: int, dup: int, blurry: int) -> None:
        if not self._is_ui_alive():
            return
        try:
            self._count_vars[config.FOLDER_BEST_PICKS].set(str(best))
            self._count_vars[config.FOLDER_REVIEW_SETS].set(str(review))
            self._count_vars[config.FOLDER_DUPLICATES].set(str(dup))
            self._count_vars[config.FOLDER_BLURRY_OR_CLOSED_EYES].set(str(blurry))
        except Exception:
            pass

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
            output_dir = str(Path(input_dir) / config.OUTPUT_SUBDIR_NAME)
            self._output_var.set(output_dir)

        mode = self._mode_var.get().strip().lower()
        if mode == "move":
            confirm = messagebox.askyesno(
                "ยืนยันโหมด Move",
                "โหมด Move จะย้ายไฟล์ต้นฉบับไปยังโฟลเดอร์ปลายทาง\nต้องการดำเนินการต่อหรือไม่?",
            )
            if not confirm:
                return

        if tasks.run_blur:
            self._active_gallery_cat = config.FOLDER_BLURRY_OR_CLOSED_EYES
        elif tasks.run_duplicates:
            self._active_gallery_cat = config.FOLDER_DUPLICATES
        else:
            self._active_gallery_cat = config.FOLDER_BEST_PICKS

        self._apply_ui_state("running")
        self._btn_open_output.configure(state="disabled")
        self._btn_top_open_output.configure(state="disabled")
        self._update_counts_ui(0, 0, 0, 0)
        self._reset_gallery()
        self.set_comparison_pairs([])
        self._update_progress_ui(0.0, f"กำลังเริ่มต้น ({tasks.summary_label()})...")
        self._schedule_telemetry_tick()

        blur_threshold = float(self._blur_var.get())
        blur_mode = self._blur_mode_var.get().strip() or "protect_bokeh"
        bokeh_sens = self._bokeh_sens_var.get().strip().lower() or "medium"
        self._worker_thread = threading.Thread(
            target=self._run_pipeline_worker,
            args=(Path(input_dir), Path(output_dir), blur_threshold, mode, tasks, blur_mode, bokeh_sens),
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

    def _safe_after_ui(self, fn: object) -> None:
        if not self._is_ui_alive():
            return

        def _guarded() -> None:
            if not self._is_ui_alive():
                return
            try:
                fn()  # type: ignore[misc]
            except Exception:
                pass

        try:
            self.after(0, _guarded)
        except Exception:
            pass

    def _run_pipeline_worker(
        self,
        input_dir: Path,
        output_dir: Path,
        blur_threshold: float,
        mode: str,
        tasks: TaskSelection,
        blur_mode: str = "protect_bokeh",
        bokeh_sensitivity: str = "medium",
    ) -> None:
        def on_progress(frac: float, msg: str) -> None:
            self._safe_after_ui(lambda f=frac, m=msg: self._update_progress_ui(f, m))

        def on_counts(best: int, review: int, dup: int, blurry: int) -> None:
            self._safe_after_ui(
                lambda b=best, r=review, d=dup, bl=blurry: self._update_counts_ui(b, r, d, bl)
            )

        def on_state(state: str, msg: str) -> None:
            def _apply() -> None:
                if state in ("running", "paused"):
                    self._apply_ui_state(state)
                self._status_var.set(msg)
                if state == "paused":
                    self._refresh_resume_banner()

            self._safe_after_ui(_apply)

        def on_item(rec: PhotoRecord) -> None:
            self._safe_after_ui(lambda r=rec: self.add_or_update_gallery_item(r))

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
                blur_mode=blur_mode,
                bokeh_sensitivity=bokeh_sensitivity,
            )
            self._safe_after_ui(lambda res=result: self._finish_run(res))
        except Exception as exc:
            err_msg = str(exc)
            self._safe_after_ui(lambda msg=err_msg: self._handle_worker_error(msg))

    def _finish_run(self, result: PipelineResult) -> None:
        if self._closing:
            return
        self._last_result = result
        self._apply_ui_state("idle")
        self._refresh_resume_banner()

        if result.cancelled:
            self._status_var.set(
                "หยุดการทำงานแล้ว — บันทึกความคืบหน้าและประวัติลง cache.db เรียบร้อย (กด Start/Resume เพื่อทำต่อได้)"
            )
            return

        if result.total_scanned == 0:
            self._update_progress_ui(0.0, "ไม่พบไฟล์รูปภาพ (.jpg, .png, .webp, .heic) ในโฟลเดอร์ที่เลือก")
            messagebox.showinfo("ไม่พบรูปภาพ", "ไม่พบไฟล์รูปภาพที่รองรับในโฟลเดอร์ Input")
            return

        self._update_counts_ui(
            len(result.best_picks),
            len(result.review_sets),
            len(result.duplicates),
            len(result.blurry_or_closed_eyes),
        )
        for rec in result.blurry_or_closed_eyes + result.duplicates + result.review_sets + result.best_picks:
            self.add_or_update_gallery_item(rec)

        self.set_comparison_pairs(result.comparison_pairs)
        if self._tabview.get() == TAB_HISTORY:
            self.refresh_history_view()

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
        self._render_telemetry_ui()
        self._btn_open_output.configure(state="normal")
        self._btn_top_open_output.configure(state="normal")
        self._sync_open_output_buttons()
        self._update_selection_action_bar()

        if result.errors:
            messagebox.showwarning(
                "เสร็จสิ้นพร้อมข้อผิดพลาดบางส่วน",
                f"พบข้อผิดพลาด {len(result.errors)} รายการ:\n" + "\n".join(result.errors[:5]),
            )

    def _handle_worker_error(self, error_message: str) -> None:
        if self._closing:
            return
        self._apply_ui_state("idle")
        self._refresh_resume_banner()
        self._update_progress_ui(0.0, f"เกิดข้อผิดพลาด: {error_message}")
        messagebox.showerror("เกิดข้อผิดพลาด", f"ไม่สามารถประมวลผลได้:\n{error_message}")

    def _on_close(self) -> None:
        self._closing = True
        for after_attr in ("_history_search_after_id", "_telemetry_after_id"):
            after_id = getattr(self, after_attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except Exception:
                    pass
                setattr(self, after_attr, None)

        if self._run_state in ("running", "paused"):
            self._pipeline.pause()
            if self._worker_thread is not None and self._worker_thread.is_alive():
                # Give worker a brief window to hit pause_or_stop_check and flush checkpoint
                self._worker_thread.join(timeout=0.5)

        try:
            self._cache_manager.flush()
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._cache_manager.close()
        except Exception:
            pass
        try:
            if self.winfo_exists():
                self.destroy()
        except Exception:
            pass


def main() -> None:
    app = PhotoOrganizerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
