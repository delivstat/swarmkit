"""Numbered on-screen elements from the accessibility tree: what a screen reader sees."""

import pyatspi

WANT = {
    "push button",
    "toggle button",
    "text",
    "entry",
    "menu item",
    "menu",
    "check box",
    "radio button",
    "combo box",
    "page tab",
    "list item",
    "table cell",
    "label",
    "icon",
}


def walk(acc, out, depth=0):
    if depth > 40 or acc is None:
        return
    try:
        role = acc.getRoleName()
        st = acc.getState()
        showing = st.contains(pyatspi.STATE_SHOWING) and st.contains(pyatspi.STATE_VISIBLE)
        if showing and role in WANT:
            ext = acc.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
            name = (acc.name or "").strip()
            sized = ext.width > 0 and ext.height > 0
            long_label = role == "label" and len(name) > 60
            if sized and (name or role in ("text", "entry")) and not long_label:
                out.append((role, name, ext.x + ext.width // 2, ext.y + ext.height // 2))
        for i in range(acc.childCount):
            walk(acc.getChildAtIndex(i), out, depth + 1)
    except Exception:
        pass


out = []
desk = pyatspi.Registry.getDesktop(0)
for i in range(desk.childCount):
    walk(desk.getChildAtIndex(i), out)
for n, (role, name, x, y) in enumerate(out, 1):
    print(f'{n}: {role} "{name}" ({x},{y})')
