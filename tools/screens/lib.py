"""Helpers to write screen schemas. Run a screen's file to rebuild app/screens/<name>.json."""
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


def nav(screen, **params):
    return {"type": "navigate", "screen": screen, **({"params": params} if params else {})}


def t(kind, color="$neutral.text", **extra):
    """A named text style plus colour and overrides."""
    return [f"$type.{kind}", {"color": color, **extra}]


CENTER = {"alignItems": "center", "justifyContent": "center"}


def card(style, *children, on_press=None, **props):
    base = [{"backgroundColor": "$neutral.surface", "borderColor": "$neutral.border", "borderWidth": 1,
             "borderStyle": "solid", "borderRadius": 22, "padding": 16}, style or {}]
    if on_press is None:
        return view(base, *children, shadow="card", **props)
    return touch(base, *children, shadow="card", onPress=on_press, activeOpacity=0.8, role="button", **props)


def chip(label, bg="$brand.pTint", fg="$brand.pInk", **props):
    return view({"alignSelf": "flex-start", "backgroundColor": bg, "borderRadius": 999,
                 "paddingHorizontal": 9, "paddingVertical": 3},
                text(label, t("overline", fg, fontWeight="800")), **props)


def button(label, on_press, size="lg", variant="primary", busy=None, style=None, **props):
    """The app's pill button. `busy` is a state name: a spinner shows while that call runs."""
    height = {"sm": 44, "md": 48, "lg": 52}[size]
    looks = {"primary": ("$brand.p", "#FFFFFF", "$brand.p"),
             "secondary": ("$brand.pTint", "$brand.pInk", "transparent")}[variant]
    box = {"minHeight": height, "borderRadius": 999, "paddingHorizontal": 12 if size == "sm" else 20,
           "backgroundColor": looks[0], "borderColor": looks[2], "borderWidth": 1, "alignItems": "center",
           "justifyContent": "center", "flexDirection": "row", "gap": 8, "opacity": 1}
    if size == "lg":
        box["alignSelf"] = "stretch"
    label_style = ["$type.button"] + ([{"fontSize": 14}] if size == "sm" else []) + [{"color": looks[1]}]
    kids = [text(label, label_style, numberOfLines=1, adjustsFontSizeToFit=True, minimumFontScale=0.75)]
    if busy:
        kids.insert(0, el("spinner", None, color=looks[1], size="small", if_="{{state.%s}}" % busy))
        on_press = {"type": "when", "test": "{{!state.%s}}" % busy, "then": on_press}
    if variant == "primary":
        props["shadow"] = "card"
    return touch([box, style or {}], *kids, onPress=on_press, activeOpacity=0.8, role="button", label=label, **props)


def loading(message, **props):
    return view({"alignItems": "center", "justifyContent": "center", "gap": 12, "paddingVertical": 32},
                el("spinner", None, size="large", color="$brand.p"),
                text(message, t("body", "$neutral.textSecondary")), role="progressbar", **props)


def empty(title, message, action=None, **props):
    kids = [view({"width": 72, "height": 72, "borderRadius": 36, "backgroundColor": "$brand.pTint",
                  "alignItems": "center", "justifyContent": "center", "marginBottom": 8},
                 icon("inbox", 32, "$brand.pInk")),
            text(title, t("h2", textAlign="center")),
            text(message, t("body", "$neutral.textSecondary", textAlign="center"))]
    if action is not None:
        kids.append(view({"marginTop": 12}, button("Try again", action, size="sm")))
    return view({"alignItems": "center", "paddingVertical": 32, "paddingHorizontal": 24, "gap": 8}, *kids, **props)


def header(title, chip_label=None):
    """Gradient header: back, title and a white pill."""
    row = [touch({"width": 44, "height": 44, "borderRadius": 22, "backgroundColor": "rgba(255,255,255,0.18)",
                  "alignItems": "center", "justifyContent": "center"},
                 icon("DChevronLeftIcon", 22, "#FFFFFF"), onPress={"type": "back"}, activeOpacity=0.8,
                 role="button", label="Back"),
           text(title, t("h1", "#FFFFFF", flex=1, fontSize=20), numberOfLines=1)]
    if chip_label:
        row.append(view({"backgroundColor": "#FFFFFF", "borderRadius": 999, "paddingHorizontal": 13, "paddingVertical": 7},
                        text(chip_label, t("caption", "$brand.pInkOnWhite", fontWeight="700"), numberOfLines=1),
                        if_="{{%s}}" % chip_label.strip("{}")))
    return view({"backgroundColor": "$brand.p", "borderBottomLeftRadius": 34, "borderBottomRightRadius": 34, "zIndex": 1},
                view({"borderBottomLeftRadius": 34, "borderBottomRightRadius": 34, "overflow": "hidden"},
                     el("gradient", None, from_="$brand.p", to="$brand.pDark", glow="$brand.s", statusBand=True),
                     view({"paddingTop": "{{env.insetTop + 6}}", "paddingHorizontal": 20, "paddingBottom": 20},
                          view({"flexDirection": "row", "alignItems": "center", "gap": 10, "minHeight": 44}, *row))),
                shadow="raised")


def announcements(inset=True):
    """Notes an admin posts for this screen."""
    tone = "{{note.tone == 'warning' ? '$status.warning.%s' : note.tone == 'success' ? '$status.success.%s' : '$brand.%s'}}"
    ink = tone % ("ink", "ink", "pInk")
    one = view({"backgroundColor": tone % ("bg", "bg", "pTint"), "borderRadius": 16, "borderLeftWidth": 4,
                "borderLeftColor": tone % ("solid", "solid", "p"), "paddingVertical": 10, "paddingLeft": 14,
                "paddingRight": 8, "flexDirection": "row", "alignItems": "center", "gap": 8},
               text("{{note.text}}", {"flex": 1, "color": ink, "fontSize": 13, "lineHeight": 18, "fontWeight": "600"}),
               touch({"minHeight": 36, "justifyContent": "center", "paddingHorizontal": 6},
                     text("{{note.actionLabel}}", {"color": ink, "fontSize": 13, "fontWeight": "800",
                                                   "textDecorationLine": "underline"}),
                     if_="{{note.action}}", onPress="{{note.action}}", role="button",
                     hitSlop={"top": 10, "bottom": 10, "left": 8, "right": 8}),
               for_="{{announcements}}", as_="note")
    return view({"gap": 6, "marginBottom": 8, "paddingHorizontal": 20 if inset else 0}, one, if_="{{announcements.length > 0}}")


def shell(title, chip_label, *body, banners=False):
    """Header, banner ad, then the screen's body."""
    top = [el("statusbar", None, barStyle="light-content"), header(title, chip_label),
           el("ad", None, containerStyle={"marginVertical": 8})]
    if banners:
        top.append(announcements())
    return view({"flex": 1, "backgroundColor": "$neutral.bg", "paddingBottom": "{{env.insetBottom}}"}, *top, *body)


def bottom_bar(*children):
    return view({"paddingHorizontal": 16, "paddingTop": 12, "borderTopLeftRadius": 24, "borderTopRightRadius": 24,
                 "backgroundColor": "$neutral.surface", "paddingBottom": 16}, *children, shadow="float")


def write(name, root, **parts):
    screen = {"schema": 1, "screen": name, "components": {}, **parts, "root": root}
    (OUT / f"{name}.json").write_text(json.dumps(screen, ensure_ascii=False, indent=1), encoding="utf-8")
