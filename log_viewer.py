"""A simple Tkinter GUI for viewing log files.

Usage: py log_viewer.py [path/to/file.log]
"""

from __future__ import annotations

import bisect
import os
import re
import sys
import tkinter as tk
from collections import defaultdict
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

from file_drop import enable_file_drop
from log_parser import LEVEL_ORDER, LogEntry, Style, load_file

ALL_LOGGERS = "(all loggers)"
OTHER_LEVEL = "OTHER"  # unknown levels and lines that aren't log entries
LEVEL_WIDTH = max(len(level) for level in LEVEL_ORDER)
FOLLOW_INTERVAL_MS = 1000
SEARCH_DELAY_MS = 300
TAG_BATCH = 20000  # indices per Text.tag_add call
# Tk 8.6 stores text as UTF-16, so characters outside the BMP (e.g. emoji) take two index columns.
NON_BMP_RE = re.compile(r"[\U00010000-\U0010FFFF]")

LEVEL_STYLES = {
    "DEBUG": {"foreground": "#808080"},
    "INFO": {"foreground": "#00a000"},
    "WARNING": {"foreground": "#c07000"},
    "ERROR": {"foreground": "#d00000"},
    "CRITICAL": {"foreground": "#ffffff", "background": "#c00000"},
}
ROW_BACKGROUNDS = {"WARNING": "#fff8e1", "ERROR": "#fdecea", "CRITICAL": "#fbd5d5"}


def tk_len(s: str) -> int:
    """Length of s in Tk text index columns."""
    return len(s) if s.isascii() else len(s) + len(NON_BMP_RE.findall(s))


def advance(line: int, col: int, chunk: str) -> tuple[int, int]:
    """Text index (line, column) reached after inserting chunk at (line, col)."""
    newlines = chunk.count("\n")
    if not newlines:
        return line, col + tk_len(chunk)
    return line + newlines, tk_len(chunk[chunk.rfind("\n") + 1:])


class LogViewer(tk.Tk):
    def __init__(self, path: str | None = None):
        super().__init__()
        self.title("Log Viewer")
        self.geometry("1280x720")
        self._set_icon()

        self.path: str | None = None
        self.file_signature = None
        self.entries: list[LogEntry] = []
        self.shown: list[LogEntry] = []
        self.shown_lines: list[int] = []  # Text line where each shown entry starts
        self.pattern: re.Pattern | None = None
        self.rendered_with_search_filter = False
        self.matches: list[tuple[str, str]] = []
        self.match_pos = -1
        self.search_job = None
        self.follow_job = None
        self.style_tags: dict[Style, tuple[str, ...]] = {}

        family = "Consolas" if "Consolas" in tkfont.families() else "Courier"
        self.text_font = tkfont.Font(family=family, size=10)
        self.bold_font = tkfont.Font(family=family, size=10, weight="bold")

        self.level_vars = {level: tk.BooleanVar(value=True) for level in [*LEVEL_ORDER, OTHER_LEVEL]}
        self.level_buttons: dict[str, ttk.Checkbutton] = {}
        # Ticked when every level / no level is shown; clicking them selects all / none.
        self.all_levels_var = tk.BooleanVar(value=True)
        self.no_levels_var = tk.BooleanVar(value=False)
        self.logger_var = tk.StringVar(value=ALL_LOGGERS)
        self.follow_var = tk.BooleanVar(value=False)
        self.wrap_var = tk.BooleanVar(value=False)
        self.search_var = tk.StringVar()
        self.regex_var = tk.BooleanVar(value=False)
        self.case_var = tk.BooleanVar(value=False)
        self.filter_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Open a log file with File > Open (Ctrl+O)")

        self._build_menu()
        self._build_toolbar()
        self._build_text()
        ttk.Label(self, textvariable=self.status_var, anchor="w", relief="sunken", padding=(6, 2)).pack(
            side="bottom", fill="x"
        )
        self.text_frame.pack(side="top", fill="both", expand=True)
        self._bind_keys()
        if enable_file_drop(self, self._on_files_dropped):
            self.status_var.set("Open a log file with File > Open (Ctrl+O), or drop one onto this window")

        if path:
            self.after_idle(self.open_file, path)

    # ---------------------------------------------------------------- UI construction

    def _set_icon(self) -> None:
        # In a PyInstaller build, bundled data files are unpacked under sys._MEIPASS.
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        icon = os.path.join(base, "assets", "log_viewer.ico")
        if sys.platform != "win32" or not os.path.exists(icon):
            return
        try:
            self.iconbitmap(default=icon)  # default= also applies it to dialogs
        except tk.TclError:
            return
        # Tk uses the first image in the .ico (16 px) for the large icon too, so the taskbar and
        # Alt+Tab show it blurry. Load the sizes Windows asks for and set them on the window directly.
        import ctypes
        user32 = ctypes.WinDLL("user32")  # private instance so argtypes don't clash with file_drop
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        image_icon, load_from_file, wm_seticon = 1, 0x10, 0x80
        self.update_idletasks()  # make sure the window frame exists
        hwnd = int(self.wm_frame(), 16)
        for which, metric in ((1, 11), (0, 49)):  # (ICON_BIG, SM_CXICON), (ICON_SMALL, SM_CXSMICON)
            size = user32.GetSystemMetrics(metric)
            hicon = user32.LoadImageW(None, icon, image_icon, size, size, load_from_file)
            if hicon:
                user32.SendMessageW(hwnd, wm_seticon, which, hicon)

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)
        file_menu = tk.Menu(menubar, tearoff=False)
        file_menu.add_command(label="Open...", accelerator="Ctrl+O", command=self.ask_open)
        file_menu.add_command(label="Reload", accelerator="F5", command=self.reload)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.destroy)
        menubar.add_cascade(label="File", menu=file_menu)

        edit_menu = tk.Menu(menubar, tearoff=False)
        self._add_copy_commands(edit_menu)
        menubar.add_cascade(label="Edit", menu=edit_menu)

        view_menu = tk.Menu(menubar, tearoff=False)
        view_menu.add_checkbutton(label="Wrap lines", variable=self.wrap_var, command=self._apply_wrap)
        view_menu.add_checkbutton(label="Follow file (tail)", variable=self.follow_var, command=self._toggle_follow)
        view_menu.add_separator()
        view_menu.add_command(label="Find", accelerator="Ctrl+F", command=self._focus_search)
        view_menu.add_command(label="Find next", accelerator="F3", command=self.find_next)
        view_menu.add_command(label="Find previous", accelerator="Shift+F3", command=self.find_prev)
        view_menu.add_separator()
        view_menu.add_command(label="Zoom in", accelerator="Ctrl++", command=lambda: self.zoom(1))
        view_menu.add_command(label="Zoom out", accelerator="Ctrl+-", command=lambda: self.zoom(-1))
        view_menu.add_command(label="Reset zoom", accelerator="Ctrl+0", command=lambda: self.zoom(0))
        menubar.add_cascade(label="View", menu=view_menu)
        self.config(menu=menubar)

    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self, padding=(4, 4, 4, 0))
        bar.pack(side="top", fill="x")
        ttk.Button(bar, text="Open...", command=self.ask_open).pack(side="left")
        ttk.Button(bar, text="Reload", command=self.reload).pack(side="left", padx=(4, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Label(bar, text="Logger:").pack(side="left")
        self.logger_combo = ttk.Combobox(bar, textvariable=self.logger_var, state="readonly", width=30)
        self.logger_combo["values"] = [ALL_LOGGERS]
        self.logger_combo.bind("<<ComboboxSelected>>", lambda e: self.render())
        self.logger_combo.pack(side="left", padx=(4, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Checkbutton(bar, text="Follow file", variable=self.follow_var, command=self._toggle_follow).pack(side="left")
        ttk.Checkbutton(bar, text="Wrap lines", variable=self.wrap_var, command=self._apply_wrap).pack(
            side="left", padx=(8, 0))

        levels = ttk.Frame(self, padding=(4, 4, 4, 0))
        levels.pack(side="top", fill="x")
        ttk.Label(levels, text="Levels:").pack(side="left")
        for level, var in self.level_vars.items():
            button = ttk.Checkbutton(levels, text=level, variable=var, command=self._on_level_toggled)
            button.pack(side="left", padx=(4, 0))
            self.level_buttons[level] = button
        ttk.Separator(levels, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Checkbutton(levels, text="Select All", variable=self.all_levels_var,
                        command=lambda: self._set_all_levels(True)).pack(side="left")
        ttk.Checkbutton(levels, text="Select None", variable=self.no_levels_var,
                        command=lambda: self._set_all_levels(False)).pack(side="left", padx=(4, 0))

        search = ttk.Frame(self, padding=4)
        search.pack(side="top", fill="x")
        ttk.Label(search, text="Search:").pack(side="left")
        self.search_entry = ttk.Entry(search, textvariable=self.search_var, width=40)
        self.search_entry.pack(side="left", padx=(4, 0))
        self.search_entry.bind("<Return>", lambda e: self.find_next())
        self.search_entry.bind("<Shift-Return>", lambda e: self.find_prev())
        self.search_entry.bind("<Escape>", lambda e: self.search_var.set(""))
        self.search_var.trace_add("write", lambda *_: self._schedule_search())
        ttk.Button(search, text="Prev", width=6, command=self.find_prev).pack(side="left", padx=(4, 0))
        ttk.Button(search, text="Next", width=6, command=self.find_next).pack(side="left", padx=(4, 0))
        for label, var in (("Regex", self.regex_var), ("Match case", self.case_var),
                           ("Only matching entries", self.filter_var)):
            ttk.Checkbutton(search, text=label, variable=var, command=self.apply_search).pack(side="left", padx=(8, 0))
        self.match_label = ttk.Label(search, text="")
        self.match_label.pack(side="left", padx=(12, 0))

    def _build_text(self) -> None:
        self.text_frame = ttk.Frame(self)
        self.text = tk.Text(self.text_frame, wrap="none", font=self.text_font, undo=False,
                            borderwidth=0, padx=4, pady=2, state="disabled",
                            selectbackground="#cce4ff", selectforeground="#000000",
                            inactiveselectbackground="#cce4ff")
        yscroll = ttk.Scrollbar(self.text_frame, orient="vertical", command=self.text.yview)
        xscroll = ttk.Scrollbar(self.text_frame, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        self.text_frame.rowconfigure(0, weight=1)
        self.text_frame.columnconfigure(0, weight=1)

        # Tags created later take priority, so row backgrounds go first and search highlights last.
        for level, color in ROW_BACKGROUNDS.items():
            self.text.tag_configure("row_" + level, background=color)
        self.text.tag_configure("ts", foreground="#6a6a6a")
        self.text.tag_configure("logger", foreground="#0451a5")
        for level, options in LEVEL_STYLES.items():
            self.text.tag_configure("lvl_" + level, font=self.bold_font, **options)
        self.text.tag_configure("bold", font=self.bold_font)
        self._configure_match_tags()

    def _configure_match_tags(self) -> None:
        self.text.tag_configure("match", background="#ffff66", foreground="#000000")
        self.text.tag_configure("current_match", background="#ff9632", foreground="#000000")
        self.text.tag_raise("match")
        self.text.tag_raise("current_match")
        self.text.tag_raise("sel")

    def _add_copy_commands(self, menu: tk.Menu) -> None:
        menu.add_command(label="Copy", accelerator="Ctrl+C", command=self.copy_selection)
        menu.add_command(label="Select all", accelerator="Ctrl+A", command=self.select_all)

    def _bind_keys(self) -> None:
        self.bind("<Control-o>", lambda e: self.ask_open())
        self.bind("<F5>", lambda e: self.reload())
        self.bind("<Control-f>", lambda e: self._focus_search())
        self.bind("<F3>", lambda e: self.find_next())
        self.bind("<Shift-F3>", lambda e: self.find_prev())
        for key in ("<Control-plus>", "<Control-equal>", "<Control-KP_Add>"):
            self.bind(key, lambda e: self.zoom(1))
        for key in ("<Control-minus>", "<Control-KP_Subtract>"):
            self.bind(key, lambda e: self.zoom(-1))
        self.bind("<Control-0>", lambda e: self.zoom(0))
        self.text.bind("<Control-MouseWheel>", lambda e: (self.zoom(1 if e.delta > 0 else -1), "break")[1])
        # The Text is read-only (disabled); make sure clicking it still gives focus for copy/select-all.
        self.text.bind("<Button-1>", lambda e: self.text.focus_set())
        # Upper-case variants so the shortcuts also work with Caps Lock on.
        for key in ("<Control-c>", "<Control-C>", "<Control-Insert>"):
            self.text.bind(key, lambda e: (self.copy_selection(), "break")[1])
        for key in ("<Control-a>", "<Control-A>"):
            self.text.bind(key, lambda e: (self.select_all(), "break")[1])

        self.context_menu = tk.Menu(self, tearoff=False)
        self._add_copy_commands(self.context_menu)
        self.text.bind("<Button-3>", self._show_context_menu)

    def _show_context_menu(self, event) -> None:
        self.text.focus_set()
        has_selection = bool(self.text.tag_ranges("sel"))
        self.context_menu.entryconfigure("Copy", state="normal" if has_selection else "disabled")
        self.context_menu.tk_popup(event.x_root, event.y_root)

    # ---------------------------------------------------------------- clipboard

    def copy_selection(self) -> None:
        ranges = self.text.tag_ranges("sel")
        if not ranges:
            return
        text = self.text.get(ranges[0], ranges[-1])
        self.clipboard_clear()
        self.clipboard_append(text)
        lines = text.count("\n") + (0 if text.endswith("\n") else 1)
        self.status_var.set(f"Copied {len(text):,} characters ({lines:,} line{'s' if lines != 1 else ''}) to the clipboard")
        self.after(3000, self._update_status)

    def select_all(self) -> None:
        self.text.tag_add("sel", "1.0", "end-1c")

    # ---------------------------------------------------------------- file handling

    def ask_open(self) -> None:
        initial_dir = os.path.dirname(self.path) if self.path else None
        path = filedialog.askopenfilename(
            parent=self, title="Open log file", initialdir=initial_dir,
            filetypes=[("Log files", "*.log *.txt *.log.*"), ("All files", "*.*")],
        )
        if path:
            self.open_file(path)

    def _on_files_dropped(self, paths: list[str]) -> None:
        files = [p for p in paths if os.path.isfile(p)]
        if not files:
            messagebox.showwarning("Log Viewer", "Drop a log file, not a folder.", parent=self)
            return
        # The viewer shows one file at a time; open the first one dropped.
        self.open_file(files[0])
        self.lift()
        self.focus_force()

    def open_file(self, path: str) -> None:
        path = os.path.abspath(path)
        if not self._load(path):
            return
        self.path = path
        self.title(f"Log Viewer - {path}")
        self.logger_var.set(ALL_LOGGERS)
        self.render()
        if self.follow_var.get():
            self.text.see("end")
        else:
            self.text.yview_moveto(0)

    def reload(self, *, scroll_to_end: bool = False) -> None:
        if not self.path:
            return
        top = self._top_entry_line_no()
        if not self._load(self.path):
            return
        self.render()
        if scroll_to_end:
            self.text.see("end")
        elif top is not None:
            self._scroll_to_entry(top)

    def _load(self, path: str) -> bool:
        try:
            signature = self._signature(path)
            entries = load_file(path)
        except OSError as exc:
            messagebox.showerror("Log Viewer", f"Could not open {path}:\n{exc}", parent=self)
            return False
        self.entries = entries
        self.file_signature = signature
        self._update_filter_choices()
        return True

    @staticmethod
    def _signature(path: str):
        stat = os.stat(path)
        return stat.st_mtime_ns, stat.st_size

    def _update_filter_choices(self) -> None:
        counts = dict.fromkeys(self.level_vars, 0)
        for entry in self.entries:
            counts[entry.level if entry.level in counts else OTHER_LEVEL] += 1
        for level, button in self.level_buttons.items():
            button.configure(text=f"{level} ({counts[level]})")

        loggers = sorted({e.logger for e in self.entries if e.logger})
        self.logger_combo["values"] = [ALL_LOGGERS, *loggers]
        if self.logger_var.get() not in self.logger_combo["values"]:
            self.logger_var.set(ALL_LOGGERS)

    def _set_all_levels(self, show: bool) -> None:
        for var in self.level_vars.values():
            var.set(show)
        self._on_level_toggled()

    def _on_level_toggled(self) -> None:
        shown = [var.get() for var in self.level_vars.values()]
        self.all_levels_var.set(all(shown))
        self.no_levels_var.set(not any(shown))
        top = self._top_entry_line_no()
        self.render()
        if top is not None:
            self._scroll_to_entry(top)

    def _toggle_follow(self) -> None:
        if self.follow_job is not None:
            self.after_cancel(self.follow_job)
            self.follow_job = None
        if self.follow_var.get():
            self.text.see("end")
            self.follow_job = self.after(FOLLOW_INTERVAL_MS, self._poll_file)

    def _poll_file(self) -> None:
        self.follow_job = None
        if not self.follow_var.get():
            return
        if self.path:
            try:
                changed = self._signature(self.path) != self.file_signature
            except OSError:
                changed = False  # file temporarily missing (e.g. during log rotation)
            if changed:
                at_end = self.text.yview()[1] >= 0.999
                self.reload(scroll_to_end=at_end)
        self.follow_job = self.after(FOLLOW_INTERVAL_MS, self._poll_file)

    # ---------------------------------------------------------------- rendering

    def _filtered_entries(self) -> list[LogEntry]:
        """The entries that pass the level, logger and search filters."""
        enabled = {level for level, var in self.level_vars.items() if var.get()}
        other_enabled = OTHER_LEVEL in enabled
        logger = self.logger_var.get()
        pattern = self.pattern if self.filter_var.get() else None
        self.rendered_with_search_filter = pattern is not None

        def passes(entry: LogEntry) -> bool:
            if entry.level in self.level_vars:
                if entry.level not in enabled:
                    return False
            elif not other_enabled:
                return False
            if logger != ALL_LOGGERS and entry.logger != logger:
                return False
            if pattern is not None:
                fields = (entry.timestamp, entry.logger, entry.level, entry.message)
                return any(pattern.search(f) for f in fields)
            return True

        return [e for e in self.entries if passes(e)]

    def render(self) -> None:
        """Redraw the text widget from self.entries using the current filters."""
        # Inserting plain text once and tagging ranges afterwards is much faster than
        # inserting many (text, tags) pairs.
        self.shown = self._filtered_entries()
        logger_width = max((len(e.logger) for e in self.shown), default=0)

        parts: list[str] = []
        ranges: dict[str, list[str]] = defaultdict(list)
        self.shown_lines = []
        line = 1
        for entry in self.shown:
            self.shown_lines.append(line)
            start_line = line
            col = 0
            if entry.timestamp:
                header = [(entry.timestamp, "ts"), (entry.logger.ljust(logger_width), "logger"),
                          (entry.level.ljust(LEVEL_WIDTH), "lvl_" + entry.level)]
                for chunk, tag in header:
                    end = col + tk_len(chunk)
                    ranges[tag] += (f"{line}.{col}", f"{line}.{end}")
                    parts.append(chunk + "  ")
                    col = end + 2
            for chunk, style in entry.segments:
                tags = self._tags_for_style(style)
                start = f"{line}.{col}"
                line, col = advance(line, col, chunk)
                for tag in tags:
                    ranges[tag] += (start, f"{line}.{col}")
                parts.append(chunk)
            parts.append("\n")
            line += 1
            if entry.level in ROW_BACKGROUNDS:
                # Include the newline so the background extends to the right edge.
                ranges["row_" + entry.level] += (f"{start_line}.0", f"{line}.0")

        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if parts:
            parts.pop()  # the Text widget already ends with a newline
        self.text.insert("1.0", "".join(parts))
        for tag, indices in ranges.items():
            for i in range(0, len(indices), TAG_BATCH):
                self.text.tag_add(tag, *indices[i:i + TAG_BATCH])
        self.text.configure(state="disabled")
        self._highlight_matches()
        self._update_status()

    def _tags_for_style(self, style: Style) -> tuple[str, ...]:
        tags = self.style_tags.get(style)
        if tags is None:
            tags = []
            if style.fg:
                tags.append("fg" + style.fg)
                self.text.tag_configure("fg" + style.fg, foreground=style.fg)
            if style.bg:
                tags.append("bg" + style.bg)
                self.text.tag_configure("bg" + style.bg, background=style.bg)
            if style.bold:
                tags.append("bold")
            tags = self.style_tags[style] = tuple(tags)
            self._configure_match_tags()  # keep search highlights above newly created colour tags
        return tags

    def _update_status(self) -> None:
        if not self.path:
            return
        status = f"{self.path}   |   showing {len(self.shown):,} of {len(self.entries):,} entries"
        if self.follow_var.get():
            status += "   |   following"
        self.status_var.set(status)

    def _apply_wrap(self) -> None:
        self.text.configure(wrap="char" if self.wrap_var.get() else "none")

    def zoom(self, step: int) -> None:
        size = 10 if step == 0 else max(6, min(40, self.text_font.cget("size") + step))
        self.text_font.configure(size=size)
        self.bold_font.configure(size=size)

    def _top_entry_line_no(self) -> int | None:
        """Source line number of the entry at the top of the view."""
        if not self.shown:
            return None
        line = int(self.text.index("@0,0").split(".")[0])
        i = max(bisect.bisect_right(self.shown_lines, line) - 1, 0)
        return self.shown[i].line_no

    def _scroll_to_entry(self, line_no: int) -> None:
        i = bisect.bisect_left([e.line_no for e in self.shown], line_no)
        if i < len(self.shown):
            self.text.yview(f"{self.shown_lines[i]}.0")

    # ---------------------------------------------------------------- search

    def _focus_search(self) -> None:
        self.search_entry.focus_set()
        self.search_entry.select_range(0, "end")

    def _schedule_search(self) -> None:
        if self.search_job is not None:
            self.after_cancel(self.search_job)
        self.search_job = self.after(SEARCH_DELAY_MS, self.apply_search)

    def apply_search(self) -> None:
        if self.search_job is not None:
            self.after_cancel(self.search_job)
            self.search_job = None
        self.pattern = self._compile_pattern()
        if self.filter_var.get() or self.rendered_with_search_filter:
            top = self._top_entry_line_no()
            self.render()
            if top is not None:
                self._scroll_to_entry(top)
        else:
            self._highlight_matches()

    def _compile_pattern(self) -> re.Pattern | None:
        text = self.search_var.get()
        if not text:
            return None
        flags = 0 if self.case_var.get() else re.IGNORECASE
        try:
            return re.compile(text if self.regex_var.get() else re.escape(text), flags)
        except re.error as exc:
            self.match_label.configure(text=f"Invalid regex: {exc}", foreground="#d00000")
            return None

    def _highlight_matches(self) -> None:
        self.text.tag_remove("match", "1.0", "end")
        self.text.tag_remove("current_match", "1.0", "end")
        self.matches = []
        self.match_pos = -1
        if self.pattern is None:
            if not self.search_var.get():
                self.match_label.configure(text="")
            return
        content = self.text.get("1.0", "end-1c")
        for line_no, line in enumerate(content.split("\n"), 1):
            ascii_line = line.isascii()
            for m in self.pattern.finditer(line):
                start, end = m.span()
                if end > start:
                    if not ascii_line:
                        start, end = tk_len(line[:start]), tk_len(line[:end])
                    self.matches.append((f"{line_no}.{start}", f"{line_no}.{end}"))
        flat = [index for match in self.matches for index in match]
        for i in range(0, len(flat), TAG_BATCH):
            self.text.tag_add("match", *flat[i:i + TAG_BATCH])
        self._update_match_label()

    def _update_match_label(self) -> None:
        if not self.matches:
            self.match_label.configure(text="No matches", foreground="#d00000")
        elif self.match_pos < 0:
            self.match_label.configure(text=f"{len(self.matches):,} matches", foreground="")
        else:
            self.match_label.configure(text=f"{self.match_pos + 1:,} of {len(self.matches):,}", foreground="")

    def find_next(self) -> None:
        self._step_match(1)

    def find_prev(self) -> None:
        self._step_match(-1)

    def _step_match(self, step: int) -> None:
        if self.search_job is not None:  # apply a pending search right away
            self.apply_search()
        if not self.matches:
            return
        if self.match_pos < 0:
            # Start from the first match at or below the top of the current view.
            top_line = int(self.text.index("@0,0").split(".")[0])
            match_lines = [int(start.split(".")[0]) for start, _ in self.matches]
            first = bisect.bisect_left(match_lines, top_line)
            self.match_pos = first if step > 0 else first - 1
        else:
            self.match_pos += step
        self.match_pos %= len(self.matches)
        start, end = self.matches[self.match_pos]
        self.text.tag_remove("current_match", "1.0", "end")
        self.text.tag_add("current_match", start, end)
        self.text.see(start)
        self._update_match_label()


def main() -> None:
    if sys.platform == "win32":
        # Give the app its own taskbar identity so Windows shows our icon rather than python.exe's
        # when running from source, and doesn't group it with other Python programs.
        import ctypes
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LogViewer.LogViewer")
        except (AttributeError, OSError):
            pass
    path = sys.argv[1] if len(sys.argv) > 1 else None
    app = LogViewer(path)
    app.mainloop()


if __name__ == "__main__":
    main()
