"""Past papers, one paper, daily practice, ready to start."""
from lib import (bottom_bar, button, card, chip, el, empty, icon, loading, nav, shell, t, text, touch, view, write)


def chevron(color, dir="right"):
    return icon("chevron-down" if dir == "down" else "chevron-right", 18, color)


def states(name, loading_text, failed_title):
    return [loading(loading_text, if_="{{!%s && !status.%s.failed}}" % (name, name)),
            empty(failed_title, "Check your connection and try again.", action={"type": "reload", "source": name},
                  if_="{{!%s && status.%s.failed}}" % (name, name))]


# ---------- past papers, a block per year ----------
paper = touch(
    {"flexDirection": "row", "alignItems": "center", "gap": 8, "borderWidth": 1, "borderRadius": 16,
     "paddingHorizontal": 14, "paddingVertical": 12, "backgroundColor": "$neutral.surface", "borderColor": "$neutral.border"},
    view({"flex": 1},
         view({"flexDirection": "row", "alignItems": "center", "gap": 8},
              text("{{p.title}}", t("title", fontWeight="800", flexShrink=1), numberOfLines=2),
              chip("In progress", "$status.warning.bg", "$status.warning.ink", if_="{{p.has_in_progress}}")),
         text("{{p.exam_date ? (p.exam_date | date) + ' · ' : ''}}{{p.total_questions}} Qs · "
              "{{p.scored_questions != null && p.scored_questions < p.total_questions ? (p.total_questions - p.scored_questions) + ' not counted' : (p.max_score | score) + ' marks'}}",
              t("caption", "$neutral.textSecondary", marginTop=3),
              text(" · {{p.best_score != null ? 'Best ' + (p.best_score | score) + ' / ' + (p.max_score | score) : 'Attempted ' + p.attempt_count + 'x'}}",
                   {"color": "$status.success.ink", "fontWeight": "800"}, if_="{{p.attempt_count > 0}}"))),
    chevron("$neutral.textSecondary"),
    for_="{{year.items}}", as_="p", onPress=nav("PyqPaper", slug="{{p.slug}}"), activeOpacity=0.8,
    role="button", label="{{p.title}}")

year = view(
    {"borderWidth": 1, "borderRadius": 20, "marginBottom": 10, "overflow": "hidden",
     "backgroundColor": "$neutral.surface", "borderColor": "{{isOpen ? '$brand.pTint2' : '$neutral.border'}}"},
    touch([{"flexDirection": "row", "alignItems": "center", "gap": 10, "paddingHorizontal": 16, "minHeight": 52},
           {"borderBottomWidth": "{{isOpen ? env.hairline : 0}}", "borderBottomColor": "$neutral.border"}],
          text("{{year.key}}", t("title", flex=1, fontWeight="800")),
          view({"minWidth": 24, "height": 24, "borderRadius": 12, "alignItems": "center", "justifyContent": "center",
                "paddingHorizontal": 6, "backgroundColor": "$brand.pTint"},
               text("{{year.items.length}}", {"fontSize": 12, "fontWeight": "800", "color": "$brand.pInk"})),
          icon("{{isOpen ? 'chevron-down' : 'chevron-right'}}", 18, "$neutral.text"),
          onPress={"type": "set", "key": "open{{year.key}}", "value": "{{!isOpen}}"}, role="button",
          expanded="{{isOpen}}", label="{{year.key}}, {{year.items.length}} {{year.items.length == 1 ? 'paper' : 'papers'}}"),
    view({"padding": 10, "gap": 8}, paper, if_="{{isOpen}}"),
    for_="{{years}}", as_="year", vars={"isOpen": "{{state['open' + year.key] ?? yearIndex == 0}}"})

write("pyqList",
      shell("Previous Year Papers", "{{env.examLabel}}",
            *states("papers", "Loading papers...", "Couldn't load papers"),
            empty("No papers yet", "Papers will appear here soon.", if_="{{papers && !papers.length}}"),
            el("scroll", None, year, contentStyle={"paddingHorizontal": 16, "paddingBottom": 32}, if_="{{papers.length > 0}}"),
            banners=True),
      data={"papers": {"source": "api", "path": "/api/pyq/papers"}, "announcements": {"source": "announcements", "screen": "papers"}},
      derive={"years": {"from": "{{papers}}", "groupBy": "year", "order": "desc"}})


# ---------- one paper ----------
def row(label, value, first=False, **props):
    return view([{"flexDirection": "row", "justifyContent": "space-between", "alignItems": "center", "gap": 12,
                  "paddingVertical": 12, "borderTopWidth": "{{env.hairline}}", "borderTopColor": "$neutral.border"},
                 {"marginTop": 8} if first else {}],
                text(label, t("body", "$neutral.textSecondary")),
                text(value, t("title", flexShrink=1, textAlign="right")), **props)


INTRO = lambda sub: [text("Ready to start", t("h2")), text(sub, t("body", "$neutral.textSecondary", marginTop=4, marginBottom=12))]

start_paper = {
    "type": "api", "method": "post", "path": "/api/pyq/papers/{{params.slug}}/start", "busy": "starting",
    "then": nav("PracticeQuiz", kind="pyq", attemptId="{{result.attempt_id}}"),
    "catch": {"type": "when", "test": "{{error.status == 400 && error.detail ~ 'unfinished'}}",
              "then": {"type": "alert", "title": "Too Many Unfinished Tests",
                       "message": "You have 3 unfinished tests or papers. Complete or delete one in Recent Activities before starting a new one.",
                       "buttons": [{"text": "View Unfinished Tests", "action": nav("RecentActivities")}, {"text": "Cancel", "style": "cancel"}]},
              "else": {"type": "alert", "title": "Error", "message": "Couldn't start the paper. Please try again."}}}

details = card({},
    view({"alignSelf": "flex-start"}, chip("PAPER")),
    text("{{paper.title}}", {"fontSize": 22, "lineHeight": 28, "fontWeight": "800", "marginTop": 10, "color": "$neutral.text"}),
    row("Date", "{{paper.exam_date | date}}", first=True, if_="{{paper.exam_date}}"),
    view(None, row("Duration", "{{paper.duration_minutes}} minutes", first=True), if_="{{!paper.exam_date}}"),
    row("Duration", "{{paper.duration_minutes}} minutes", if_="{{paper.exam_date}}"),
    row("Questions", "{{paper.total_questions}}"),
    row("Not counted", "{{paper.scored_questions != null && paper.total_questions > paper.scored_questions ? paper.total_questions - paper.scored_questions : 0}}"),
    row("Marks", "{{first.marks != null ? '+' + first.marks + ' / ' + (first.negative_marks ? '-' + first.negative_marks : '0') + ', ' : ''}}max {{paper.max_score | score}}"))

attempts = card({"marginTop": 12},
    view({"alignSelf": "flex-start"}, chip("YOUR ATTEMPTS")),
    view([{"flexDirection": "row", "justifyContent": "space-between", "alignItems": "center", "gap": 12,
           "paddingVertical": 12, "borderTopWidth": "{{env.hairline}}", "borderTopColor": "$neutral.border"},
          {"marginTop": "{{aIndex == 0 ? 8 : 0}}"}],
         text("Attempt {{a.attempt_no}}{{a.submitted_at ? ' · ' + (a.submitted_at | dayMonth) : ''}}", t("body", flex=1),
              onPress=nav("PracticeResult", kind="pyq", attemptId="{{a.attempt_id}}")),
         text("{{a.score | score}} / {{a.max_score | score}}", ["$type.numeral", {"fontWeight": "800", "color": "$neutral.text"}]),
         for_="{{submitted}}", as_="a"),
    if_="{{submitted.length > 0}}")

write("pyqPaper",
      shell("Previous Year Papers", "{{env.examLabel}}",
            *states("paper", "Loading paper...", "Couldn't load this paper"),
            el("scroll", None, *INTRO("Check the details, then start an attempt."), details, attempts,
               contentStyle={"paddingHorizontal": 16, "paddingBottom": 24}, if_="{{paper}}"),
            view(None, bottom_bar(
                text("{{ongoing.answered_count}} of {{ongoing.total_questions}} answered{{ongoing.remaining_seconds ? '  ·  ' + (ongoing.remaining_seconds | remaining) : ''}}",
                     t("caption", "$neutral.textSecondary", marginBottom=8, textAlign="center"), if_="{{ongoing}}"),
                button("{{ongoing ? 'Resume attempt' : submitted.length ? 'Start new attempt' : 'Start attempt'}}",
                       start_paper, busy="starting")), if_="{{paper}}")),
      data={"paper": {"source": "api", "path": "/api/pyq/papers/{{params.slug}}"}},
      derive={"first": {"from": "{{paper.sections}}", "find": "{{true}}"},
              "ongoing": {"from": "{{paper.attempts}}", "find": "{{item.status == 'in_progress'}}"},
              "submitted": {"from": "{{paper.attempts}}", "filter": "{{item.status == 'submitted'}}"}})


# ---------- daily practice ----------
open_set = {"type": "when", "test": "{{s.status == 'submitted' && s.attempt_id}}",
            "then": nav("PracticeResult", kind="dpp", attemptId="{{s.attempt_id}}"),
            "else": {"type": "when", "test": "{{s.status == 'not_started'}}",
                     "then": nav("DppReady", subjectKey="{{s.subject_key}}"),
                     "else": {"type": "api", "method": "post", "path": "/api/dpp/sets/{{s.subject_key}}/start", "busy": "opening{{s.subject_key}}",
                              "then": nav("PracticeQuiz", kind="dpp", attemptId="{{result.attempt_id}}"),
                              "catch": [{"type": "alert", "title": "Error",
                                         "message": "{{error.status == 409 ? 'Today\\'s set is already submitted.' : 'Couldn\\'t start the set. Please try again.'}}"},
                                        {"type": "reload", "source": "today"}]}}}

STREAK_BG = "{{env.isDark ? '$streak.tintDark' : '$streak.tint'}}"
STREAK_INK = "{{env.isDark ? '$streak.inkDark' : '$streak.ink'}}"
one_set = card({"marginTop": 10},
    view({"flexDirection": "row", "alignItems": "center", "gap": 12},
         view({"flex": 1},
              text("{{s.subject_name ?? s.subject_key}}", {"fontSize": 16, "lineHeight": 22, "fontWeight": "800", "color": "$neutral.text"}, numberOfLines=2),
              view({"flexDirection": "row", "alignItems": "center", "gap": 8, "marginTop": 4, "flexWrap": "wrap"},
                   text("{{s.question_count}} questions · {{s.time_limit_minutes}} min", t("caption", "$neutral.textSecondary")),
                   view({"borderRadius": 999, "paddingHorizontal": 9, "paddingVertical": 3,
                         "backgroundColor": "{{s.status == 'submitted' ? '$status.success.bg' : s.status == 'in_progress' ? (env.isDark ? '$streak.tintDark' : '$streak.tint') : '$neutral.tintGray'}}"},
                        text("{{state['opening' + s.subject_key] ? 'Opening...' : label}}",
                             {"fontSize": 11, "fontWeight": "800",
                              "color": "{{s.status == 'submitted' ? '$status.success.ink' : s.status == 'in_progress' ? (env.isDark ? '$streak.inkDark' : '$streak.ink') : '$neutral.textSecondary'}}"})))),
         chevron("$neutral.textSecondary")),
    on_press=open_set, for_="{{today.sets}}", as_="s", label="{{s.subject_name}}. {{label}}",
    vars={"label": "{{s.status == 'submitted' ? 'Done ' + (s.correct_count | score) + ' / ' + s.question_count : s.status == 'in_progress' ? 'Resume · ' + (s.answered_count ?? 0) + ' of ' + s.question_count : 'Not started'}}"})

write("dpp",
      shell("Daily Practice", "{{today.date | day}}",
            *states("today", "Loading today's practice...", "Couldn't load today's practice"),
            empty("No practice today", "Come back tomorrow for a fresh set.", if_="{{today && !today.sets.length}}"),
            el("scroll", None,
               text("{{allDone ? 'All done for today' : 'Today\\'s practice'}}", t("h2")),
               text("{{allDone ? 'Come back after midnight for new sets.' : 'One attempt per set. New sets at midnight.'}}",
                    t("body", "$neutral.textSecondary", marginTop=4, marginBottom=6)),
               one_set, contentStyle={"paddingHorizontal": 16, "paddingBottom": 32}, if_="{{today.sets.length > 0}}"),
            banners=True),
      data={"today": {"source": "api", "path": "/api/dpp/today"}, "announcements": {"source": "announcements", "screen": "daily"}},
      derive={"allDone": {"from": "{{today.sets}}", "every": "{{item.status == 'submitted'}}"}})


# ---------- ready to start ----------
start_set = {"type": "api", "method": "post", "path": "/api/dpp/sets/{{params.subjectKey}}/start", "busy": "starting",
             "then": {"type": "replace", "screen": "PracticeQuiz", "params": {"kind": "dpp", "attemptId": "{{result.attempt_id}}"}},
             "catch": {"type": "alert", "title": "Error",
                       "message": "{{error.status == 409 ? 'Today\\'s set is already submitted.' : 'Couldn\\'t start the set. Please try again.'}}"}}

write("dppReady",
      shell("Daily Practice", "{{today.date | day}}",
            loading("Loading...", if_="{{!set}}"),
            view({"flex": 1, "paddingHorizontal": 16}, *INTRO("Check the details, then start."),
                 card({},
                      view({"alignSelf": "flex-start"}, chip("TODAY")),
                      text("{{set.subject_name ?? set.subject_key}}", {"fontSize": 22, "lineHeight": 28, "fontWeight": "800", "color": "$neutral.text", "marginTop": 10}),
                      row("Questions", "{{set.question_count}}", first=True),
                      row("Time", "{{set.time_limit_minutes}} minutes"),
                      row("Marks", "{{set.marking}}", if_="{{set.marking}}"),
                      row("Attempts", "Only 1")),
                 view({"marginTop": 12, "borderRadius": 14, "paddingHorizontal": 14, "paddingVertical": 10,
                       "backgroundColor": "{{env.isDark ? '$streak.tintDark' : '#FFF3CD'}}"},
                      text("You can attempt this set once. If you leave, resume it today before midnight.",
                           {"fontSize": 13, "lineHeight": 18, "fontWeight": "700", "color": "{{env.isDark ? '$streak.inkDark' : '#4A3500'}}"})),
                 if_="{{set}}"),
            view(None, bottom_bar(button("Start", start_set, busy="starting")), if_="{{set}}")),
      data={"today": {"source": "api", "path": "/api/dpp/today", "onError": {"type": "back"}}},
      derive={"set": {"from": "{{today.sets}}", "find": "{{item.subject_key == params.subjectKey}}"}})
