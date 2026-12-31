# Council registration foundations (CS-1002)

Use `webcaf.webcaf.utils.registration` with the current authenticated actor. The
journey must validate the selected council against the sign-in and council
selection rules before passing its ID to the service. Registration status pages
must use claimant ownership, independently of active council selection.

* `save_details` creates or updates a draft for a pending profile. It never
  overwrites an active profile. Migration 0049 initially marked all profiles active.
  Migration 0050 defaults new profiles to pending. Authorised provisioning through
  Django Admin and the existing user management form explicitly creates active
  profiles. A duplicate add leaves a pending profile unchanged and directs the administrator to support.
* `submitted_registration_statuses` returns one status per submitted registration
  across councils, excluding drafts. It uses the same ownership rules as
  `registration_for`, including rejections retained after profile removal.
* `registration_for` returns the current claimant's status for one council.
  The result omits internal comments and the reviewer. Do not pass raw
  registration objects to claimant templates.
* `submit_registration` takes the council lock before submission. It returns the
  registration ID and a flag that is true only on first submission. Use that flag to schedule
  E00 after transaction commit. A competing draft raises `JoinRequired`.
  Handle this outside the service transaction in CS-963 by creating an
  individual join request and routing to Screen 22 without E00. The separate
  access request workflow owns that write. The draft alone grants no access.
* `record_decision` requires active staff with webcaf.decide_orgregistration.
  A true flag identifies a new decision for E01 or E01b. Notification errors
  must not roll back registration or decision writes. Reliable delivery and
  retries are separate concerns.
* `complete_registration` currently requires staff with
  webcaf.change_orgregistration. No automatic trigger is configured.

| Current state | Allowed next state |
| --- | --- |
| In Progress | Waiting for MHCLG |
| Waiting for MHCLG | Approved or Not Approved |
| Approved | Completed |
| Not Approved or Completed | None |

Decisions and completion do not activate a profile. A separate access grant
must satisfy the agreed access rules. Active profiles are still subject to
organisation and role checks. Keep the registration flow separate from
OrgAccessRequest, which will represent an individual's request to join.

## Other councils (CS-966)

Screen 28 uses the server-side session. `CONFIRMED_COUNCIL` identifies the
primary council. `NEEDS_OTHER_COUNCILS` is absent until a valid answer, then
`True` or `False`. Screen 29 (CS-985) should store validated additional council
IDs in `ADDITIONAL_COUNCILS`, excluding the primary council. A No answer removes
only those extra selections. This step never creates or edits a profile, draft,
access request or role.

Link to `other-councils` without a query string for normal navigation. For
Change Other councils use `?change=first` from Screen 04 or `?change=join` from
Screen 05. Change requires an existing answer and the claimant's in-progress
draft for the confirmed council. Back returns to that originating review page;
otherwise it returns to confirmation.

On Continue, `review_destination` checks the updated selection: multiple
councils go to Screen 24, a live council registration (including one waiting
for approval) to Screen 05, and a first registration to Screen 04. If Yes
requires new selections, Screen 29 receives the same `change` parameter and
must complete selection before returning to review. The destination screens
are reserved for CS-963, CS-981, CS-985 and CS-986.

## Assumptions requiring confirmation

- One registration per profile. Multiple claimants can save drafts. Only one
  waiting, approved or completed registration per council is permitted.
  A rejection releases the council for another claimant, without permitting
  the rejected claimant to resubmit for that council. The claimant user ID
  survives profile removal, so the original user can still see their rejection.
  Deleting the user account clears the claimant reference. The restriction
  applies to the same user account, without storing a second email address.
- Profile deletion during review is protected to avoid an unreviewable
  registration. Otherwise Django clears only the profile reference. The council,
  timestamps, decision and comment remain. Deleting a reviewer clears their
  user reference. No automated retention policy is implemented.
- Confirm completion and activation triggers, reviewer permissions, retention
  and draft recovery. Job title is optional at the service boundary pending
  CS-877. No new registration pages, Django Admin actions or emails are wired.
- Keep profile details out of history copies. Use sensitive POST handling in
  future views and verify monitoring with the actual route and field names.

## Upgrading through 0051

Apply through 0051 before serving traffic. This migration backfills claimant IDs
from linked profiles. If a rejected registration has already lost its profile,
the migration stops. Reconcile ownership from verified records before retrying.
Do not infer the claimant from the organisation alone.

0051 keeps an active profile eligible if it has a recognised legacy role or a
UserProfileRole assignment. All other active profiles become pending. Review
any roleless profiles with the service owner before rollout. Pending profiles
remain pending even with an assignment. Reversing 0051 does not restore
eligibility or retain detached claimant IDs.

## Verification

Run the registration tests against PostgreSQL with migrations enabled.
Migration 0049 adds an immediate composite foreign key following 0046.
SQLite cannot validate that migration or the row locking behaviour.
Rolling back 0049 drops registration records and the added profile fields.
