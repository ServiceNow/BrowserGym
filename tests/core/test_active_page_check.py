from browsergym.core.env import BrowserEnv


class _FakePage:
    def __init__(self, closed: bool = False):
        self._closed = closed

    def is_closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True


class _FakeContext:
    def __init__(self, pages: list[_FakePage]):
        self.pages = pages

    def new_page(self) -> _FakePage:
        page = _FakePage(closed=False)
        self.pages.append(page)
        return page


def _make_env(pages: list[_FakePage], active_page: _FakePage, page_history: dict):
    env = BrowserEnv(task_entrypoint=lambda seed: None)
    env.context = _FakeContext(pages)
    env.page = active_page
    env.page_history = page_history
    return env


def test_active_page_check_uses_most_recent_open_page_from_history():
    page1 = _FakePage(closed=False)
    page2 = _FakePage(closed=True)
    env = _make_env(pages=[page1], active_page=page2, page_history={page1: None, page2: None})

    env._active_page_check()

    assert env.page is page1
    assert env.page_history == {page1: None}


def test_active_page_check_falls_back_to_open_page_when_history_exhausted():
    page1 = _FakePage(closed=True)
    page2 = _FakePage(closed=True)
    page3 = _FakePage(closed=False)
    env = _make_env(
        pages=[page3],
        active_page=page2,
        page_history={page1: None, page2: None},
    )

    env._active_page_check()

    assert env.page is page3
    assert env.page_history == {}


def test_active_page_check_recovers_from_single_closed_history_entry():
    page1 = _FakePage(closed=True)
    page2 = _FakePage(closed=False)
    env = _make_env(pages=[page2], active_page=page1, page_history={page1: None})

    env._active_page_check()

    assert env.page is page2
    assert env.page_history == {}


def test_active_page_check_handles_closed_active_page_not_in_history():
    stale_page = _FakePage(closed=True)
    active_page = _FakePage(closed=True)
    open_page = _FakePage(closed=False)
    env = _make_env(
        pages=[open_page],
        active_page=active_page,
        page_history={stale_page: None},
    )

    env._active_page_check()

    assert env.page is open_page
    assert env.page_history == {}


def test_active_page_check_opens_new_page_when_all_pages_closed():
    closed_page = _FakePage(closed=True)
    env = _make_env(pages=[], active_page=closed_page, page_history={closed_page: None})

    env._active_page_check()

    assert len(env.context.pages) == 1
    assert env.page is env.context.pages[0]
    assert not env.page.is_closed()
