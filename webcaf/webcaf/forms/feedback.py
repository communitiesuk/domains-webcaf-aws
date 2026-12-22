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
        # Spaces at the ends are counted before they are removed (see clean_feedback).
        strip=False,
        error_messages={"required": "Enter your feedback"},
    )
    email = forms.EmailField(
        label="Email address (optional)",
        required=False,
        max_length=254,
        error_messages={"invalid": EMAIL_FORMAT_ERROR, "max_length": EMAIL_FORMAT_ERROR},
    )

    def full_clean(self):
        super().full_clean()
        # An address that is far too long fails the length and the format check, which
        # share one message. Show it once.
        errors = self._errors.get("email") if self._errors else None
        if errors:
            seen: set[str] = set()
            errors.data = [error for error in errors.data if not (error.message in seen or seen.add(error.message))]

    def clean_feedback(self) -> str:
        text = self.cleaned_data["feedback"]
        # Browsers submit a line break as two characters; the character count
        # on the page counts it as one, so count it as one here as well.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        # The limit applies to what the character count counted, which includes
        # spaces at the ends and characters that cannot be shown. The page counts
        # as JavaScript does, in UTF-16 units, so an emoji can count as two.
        length_on_the_page = len(text.encode("utf-16-le", "surrogatepass")) // 2
        # Drop control characters that cannot be shown, keeping line breaks and tabs.
        text = "".join(char for char in text if char in "\n\t" or unicodedata.category(char) != "Cc").strip()
        # Format characters such as a zero-width space cannot be seen either. They are kept
        # inside real text, where a joiner can be part of an emoji, but are not feedback alone.
        seen = "".join(char for char in text if unicodedata.category(char) != "Cf").strip()
        if not seen:
            raise ValidationError(self.fields["feedback"].error_messages["required"], code="required")
        if length_on_the_page > Feedback.MAX_LENGTH:
            raise ValidationError(f"Feedback must be {Feedback.MAX_LENGTH} characters or less", code="max_length")
        return text
