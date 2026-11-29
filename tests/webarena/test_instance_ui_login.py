from unittest.mock import MagicMock

import playwright.sync_api
import pytest

from browsergym.webarena.instance import WebArenaInstance


def _make_instance():
    inst = WebArenaInstance.__new__(WebArenaInstance)
    inst.urls = {"gitlab": "http://gitlab.test"}
    inst.credentials = {"gitlab": {"username": "user", "password": "pass"}}
    return inst


def test_ui_login_closes_login_tab():
    page = MagicMock(spec=playwright.sync_api.Page)
    login_page = page.context.new_page.return_value

    _make_instance().ui_login(site="gitlab", page=page)

    login_page.goto.assert_called_once_with("http://gitlab.test/users/sign_in")
    login_page.close.assert_called_once()
    page.close.assert_not_called()


def test_ui_login_closes_login_tab_when_login_fails():
    # callers like WebArenaVerifiedTask.setup() retry ui_login() on timeout,
    # so a failed attempt must not leave its login tab open in the agent's context
    page = MagicMock(spec=playwright.sync_api.Page)
    login_page = page.context.new_page.return_value
    login_page.get_by_label.return_value.fill.side_effect = playwright.sync_api.TimeoutError(
        "Timeout exceeded"
    )

    with pytest.raises(playwright.sync_api.TimeoutError):
        _make_instance().ui_login(site="gitlab", page=page)

    login_page.close.assert_called_once()
    page.close.assert_not_called()
