# Footer links

The footer is the same on every page, signed in or signed out. It always shows **Get help**, **Cookies**, and
**Privacy notice**.

The **Accessibility statement** link is hidden until its content is approved. Set the
`FOOTER_ACCESSIBILITY_STATEMENT_ENABLED` environment variable to `True` to show the link. Leave it unset or set it to
`False` to hide the link. The page itself stays at its address.

**The Accessibility statement link must be switched on before public beta.**

The links and their order are listed once, in `FOOTER_LINKS` in `webcaf/webcaf/templatetags/layout_tags.py`.
