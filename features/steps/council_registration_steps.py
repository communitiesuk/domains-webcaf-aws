from behave import given, then, when
from playwright.sync_api import expect

from features.util import run_async_orm


@given("the claimant's email domain is allowed")
def registration_domain(context):
    from webcaf.webcaf.models import AllowedEmailDomain

    context.claimant_domain, _ = run_async_orm(AllowedEmailDomain.objects.get_or_create, domain="cs962.example.gov.uk")


@when("the claimant opens registration with {count:d} matching council")
@when("the claimant opens registration with {count:d} matching councils")
def open_registration(context, count):
    from webcaf.webcaf.models import Organisation, OrganisationEmailDomain

    for name, code in [("Westborough Borough Council", "E06000002"), ("Eastborough Council", "E06000003")][:count]:
        council = run_async_orm(Organisation.objects.create, name=name, organisation_type="council", gss_code=code)
        context.add_cleanup(run_async_orm, council.delete)
        run_async_orm(OrganisationEmailDomain.objects.create, domain=context.claimant_domain, organisation=council)
    context.page.goto(context.config.userdata["base_url"] + "/register-your-council/")
    expect(context.page.get_by_role("link", name="Back", exact=True)).to_have_count(0)


@then("the council confirmation has no answer")
def unanswered_council(context):
    page = context.page
    expect(page.get_by_role("group", name="Is Westborough Borough Council your council?")).to_be_visible()
    expect(page.get_by_role("radio")).to_have_count(2)
    expect(page.locator("input[type=radio]:checked")).to_have_count(0)


@then("the council error summary has focus and links to the first answer")
def council_error_focus(context):
    page = context.page
    expect(page).to_have_title(
        "Error: Is this your council? – Assess and manage your council’s cyber resilience – GOV.UK"
    )
    summary = page.locator(".govuk-error-summary")
    expect(summary).to_be_focused()
    message = "Select 'Yes, this is my council' if Westborough Borough Council is your council"
    expect(summary.get_by_role("link", name=message)).to_be_visible()
    expect(page.locator("#council-error")).to_contain_text(message)
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page.get_by_role("radio", name="Yes, this is my council")).to_be_focused()


@then("the other councils question has no answer")
def unanswered_other_councils(context):
    page = context.page
    question = "Do you need access to any other councils?"
    expect(page).to_have_title(f"{question} – Assess and manage your council’s cyber resilience – GOV.UK")
    expect(page.get_by_role("heading", name=question, level=1)).to_be_visible()
    group = page.get_by_role("group", name=question)
    expect(group.get_by_role("radio", name="Yes")).not_to_be_checked()
    expect(group.get_by_role("radio", name="No")).not_to_be_checked()


@then("the other councils error summary has focus and links to the first answer")
def other_councils_error_focus(context):
    page = context.page
    expect(page).to_have_title(
        "Error: Do you need access to any other councils? – Assess and manage your council’s cyber resilience – GOV.UK"
    )
    summary = page.locator(".govuk-error-summary")
    expect(summary).to_be_focused()
    message = "Select yes if you need access to any other councils"
    expect(page.locator("#other-councils-error")).to_contain_text(message)
    page.keyboard.press("Tab")
    expect(summary.get_by_role("link", name=message)).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_role("radio", name="Yes", exact=True)).to_be_focused()


@when("the claimant revisits the other councils question")
def revisit_other_councils(context):
    context.page.goto(context.config.userdata["base_url"] + "/register-your-council/other-councils/")


@then('the saved other councils answer is "{answer}"')
def saved_other_councils(context, answer):
    expect(context.page.get_by_role("radio", name=answer, exact=True)).to_be_checked()


@when("the claimant selects Yes using the keyboard")
@when("the claimant confirms the council using the keyboard")
def keyboard_confirmation(context):
    context.page.keyboard.press("Space")
    context.page.keyboard.press("Tab")
    context.page.keyboard.press("Enter")


@then('the claimant reaches the "{step}" registration step')
def registration_destination(context, step):
    expect(context.page).to_have_url(context.config.userdata["base_url"] + f"/register-your-council/{step}/")
