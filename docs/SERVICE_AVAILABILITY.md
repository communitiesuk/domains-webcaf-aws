# Planned maintenance

WebCAF serves a maintenance page with HTTP 503 when `MAINTENANCE_MODE` is enabled.
Previously saved assessments remain in the database. Requests that reach the maintenance
page, including form submissions, stop before WebCAF processes them.

## AWS setup

Deploy the application with maintenance mode off first. Confirm the current ALB target
group and ECS container health-check settings with the infrastructure team. For a
Django liveness probe, use HTTP `GET /health/` with an expected status of 200. The path
includes a trailing slash and bypasses maintenance, sessions and database access. Move
any probe that uses the public landing page to `/health/` before enabling maintenance.
Keep any separate dependency checks in place.

Verify that targets stay healthy and that the public endpoint serves the application's
503 page without caching or replacing it. Infrastructure fallback when Django cannot
respond is covered by CS-854.

## Enable, update or end maintenance

Use the environment's ECS configuration process to set these values on the web container
and roll out the task definition with the **same application image**.

| Environment variable | Value |
| --- | --- |
| `MAINTENANCE_MODE` | `true` to enable maintenance. Defaults to `false`. |
| `MAINTENANCE_MESSAGE` | Optional plain text explaining the interruption. Leave it blank to show the return date and time directly after the heading. |
| `MAINTENANCE_RETURN_AT` | Expected return date and time with an explicit UTC offset, for example `2027-07-01T12:30:00+01:00`. WebCAF displays it in UK time. |

When enabled, Django validates the return time at startup. An invalid or
missing return time prevents the new task from starting. During a rolling update, tasks can
briefly serve different states. After rollout, verify the public page returns 503 with
the expected wording and time, and that `/health/` still returns 200.

To update the wording or time, change the values and roll out the task definition again.
To restore service, set `MAINTENANCE_MODE=false`, roll out the task definition and
verify the public landing page returns 200 and normal sign-in works. The expected
return time is informational. Maintenance stays enabled until an operator turns it off.

## Update outage page copy

Use the same configuration-only rollout to change the planned or unplanned page copy.
Unset variables use the default copy. Set copy as plain text.

| Environment variable | Controls |
| --- | --- |
| `OUTAGE_HEADING` | Main heading on both pages |
| `OUTAGE_PLANNED_RETURN_INTRO` | Wording before the configured return time |
| `OUTAGE_UNPLANNED_MESSAGE` | Main message on the unplanned page |
| `OUTAGE_PLANNED_SAVED_WORK` | Saved-work reassurance on the planned page |
| `OUTAGE_UNPLANNED_SAVED_WORK` | Saved-work reassurance on the unplanned page |
| `OUTAGE_PLANNED_CONTACT_INTRO` | Wording before the email address on the planned page |
| `OUTAGE_UNPLANNED_CONTACT_INTRO` | Wording before the email address on the unplanned page |
| `OUTAGE_CONTACT_EMAIL` | CAF email address shown as plain text on both pages |
