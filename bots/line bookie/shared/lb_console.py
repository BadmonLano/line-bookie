# -*- coding: utf-8 -*-
r"""lb_console.py - one window-fitting rich console for every Line Bookie menu (2026-11-13).

The owner (minimized window screenshot): after shrinking the window, boxes drawn earlier at full width wrapped into
stray '|' bars, borders ran off the right edge, titles were cut and a prompt hint showed struck through.

Cause: the terminal reflows text that is already on screen when the window narrows; a box drawn 200 columns wide
cannot be re-shaped after the fact by any program. Rich already measured the window on every draw, but nothing
redrew the active menu after a resize, and full-width boxes on a wide window break on any later shrink.

Fix:
  * FitConsole: the width used for every draw is the live window width, capped at LB_CONSOLE_MAX_WIDTH (120).
  * It remembers what the current menu screen printed (the "frame"). Before each prompt, and while a prompt is
    waiting (background watcher, debounced), a changed window size clears the visible screen and redraws that
    frame plus the prompt at the new width. Old scrollback from before a resize is never rewritten (no terminal
    allows that) and is never cleared, so earlier results stay scrollable.
  * prompt_text(): builds prompts as Text, so defaults such as [s] are shown literally instead of being read as
    rich markup ([s] = strikethrough, which struck through '(q = back) >' on the tune prompt).
LB_CONSOLE_LIVE_REDRAW=0 turns the while-waiting redraw off (redraw before the next prompt still happens).
"""
import os
import threading
import time
from contextlib import contextmanager

from rich.console import Console, ConsoleDimensions
from rich.control import Control
from rich.text import Text

GREEN = "#39FF14"


def _env_int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


MAX_WIDTH = max(40, _env_int("LB_CONSOLE_MAX_WIDTH", 120))
MIN_WIDTH = 40          # layouts are designed for >= 40 columns; below that boxes still fit, just cramped
FRAME_LIMIT = 80        # most print calls kept for one menu screen
POLL_S, SETTLE_S = 0.15, 0.30


class FitConsole(Console):
    def __init__(self, *a, max_width=None, **kw):
        super().__init__(*a, **kw)
        self.max_width = max_width or MAX_WIDTH
        self._frame = []                # [(objects, kwargs)] printed since this menu screen started
        self._frame_size = None         # real window size when the frame was drawn
        self._frame_done = False        # a prompt was answered: the next print starts a new frame
        self._quiet = 0                 # >0: prints are not recorded (prompt text, redraw replay)
        self._redraw_lock = threading.RLock()

    # ---- size -------------------------------------------------------------------------------------
    def real_size(self):
        """Window size as the terminal reports it now (no cap)."""
        return Console.size.fget(self)

    @property
    def size(self):
        s = self.real_size()
        return ConsoleDimensions(max(1, min(s.width, self.max_width)), s.height)

    @size.setter
    def size(self, new_size):
        Console.size.fset(self, new_size)

    # ---- frame recording ----------------------------------------------------------------------------
    def print(self, *objects, **kw):
        rec = (not self._quiet and objects and not getattr(self, "_live_stack", None)
               and not any(isinstance(o, Control) for o in objects))
        if rec:
            if self._frame_done:
                self.new_frame()
            self._frame.append((objects, dict(kw)))
            del self._frame[:-FRAME_LIMIT]
            if self._frame_size is None:
                self._frame_size = self.real_size()
        return super().print(*objects, **kw)

    def new_frame(self):
        self._frame, self._frame_size, self._frame_done = [], None, False

    def keep_frame(self):
        """Call before printing a short re-ask message so the menu above stays part of this screen."""
        self._frame_done = False

    def clear(self, home=True):
        self.new_frame()
        return super().clear(home)

    def redraw(self, prompt=None):
        """Clear the visible screen and redraw this menu screen at the current width."""
        with self._redraw_lock:
            frame = list(self._frame)
            self._quiet += 1
            try:
                super().clear()
                for objs, kw in frame:
                    try:
                        super().print(*objs, **kw)
                    except Exception:            # noqa: BLE001 - a stale renderable never breaks the menu
                        pass
                if prompt is not None:
                    super().print(prompt, end="")
            finally:
                self._quiet -= 1
            self._frame_size = self.real_size()

    def refit(self, prompt=None):
        """Redraw now if the window changed size since this screen was drawn. True when it redrew."""
        if not self._frame or self._frame_size is None or not self.is_terminal:
            return False
        if self.real_size() == self._frame_size:
            return False
        self.redraw(prompt)
        return True

    # ---- prompts ------------------------------------------------------------------------------------
    def _watch(self, stop, prompt):
        seen = self.real_size()
        changed_at = None
        while not stop.wait(POLL_S):
            now = self.real_size()
            if now != seen:
                seen, changed_at = now, time.monotonic()
                continue
            if changed_at and time.monotonic() - changed_at >= SETTLE_S:
                changed_at = None
                if not stop.is_set() and self._frame and now != self._frame_size:
                    self.redraw(prompt)

    @contextmanager
    def prompting(self, prompt=None, show=False):
        """Wrap one wait for input. Redraws first if the window changed; while waiting, a resize redraws the
        screen and the prompt. show=True prints the prompt here (single-key prompts); con.input prints its own."""
        self.refit()
        self._quiet += 1
        stop = threading.Event()
        th = None
        try:
            if show and prompt is not None:
                super().print(prompt, end="")
            live = os.environ.get("LB_CONSOLE_LIVE_REDRAW", "1") != "0"
            if live and self.is_terminal and self._frame:
                th = threading.Thread(target=self._watch, args=(stop, prompt), daemon=True, name="lb-console-fit")
                th.start()
            yield self
        finally:
            stop.set()
            if th is not None:
                th.join(1.0)
            self._quiet -= 1
            self._frame_done = True

    def input(self, prompt="", **kw):
        with self.prompting(prompt):
            return super().input(prompt, **kw)


def prompt_text(prompt, default=None, back=True):
    """'prompt [default] (q = back) > ' as Text: nothing in it is read as markup."""
    t = Text()
    t.append(str(prompt), style=f"bold {GREEN}")
    if default not in (None, ""):
        t.append(f" [{default}]")
    if back:
        t.append(" (q = back)", style="dim")
    t.append(" > ")
    return t


_CON = None


def console():
    """The one process-wide console (line_bookie, basketball and soccer menus share it, so a redraw shows the
    whole screen whichever module drew each box)."""
    global _CON
    if _CON is None:
        _CON = FitConsole(highlight=False)
    return _CON
