"""The apps served by this backend, and every spelling clients use for them."""

APPS = {
    # app_id (also the old Mongo database name): display name, client spellings, old host label
    "jee-mains": ("JEE Main", ["jeemains", "jeemain"], "jeemain"),
    "neet": ("NEET", ["neet"], "neet"),
    "jee-advanced": ("JEE Advanced", ["jeeadvanced"], "jeeadvanced"),
    "mht-cet-pcm": ("MHT-CET Engineering", ["mhtcetpcm"], "mhtcetpcm"),
    "mht-cet-pcb": ("MHT-CET Medical", ["mhtcetpcb"], "mhtcetpcb"),
    "mpsc-gs": ("MPSC", ["mpscgs"], "mpscgs"),
    "police-bharti": ("Police Bharti", ["policebharti"], "policebharti"),
}

_ALIASES = {alias: app_id for app_id, (_, aliases, _) in APPS.items() for alias in [app_id, *aliases]}


def resolve_key(key):
    return _ALIASES.get((key or "").strip().lower())


def resolve_host(host):
    """neet.entrancemocktest.in -> neet; unknown hosts (api2, localhost) resolve to nothing."""
    label = (host or "").split(":")[0].split(".")[0].lower()
    for app_id, (_, _, old_label) in APPS.items():
        if label == old_label:
            return app_id
    return None
