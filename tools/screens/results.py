"""The result of a test, and the result of a paper or daily set: one layout, two sources."""
from lib import (CENTER, announcements, card, empty, el, icon, loading, nav, t, text, touch, view, write)

SURFACE_CARD = {"backgroundColor": "$neutral.surface", "borderColor": "$neutral.border", "borderWidth": 1, "borderRadius": "$radius.xl"}
STRIP = view({"position": "absolute", "top": 0, "left": 0, "right": 0, "height": "{{env.insetTop}}", "backgroundColor": "$brand.p", "zIndex": 50},
             pointerEvents="none")


def pick(field):
    """One of the three fixed accuracy colours: green, orange, red."""
    colors = {"from": ("#4CAF50", "#FF9800", "#F44336"), "to": ("#66BB6A", "#FFB74D", "#EF5350"), "ink": ("#0B2A10", "#2B1600", "#140000"),
              "track": ("rgba(11,42,16,0.22)", "rgba(43,22,0,0.22)", "rgba(20,0,0,0.22)")}[field]
    return "{{r.band == 'good' ? '%s' : r.band == 'average' ? '%s' : '%s'}}" % colors


def bubble(size, **where):
    return view({"position": "absolute", "width": size, "height": size, "borderRadius": size // 2,
                 "backgroundColor": "rgba(255,255,255,0.22)", **where}, pointerEvents="none")


score_card = view(
    {"borderRadius": "$radius.sheet", "backgroundColor": pick("from")},
    view({"borderRadius": "$radius.sheet", "overflow": "hidden", "paddingHorizontal": 20, "paddingVertical": 18},
         el("gradient", None, from_=pick("from"), to=pick("to")),
         bubble(150, right=-44, top=-56), bubble(90, left=-30, bottom=-40),
         text("Your Score", {"color": pick("ink"), "fontSize": 13, "fontWeight": "800", "letterSpacing": 0.8, "textTransform": "uppercase"}),
         view({"flexDirection": "row", "alignItems": "center", "justifyContent": "space-between", "marginTop": 6},
              view({"flexShrink": 1},
                   text("{{r.score}}", ["$type.numeral", {"color": pick("ink"), "fontSize": 56, "lineHeight": 64, "fontWeight": "800", "letterSpacing": -2}],
                        text("/{{r.max}}", {"fontSize": 24, "fontWeight": "700", "letterSpacing": 0})),
                   text("{{r.accuracyText}}% Accuracy", {"color": pick("ink"), "fontSize": 15, "fontWeight": "800", "marginTop": 4})),
              el("gauge", None,
                 text("{{r.accuracyText}}%", {"color": pick("ink"), "fontSize": 18, "lineHeight": 24, "fontWeight": "800", "letterSpacing": -0.4}),
                 text("Accuracy", {"color": pick("ink"), "fontSize": 10, "fontWeight": "800", "letterSpacing": 0.6, "textTransform": "uppercase"}),
                 value="{{r.accuracy}}", size=108, width=11, color=pick("ink"), trackColor=pick("track"),
                 label="{{r.accuracyText}} percent accuracy"))),
    shadow="raised", label="Your score")


def metric(label, value, name, bg, ink):
    return view([{"flex": 1, "minHeight": 76, "flexDirection": "row", "alignItems": "center", "gap": 10, "paddingHorizontal": 12}, SURFACE_CARD],
                view({"width": 40, "height": 40, "borderRadius": 14, "backgroundColor": bg, **CENTER}, icon(name, 20, ink)),
                view({"flex": 1},
                     text(label, t("caption", "$neutral.textSecondary"), numberOfLines=1),
                     text(value, ["$type.numeral", {"fontSize": 20, "lineHeight": 26, "fontWeight": "800", "color": "$neutral.text"}],
                          numberOfLines=1, adjustsFontSizeToFit=True)),
                shadow="card")


metrics = [
    view({"flexDirection": "row", "gap": 12}, metric("Correct", "{{r.correct}}", "r-check", "$status.success.bg", "$status.success.ink"),
         metric("Incorrect", "{{r.wrong}}", "r-close", "$status.error.bg", "$status.error.ink")),
    view({"flexDirection": "row", "gap": 12}, metric("Unanswered", "{{r.unanswered}}", "r-list", "$neutral.tintGray", "$neutral.textSecondary"),
         metric("Time Spent", "{{r.time}}", "r-clock", "$brand.pTint", "$brand.pInk")),
]

rank_column = {"flex": 1, "alignItems": "center"}
rank = card({"paddingBottom": 14},
    text("Rank Prediction", t("h2", fontSize=17, marginBottom=12)),
    view({"flexDirection": "row", "alignItems": "center"},
         view(rank_column,
              text("{{r.rank.percentile}}%", ["$type.numeral", {"fontSize": 32, "lineHeight": 36, "fontWeight": "800", "letterSpacing": -0.6, "color": "$brand.pInk"}]),
              text("Percentile", t("caption", "$neutral.textSecondary", marginTop=2))),
         view({"width": 1, "height": 52, "marginHorizontal": 10, "backgroundColor": "$neutral.border"}),
         view(rank_column,
              text("{{r.rank.lower | number}} - {{r.rank.upper | number}}", ["$type.numeral", {"fontSize": 15, "lineHeight": 36, "fontWeight": "800", "color": "$neutral.text"}],
                   numberOfLines=1, adjustsFontSizeToFit=True),
              text("Expected Rank Range", t("caption", "$neutral.textSecondary", marginTop=2, textAlign="center")))),
    text("Based on {{r.rank.year}} data", t("caption", "$neutral.textSecondary", fontStyle="italic", textAlign="center", marginTop=10)),
    if_="{{r.rank}}")

by_subject = card({},
    text("By subject", t("h2", fontSize=17, marginBottom=6)),
    view({"flexDirection": "row", "justifyContent": "space-between", "paddingVertical": 8},
         text("{{s.name}}", t("body")),
         text("{{s.got}} / {{s.max}}", ["$type.numeral", {"fontWeight": "800", "color": "$neutral.text"}]),
         for_="{{r.subjects}}", as_="s"),
    text("{{r.notCounted}} {{r.notCounted == 1 ? 'question' : 'questions'}} not counted (no official key)",
         t("caption", "$neutral.textSecondary", marginTop=8), if_="{{r.notCounted}}"),
    if_="{{params.kind == 'pyq' && (r.subjects.length || r.notCounted)}}")

set_complete = card({},
    text("Set complete", t("h2", fontSize=17, marginBottom=6)),
    text("This set can be attempted once. New sets arrive at midnight.", t("body", "$neutral.textSecondary")),
    if_="{{params.kind == 'dpp'}}")


def pill(label, name, on_press):
    return touch({"minHeight": 44, "justifyContent": "center"},
                 view({"height": 44, "flexDirection": "row", "alignItems": "center", "gap": 6, "paddingHorizontal": 14, "borderRadius": "$radius.pill",
                       "borderWidth": 1, "borderColor": "$neutral.border", "backgroundColor": "$neutral.surface"},
                      icon(name, 18, "$brand.pInk"),
                      text(label, t("title", "$brand.pInk", fontSize=14, fontWeight="700"), numberOfLines=1)),
                 onPress=on_press, activeOpacity=0.7, role="button", label=label)


def layout(close, review, title, extra):
    header = view([{"borderBottomLeftRadius": "$radius.sheet", "borderBottomRightRadius": "$radius.sheet", "paddingHorizontal": 20,
                    "paddingBottom": 14, "gap": 2, "zIndex": 1}, {"backgroundColor": "$neutral.surface", "paddingTop": "{{env.insetTop + 8}}"}],
                  view({"flexDirection": "row", "justifyContent": "space-between", "alignItems": "center", "minHeight": 48},
                       view({"flexShrink": 0, "paddingHorizontal": 12, "paddingVertical": 6, "borderRadius": "$radius.pill", "backgroundColor": "$brand.pTint"},
                            text("{{r.badge}}", t("overline", "$brand.pInk", fontSize=11, lineHeight=14, fontWeight="800", letterSpacing=0.7, textTransform="uppercase"))),
                       pill("Close", "r-close", close)),
                  text(title, t("h1", fontSize=20, lineHeight=26), numberOfLines=2),
                  shadow="card")
    review_button = touch(
        {"minHeight": 52, "borderRadius": "$radius.pill", "paddingHorizontal": 20, "backgroundColor": "#2E7D32", "borderColor": "#2E7D32",
         "borderWidth": 1, "alignItems": "center", "justifyContent": "center", "flexDirection": "row", "gap": 8, "alignSelf": "stretch", "opacity": 1},
        text("Review Answers", ["$type.button", {"color": "#FFFFFF"}], numberOfLines=1, adjustsFontSizeToFit=True, minimumFontScale=0.75),
        view(None, icon("r-arrowRight", 20, "#FFFFFF")),
        onPress=review, activeOpacity=0.8, role="button", label="Review Answers", shadow="card")
    return view({"flex": 1, "backgroundColor": "$neutral.bg"},
                el("statusbar", None, barStyle="light-content"), STRIP, header,
                el("ad", None, containerStyle={"marginVertical": 8}), announcements(inset=False),
                el("scroll", {"flex": 1}, score_card, *metrics, *extra,
                   contentStyle={"paddingHorizontal": 16, "paddingTop": 12, "paddingBottom": 16, "gap": 12}),
                view({"paddingHorizontal": 16, "paddingTop": 12, "backgroundColor": "$neutral.bg",
                      "paddingBottom": "{{(env.insetBottom > 8 ? env.insetBottom : 8) + 12}}"}, review_button))


def pending():
    """While loading, or when it could not be loaded: a plain bar with a back arrow."""
    bar = view({"backgroundColor": "$neutral.surface", "paddingTop": "{{env.insetTop}}", "borderBottomWidth": 1, "borderBottomColor": "$neutral.border"},
               view({"height": 56, "flexDirection": "row", "alignItems": "center", "paddingHorizontal": 8},
                    touch({"width": 44, "height": 44, **CENTER}, icon("appbar-back", 24, "$neutral.text"), onPress={"type": "back"}, role="button", label="Back"),
                    text("Result", t("h2", flex=1), numberOfLines=1)))
    return view({"flex": 1, "backgroundColor": "$neutral.bg"},
                el("statusbar", None, barStyle="{{env.isDark ? 'light-content' : 'dark-content'}}"), bar,
                loading("Loading result...", if_="{{!status.r.failed}}"),
                empty("Couldn't load the result", "Check your connection and try again.", action={"type": "reload", "source": "r"}, if_="{{status.r.failed}}"),
                if_="{{!r}}")


rating = el("modal", None,
    view({"flex": 1, **CENTER, "padding": 20, "backgroundColor": "rgba(15,23,42,0.56)"},
         view({"width": "100%", "maxWidth": 400, "borderRadius": "$radius.xl", "padding": 24, "alignItems": "center", "backgroundColor": "$neutral.surface"},
              view({"width": 60, "height": 60, "borderRadius": 30, **CENTER, "marginBottom": 16, "backgroundColor": "$brand.pTint"}, icon("star", 30, "$brand.pInk")),
              text("Rate {{env.appName}}", t("h2", fontSize=20, lineHeight=26, textAlign="center", marginBottom=8)),
              text("If this app is helping your preparation, a quick rating on Google Play helps other students find it. It only takes a moment.",
                   t("body", "$neutral.textSecondary", fontSize=15, lineHeight=22, textAlign="center", marginBottom=20)),
              touch({"minHeight": 48, "borderRadius": "$radius.pill", "paddingHorizontal": 20, "backgroundColor": "$brand.p", "borderColor": "$brand.p",
                     "borderWidth": 1, **CENTER, "alignSelf": "stretch"},
                    text("Rate now", ["$type.button", {"color": "#FFFFFF"}]),
                    onPress=[{"type": "set", "key": "rating", "value": False}, {"type": "native", "name": "rateApp"}], role="button", label="Rate now", shadow="card"),
              touch({"marginTop": 16, "paddingVertical": 4, "paddingHorizontal": 8},
                    text("Skip for now", {"color": "$neutral.textSecondary", "fontSize": 12}),
                    onPress=[{"type": "set", "key": "rating", "value": False}, {"type": "native", "name": "skipRating"}], role="button", label="Skip for now",
                    hitSlop={"top": 12, "bottom": 12, "left": 12, "right": 12}),
              shadow="float", role="alert")),
    visible="{{state.rating}}", onClose=[{"type": "set", "key": "rating", "value": False}, {"type": "native", "name": "skipRating"}])

NOTES = {"source": "announcements", "screen": "result"}

# a test
close = {"type": "backTo", "screen": "RecentActivities"}
write("analysis",
      view({"flex": 1}, pending(),
           view({"flex": 1}, layout(close, nav("Review", attemptId="{{params.attemptId}}"), "{{r.title}}", [rank]), if_="{{r}}"),
           rating),
      data={"r": {"source": "api", "path": "/api/screens/result/data?attempt_id={{params.attemptId}}"}, "announcements": NOTES},
      back={"do": close}, state={"rating": False},
      onOpen={"type": "when", "test": "{{params.justSubmitted}}", "then": {"type": "native", "name": "askRating", "key": "rating"}})

# a paper or a daily set
leave = {"type": "when", "test": "{{params.kind == 'dpp'}}",
         "then": {"type": "backTo", "screen": "Dpp", "orElse": "Home"},
         "else": {"type": "when", "test": "{{r.paperSlug}}", "then": {"type": "backTo", "screen": "PyqList", "orElse": "Home"},
                  "else": {"type": "backTo", "screen": "Home"}}}
write("practiceResult",
      view({"flex": 1}, pending(),
           view({"flex": 1}, layout(leave, nav("PracticeReview", kind="{{params.kind}}", attemptId="{{params.attemptId}}"),
                                    "{{r.title}}{{r.date ? ' · ' + (r.date | day) : ''}}", [by_subject, set_complete]), if_="{{r}}")),
      data={"r": {"source": "api", "path": "/api/screens/practice-result/data?kind={{params.kind}}&attempt_id={{params.attemptId}}"},
            "announcements": NOTES},
      back={"if": "{{params.justSubmitted}}", "do": leave})
