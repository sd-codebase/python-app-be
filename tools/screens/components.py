"""Every component two screens can share. Run it to write them into app/screens/kit.json.

Change one here (or publish a changed kit) and every screen that uses it changes.
"""
import json

from lib import CENTER, OUT, el, icon, nav, t, text, touch, use, view

C = {}


def component(name, node, **defaults):
    C[name] = {**node, "defaults": defaults} if defaults else node


SLOT = {"type": "slot"}
SURFACE = {"backgroundColor": "$neutral.surface", "borderColor": "$neutral.border", "borderWidth": 1, "borderStyle": "solid",
           "borderRadius": 22, "padding": 16}
SURFACE_PILL = "{{env.isDark ? '$neutral.surface' : '#FFFFFF'}}"

# ---------- boxes ----------
component("card", view([SURFACE, "{{extra}}"], SLOT, shadow="card", label="{{label}}"), extra={}, label=None)
component("pressCard", touch([SURFACE, "{{extra}}"], SLOT, shadow="card", onPress="{{onPress}}", activeOpacity=0.8,
                             role="button", label="{{label}}"), extra={}, label=None, onPress=None)
component("chip", view({"alignSelf": "flex-start", "backgroundColor": "{{bg}}", "borderRadius": 999,
                        "paddingHorizontal": 9, "paddingVertical": 3},
                       text("{{text}}", t("overline", "{{fg}}", fontWeight="800"))),
          bg="$brand.pTint", fg="$brand.pInk")


# ---------- buttons ----------
def button(name, height, bg, fg, border, *, stretch=True, size=None, shadow=True, trailing=None, extra=None):
    box = {"minHeight": height, "borderRadius": 999, "paddingHorizontal": 12 if height == 44 else 20, "backgroundColor": bg,
           "borderColor": border, "borderWidth": 1, "alignItems": "center", "justifyContent": "center",
           "flexDirection": "row", "gap": 8, "opacity": 1, **(extra or {})}
    if stretch:
        box["alignSelf"] = "stretch"
    label = text("{{label}}", ["$type.button"] + ([{"fontSize": size}] if size else []) + [{"color": fg}],
                 numberOfLines=1, adjustsFontSizeToFit=True, minimumFontScale=0.75)
    kids = [el("spinner", None, color=fg, size="small", if_="{{busy}}"), label]
    if trailing:
        kids.append(view(None, icon(trailing, 20 if trailing == "r-arrowRight" else 18, fg)))
    component(name, touch([box, "{{extra}}"], *kids, onPress="{{busy ? null : onPress}}", activeOpacity=0.8, role="button",
                          label="{{label}}", **({"shadow": "card"} if shadow else {})), busy=False, extra={}, onPress=None)


button("buttonPrimary", 52, "$brand.p", "#FFFFFF", "$brand.p")
button("buttonSmall", 44, "$brand.p", "#FFFFFF", "$brand.p", stretch=False, size=14)
button("buttonSecondary", 44, "$brand.pTint", "$brand.pInk", "transparent", stretch=False, size=14, shadow=False)
button("buttonSuccess", 52, "#2E7D32", "#FFFFFF", "#2E7D32", trailing="r-arrowRight")
button("buttonOnHero", 52, SURFACE_PILL, "{{env.isDark ? '$brand.pInk' : '$brand.pInkOnWhite'}}",
       "{{env.isDark ? '$neutral.border' : '#FFFFFF'}}", trailing="PlayIcon", extra={"marginTop": 16})

# ---------- waiting, nothing, trouble ----------
component("loading", view({"alignItems": "center", "justifyContent": "center", "gap": 12, "paddingVertical": 32},
                          el("spinner", None, size="large", color="$brand.p"),
                          text("{{message}}", t("body", "$neutral.textSecondary"), if_="{{message}}"), role="progressbar"),
          message=None)
component("emptyState", view(
    {"alignItems": "center", "paddingVertical": 32, "paddingHorizontal": 24, "gap": 8},
    view({"width": 72, "height": 72, "borderRadius": 36, "backgroundColor": "$brand.pTint", **CENTER, "marginBottom": 8},
         icon("{{icon}}", 32, "$brand.pInk")),
    text("{{title}}", t("h2", textAlign="center")),
    text("{{message}}", t("body", "$neutral.textSecondary", textAlign="center"), if_="{{message}}"),
    view({"marginTop": 12}, use("buttonSmall", label="{{actionLabel}}", onPress="{{action}}"), if_="{{action}}")),
    icon="inbox", message=None, action=None, actionLabel="Try again")

# ---------- headers ----------
component("header", view(
    {"backgroundColor": "$brand.p", "borderBottomLeftRadius": 34, "borderBottomRightRadius": 34, "zIndex": 1},
    view({"borderBottomLeftRadius": 34, "borderBottomRightRadius": 34, "overflow": "hidden"},
         el("gradient", None, from_="$brand.p", to="$brand.pDark", glow="$brand.s", statusBand=True),
         view({"paddingTop": "{{env.insetTop + 6}}", "paddingHorizontal": 20, "paddingBottom": 20},
              view({"flexDirection": "row", "alignItems": "center", "gap": 10, "minHeight": 44},
                   touch({"width": 44, "height": 44, "borderRadius": 22, "backgroundColor": "rgba(255,255,255,0.18)", **CENTER},
                         icon("DChevronLeftIcon", 22, "#FFFFFF"), onPress={"type": "back"}, activeOpacity=0.8, role="button",
                         label="Back"),
                   text("{{title}}", t("h1", "#FFFFFF", flex=1, fontSize=20), numberOfLines=1),
                   view({"backgroundColor": "#FFFFFF", "borderRadius": 999, "paddingHorizontal": 13, "paddingVertical": 7},
                        text("{{chip}}", t("caption", "$brand.pInkOnWhite", fontWeight="700"), numberOfLines=1),
                        if_="{{chip}}")))),
    shadow="raised"), chip=None)

component("appBar", view(
    {"backgroundColor": "$neutral.surface", "paddingTop": "{{env.insetTop}}", "borderBottomWidth": 1,
     "borderBottomColor": "$neutral.border"},
    view({"height": 56, "flexDirection": "row", "alignItems": "center", "paddingHorizontal": 8},
         touch({"width": 44, "height": 44, **CENTER}, icon("appbar-back", 24, "$neutral.text"), onPress="{{onBack}}",
               role="button", label="Back"),
         text("{{title}}", t("h2", flex=1), numberOfLines=1),
         SLOT)), onBack={"type": "back"})

component("statusStrip", view({"position": "absolute", "top": 0, "left": 0, "right": 0, "height": "{{env.insetTop}}",
                               "backgroundColor": "$brand.p", "zIndex": 50}, pointerEvents="none"))

# ---------- announcements an admin posts ----------
tone = "{{note.tone == 'warning' ? '$status.warning.%s' : note.tone == 'success' ? '$status.success.%s' : '$brand.%s'}}"
ink = tone % ("ink", "ink", "pInk")
component("announcements", view(
    {"gap": 6, "marginBottom": 8, "paddingHorizontal": "{{inset}}"},
    view({"backgroundColor": tone % ("bg", "bg", "pTint"), "borderRadius": 16, "borderLeftWidth": 4,
          "borderLeftColor": tone % ("solid", "solid", "p"), "paddingVertical": 10, "paddingLeft": 14,
          "paddingRight": 8, "flexDirection": "row", "alignItems": "center", "gap": 8},
         text("{{note.text}}", {"flex": 1, "color": ink, "fontSize": 13, "lineHeight": 18, "fontWeight": "600"}),
         touch({"minHeight": 36, "justifyContent": "center", "paddingHorizontal": 6},
               text("{{note.actionLabel}}", {"color": ink, "fontSize": 13, "fontWeight": "800", "textDecorationLine": "underline"}),
               if_="{{note.action}}", onPress="{{note.action}}", role="button",
               hitSlop={"top": 10, "bottom": 10, "left": 8, "right": 8}),
         for_="{{announcements}}", as_="note"),
    if_="{{announcements.length > 0}}"), inset=20)

# ---------- page frames ----------
component("page", view(
    {"flex": 1, "backgroundColor": "$neutral.bg", "paddingBottom": "{{env.insetBottom}}"},
    el("statusbar", None, barStyle="light-content"),
    use("header", title="{{title}}", chip="{{chip}}"),
    el("ad", None, containerStyle={"marginVertical": 8}, if_="{{ad}}"),
    view({"height": 8}, if_="{{!ad}}"),
    use("announcements", if_="{{banners}}"),
    SLOT), chip=None, banners=False, ad=True)

component("bottomBar", view(
    {"paddingHorizontal": 16, "paddingTop": 12, "borderTopLeftRadius": 24, "borderTopRightRadius": 24,
     "backgroundColor": "$neutral.surface", "paddingBottom": 16}, SLOT, shadow="float"))

component("keyValueRow", view(
    {"flexDirection": "row", "justifyContent": "space-between", "alignItems": "center", "gap": 12, "paddingVertical": 12,
     "borderTopWidth": "{{env.hairline}}", "borderTopColor": "$neutral.border", "marginTop": "{{top}}"},
    text("{{label}}", t("body", "$neutral.textSecondary")),
    text("{{value}}", t("title", flexShrink=1, textAlign="right"))), top=0)

component("dialog", el(
    "modal", None,
    view({"flex": 1, **CENTER, "padding": 20, "backgroundColor": "rgba(15,23,42,0.56)"},
         view({"width": "100%", "maxWidth": 400, "borderRadius": "$radius.xl", "padding": 24, "alignItems": "center",
               "backgroundColor": "$neutral.surface"}, SLOT, shadow="float", role="alert")),
    visible="{{visible}}", onClose="{{onClose}}"))

component("introHeading", view(
    None, text("{{title}}", t("h2")),
    text("{{subtitle}}", t("body", "$neutral.textSecondary", marginTop=4, marginBottom=12))), title="Ready to start")

# ---------- home and activity lists ----------
component("sectionHeader", view(
    {"flexDirection": "row", "alignItems": "center", "justifyContent": "space-between", "minHeight": 44, "marginBottom": 4},
    text("{{title}}", ["$type.h2", {"color": "$neutral.text"}]),
    touch({"minHeight": 44, "justifyContent": "center", "paddingLeft": 12},
          text("{{actionLabel}}", {"color": "$brand.pInk", "fontSize": 14, "fontWeight": "700"}),
          if_="{{actionLabel}}", onPress="{{action}}", activeOpacity=0.7, role="button")), actionLabel=None, action=None)

component("practiceRow", touch(
    {"backgroundColor": "$neutral.surface", "borderColor": "$neutral.border", "borderWidth": 1, "borderStyle": "solid",
     "borderRadius": 22, "padding": 10, "marginBottom": 10},
    view({"flexDirection": "row", "alignItems": "center", "gap": 12},
         view({"width": 44, "height": 44, "borderRadius": 22, "backgroundColor": "$brand.pTint", **CENTER},
              icon("{{icon}}", 24, "$brand.pInk")),
         view({"flex": 1, "minWidth": 0},
              text("{{title}}", {"fontSize": 15, "lineHeight": 20, "fontWeight": "800", "marginTop": 0, "color": "$neutral.text"}),
              text("{{subtitle}}", ["$type.overline", {"fontSize": 10, "letterSpacing": 0.5, "marginTop": 3, "color": "$neutral.textSecondary"}])),
         use("chip", text="{{chip}}", if_="{{chip}}"),
         text("›", {"fontSize": 22, "lineHeight": 24, "fontWeight": "600", "color": "$brand.pInk"}, if_="{{!chip}}")),
    shadow="card", onPress="{{action}}", activeOpacity=0.8, role="button",
    label="{{title}}. {{subtitle}}{{chip ? '. ' + chip : ''}}"), chip=None)


def segment(value, bg, fg):
    return view({"backgroundColor": bg, "paddingHorizontal": 8, "paddingVertical": 2, "minWidth": 28, "alignItems": "center"},
                text(value, ["$type.numeral", {"fontSize": 12, "lineHeight": 18, "fontWeight": "800", "color": fg}]))


def meta(name, value, style=None, **props):
    return view([{"flexDirection": "row", "alignItems": "center", "gap": 3, "flexShrink": 0}] + ([style] if style else []),
                icon(name, 12, "$brand.pInk"),
                text(value, ["$type.caption", {"color": "$neutral.textSecondary", "fontWeight": "500"}]
                     + ([{"flexShrink": 1}] if style else []), numberOfLines=1),
                accessible=True, **props)


def round_button(label, name, size, action, primary):
    return touch({"width": 40, "height": 40, "borderRadius": 20, **CENTER, "backgroundColor": "$brand.p" if primary else "$brand.pTint"},
                 icon(name, size, "#FFFFFF" if primary else "$brand.pInk"), onPress=action, label=label, role="button",
                 pressedOpacity=0.7, hitSlop=4)


band = "{{card.band == 'none' ? '$neutral.%s' : card.band == 'ok' ? '$status.success.%s' : card.band == 'warn' ? '$status.warning.%s' : '$status.error.%s'}}"
component("activityCard", view(
    {"flexDirection": "row", "gap": 10, "alignItems": "flex-start", "borderRadius": 22, "borderWidth": 1, "padding": 14,
     "marginBottom": 10, "backgroundColor": "$neutral.surface", "borderColor": "$neutral.border"},
    view({"borderWidth": 4, **CENTER, "marginTop": 2, "width": 56, "height": 56, "borderRadius": 28,
          "borderColor": band % ("border", "solid", "solid", "solid"), "backgroundColor": band % ("tintGray", "bg", "bg", "bg")},
         text("{{card.score}}", ["$type.numeral", {"fontSize": "{{card.scoreSize}}", "lineHeight": "{{card.scoreSize + 1}}",
                                                    "fontWeight": "800", "color": band % ("text", "ink", "ink", "ink")}], numberOfLines=1),
         text("/{{card.max}}", ["$type.numeral", {"fontSize": 10, "lineHeight": 11, "fontWeight": "700", "marginTop": 2,
                                                   "color": "$neutral.textSecondary"}], numberOfLines=1),
         accessible=True, role="image", label="Score {{card.score}}/{{card.max}}"),
    view({"flex": 1, "minWidth": 0},
         text("{{card.title}}", ["$type.title", {"color": "$neutral.text"}], numberOfLines=1, ellipsizeMode="tail"),
         view({"flexDirection": "row", "alignItems": "center", "flexWrap": "nowrap", "marginTop": 6, "gap": 8},
              use("chip", text="{{card.typeLabel}}"),
              meta("DCalendarIcon", "{{card.submittedAt | ago}}", label="Completed {{card.submittedAt | ago}}"),
              meta("DClockIcon", "{{card.duration}}", {"flexShrink": 1, "minWidth": 0}, label="Time taken {{card.duration}}",
                   if_="{{card.duration != null}}")),
         view({"flexDirection": "row", "alignItems": "center", "justifyContent": "space-between", "marginTop": 12},
              view({"flexDirection": "row", "borderRadius": 999, "overflow": "hidden", "alignSelf": "flex-start"},
                   segment("{{card.correct}}", "$status.success.bg", "$status.success.ink"),
                   segment("{{card.wrong}}", "$status.error.bg", "$status.error.ink"),
                   segment("{{card.skipped}}", "$neutral.tintGray", "$neutral.textSecondary"),
                   accessible=True, label="{{card.correct}} correct, {{card.wrong}} wrong, {{card.skipped}} skipped"),
              view({"flexDirection": "row", "alignItems": "center", "justifyContent": "flex-end", "gap": 6},
                   round_button("Analysis", "AnalysisIcon", 20, "{{card.kind ? practiceResult : testAnalysis}}", False),
                   round_button("Review", "EyeIcon", 22, "{{card.kind ? practiceReview : testReview}}", True)))),
    shadow="card", vars={
        "practiceResult": nav("PracticeResult", kind="{{card.kind}}", attemptId="{{card.id}}"),
        "testAnalysis": nav("Analysis", attemptId="{{card.id}}"),
        "practiceReview": nav("PracticeReview", kind="{{card.kind}}", attemptId="{{card.id}}"),
        "testReview": nav("Review", attemptId="{{card.id}}")}))

# text styles with a name, so one change resizes every place that uses it
TYPE = {
    "cardTitle": {"fontSize": 22, "lineHeight": 28, "fontWeight": "800"},
    "rowTitle": {"fontSize": 16, "lineHeight": 22, "fontWeight": "800"},
}

if __name__ == "__main__":
    path = OUT / "kit.json"
    kit = json.loads(path.read_text(encoding="utf-8"))
    kit["components"] = C
    kit["theme"]["type"].update(TYPE)
    path.write_text(json.dumps(kit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(C), "components")
