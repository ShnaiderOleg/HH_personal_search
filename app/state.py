class _State:
    poller = None
    telegram_reaction_poller = None
    resume_browser_manager = None


state = _State()


def get_poller():
    return state.poller


def get_resume_browser_manager():
    return state.resume_browser_manager
