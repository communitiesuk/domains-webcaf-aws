# Footer links

The footer is the same on every page, signed in or signed out. It always shows **Get help**, **Cookies**, and
**Privacy notice**.

The links and their order are listed once, in `FOOTER_LINKS` in `webcaf/webcaf/templatetags/layout_tags.py`.

## Accessibility statement

With `FOOTER_ACCESSIBILITY_STATEMENT_ENABLED` unset or `False`, `/public/accessibility/` serves the existing
statement and the footer link is hidden. Set it to `True` to serve the new statement at the same URL and show the
footer link. Keep the setting off in public deployments until [CS-930](https://mhclgdigital.atlassian.net/browse/CS-930)
publishes the approved statement. Enable the link before public beta.

## Privacy notice

`FOOTER_PRIVACY_NOTICE_ENABLED` selects the notice served at `/public/privacy/`; it does not change the footer link.
With the setting unset or `False`, the page serves the existing `privacy.html` template. Set it to `True` in a
review-only environment to verify the new `privacy_notice.html` template. The legacy URL `/public/data-usage-policy/`
redirects to `/public/privacy/`, so it shows the same notice as the footer and sitemap.

Keep the setting off in environments used by service users until [CS-932](https://mhclgdigital.atlassian.net/browse/CS-932)
publishes the approved wording through the normal release process.

## Get help page

**Get help** opens `/public/help/`. Its text is in `webcaf/webcaf/templates/help.html`.

Three addresses on the page are settings, each read from an environment variable of the same name, so they can be
changed per environment without a code change:

| Setting | Used for | Default |
|---|---|---|
| `GET_HELP_GUIDANCE_URL` | Read the CAF for local government guidance | the guidance page on security.gov.uk |
| `GET_HELP_WEBINARS_URL` | Watch previous webinars on the Local Digital website | `https://www.localdigital.gov.uk/` (placeholder) |
| `GET_HELP_FEEDBACK_URL` | Give feedback button | `#` (placeholder until the feedback form exists) |

The Back link goes to the page the person came from when that page is on WebCAF. Otherwise it goes to the dashboard
(signed in) or the start page (signed out).
