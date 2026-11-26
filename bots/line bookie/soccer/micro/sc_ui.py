# -*- coding: utf-8 -*-
r"""sc_ui.py - rich menu helpers for the soccer sector (copy of the basketball look, kept in
soccer\micro so the sector stays self-contained)."""
GREEN, PURPLE = "#39FF14", "#8A2BE2"
try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    try:                                            # 2026-11-13: window-fitting shared console (redraws on resize)
        import sys as _sys
        from pathlib import Path as _P
        _SH = str(_P(__file__).resolve().parents[2] / "shared")
        if _SH not in _sys.path:
            _sys.path.append(_SH)
        import lb_console as LBC
        con = LBC.console()
    except Exception:                               # noqa: BLE001
        LBC = None
        con = Console(highlight=False)
    RICH = True
except ImportError:
    RICH, con = False, None


class Back(Exception):
    pass


def out(s=""):
    if RICH:
        con.print(s)
    else:
        print(s)


def ask(prompt, default=None, choices=None):
    hint = f" [{default}]" if default not in (None, "") else ""
    while True:
        try:
            v = con.input(Text.assemble((str(prompt), f"bold {GREEN}"), hint, (" (q = back)", "dim"), " > ")) if RICH else input(f"{prompt}{hint} (q = back) > ")
        except (EOFError, KeyboardInterrupt):
            raise Back()
        v = (v or "").strip()
        if v.lower() in ("q", "esc", "\x1b"):
            raise Back()
        if not v and default is not None:
            return str(default)
        if choices and v.lower() not in [c.lower() for c in choices]:
            if RICH and hasattr(con, "keep_frame"):
                con.keep_frame()
            out(f"choose one of: {', '.join(choices)}")
            continue
        return v


def yes(prompt, default="n"):
    return ask(prompt + " (y/n)", default, ["y", "n", "yes", "no"]).lower().startswith("y")


def table(title, cols, rows, border=GREEN):
    if not RICH:
        print(f"\n  {title}\n  " + " | ".join(cols))
        for r in rows:
            print("  " + " | ".join(str(x) for x in r))
        return
    t = Table(box=box.SIMPLE_HEAD, header_style=f"bold {PURPLE}", show_edge=False)
    for c in cols:
        t.add_column(c)
    for r in rows:
        t.add_row(*[x if isinstance(x, Text) else str(x) for x in r])
    con.print(Panel(t, title=title, border_style=border, box=box.ROUNDED))


def menu_panel(title, items, sub=""):
    if not RICH:
        print(f"\n  == {title} ==")
        for k, v in items:
            print(f"   {k}  {v}")
        if sub:
            print(f"  {sub}")
        return
    t = Table.grid(padding=(0, 2))
    for k, v in items:
        t.add_row(Text(k, style=f"bold {GREEN}"), v if isinstance(v, Text) else Text(v, style="white"))
    con.print(Panel(t, title=title, subtitle=Text(sub, style="dim") if sub else None, border_style=GREEN, box=box.ROUNDED))


def grey(s):
    return Text(s, style="dim") if RICH else s
