from django import forms

from webcaf.webcaf.models import Organisation


class OrganisationAdminForm(forms.ModelForm):
    """Shared organisation validation for Admin and the council CSV import."""

    class Meta:
        model = Organisation
        fields = ["name", "gss_code", "organisation_type"]
