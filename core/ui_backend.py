"""UI backend loader: uses real CustomTkinter/Tkinter on desktop displays,
and falls back cleanly to a lightweight headless backend on Android/CI
environments without an X11/Wayland display server.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from typing import Any, Callable, Optional


def _detect_gui_display() -> bool:
    """Return True if a real Tkinter display can be opened."""
    if os.environ.get("PHOTO_ORGANIZER_HEADLESS", "").strip().lower() in {"1", "true", "yes"}:
        return False

    # On non-Windows/non-macOS platforms (Linux/Android), require DISPLAY or WAYLAND_DISPLAY
    if os.name != "nt" and sys.platform != "darwin":
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            return False

    try:
        import tkinter as _tk

        root = _tk.Tk()
        root.withdraw()
        root.destroy()
        import customtkinter as _ctk  # noqa: F401
        return True
    except Exception:
        return False


IS_HEADLESS: bool = not _detect_gui_display()

if not IS_HEADLESS:
    from tkinter import filedialog, messagebox, ttk
    import customtkinter as ctk
else:
    # ------------------------------------------------------------------
    # Lightweight stateful Headless Tk / CustomTkinter compatibility layer
    # ------------------------------------------------------------------

    class _Var:
        def __init__(self, master: Any = None, value: Any = None, name: Optional[str] = None) -> None:
            self._master = master
            self._value = value
            self._name = name or f"var_{id(self)}"
            self._traces: dict[str, list[tuple[str, Callable[..., Any]]]] = {
                "write": [],
                "read": [],
                "unset": [],
            }

        def get(self) -> Any:
            return self._value

        def set(self, value: Any) -> None:
            self._value = self._coerce(value)
            for _cb_id, cb in list(self._traces.get("write", [])):
                try:
                    cb(self._name, "", "write")
                except TypeError:
                    cb()

        def _coerce(self, value: Any) -> Any:
            return value

        def trace_add(self, mode: str, callback: Callable[..., Any]) -> str:
            cb_id = f"trace_{id(callback)}_{len(self._traces.setdefault(mode, []))}"
            self._traces[mode].append((cb_id, callback))
            return cb_id

        def trace_remove(self, mode: str, cbname: str) -> None:
            items = self._traces.get(mode, [])
            self._traces[mode] = [(cid, cb) for cid, cb in items if cid != cbname]

    class _StringVar(_Var):
        def __init__(self, master: Any = None, value: str = "", name: Optional[str] = None) -> None:
            super().__init__(master=master, value=str(value), name=name)

        def _coerce(self, value: Any) -> str:
            return "" if value is None else str(value)

    class _BooleanVar(_Var):
        def __init__(self, master: Any = None, value: bool = False, name: Optional[str] = None) -> None:
            super().__init__(master=master, value=bool(value), name=name)

        def _coerce(self, value: Any) -> bool:
            return bool(value)

    class _DoubleVar(_Var):
        def __init__(self, master: Any = None, value: float = 0.0, name: Optional[str] = None) -> None:
            super().__init__(master=master, value=float(value), name=name)

        def _coerce(self, value: Any) -> float:
            return float(value)

    class _Widget:
        def __init__(self, master: Any = None, **kwargs: Any) -> None:
            self.master = master
            self._children: list[_Widget] = []
            self._exists = True
            self._config: dict[str, Any] = {"state": "normal", "text": ""}
            self._config.update(kwargs)
            self._bindings: dict[str, list[Callable[..., Any]]] = {}
            self._after_queue: list[tuple[int, Callable[..., Any]]] = []
            self._after_counter = 0
            if master is not None and hasattr(master, "_children"):
                master._children.append(self)

        def configure(self, **kwargs: Any) -> None:
            self._config.update(kwargs)

        config = configure

        def cget(self, key: str) -> Any:
            return self._config.get(key)

        def __getitem__(self, key: str) -> Any:
            return self.cget(key)

        def __setitem__(self, key: str, value: Any) -> None:
            self.configure(**{key: value})

        def grid(self, *args: Any, **kwargs: Any) -> None:
            self._visible = True

        def grid_remove(self) -> None:
            self._visible = False

        def grid_forget(self) -> None:
            self._visible = False

        def pack(self, *args: Any, **kwargs: Any) -> None:
            self._visible = True

        def pack_forget(self) -> None:
            self._visible = False

        def place(self, *args: Any, **kwargs: Any) -> None:
            self._visible = True

        def grid_columnconfigure(self, *args: Any, **kwargs: Any) -> None:
            pass

        def grid_rowconfigure(self, *args: Any, **kwargs: Any) -> None:
            pass

        def grid_propagate(self, flag: bool = True) -> None:
            pass

        def pack_propagate(self, flag: bool = True) -> None:
            pass

        def bind(self, sequence: str, func: Optional[Callable[..., Any]] = None, add: Optional[str] = None) -> None:
            if func is not None:
                self._bindings.setdefault(sequence, []).append(func)

        def unbind(self, sequence: str, funcid: Optional[str] = None) -> None:
            self._bindings.pop(sequence, None)

        def winfo_children(self) -> list[_Widget]:
            return list(self._children)

        def winfo_exists(self) -> bool:
            return self._exists

        def winfo_width(self) -> int:
            return int(self._config.get("width", 1200) or 1200)

        def winfo_height(self) -> int:
            return int(self._config.get("height", 800) or 800)

        def after(self, ms: int, func: Optional[Callable[..., Any]] = None, *args: Any) -> str:
            self._after_counter += 1
            aid = f"after_{self._after_counter}"
            if func is not None:
                self._after_queue.append((self._after_counter, lambda: func(*args)))
            return aid

        def after_cancel(self, aid: str) -> None:
            self._after_queue.clear()

        def update_idletasks(self) -> None:
            while self._after_queue:
                _, fn = self._after_queue.pop(0)
                if self._exists:
                    fn()

        def update(self) -> None:
            self.update_idletasks()

        def destroy(self) -> None:
            for child in list(self._children):
                child.destroy()
            self._children.clear()
            self._after_queue.clear()
            self._exists = False
            if self.master is not None and hasattr(self.master, "_children"):
                try:
                    self.master._children.remove(self)
                except ValueError:
                    pass

    class _RootWindow(_Widget):
        def __init__(self, master: Any = None, **kwargs: Any) -> None:
            super().__init__(master=master, **kwargs)
            self._title = ""
            self._geometry = ""
            self._protocols: dict[str, Callable[..., Any]] = {}

        def title(self, text: Optional[str] = None) -> str:
            if text is not None:
                self._title = text
            return self._title

        def geometry(self, geom: Optional[str] = None) -> str:
            if geom is not None:
                self._geometry = geom
            return self._geometry

        def minsize(self, width: int = 0, height: int = 0) -> None:
            self._minsize = (width, height)

        def maxsize(self, width: int = 0, height: int = 0) -> None:
            self._maxsize = (width, height)

        def protocol(self, name: str, func: Optional[Callable[..., Any]] = None) -> None:
            if func is not None:
                self._protocols[name] = func

        def transient(self, master: Any = None) -> None:
            self._transient_master = master

        def grab_set(self) -> None:
            pass

        def focus_set(self) -> None:
            pass

        focus = focus_set
        focus_force = focus_set

        def lift(self) -> None:
            pass

        def withdraw(self) -> None:
            pass

        def mainloop(self) -> None:
            pass

    class _ValueWidget(_Widget):
        def __init__(self, master: Any = None, **kwargs: Any) -> None:
            super().__init__(master=master, **kwargs)
            self._val: Any = kwargs.get("value", 0.0)
            if "values" in kwargs and kwargs["values"] and "variable" not in kwargs:
                self._val = kwargs["values"][0]

        def set(self, value: Any) -> None:
            self._val = value
            var = self._config.get("variable")
            if var is not None and hasattr(var, "set"):
                var.set(value)

        def get(self) -> Any:
            var = self._config.get("variable")
            if var is not None and hasattr(var, "get"):
                return var.get()
            return self._val

    class _CTkTabview(_Widget):
        def __init__(self, master: Any = None, **kwargs: Any) -> None:
            super().__init__(master=master, **kwargs)
            self._tabs: dict[str, _Widget] = {}
            self._current: str = ""

        def add(self, name: str) -> _Widget:
            frame = _Widget(self)
            self._tabs[name] = frame
            if not self._current:
                self._current = name
            return frame

        def tab(self, name: str) -> _Widget:
            return self._tabs[name]

        def set(self, name: str) -> None:
            if name in self._tabs:
                self._current = name

        def get(self) -> str:
            return self._current

    class _CTkFont:
        def __init__(self, family: Optional[str] = None, size: int = 13, weight: str = "normal", **kwargs: Any) -> None:
            self.family = family
            self.size = size
            self.weight = weight
            self.kwargs = kwargs

    class _CTkImage:
        def __init__(self, light_image: Any = None, dark_image: Any = None, size: tuple[int, int] = (20, 20)) -> None:
            self.light_image = light_image
            self.dark_image = dark_image or light_image
            self.size = size

    class _Treeview(_Widget):
        def __init__(self, master: Any = None, **kwargs: Any) -> None:
            super().__init__(master=master, **kwargs)
            self._items: dict[str, dict[str, Any]] = {}
            self._order: list[str] = []
            self._selection: tuple[str, ...] = ()
            self._headings: dict[str, dict[str, Any]] = {}
            self._columns: dict[str, dict[str, Any]] = {}
            self._iid_counter = 0

        def heading(self, column: str, **kwargs: Any) -> dict[str, Any]:
            self._headings.setdefault(column, {}).update(kwargs)
            return self._headings[column]

        def column(self, column: str, **kwargs: Any) -> dict[str, Any]:
            self._columns.setdefault(column, {}).update(kwargs)
            return self._columns[column]

        def insert(
            self,
            parent: str,
            index: Any,
            iid: Optional[str] = None,
            **kwargs: Any,
        ) -> str:
            if iid is None:
                self._iid_counter += 1
                iid = f"I{self._iid_counter:04X}"
            self._items[iid] = {
                "parent": parent,
                "text": kwargs.get("text", ""),
                "values": tuple(kwargs.get("values", ())),
                "tags": tuple(kwargs.get("tags", ())),
            }
            if iid not in self._order:
                self._order.append(iid)
            return iid

        def delete(self, *items: str) -> None:
            for iid in items:
                self._items.pop(iid, None)
                if iid in self._order:
                    self._order.remove(iid)
            self._selection = tuple(i for i in self._selection if i in self._items)

        def get_children(self, item: str = "") -> tuple[str, ...]:
            return tuple(iid for iid in self._order if self._items[iid]["parent"] == item)

        def item(self, iid: str, option: Optional[str] = None, **kwargs: Any) -> Any:
            data = self._items.get(iid, {"text": "", "values": (), "tags": ()})
            if kwargs:
                data.update(kwargs)
            if option is not None:
                return data.get(option)
            return dict(data)

        def selection(self) -> tuple[str, ...]:
            return self._selection

        def selection_set(self, items: Any) -> None:
            if isinstance(items, str):
                self._selection = (items,) if items in self._items else ()
            else:
                self._selection = tuple(i for i in items if i in self._items)

        def yview(self, *args: Any) -> None:
            pass

        def xview(self, *args: Any) -> None:
            pass

    class _Style:
        def __init__(self, master: Any = None) -> None:
            self.master = master

        def theme_use(self, themename: Optional[str] = None) -> str:
            return themename or "clam"

        def configure(self, style: str, **kwargs: Any) -> None:
            pass

        def map(self, style: str, **kwargs: Any) -> None:
            pass

    class _Scrollbar(_Widget):
        def set(self, *args: Any) -> None:
            pass

    _appearance_mode = "Dark"

    def _set_appearance_mode(mode: str) -> None:
        global _appearance_mode
        _appearance_mode = "Dark" if mode.lower() == "dark" else "Light"

    def _get_appearance_mode() -> str:
        return _appearance_mode

    def _set_default_color_theme(theme: str) -> None:
        pass

    ctk = SimpleNamespace(
        CTk=_RootWindow,
        CTkToplevel=_RootWindow,
        CTkFrame=_Widget,
        CTkScrollableFrame=_Widget,
        CTkLabel=_Widget,
        CTkButton=_Widget,
        CTkCheckBox=_ValueWidget,
        CTkEntry=_ValueWidget,
        CTkSlider=_ValueWidget,
        CTkProgressBar=_ValueWidget,
        CTkOptionMenu=_ValueWidget,
        CTkSegmentedButton=_ValueWidget,
        CTkTabview=_CTkTabview,
        CTkFont=_CTkFont,
        CTkImage=_CTkImage,
        StringVar=_StringVar,
        BooleanVar=_BooleanVar,
        DoubleVar=_DoubleVar,
        set_appearance_mode=_set_appearance_mode,
        get_appearance_mode=_get_appearance_mode,
        set_default_color_theme=_set_default_color_theme,
    )

    ttk = SimpleNamespace(
        Treeview=_Treeview,
        Style=_Style,
        Scrollbar=_Scrollbar,
    )

    filedialog = SimpleNamespace(
        askdirectory=lambda **kwargs: "",
    )

    messagebox = SimpleNamespace(
        showinfo=lambda *args, **kwargs: "ok",
        showwarning=lambda *args, **kwargs: "ok",
        showerror=lambda *args, **kwargs: "ok",
        askyesno=lambda *args, **kwargs: True,
    )
