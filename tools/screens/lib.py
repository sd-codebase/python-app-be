"""Helpers to write screen schemas. Run a screen's file to rebuild app/screens/<name>.json.

Anything that looks the same on two screens is a shared component: it is drawn once in
components.py (which writes it into the kit) and the screens only `use` it, so one change
to a component changes every screen.
"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "app" / "screens"


def el(type, style=None, *children, **props):
    node = {"type": type}
    if style is not None:
        node["style"] = style
    for key, value in props.items():
        node[key.rstrip("_")] = value
    if children:
        node["children"] = list(children)
    return node


def view(style=None, *children, **props):
    return el("view", style, *children, **props)


def text(value, style, *children, **props):
    return el("text", style, *children, text=value, **props)


def touch(style, *children, **props):
    return el("touch", style, *children, **props)


def icon(name, size, color, **props):
    return el("icon", None, name=name, size=size, color=color, **props)


def use(component, *children, if_=None, for_=None, as_=None, vars=None, **given):
    node = {"use": component, "with": {key.rstrip("_"): value for key, value in given.items()}}
    for key, value in (("if", if_), ("for", for_), ("as", as_), ("vars", vars)):
        if value is not None:
            node[key] = value
    if children:
        node["children"] = list(children)
    return node


def nav(screen, **params):
    return {"type": "navigate", "screen": screen, **({"params": params} if params else {})}


def t(kind, color="$neutral.text", **extra):
    """A named text style plus colour and overrides."""
    return [f"$type.{kind}", {"color": color, **extra}]


CENTER = {"alignItems": "center", "justifyContent": "center"}


# ---------- the shared components, as screens use them ----------

def card(style, *children, on_press=None, **given):
    if on_press is None:
        return use("card", *children, extra=style or {}, **given)
    return use("pressCard", *children, extra=style or {}, onPress=on_press, **given)


def chip(label, bg="$brand.pTint", fg="$brand.pInk", **given):
    return use("chip", text_=label, bg=bg, fg=fg, **given)


def button(label, on_press, variant="primary", busy=None, **given):
    """primary, small or secondary. `busy` is a state name: a spinner shows while that call runs."""
    if busy:
        given["busy"] = "{{state.%s}}" % busy
    name = {"primary": "buttonPrimary", "small": "buttonSmall", "secondary": "buttonSecondary",
            "success": "buttonSuccess", "onHero": "buttonOnHero"}[variant]
    return use(name, label=label, onPress=on_press, **given)


def loading(message, **given):
    return use("loading", message=message, **given)


def empty(title, message, action=None, icon_name="inbox", **given):
    return use("emptyState", title=title, message=message, action=action, icon=icon_name, **given)


def states(name, loading_text, failed_title):
    return [loading(loading_text, if_="{{!%s && !status.%s.failed}}" % (name, name)),
            empty(failed_title, "Check your connection and try again.", action={"type": "reload", "source": name},
                  if_="{{!%s && status.%s.failed}}" % (name, name))]


def header(title, chip_label=None):
    return use("header", title=title, chip=chip_label)


def announcements(inset=True):
    return use("announcements", inset=20 if inset else 0)


def shell(title, chip_label, *body, banners=False, ad=True, **given):
    """Header, banner ad, then the screen's body."""
    return use("page", *body, title=title, chip=chip_label, banners=banners, ad=ad, **given)


def bottom_bar(*children, **given):
    return use("bottomBar", *children, **given)


def row(label, value, first=False, **given):
    return use("keyValueRow", label=label, value=value, top=8 if first else 0, **given)


def dialog(visible, on_close, *children):
    return use("dialog", *children, visible=visible, onClose=on_close)


def write(name, root, **parts):
    screen = {"schema": 1, "screen": name, "components": {}, **parts, "root": root}
    (OUT / f"{name}.json").write_text(json.dumps(screen, ensure_ascii=False, indent=1), encoding="utf-8")
