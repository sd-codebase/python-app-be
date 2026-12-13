from lib import el, icon, nav, text, touch, use as _use, view, write

def use(name, _if=None, _for=None, _as=None, **props):
    return _use(name, if_=_if, for_=_for, as_=_as, **props)
H1="$type.h1"; WHITE={"color":"#FFFFFF"}
SURFACE_PILL="{{env.isDark ? '$neutral.surface' : '#FFFFFF'}}"

def button(label, variant, onPress):
    name={"onHero":"buttonOnHero","secondary":"buttonSecondary","primary":"buttonPrimary"}[variant]
    return use(name, label=label, onPress=onPress)

# ---- hero
def circle(ic, size, color, **kw): return icon(ic,size,color,**kw)
hero=view({"backgroundColor":"$brand.p","borderBottomLeftRadius":34,"borderBottomRightRadius":34},
  view({"borderBottomLeftRadius":34,"borderBottomRightRadius":34,"overflow":"hidden"},
    el("gradient",None,from_="$brand.p",to="$brand.pDark",glow="$brand.s",statusBand=True),
    view({"paddingTop":"{{env.insetTop + 12}}","paddingHorizontal":20,"paddingBottom":20},
      view({"flexDirection":"row","alignItems":"center","gap":10,"minHeight":56},
        view({"flex":1,"minWidth":0},
          text("Hello, {{user.full_name}}!",[H1,WHITE],numberOfLines=1,**{"if":"{{user.full_name}}"}),
          text("Target: {{user.course_name}} {{user.exam_year}}",["$type.caption",{"color":"#FFFFFF","opacity":0.92,"marginTop":2}],**{"if":"{{user.full_name}}"}),
          text("{{env.appName}}",[H1,WHITE],**{"if":"{{!user.full_name}}"})),
        touch({"height":44,"borderRadius":22,"paddingHorizontal":14,"flexDirection":"row","alignItems":"center","gap":6,"backgroundColor":SURFACE_PILL},
          icon("FlameIcon",18,"$streak.flame"),
          text("{{home.streak.current}}",["$type.numeral",{"fontSize":15,"fontWeight":"800","color":"{{env.isDark ? '$streak.inkDark' : '$streak.ink'}}"}]),
          **{"if":"{{home.streak}}","shadow":"card","onPress":{"type":"set","key":"streakOpen","value":True},"activeOpacity":0.8,"role":"button","label":"{{home.streak.current}} day streak. Tap for details"}),
        touch({"width":44,"height":44,"borderRadius":22,"alignItems":"center","justifyContent":"center","backgroundColor":SURFACE_PILL},
          icon("SunIcon",22,"$brand.pInk",**{"if":"{{env.isDark}}"}),
          icon("DMoonIcon",20,"$brand.pInkOnWhite",**{"if":"{{!env.isDark}}"}),
          shadow="card",onPress={"type":"toggleTheme"},activeOpacity=0.8,label="Switch theme")),
      view({"marginTop":14},
        text("Continue",["$type.overline",WHITE,{"fontSize":11,"letterSpacing":0.9,"textTransform":"uppercase","marginBottom":4}]),
        text("{{unfinished}} unfinished test{{unfinished > 1 ? 's' : ''}}, tap to resume",["$type.display",WHITE]),
        text("{{fromPractice ? practice.title + ': ' + practice.answered + ' of ' + practice.total + ' answered' : draft.testName + ': ' + draft.answeredCount + ' of ' + draft.routeParams.totalQuestions + ' answered'}}",["$type.caption",WHITE,{"fontSize":13,"lineHeight":18,"marginTop":4,"opacity":0.95}],numberOfLines=1),
        button("Resume","onHero",onPress="{{unfinished > 1 ? toList : fromPractice ? toPractice : toDraft}}"),
        **{"if":"{{unfinished > 0}}"}))),
  shadow="raised", vars={
    "unfinished":"{{(drafts.count ?? 0) + (home.openPractice.count ?? 0)}}",
    "draft":"{{drafts.latest}}","practice":"{{home.openPractice.latest}}",
    "fromPractice":"{{home.openPractice.latest && (!drafts.latest || home.openPractice.latest.startedAt >= drafts.latest.savedAt)}}",
    "toList":nav("RecentActivities"),
    "toPractice":nav("PracticeQuiz",kind="{{practice.kind}}",attemptId="{{practice.attemptId}}"),
    "toDraft":{"type":"navigate","screen":"Quiz","params":"{{draft.routeParams}}"}})

# ---- content
def setup(kind): return nav("SetupYourTests",practiceType=kind)
banner=view({"backgroundColor":"$status.warning.bg","borderRadius":16,"borderLeftWidth":4,"borderLeftColor":"$status.warning.solid","paddingVertical":10,"paddingLeft":14,"paddingRight":8,"flexDirection":"row","alignItems":"center","gap":8},
  text("{{notice}}",{"flex":1,"color":"$status.warning.ink","fontSize":13,"lineHeight":18,"fontWeight":"600"}),
  touch({"minHeight":36,"justifyContent":"center","paddingHorizontal":6},
    text("Dismiss",{"color":"$status.warning.ink","fontSize":13,"fontWeight":"800","textDecorationLine":"underline"}),
    **{"if":"{{noticeIndex == notices.length - 1}}","onPress":{"type":"native","name":"dismissNotices"},"hitSlop":{"top":10,"bottom":10,"left":8,"right":8},"role":"button"}),
  **{"for":"{{notices}}","as":"notice"})
content=el("scroll",{"flex":1},*[
  view({"marginTop":8,"marginBottom":8,"gap":6},banner,**{"if":"{{notices.length > 0}}"}),
  view({"marginBottom":12},
    use("sectionHeader",title="Practice zone"),
    use("practiceRow",icon="DCalendarCheckIcon",title="Daily Practice",
        subtitle="{{home.daily ? 'TODAY: ' + home.daily.count + (home.daily.count == 1 ? ' SUBJECT, ' : ' SUBJECTS, ') + home.daily.questions + ' QUESTIONS EACH' : 'NEW EVERY DAY'}}",
        chip="{{home.daily ? home.daily.done + ' OF ' + home.daily.count + ' DONE' : null}}",action=nav("Dpp")),
    use("practiceRow",icon="DFileTextIcon",title="Previous Year Papers",
        subtitle="{{home.papers ? home.papers.count + ' REAL PAPERS, ' + home.papers.from + ' TO ' + home.papers.to : 'REAL PAPERS'}}",action=nav("PyqList")),
    use("practiceRow",icon="DLayersIcon",title="Full Mock Test",subtitle="REAL EXAM FEEL",action=setup("Full Mock")),
    use("practiceRow",icon="DBookIcon",title="Subject Test",subtitle="FULL SUBJECT",action=setup("Subject-wise")),
    use("practiceRow",icon="DListIcon",title="Chapter Test",subtitle="UNIT MASTERY",action=setup("Chapter-wise")),
    anchor="practice"),
  view({"marginBottom":8},
    use("sectionHeader",title="Recent Activities",actionLabel="See All",action=nav("RecentActivities")),
    view({"paddingVertical":20,"alignItems":"center"}, el("spinner",None,color="$brand.p",size="small"), **{"if":"{{status.home.loading}}"}),
    view({"paddingVertical":20,"alignItems":"center"},
      text("{{status.home.failed ? 'Couldn\\'t load recent activities. Check your connection.' : 'No recent activities yet'}}",{"fontSize":14,"textAlign":"center","color":"$neutral.textSecondary"}),
      view({"marginTop":8}, button("Try again","secondary",onPress={"type":"reload","source":"home"}), **{"if":"{{status.home.failed}}"}),
      **{"if":"{{!status.home.loading && (status.home.failed || !home.recent.length)}}"}),
    use("activityCard",_if="{{!status.home.loading && !status.home.failed}}",_for="{{home.recent}}",_as="card"))
], contentStyle={"paddingHorizontal":20,"paddingTop":8,"paddingBottom":24}, ref="content")

# ---- streak sheet
day=view({"alignItems":"center","gap":4},
  text("{{d.letter}}",{"fontSize":11,"fontWeight":"700","color":"$neutral.textSecondary"}),
  view({"width":34,"height":34,"borderRadius":17,"alignItems":"center","justifyContent":"center",
        "backgroundColor":"{{d.state == 'done' ? '$streak.flame' : d.state == 'today' ? '$neutral.surface' : 'transparent'}}",
        "borderWidth":"{{d.state == 'today' ? 2 : 0}}","borderColor":"$streak.flame"},
    el("ring",{"position":"absolute"},size=34,color="{{env.isDark ? '#5C6673' : '$streak.dashed'}}",width=1.8,dash="0.01 3.92",**{"if":"{{d.state != 'today' && d.state != 'done'}}"}),
    text("{{d.state == 'done' ? '✓' : d.letter}}",{"fontSize":12,"fontWeight":"800","color":"{{d.state == 'done' ? '#FFFFFF' : d.state == 'today' ? (env.isDark ? '$streak.inkDark' : '$streak.ink') : '$neutral.textSecondary'}}"})),
  **{"for":"{{home.streak.week}}","as":"d"})
sheet=el("sheet",None,*[
  view(None,
    view({"flexDirection":"row","alignItems":"center","gap":12},
      view({"width":52,"height":52,"borderRadius":26,"backgroundColor":"{{env.isDark ? '$streak.tintDark' : '$streak.tint'}}","alignItems":"center","justifyContent":"center"}, icon("FlameIcon",30,"$streak.flame")),
      view(None,
        text("{{home.streak.current}} day streak",{"fontSize":24,"lineHeight":28,"fontWeight":"800","color":"$neutral.text"}),
        text("Best: {{home.streak.best}} {{home.streak.best == 1 ? 'day' : 'days'}}",{"fontSize":13,"fontWeight":"600","color":"$neutral.textSecondary"}))),
    view({"flexDirection":"row","justifyContent":"space-between","marginTop":18,"marginBottom":6}, day),
    text("{{home.streak.submitted_today ? 'Today\\'s streak is safe. Come back tomorrow to keep it going.' : 'Submit any one Daily Practice set today to keep your streak alive.'}}",{"fontSize":14,"lineHeight":20,"fontWeight":"600","color":"$neutral.text","marginTop":12}),
    text("A set you start but do not submit does not count.",{"fontSize":12,"lineHeight":16,"fontWeight":"600","color":"$neutral.textSecondary","marginTop":6}),
    view({"marginTop":18,"marginBottom":6},
      button("{{home.daily.resumeSubject != null ? 'Resume ' + home.daily.resumeSubject : home.daily && home.daily.done == home.daily.count ? 'Open daily practice' : 'Do today\\'s practice'}}","primary",
             onPress=[{"type":"set","key":"streakOpen","value":False},nav("Dpp")])),
    **{"if":"{{home.streak}}"})], visible="{{state.streakOpen && home.streak}}", onClose={"type":"set","key":"streakOpen","value":False})

# ---- tab bar
def tab(label, ic, active, action):
    fg="#FFFFFF" if active else "$neutral.textSecondary"
    kw={"onPress":action} if action else {}
    return touch({"flex":1,"height":52,"borderRadius":22,"alignItems":"center","justifyContent":"center","gap":2,"backgroundColor":"$brand.p" if active else "transparent"},
      icon(ic,22,fg), text(label,{"fontSize":11,"fontWeight":"700","color":fg}), activeOpacity=0.8, role="tab", selected=active, **kw)
tabbar=view({"position":"absolute","left":16,"right":16,"bottom":"{{env.tabBarBottom}}"},
  view({"height":68,"borderRadius":28,"backgroundColor":"$neutral.surface","borderWidth":1,"borderColor":"$neutral.border","flexDirection":"row","alignItems":"center","paddingHorizontal":8,"gap":4},
    tab("Home","DHomeIcon",True,None),
    tab("Practice","DPencilIcon",False,{"type":"scrollTo","ref":"content","anchor":"practice","offset":-8}),
    tab("Activities","DPulseIcon",False,nav("RecentActivities")),
    tab("Profile","DUserIcon",False,nav("Profile")),
    shadow="float", role="tablist"),
  pointerEvents="box-none")

write("home",
 view({"flex":1,"backgroundColor":"$neutral.bg"},
   el("statusbar",None,barStyle="light-content"), hero, content, sheet, el("ad",None,position="bottom"),
   view({"height":"{{env.barSpace}}"}), tabbar),
 data={"home":{"source":"api","path":"/api/screens/home/data","refresh":"focus"},
       "user":{"source":"user"},"drafts":{"source":"drafts","refresh":"focus"},"notices":{"source":"notices"}},
 state={"streakOpen":False},
 onEnter=[{"type":"native","name":"prefetch"}])
