"""Modal dialogs for PhotoOrganizerAI: Image Zoom Quick View & 30-Day Trash Manager."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageOps

from core.i18n import t
from core.image_loader import open_pil_image
from core.models import PhotoRecord, TrashItem
from core.trash_manager import TrashManager, format_bytes
from core.ui_backend import ctk, messagebox
from core.ui_theme import PALETTE, create_badge, create_card, font

_CATEGORY_BADGE_MAP: dict[str, tuple[str, str]] = {
    "1_Best_Picks": ("Best Pick", "best_picks"),
    "2_Review_Sets": ("Review Set", "review_sets"),
    "3_Duplicates": ("Duplicate", "duplicates"),
    "4_Blurry_or_ClosedEyes": ("Blurry / Eyes", "blurry"),
}


def _best_existing_path(record: PhotoRecord) -> Optional[Path]:
    if record.destination_path and record.destination_path.exists():
        return record.destination_path
    if record.path and record.path.exists():
        return record.path
    return None


def _category_badge_info(category: Optional[str]) -> tuple[str, str]:
    if not category:
        return ("Uncategorized", "neutral")
    if category in _CATEGORY_BADGE_MAP:
        return _CATEGORY_BADGE_MAP[category]
    return (category, "neutral")


class ImageZoomDialog(ctk.CTkToplevel):
    """Full-size Quick View / Zoom modal to inspect photo sharpness before keeping or deleting."""

    def __init__(
        self,
        master: ctk.CTk,
        records: list[PhotoRecord],
        start_index: int,
        is_selected_fn: Callable[[PhotoRecord], bool],
        toggle_select_fn: Callable[[PhotoRecord, bool], None],
    ) -> None:
        super().__init__(master)
        self.title(t("dlg_zoom_title"))
        self.geometry("1040x780")
        self.minsize(780, 560)
        self.transient(master)
        self.configure(fg_color=PALETTE["bg"])

        self._records = records
        self._index = max(0, min(start_index, len(records) - 1)) if records else 0
        self._is_selected_fn = is_selected_fn
        self._toggle_select_fn = toggle_select_fn
        self._zoom_mode = "fit"  # "fit" | "100%"
        self._ctk_img: Optional[ctk.CTkImage] = None
        self._check_var = ctk.BooleanVar(value=False)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Top navigation & controls bar
        top = create_card(self, corner_radius=12, alt=False, border=True)
        top.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        top.grid_columnconfigure(2, weight=1)

        self._btn_prev = ctk.CTkButton(
            top,
            text=t("dlg_prev_btn"),
            width=96,
            height=32,
            corner_radius=8,
            font=font(12, bold=True),
            fg_color=PALETTE["control_bg"],
            hover_color=PALETTE["control_hover"],
            border_width=1,
            border_color=PALETTE["border"],
            text_color=PALETTE["text"],
            command=self._prev,
        )
        self._btn_prev.grid(row=0, column=0, padx=(10, 6), pady=10)

        self._btn_next = ctk.CTkButton(
            top,
            text=t("dlg_next_btn"),
            width=96,
            height=32,
            corner_radius=8,
            font=font(12, bold=True),
            fg_color=PALETTE["control_bg"],
            hover_color=PALETTE["control_hover"],
            border_width=1,
            border_color=PALETTE["border"],
            text_color=PALETTE["text"],
            command=self._next,
        )
        self._btn_next.grid(row=0, column=1, padx=(0, 10), pady=10)

        self._title_label = ctk.CTkLabel(
            top,
            text="",
            font=font(13, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        )
        self._title_label.grid(row=0, column=2, sticky="ew", padx=6)

        self._category_badge = create_badge(top, text="-", tone="neutral")
        self._category_badge.grid(row=0, column=3, padx=(4, 8), pady=10)

        self._chk_delete = ctk.CTkCheckBox(
            top,
            text=t("dlg_chk_delete"),
            variable=self._check_var,
            font=font(12),
            text_color=PALETTE["text_secondary"],
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            border_color=PALETTE["border"],
            command=self._on_toggle_check,
        )
        self._chk_delete.grid(row=0, column=4, padx=(6, 10), pady=10)

        self._btn_zoom = ctk.CTkButton(
            top,
            text=t("dlg_zoom_100"),
            width=110,
            height=32,
            corner_radius=8,
            font=font(12, bold=True),
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            text_color=PALETTE["primary_text"],
            command=self._toggle_zoom_mode,
        )
        self._btn_zoom.grid(row=0, column=5, padx=(0, 10), pady=10)

        # Image display area (scrollable when zoomed to 100%)
        self._img_scroll = ctk.CTkScrollableFrame(
            self,
            corner_radius=12,
            fg_color=PALETTE["bg_elevated"],
            border_width=1,
            border_color=PALETTE["border"],
        )
        self._img_scroll.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        self._img_scroll.grid_columnconfigure(0, weight=1)
        self._img_scroll.grid_rowconfigure(0, weight=1)

        self._img_label = ctk.CTkLabel(
            self._img_scroll,
            text="",
            font=font(13),
            text_color=PALETTE["text_muted"],
        )
        self._img_label.grid(row=0, column=0, padx=8, pady=8)

        # Bottom metadata bar
        bottom = create_card(self, corner_radius=12, alt=False, border=True)
        bottom.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 12))
        self._meta_label = ctk.CTkLabel(
            bottom,
            text="",
            font=font(12),
            text_color=PALETTE["text_secondary"],
            justify="left",
            anchor="w",
        )
        self._meta_label.pack(fill="x", padx=14, pady=10)

        self.bind("<Left>", lambda _e: self._prev())
        self.bind("<Right>", lambda _e: self._next())
        self.bind("<Escape>", lambda _e: self.destroy())

        self._render_current()

    def _toggle_zoom_mode(self) -> None:
        self._zoom_mode = "100%" if self._zoom_mode == "fit" else "fit"
        self._btn_zoom.configure(
            text=t("dlg_zoom_fit") if self._zoom_mode == "100%" else t("dlg_zoom_100")
        )
        self._render_current()

    def _on_toggle_check(self) -> None:
        if not self._records:
            return
        rec = self._records[self._index]
        self._toggle_select_fn(rec, bool(self._check_var.get()))

    def _prev(self) -> None:
        if self._index > 0:
            self._index -= 1
            self._render_current()

    def _next(self) -> None:
        if self._index < len(self._records) - 1:
            self._index += 1
            self._render_current()

    def _render_current(self) -> None:
        if not self._records:
            self._title_label.configure(text=t("dlg_no_images"))
            self._category_badge.configure(text=t("dlg_no_data"), tone="neutral")
            return

        rec = self._records[self._index]
        self._title_label.configure(
            text=f"{rec.path.name}  ({self._index + 1} / {len(self._records)})"
        )
        badge_text, badge_tone = _category_badge_info(rec.category)
        self._category_badge.configure(text=badge_text, tone=badge_tone)

        self._check_var.set(self._is_selected_fn(rec))
        self._btn_prev.configure(state="normal" if self._index > 0 else "disabled")
        self._btn_next.configure(state="normal" if self._index < len(self._records) - 1 else "disabled")

        img_path = _best_existing_path(rec)
        if img_path is not None:
            try:
                with open_pil_image(img_path) as img:
                    img = ImageOps.exif_transpose(img).convert("RGB")
                    orig_w, orig_h = img.size
                    if self._zoom_mode == "fit":
                        img.thumbnail((960, 610), Image.Resampling.LANCZOS)
                    else:
                        # Cap extreme images to 2400px so Tkinter stays responsive
                        if max(orig_w, orig_h) > 2400:
                            img.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                    w, h = img.size
                    self._ctk_img = ctk.CTkImage(
                        light_image=img.copy(),
                        dark_image=img.copy(),
                        size=(w, h),
                    )
                    self._img_label.configure(image=self._ctk_img, text="")
            except Exception as exc:
                self._ctk_img = None
                self._img_label.configure(image=None, text=t("dlg_img_load_failed", exc=exc))
        else:
            self._ctk_img = None
            self._img_label.configure(image=None, text=t("dlg_img_not_found"))

        eye_status = (
            t("dlg_eye_closed")
            if rec.eyes_closed
            else (
                t("dlg_eye_normal_faces", count=rec.faces_detected)
                if rec.faces_detected > 0
                else t("dlg_eye_no_faces")
            )
        )
        size_text = format_bytes(rec.file_size) if rec.file_size > 0 else "-"
        reason_text = t("dlg_reason_suffix", reason=rec.reject_reason) if rec.reject_reason else ""
        self._meta_label.configure(
            text=t(
                "dlg_zoom_meta",
                category=rec.category or "-",
                sharpness=f"{rec.effective_sharpness:.1f}",
                quality=f"{rec.quality_score:.1f}",
                eye_status=eye_status,
                size_text=size_text,
                reason_text=reason_text,
                path=img_path or rec.path,
            )
        )


class TrashDialog(ctk.CTkToplevel):
    """30-Day Trash Manager modal for viewing, restoring, or emptying _Trash_30Days."""

    def __init__(
        self,
        master: ctk.CTk,
        trash_manager: TrashManager,
        on_changed_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(master)
        self.title(t("dlg_trash_title"))
        self.geometry("920x640")
        self.minsize(720, 480)
        self.transient(master)
        self.configure(fg_color=PALETTE["bg"])

        self._trash_manager = trash_manager
        self._on_changed = on_changed_callback
        self._items: list[TrashItem] = []
        self._check_vars: dict[int, ctk.BooleanVar] = {}
        self._thumb_refs: list[ctk.CTkImage] = []

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Top summary & select controls
        top = create_card(self, corner_radius=12, alt=False, border=True)
        top.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        top.grid_columnconfigure(0, weight=1)

        self._summary_label = ctk.CTkLabel(
            top,
            text="",
            font=font(13, bold=True),
            text_color=PALETTE["text"],
            anchor="w",
        )
        self._summary_label.grid(row=0, column=0, sticky="ew", padx=14, pady=10)

        ctk.CTkButton(
            top,
            text=t("dlg_select_all"),
            width=96,
            height=30,
            corner_radius=8,
            font=font(12, bold=True),
            fg_color=PALETTE["primary"],
            hover_color=PALETTE["primary_hover"],
            text_color=PALETTE["primary_text"],
            command=self._select_all,
        ).grid(row=0, column=1, padx=(4, 4), pady=10)

        ctk.CTkButton(
            top,
            text=t("dlg_deselect_all"),
            width=100,
            height=30,
            corner_radius=8,
            font=font(12),
            fg_color=PALETTE["control_bg"],
            hover_color=PALETTE["control_hover"],
            border_width=1,
            border_color=PALETTE["border"],
            text_color=PALETTE["text_secondary"],
            command=self._deselect_all,
        ).grid(row=0, column=2, padx=(0, 12), pady=10)

        # Scrollable list of trashed items
        self._list_scroll = ctk.CTkScrollableFrame(
            self,
            corner_radius=12,
            fg_color=PALETTE["bg_elevated"],
            border_width=1,
            border_color=PALETTE["border"],
        )
        self._list_scroll.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))
        self._list_scroll.grid_columnconfigure(0, weight=1)

        # Bottom action buttons
        bottom = ctk.CTkFrame(self, fg_color="transparent")
        bottom.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 14))
        bottom.grid_columnconfigure(1, weight=1)

        self._btn_restore = ctk.CTkButton(
            bottom,
            text=t("dlg_restore_selected"),
            height=38,
            corner_radius=8,
            font=font(13, bold=True),
            fg_color=PALETTE["best_picks"],
            hover_color=PALETTE["best_picks_hover"],
            text_color=PALETTE["primary_text"],
            command=self._restore_selected,
        )
        self._btn_restore.grid(row=0, column=0, padx=(0, 8))

        self._btn_empty = ctk.CTkButton(
            bottom,
            text=t("dlg_empty_trash_now"),
            height=38,
            corner_radius=8,
            font=font(13, bold=True),
            fg_color=PALETTE["blurry"],
            hover_color=PALETTE["blurry_hover"],
            text_color=PALETTE["primary_text"],
            command=self._empty_trash_now,
        )
        self._btn_empty.grid(row=0, column=1, sticky="w", padx=(0, 8))

        ctk.CTkButton(
            bottom,
            text=t("dlg_close"),
            width=84,
            height=38,
            corner_radius=8,
            font=font(13),
            fg_color=PALETTE["control_bg"],
            hover_color=PALETTE["control_hover"],
            border_width=1,
            border_color=PALETTE["border"],
            text_color=PALETTE["text"],
            command=self.destroy,
        ).grid(row=0, column=2, sticky="e")

        self.refresh()

    def refresh(self) -> None:
        for child in self._list_scroll.winfo_children():
            child.destroy()
        self._check_vars.clear()
        self._thumb_refs.clear()

        self._items = self._trash_manager.list_trash_items()
        total_bytes = sum(i.file_size for i in self._items)
        self._summary_label.configure(
            text=t("dlg_trash_summary", count=f"{len(self._items):,}", size=format_bytes(total_bytes))
        )

        if not self._items:
            ctk.CTkLabel(
                self._list_scroll,
                text=t("dlg_trash_empty"),
                font=font(13),
                text_color=PALETTE["text_muted"],
            ).grid(row=0, column=0, pady=40)
            self._btn_restore.configure(state="disabled")
            self._btn_empty.configure(state="disabled")
            return

        self._btn_restore.configure(state="normal")
        self._btn_empty.configure(state="normal")

        for idx, item in enumerate(self._items):
            row = create_card(self._list_scroll, corner_radius=10, alt=True, border=True)
            row.grid(row=idx, column=0, sticky="ew", padx=6, pady=(0, 6))
            row.grid_columnconfigure(2, weight=1)

            var = ctk.BooleanVar(value=False)
            self._check_vars[item.trash_id] = var

            ctk.CTkCheckBox(
                row,
                text="",
                variable=var,
                width=26,
                fg_color=PALETTE["primary"],
                hover_color=PALETTE["primary_hover"],
                border_color=PALETTE["border"],
            ).grid(row=0, column=0, padx=(10, 4), pady=8)

            # Small thumbnail
            thumb_lbl = ctk.CTkLabel(
                row,
                text="IMG",
                width=64,
                height=48,
                fg_color=PALETTE["bg_elevated"],
                text_color=PALETTE["text_dim"],
                font=font(11, bold=True),
                corner_radius=6,
            )
            thumb_lbl.grid(row=0, column=1, padx=(0, 10), pady=8)
            tpath = Path(item.trash_path)
            if tpath.exists():
                try:
                    with open_pil_image(tpath) as im:
                        im = ImageOps.exif_transpose(im).convert("RGB")
                        im.thumbnail((64, 48), Image.Resampling.LANCZOS)
                        cimg = ctk.CTkImage(light_image=im.copy(), dark_image=im.copy(), size=im.size)
                        self._thumb_refs.append(cimg)
                        thumb_lbl.configure(image=cimg, text="")
                except Exception:
                    pass

            ts_short = item.trashed_at.replace("T", " ")[:19]
            ctk.CTkLabel(
                row,
                text=t(
                    "dlg_trash_item_meta",
                    name=item.original_filename,
                    size=format_bytes(item.file_size),
                    orig_path=item.original_path,
                    trashed_at=ts_short,
                ),
                font=font(11),
                text_color=PALETTE["text_secondary"],
                anchor="w",
                justify="left",
            ).grid(row=0, column=2, sticky="ew", padx=(0, 10), pady=6)

            badge_tone = "blurry" if item.days_remaining <= 3 else "duplicates"
            create_badge(
                row,
                text=t("dlg_days_remaining", days=item.days_remaining),
                tone=badge_tone,
            ).grid(row=0, column=3, padx=(4, 14), pady=8)

    def _select_all(self) -> None:
        for var in self._check_vars.values():
            var.set(True)

    def _deselect_all(self) -> None:
        for var in self._check_vars.values():
            var.set(False)

    def _restore_selected(self) -> None:
        selected_ids = [tid for tid, v in self._check_vars.items() if v.get()]
        if not selected_ids:
            messagebox.showinfo(t("dlg_no_file_selected_title"), t("dlg_no_file_selected_msg"), parent=self)
            return
        res = self._trash_manager.restore_items(selected_ids)
        self.refresh()
        if self._on_changed:
            self._on_changed()
        messagebox.showinfo(
            t("dlg_restore_done_title"),
            t("dlg_restore_done_msg", count=f"{res.succeeded_count:,}"),
            parent=self,
        )

    def _empty_trash_now(self) -> None:
        if not self._items:
            return
        total_bytes = sum(i.file_size for i in self._items)
        confirm = messagebox.askyesno(
            t("dlg_empty_confirm_title"),
            t("dlg_empty_confirm_msg", count=f"{len(self._items):,}", size=format_bytes(total_bytes)),
            parent=self,
        )
        if not confirm:
            return
        res = self._trash_manager.empty_trash()
        self.refresh()
        if self._on_changed:
            self._on_changed()
        messagebox.showinfo(
            t("dlg_empty_done_title"),
            t("dlg_empty_done_msg", count=f"{res.succeeded_count:,}", size=format_bytes(res.bytes_affected)),
            parent=self,
        )
