# Footer links

The footer is the same on every page, signed in or signed out. It always shows **Get help** and **Cookies**.

Two more links are behind feature flags, because the content of their pages has to be approved first:

| Link | Setting | Default |
|---|---|---|
| Accessibility statement | `FOOTER_ACCESSIBILITY_STATEMENT_ENABLED` | off |
| Privacy notice | `FOOTER_PRIVACY_NOTICE_ENABLED` | off |

Each setting is read from an environment variable of the same name. Set it to `True` to show the link; leave it unset,
or set it to `False`, to hide it. The two are independent, so each link can be switched on as soon as its page is ready.

**Both links must be switched on before public beta.**

With the accessibility statement flag off, `/public/accessibility/` serves the existing statement and the footer link
is hidden. With it on, the same URL serves the new statement and the footer link is visible. Keep the flag off in
public deployments until [CS-930](https://mhclgdigital.atlassian.net/browse/CS-930) publishes the approved statement.

The privacy notice flag only controls its footer link. The privacy notice stays available at `/public/privacy/`.

The links and their order are listed once, in `FOOTER_LINKS` in `webcaf/webcaf/templatetags/layout_tags.py`.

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
