# Viewing feedback in Django Admin (CS-940)

Feedback is stored by the public Give feedback journey (CS-845). Authorised staff can
review it in Django Admin under **Webcaf → Feedback** (`/admin/webcaf/feedback/`).

## Granting access

An existing active Django Admin staff account needs the built-in Django model
permission **webcaf | feedback | Can view Feedback** (`webcaf.view_feedback`).
Grant only this permission, preferably through an approved support group in Django
Admin. Do not grant add, change or delete Feedback permissions. No new group or
individual access is provisioned automatically: confirm the authorised staff or group
with the service owner before assigning it. Django superusers can view feedback by
virtue of their existing permissions but cannot change records through the admin.
Frontend organisation roles do not grant admin feedback access.

## Reviewing submissions

The list shows the submission ID, date, notification outcome and recorded Notify
acceptance time (newest first). Select an ID to view the feedback, optional reply email,
submission date, outcome, attempt time, acceptance time and safe failure category.
Staff can select and copy the displayed text for approved support purposes. There is
no export, free-text search, create, edit, bulk action or delete functionality.

Filter by notification status or use the **Notified at → Empty** filter to locate any
submission without recorded Notify acceptance, including not attempted, failed and
unknown outcomes. Acceptance by Notify is not proof of delivery to the mailbox.
A missing acceptance timestamp does not prove that an email was never sent; check the
recorded outcome before taking operational action. This interface does not retry Notify.

## Privacy

The list leaves feedback text and contact addresses out of URLs and displays them only
on the detail page. Django Admin does not load the service analytics scripts. SQL logging
already excludes the feedback table. Sentry feedback-path scrubbing also covers admin
list/detail requests and strips sensitive event context and query strings. Django request
error logging on these routes retains only the status, not exception contents.
Gunicorn access logs retain the request method, path and protocol but omit query
strings and referrers across all routes, including local Docker Compose. This also
prevents a feedback URL's query string from being logged as a subsequent referrer.
Verify that upstream AWS access logging and deployed log handling meet the agreed
information governance requirements separately; the Gunicorn format does not control them.

Configure access using the existing Django Admin authentication arrangements and review
permissions as part of staff onboarding/offboarding. Handle copied information under the
agreed support and information governance processes. Retention and deletion are outside
this ticket.
