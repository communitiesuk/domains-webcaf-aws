# Frontend sign-in and Django Admin sign-in

WebCAF has two kinds of sign-in. Council users sign in to the frontend through an
identity provider. Staff sign in to Django Admin through an administration sign-in.
A session made by one does not count for the other: a Django Admin session cannot
open protected frontend pages, even when the account is a superuser or has a valid
organisation profile and role.

This page records how the two were mixed up before CS-510, and how they are kept
apart now.

## How sessions are made

Both kinds of sign-in end with Django's `login()`, which stores the user and the
authentication backend that accepted them in the session. The backend is stored under
the session key `_auth_user_backend` (`django.contrib.auth.BACKEND_SESSION_KEY`).
Django Admin and the frontend share one session cookie and one session store
(`SESSION_ENGINE` is the cache backend).

| Sign-in | Where | Backend recorded in the session |
| --- | --- | --- |
| GDS Internal Access (`SSO_MODE=internal-access`, the default) | `/oidc/authenticate/`, returning to `/oidc/callback/` | `webcaf.auth.OIDCBackend` |
| GOV.UK One Login (`SSO_MODE=one-login`) | `/one-login/login/`, returning to `/one-login/callback/` | `webcaf.auth.OneLoginBackend` |
| DEX and generic OIDC (`dex`, `local`, `localhost`, `external`) | `/oidc/authenticate/` | `webcaf.auth.OIDCBackend` |
| Django Admin password sign-in | `/admin/login/` | `django.contrib.auth.backends.ModelBackend` |
| Microsoft Entra ID for Django Admin (CS-566, not merged when this was written) | `/admin/login/`, returning to `/admin/entra/callback/` | `webcaf.entra_admin.EntraAdminBackend` |

Two rules already kept the account types apart at sign-in:

- The provider backends only match accounts with `is_staff=False`
  (`OIDCBackend.filter_users_by_claims`, `OneLoginBackend.get_or_create_user`). A staff
  account cannot sign in through an identity provider.
- Django Admin refuses accounts that are not staff.

## What happened before CS-510

`LoginRequiredMiddleware` (`webcaf/auth.py`) protects every route that is not on its
exempt list. Before CS-510 it only asked whether the request had an authenticated
user. It did not look at which backend had made the session. Because
`ModelBackend` is an allowed backend in every `SSO_MODE`, a person who signed in at
`/admin/login/` was treated as signed in to the frontend as well.

After the middleware, each view applies its own organisation, profile and role
checks. Those checks look up `UserProfile` rows for the signed-in user. They do not
depend on how the user signed in. So the result depended only on whether the staff
account had a `UserProfile`:

- **A staff account with a profile was let in.** This applied to any staff account,
  not only superusers.
- **A superuser could give themself a profile** in Django Admin (one form: user,
  organisation, role) and was then let in.
- **A staff account with no profile** got the normal 403 no-profile page on most
  routes.
- **Non-staff accounts were not affected**, because Django Admin is the only password
  sign-in and it refuses them.

The additional email one-time password did not help. It is switched off in Internal
Access, One Login, DEX and local modes. In `external` mode it is on outside dev and
test, but staff skip it unless the "admin verification" setting is on.

### Which routes accepted an Admin-only session

Every protected route accepted the session at the middleware. The table shows what
the views then returned, for a `GET` with a session made at `/admin/login/`.

| Route | Staff account with a GovAssure lead profile | Superuser with no profile |
| --- | --- | --- |
| `/my-account/`, `/my-account/view-draft-assessments/` | 200 | 403 |
| `/view-profiles/`, `/create-new-profile/`, `/create-or-skip-new-profile/` | 200 | 403 |
| `/create-draft-assessment/` and its `profile`, `system` and `review-type` steps | 200 | 403 |
| `/view-submitted-assessments/`, `/show-submission-confirmation/`, `/objective-confirmation/` | 200 | 403 |
| `/export-assessment-template/`, `/review-list/`, `/tip/list/` | 200 | 403 |
| `/view-organisations/`, `/change-organisation/` | 200 | 200 |
| `/view-systems/`, `/create-new-system/`, `/create-or-skip-new-system/` | 403 (role rule) | 403 |
| `/caf32/...` and `/caf40/...` assessment pages | 500, no assessment was selected | 500, no assessment was selected |

The assessment pages were requested without first choosing an assessment. A provider
session in that state is redirected to the draft assessments page; the staff session
got a server error instead. They were not requested with an assessment selected.

How this was measured: with the Django test client in One Login mode, on the CS-510
code with the new check switched off, on 12 December 2026. Only routes without an id
in the address were requested, and only with `GET`. Routes that take an id, and form
submissions, pass through the same middleware but were not requested one by one. The
same five frontend pages were also checked in a browser session against a local stack
on 9 December 2026. The behaviour was first seen in Sandbox on 9 October 2026; it has
not been re-measured there.

## What happens now

`LoginRequiredMiddleware` checks which backend made the session.

- A protected frontend route accepts a session only when it was made by an identity
  provider backend. The approved backends are listed in `APPROVED_FRONTEND_BACKENDS`
  in `webcaf/auth.py`: `webcaf.auth.OIDCBackend` and `webcaf.auth.OneLoginBackend`.
- Any other authenticated session is redirected to the configured frontend sign-in,
  `settings.LOGIN_URL`. That is `/oidc/authenticate/` in Internal Access mode and
  `/one-login/login/` in One Login mode.
- This applies whether or not the account has a profile. A superuser with no profile
  is now redirected to sign-in, where before they saw a 403.
- Organisation membership, the active-profile ownership check from CS-485
  (`webcaf/webcaf/utils/session.py`) and role rules are unchanged. They run after the
  middleware, for provider sessions.

Two places stay open to an administration session:

- **Django Admin** (`/admin`). The middleware passes these requests on and Django
  Admin applies its own staff and permission checks.
- **The email one-time password page** (`/verify-2fa-token/`). Where the "admin
  verification" setting is on, staff are sent to this page before they reach Django
  Admin, so it has to accept their session.

Routes on the middleware's exempt list, such as the start page, static files, the
sign-in and callback addresses, `/logout/` and `/session-expired/`, need no session
and are not affected.

Those pages are still served to an administration session, but they do not show it as
signed in. The header tags in `webcaf/webcaf/templatetags/layout_tags.py` treat only a
session made by an identity provider as signed in to the frontend. So on the start
page, the help pages, the sign-in error page and the 404 page, an administration
session sees the signed-out header: no menu, no Sign out button, and no name or
organisation. The 404 page offers it the start page, not the dashboard.

### What a member of staff sees

A member of staff who opens a frontend page while signed in to Django Admin is sent to
the frontend sign-in. Their Django Admin session is not ended by this; they can go
back to `/admin/` and carry on.

The provider backends only match non-staff accounts, so a staff account is never
signed in to the frontend. Someone who needs both uses two accounts: a staff account
for Django Admin, and a non-staff account, with a profile, for the frontend.

If the member of staff carries on from the redirect and signs in at the provider while
still signed in to Django Admin, what happens depends on the email the provider
returns:

- **A non-staff account has that email.** They are signed in to the frontend as that
  account. Django replaces the session, so the browser now holds the frontend
  account's session and not the Django Admin one.
- **It is the email of the staff account they are signed in to Django Admin with.**
  No account is made and they see the sign-in error page (`/authentication-error/`).
  Following the redirect from Django Admin does not give the staff account a second,
  frontend account (`is_administration_session_for` in `webcaf/auth.py`).
- **It is a separate email that no account has yet.** This is a first frontend
  sign-in, and it is treated as one: if the email domain is allowed, a non-staff
  account is made and they are signed in to the frontend as that account, which
  replaces the Django Admin session. If the domain is not allowed, no account is made
  and they see the sign-in error page.

A sign-in that ends on the error page leaves the Django Admin session as it was, in
both provider modes. They can go back to `/admin/` and carry on.

A first sign-in with no Django Admin session is unchanged by CS-510: the provider
backends still make a non-staff account for an allowed email domain that has none.
So a member of staff who signs out of Django Admin and then signs in to the frontend
with the same email gets a separate non-staff account with that email, as before
CS-510.

## Each provider

### GDS Internal Access

Internal Access is the configured frontend provider. Sessions it makes carry
`webcaf.auth.OIDCBackend` and are accepted. Automated tests cover the boundary in
Internal Access mode (`tests/test_admin_session_boundary.py`). The flow against the
real provider in deployed Sandbox or dev has not been verified with this change. See
[GDS Internal Access](INTERNAL_ACCESS.md) for the provider configuration.

### GOV.UK One Login

One Login support is retained. Sessions it makes carry `webcaf.auth.OneLoginBackend`
and are accepted. Automated tests cover the boundary in One Login mode, and the
One Login feature tests pass with the change. See
[GOV.UK One Login](GOV_UK_ONE_LOGIN.md).

Django offers a username and password to every authentication backend. The One Login
backend returns nothing when it is given credentials, so the Django Admin password
sign-in never acts on a One Login token left in the browser's session by an earlier
sign-in attempt.

### Microsoft Entra ID for Django Admin

CS-566 adds Entra ID as a sign-in for Django Admin. It was not merged when this page
was written, so this section describes the CS-566 branch and should be checked again
when that work merges.

Entra sessions carry `webcaf.entra_admin.EntraAdminBackend`. That backend is not in
`APPROVED_FRONTEND_BACKENDS`, so the frontend refuses an Entra session in the same way
as a password session. A unit test in `tests/test_auth_middleware.py` confirms that a
session from that backend is redirected. The CS-566 branch also has its own guard,
which treats an Entra session as signed out everywhere except Django Admin and the
session-expired page. The end-to-end regression test for Entra sessions belongs to
CS-566.

## Adding a sign-in method

The list of approved backends is an allow-list. A new backend is refused by the
frontend until it is added to `APPROVED_FRONTEND_BACKENDS`.

- For a new **frontend identity provider**, add its backend to
  `APPROVED_FRONTEND_BACKENDS`, and add its mode to the configurations in
  `tests/test_admin_session_boundary.py`.
- For a new **administration sign-in**, add nothing. Its sessions work in Django Admin
  and are refused by the frontend.

## Tests

- `tests/test_admin_session_boundary.py` signs in through the real `/admin/login/`
  form and through each provider backend, and checks the boundary from both sides.
  One test reads every route from the URL configuration and requests each protected
  one with seven HTTP methods from a Django Admin session. A new route that is meant
  to be open without a frontend sign-in has to be added to the lists in that test.
  Another checks that pages which need no sign-in show an administration session the
  signed-out header, and a provider session the signed-in one.
- `tests/test_auth_middleware.py` covers the middleware rule and its two exemptions.
- `tests/test_admin_session_provider_callback.py` runs the real One Login and
  Internal Access callback views with a Django Admin session, with only the calls to
  the provider replaced. It checks that the staff account's own email gets no second
  account, that a separate identity with an allowed email can complete its first
  sign-in, that a failed sign-in ends on the error page and keeps the Django Admin
  session, and that signing in as an existing frontend account still works.
