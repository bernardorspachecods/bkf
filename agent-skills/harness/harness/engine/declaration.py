DECLARATION_NAMES = ("bkf.json", ".plan-run.json")


def declaration_name(exists):
    for name in DECLARATION_NAMES:
        if exists(name):
            return name
    return None
