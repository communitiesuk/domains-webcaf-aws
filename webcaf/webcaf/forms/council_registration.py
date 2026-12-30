from django import forms


class ConfirmCouncilForm(forms.Form):
    confirmation = forms.ChoiceField(
        choices=[("yes", "Yes, this is my council"), ("no", "No, this is not my council")],
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, council_name: str, **kwargs):
        super().__init__(*args, **kwargs)
        message = f"Select 'Yes, this is my council' if {council_name} is your council"
        self.fields["confirmation"].error_messages.update(required=message, invalid_choice=message)
