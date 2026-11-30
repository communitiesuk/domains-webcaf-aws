from django import forms
from django.db import connection

from webcaf.webcaf.models import Organisation
from webcaf.webcaf.utils.organisation_names import lock_organisation_names, normalise_organisation_name


class OrganisationAdminForm(forms.ModelForm):
    """Shared validation; Admin and CSV saves wrap validation/save in one transaction."""

    def clean_name(self):
        name = self.cleaned_data["name"]
        # Django Admin's POST transaction (or the import transaction) retains
        # this lock through save. Standalone form validation remains supported.
        if connection.in_atomic_block:
            lock_organisation_names([name])
        normalised_name = normalise_organisation_name(name)
        existing_names = Organisation.objects.exclude(pk=self.instance.pk).values_list("name", flat=True)
        if any(normalise_organisation_name(existing) == normalised_name for existing in existing_names):
            raise forms.ValidationError("An organisation with this name already exists (ignoring case and whitespace).")
        return name

    class Meta:
        model = Organisation
        fields = ["name", "gss_code", "organisation_type"]
