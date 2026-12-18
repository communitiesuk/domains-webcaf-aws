import re

from behave import given, step, then, when
from django.conf import settings
from playwright.sync_api import expect

from features.util import run_async_orm

WARNING = "#session-timeout-warning"


def session_key(context):
    cookies = context.page.context.cookies(context.config.userdata["base_url"])
    return next(cookie["value"] for cookie in cookies if cookie["name"] == settings.SESSION_COOKIE_NAME)


def tabs(context):
    return [context.page, *getattr(context, "other_tabs", [])]


def move_last_activity_back(context, seconds):
    """Make the session as old as if nothing had happened for this long."""
    from webcaf.session import LAST_ACTIVITY_SESSION_KEY
    from webcaf.session_store import SessionStore

    key = session_key(context)
    context.previous_session_key = key

    def move():
        import time

        session = SessionStore(session_key=key)
        assert LAST_ACTIVITY_SESSION_KEY in session, "The session has no recorded activity"
        data = dict(session.items())
        data[LAST_ACTIVITY_SESSION_KEY] = time.time() - seconds
        # Written straight to the cache: a save through the session store keeps the later
        # activity time, so it cannot make a session older.
        session._cache.set(session.cache_key, data, session.get_expiry_age())

    run_async_orm(move)


def seconds_left(context):
    from webcaf.session import LAST_ACTIVITY_SESSION_KEY
    from webcaf.session_store import SessionStore

    key = session_key(context)

    def read():
        import time

        return settings.USER_IDLE_TIMEOUT - (time.time() - SessionStore(session_key=key)[LAST_ACTIVITY_SESSION_KEY])

    return run_async_orm(read)


@given("my account page has loaded with the inactivity warning ready")
def my_account_has_loaded(context):
    expect(context.page.locator("h1").filter(has_text="My GovAssure lead account")).to_be_visible()
    expect(context.page.locator(WARNING)).to_be_attached()
    expect(context.page.locator(WARNING)).not_to_be_visible()


@when("the session has been inactive for {minutes:d} minutes and {seconds:d} seconds without the page noticing")
def session_inactive_unnoticed(context, minutes, seconds):
    move_last_activity_back(context, minutes * 60 + seconds)


@when("the session has been inactive for {minutes:d} minutes and {seconds:d} seconds")
def session_inactive(context, minutes, seconds):
    move_last_activity_back(context, minutes * 60 + seconds)
    # Coming back online makes every open page ask the server for the time left.
    browser_context = context.page.context
    with context.page.expect_response(re.compile(r"/session/status/$")):
        browser_context.set_offline(True)
        browser_context.set_offline(False)


@then("the inactivity warning is not shown")
def warning_not_shown(context):
    expect(context.page.locator(WARNING)).not_to_be_visible()


@then("the inactivity warning is shown with a countdown of less than 2 minutes")
def warning_shown(context):
    warning = context.page.locator(WARNING)
    expect(warning).to_be_visible()
    expect(warning.get_by_role("heading", name="You are about to be signed out")).to_be_visible()
    text = warning.locator("[data-countdown]").inner_text()
    match = re.fullmatch(r"(\d+) (second|seconds|minute|minutes)", text)
    assert match, f"Unexpected countdown text: {text!r}"
    left = int(match.group(1)) * (60 if match.group(2).startswith("minute") else 1)
    assert 0 <= left <= settings.USER_IDLE_WARNING, f"Countdown shows {text!r}"


@then("the countdown matches the time the server has left")
def countdown_matches_server(context):
    # The page shows whole minutes above one minute, so compare the exact seconds it counts down from.
    shown = int(context.page.locator(WARNING).locator("[data-countdown]").get_attribute("data-seconds-left"))
    server = seconds_left(context)
    assert abs(shown - server) <= 3, f"The countdown shows {shown} seconds; the server has {server:.0f} left"


@step("I press Tab on the inactivity warning")
def press_tab_on_warning(context):
    expect(context.page.locator(WARNING)).to_be_visible()
    context.page.keyboard.press("Tab")


@then("the Sign out button on the warning has keyboard focus")
def sign_out_has_focus(context):
    expect(context.page.locator(WARNING).get_by_role("button", name="Sign out")).to_be_focused()


@then("the inactivity warning is still shown")
def warning_still_shown(context):
    # Give a renewal that should not happen time to arrive and close the warning.
    context.page.wait_for_timeout(2000)
    expect(context.page.locator(WARNING)).to_be_visible()


@then("the Stay signed in button has keyboard focus")
def stay_signed_in_has_focus(context):
    expect(context.page.locator(WARNING).get_by_role("button", name="Stay signed in")).to_be_focused()


@step("I select Stay signed in on the inactivity warning")
def select_stay_signed_in(context):
    context.page.locator(WARNING).get_by_role("button", name="Stay signed in").click()


@step("I select Sign out on the inactivity warning")
def select_sign_out(context):
    context.page.locator(WARNING).get_by_role("button", name="Sign out").click()


@then("I see the manual sign-out page")
def manual_sign_out_page(context):
    expect(context.page.get_by_role("heading", name="You have signed out")).to_be_visible(timeout=30000)
    expect(context.page.locator(WARNING)).to_have_count(0)


@step("I click on the page")
def click_on_the_page(context):
    context.page.locator("h1").first.click()


@then("the session has its full inactivity period again")
def session_is_renewed(context):
    # Activity is reported at most once per interval, so allow one interval for it to arrive.
    interval = max(1, min(60, settings.USER_IDLE_WARNING // 4))
    deadline_ms = (interval + 10) * 1000
    waited = 0
    while waited <= deadline_ms:
        left = seconds_left(context)
        if left > settings.USER_IDLE_TIMEOUT - 30:
            return
        context.page.wait_for_timeout(1000)
        waited += 1000
    raise AssertionError(f"The session was not renewed: {left:.0f} seconds left")


def assert_signed_out_automatically(page, base_url):
    expect(page).to_have_url(re.compile(rf"{re.escape(base_url)}/session-expired/$"), timeout=30000)
    expect(page.get_by_role("heading", name="You have been signed out")).to_be_visible()
    expect(page.get_by_role("button", name="Sign in again")).to_be_visible()
    expect(page.locator(WARNING)).to_have_count(0)


@then("I am signed out automatically")
def signed_out_automatically(context):
    assert_signed_out_automatically(context.page, context.config.userdata["base_url"])


@then("both tabs are signed out automatically")
def both_tabs_signed_out(context):
    for page in tabs(context):
        assert_signed_out_automatically(page, context.config.userdata["base_url"])


@then("the previous session no longer exists")
def previous_session_is_gone(context):
    from webcaf.session_store import SessionStore

    key = context.previous_session_key
    assert not run_async_orm(lambda: SessionStore().exists(key)), "The expired session is still in the session store"


@step("I open my account page")
def open_my_account(context):
    context.page.goto(context.config.userdata["base_url"] + "/my-account/")


@given("WebCAF is also open in a second tab")
def open_second_tab(context):
    # A tab opened from the first page shares its session, as a second tab in one browser does.
    with context.page.expect_popup() as popup:
        context.page.evaluate("window.open('/my-account/')")
    second = popup.value
    context.other_tabs = [second]
    context.add_cleanup(second.close)
    second.wait_for_load_state()
    expect(second.locator(WARNING)).to_be_attached()


@then("the inactivity warning is shown in both tabs")
def warning_in_both_tabs(context):
    for page in tabs(context):
        expect(page.locator(WARNING)).to_be_visible()


@when("I select Stay signed in in the second tab")
def stay_signed_in_in_second_tab(context):
    context.other_tabs[0].locator(WARNING).get_by_role("button", name="Stay signed in").click()


@when("I select Sign out in the header of the second tab")
def sign_out_in_second_tab_header(context):
    context.previous_session_key = session_key(context)
    second = context.other_tabs[0]
    second.locator("nav").get_by_role("button", name="Sign out").click()
    expect(second.get_by_role("heading", name="You have signed out")).to_be_visible(timeout=30000)


@then("the first tab shows the manual sign-out page")
def first_tab_signed_out(context):
    manual_sign_out_page(context)


@then("the inactivity warning is closed in both tabs")
def warning_closed_in_both_tabs(context):
    for page in tabs(context):
        expect(page.locator(WARNING)).not_to_be_visible()
