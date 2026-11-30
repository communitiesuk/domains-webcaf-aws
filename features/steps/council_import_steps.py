from behave import given, then, when
from playwright.sync_api import expect

from features.util import run_async_orm


def import_snapshot():
    from django.contrib.auth.models import User

    from webcaf.webcaf.models import AllowedEmailDomain, Organisation, OrganisationEmailDomain, UserProfile

    models = (
        Organisation,
        Organisation.history.model,
        AllowedEmailDomain,
        AllowedEmailDomain.history.model,
        OrganisationEmailDomain,
        OrganisationEmailDomain.history.model,
        User,
        UserProfile,
        UserProfile.history.model,
    )
    return {model._meta.label_lower: list(model.objects.order_by(model._meta.pk.name).values()) for model in models}


@given("the council CSV feature fixtures are clear")
def clear_council_import_fixtures(context):
    def clear():
        from webcaf.webcaf.models import AllowedEmailDomain, Organisation

        Organisation.objects.filter(
            name__in=["CSV Test Council", "CSV Renamed Council", "CSV Test Combined Authority"]
        ).delete()
        AllowedEmailDomain.objects.filter(domain__in=["cs681-shared.gov.uk", "cs681-new.gov.uk"]).delete()

    run_async_orm(clear)


@given('the council CSV importer has only the permissions "{permissions}"')
def set_council_import_permissions(context, permissions):
    def configure():
        from django.contrib.auth.models import Permission, User

        codenames = {value.strip() for value in permissions.split(",")}
        granted = Permission.objects.filter(content_type__app_label="webcaf", codename__in=codenames)
        assert granted.count() == len(codenames)
        user = User.objects.get(username="admin2")
        user.is_superuser = False
        user.save(update_fields=["is_superuser"])
        user.groups.clear()
        user.user_permissions.set(granted)

    run_async_orm(configure)


@when("upload this council CSV:")
def upload_council_csv(context):
    context.csv_before_upload = run_async_orm(import_snapshot)
    context.page.goto(context.config.userdata["base_url"] + "/admin/webcaf/organisation/import-org-csv/")
    context.page.locator("#csv_file").set_input_files(
        {
            "name": "councils.csv",
            "mimeType": "text/csv",
            "buffer": context.text.encode("utf-8"),
        }
    )
    context.page.get_by_role("button", name="Validate and import").click()


@then('the council import reports "{summary}"')
def check_council_import_summary(context, summary):
    expect(context.page.locator(".module > p").filter(has_text=summary)).to_have_count(1)


@then('the council import shows error "{message}"')
def check_council_import_error(context, message):
    expect(context.page.locator(".errorlist")).to_contain_text(message)


@then("the council CSV upload changed no records")
def check_council_import_unchanged(context):
    assert run_async_orm(import_snapshot) == context.csv_before_upload


@then("the council CSV upload changed no users or profiles")
def check_council_import_users_unchanged(context):
    after = run_async_orm(import_snapshot)
    for model in ("auth.user", "webcaf.userprofile", "webcaf.historicaluserprofile"):
        assert after[model] == context.csv_before_upload[model]


@then("the council CSV records have the expected subtypes and shared domain")
def check_imported_councils(context):
    def check():
        from webcaf.webcaf.models import AllowedEmailDomain, Organisation, OrganisationEmailDomain

        councils = list(Organisation.objects.filter(gss_code__in=["E06000001", "E47000001"]).order_by("gss_code"))
        assert len(councils) == 2
        assert all(council.organisation_type == "council" for council in councils)
        assert [council.council_subtype for council in councils] == ["Unitary authority", "Combined authority"]
        assert AllowedEmailDomain.objects.filter(domain="cs681-shared.gov.uk").count() == 1
        assert (
            OrganisationEmailDomain.objects.filter(
                organisation__in=councils, domain__domain="cs681-shared.gov.uk"
            ).count()
            == 2
        )
        return {council.gss_code: council.pk for council in councils}

    context.csv_imported_ids = run_async_orm(check)
    expect(context.page.get_by_role("cell", name="Unitary authority", exact=True)).to_be_visible()
    expect(context.page.get_by_role("cell", name="Combined authority", exact=True)).to_be_visible()


@then("the council CSV rename preserves organisation IDs and domain links")
def check_imported_council_rename(context):
    def check():
        from webcaf.webcaf.models import Organisation, OrganisationEmailDomain

        councils = list(Organisation.objects.filter(gss_code__in=context.csv_imported_ids))
        assert {council.gss_code: council.pk for council in councils} == context.csv_imported_ids
        assert Organisation.objects.get(gss_code="E06000001").name == "CSV Renamed Council"
        assert (
            OrganisationEmailDomain.objects.filter(
                organisation__in=councils, domain__domain="cs681-shared.gov.uk"
            ).count()
            == 2
        )

    run_async_orm(check)
