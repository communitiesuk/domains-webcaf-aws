import unicodedata

from django import forms
from django.core.exceptions import ValidationError

from webcaf.webcaf.models import Feedback

EMAIL_FORMAT_ERROR = "Enter an email address in the correct format, like name@example.com"


class FeedbackForm(forms.Form):
    """The public Give feedback form: the feedback text and an optional reply address."""

    feedback = forms.CharField(
        label="Your feedback",
        widget=forms.Textarea,
        error_messages={"required": "Enter your feedback"},
    )
    email = forms.EmailField(
        label="Email address (optional)",
        required=False,
        max_length=254,
        error_messages={"invalid": EMAIL_FORMAT_ERROR, "max_length": EMAIL_FORMAT_ERROR},
    )

    # Hidden from people; automated senders fill in every field they find.
    contact_reference = forms.CharField(required=False)

    def clean_feedback(self) -> str:
        text = self.cleaned_data["feedback"]
        # Browsers submit a line break as two characters; the character count
        # on the page counts it as one, so count it as one here as well.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # Drop control characters that cannot be shown, keeping line breaks and tabs.
        text = "".join(char for char in text if char in "\n\t" or unicodedata.category(char) != "Cc").strip()
        if not text:
            raise ValidationError(self.fields["feedback"].error_messages["required"], code="required")
        if len(text) > Feedback.MAX_LENGTH:
            raise ValidationError(f"Feedback must be {Feedback.MAX_LENGTH} characters or less", code="max_length")
        return text
