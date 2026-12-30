# GOV.UK Notify

WebCAF uses the supported
[`notifications-python-client`](https://docs.notifications.service.gov.uk/python.html) to send email notifications.
The shared integration is in `webcaf/webcaf/notification.py`.

## API key policy

Use a separate API key appropriate to each environment:

- Local development uses a Notify test key. Requests reach the real Notify API but no email is delivered.
- Sandbox uses a team and guest list key. Email is delivered only to recipients approved in the Notify service.
- Production uses a live key. A production key must not be available in local development or Sandbox.

API keys and template IDs must belong to the same Notify service. Do not commit API keys or pass them as image build
arguments. Store the Sandbox key as a GitHub Environment secret so it is masked and access-controlled in GitHub.

## Configuration

The following settings apply to the shared integration:

- `NOTIFY_API_KEY`: API credential. This is secret.
- `NOTIFY_TEST_TEMPLATE_ID`: personalisation-free template used by the test command.
- `NOTIFY_API_TIMEOUT_SECONDS`: request timeout in seconds. It must be greater than 0 and no more than 30. The default
  is 10 seconds.

The existing service journeys use these optional template settings:

- `NOTIFY_OTP_TEMPLATE_ID`
- `NOTIFY_CONFIRMATION_TEMPLATE_ID`
- `NOTIFY_ASSESSOR_EMAIL_TEMPLATE_ID`
- `NOTIFY_REVIEW_FINALISED_TEMPLATE_ID`
- `NOTIFY_TIP_APPROVED_TEMPLATE_ID`
- `NOTIFY_TIP_REJECTED_TEMPLATE_ID`
- `NOTIFY_TIP_SUBMITTED_TEMPLATE_ID`
- `NOTIFY_FEEDBACK_TEMPLATE_ID`: the email sent to the support mailbox when someone sends feedback. Feedback is
  saved whether or not this is set. The template receives `feedback`, `reply_email`, `submitter` and
  `submitted_at`.
- `FEEDBACK_NOTIFY_EMAIL`: the support mailbox that receives feedback. The default is `caf@localdigital.gov.uk`.
- `FEEDBACK_NOTIFY_RETRIES_ENABLED`: defaults to `false`. Controls scheduling of new failures and execution of
  the [feedback retry command](#scheduled-feedback-notifications). The first send is independent of this setting.

WebCAF commits the submission before calling Notify. Once stored, feedback is confirmed to the submitter even if
Notify fails or the outcome cannot be saved. `notification_status` records the latest outcome:

- `not_attempted`: new submissions use this when the template, mailbox or API key is missing. For historical
  records it can also mean that a send occurred but its outcome could not be saved.
- `accepted`: GOV.UK Notify accepted the email. `notified_at` holds the time.
- `failed`: a failure such as `rate_limit` or `validation` was recorded.
- `unresolved`: an attempt is in progress, was interrupted, or may have succeeded despite an error.

`notification_attempted_at` holds the latest attempt time. `notification_failure` holds a safe category only.
Acceptance is the end of automatic processing. WebCAF does not check subsequent email delivery.

Leaving a journey template ID blank disables that notification. The test command requires both `NOTIFY_API_KEY` and
`NOTIFY_TEST_TEMPLATE_ID`.

## Local setup

Copy `webcaf/.env.example` to `webcaf/.env` if the local environment has not already been created. Add a Notify test
API key and the personalisation-free test template ID to the ignored `webcaf/.env` file:

```dotenv
NOTIFY_API_KEY=<test-api-key>
NOTIFY_TEST_TEMPLATE_ID=<test-template-id>
```

Do not use a team or live key for local development. Check that `webcaf/.env` remains ignored before working with
credentials:

```shell
git check-ignore webcaf/.env
```

Send a test notification from the host environment:

```shell
uv run python manage.py send_test_notification developer@example.com
```

Alternatively, run it through Docker Compose:

```shell
docker compose run --rm --entrypoint python web manage.py send_test_notification developer@example.com
```

The command validates the email address and prints the Notify notification ID. It does not include the recipient in its
output. With a test API key, Notify accepts the request without delivering an email.

## Sandbox setup

Sandbox uses a team and guest list API key so test emails can be delivered to approved recipients.

1. Add each approved recipient to the team or guest list in the Sandbox Notify service.
2. Set the Sandbox GitHub Environment secret `NOTIFY_API_KEY` to the team API key.
3. Set the Sandbox GitHub Environment variable `NOTIFY_TEST_TEMPLATE_ID` to the Sandbox template ID.
4. Deploy a new ECS task so both values are injected into the application environment.

Run the command inside the deployed application container with an approved recipient:

```shell
python manage.py send_test_notification approved-recipient@example.gov.uk
```

The current Sandbox workflow passes the GitHub secret to the ECS task definition as an environment variable. GitHub
masks the value in workflow logs, but users who can read ECS task definitions may be able to view it. Restrict access
accordingly. Deploy a new task after rotating the GitHub secret. Migration to AWS Secrets Manager is planned separately.

This repository currently wires Notify into the Sandbox deployment workflow only. The application settings support
later environments, but their authoritative infrastructure or deployment configuration must inject separate Notify
keys and templates before notifications are enabled there. Never reuse the production key in another environment.

## Automated tests

Normal unit and command tests mock `NotificationsAPIClient` and make no network requests. Feature-test containers
explicitly clear all Notify configuration so a developer's local credentials cannot be inherited.

Opt-in tests confirm communication with the real Notify API using a test key. Add these values only to the ignored
`webcaf/.env` file. The feedback retry test is skipped unless `NOTIFY_INTEGRATION_FEEDBACK_TEMPLATE_ID` is set:

```dotenv
NOTIFY_INTEGRATION_API_KEY=<test-api-key>
NOTIFY_INTEGRATION_TEMPLATE_ID=<test-template-id>
NOTIFY_INTEGRATION_FEEDBACK_TEMPLATE_ID=<feedback-test-template-id>
```

Run the integration tests on the host with the simulator and PostgreSQL running:

```shell
RUN_GOVUK_NOTIFY_INTEGRATION_TESTS=true uv run pytest tests/test_notify_integration.py
```

Or run it in Docker Compose:

```shell
docker compose run --rm -e RUN_GOVUK_NOTIFY_INTEGRATION_TESTS=true \
  --entrypoint pytest web tests/test_notify_integration.py
```

Both tests use Notify's `simulate-delivered@notifications.service.gov.uk` smoke-test recipient and must only
run with a Notify test key. Notify validates the request without delivering or persisting an email for this recipient.
The feedback test creates one synthetic, due failure in the empty Django test database. It checks that Notify
acceptance is recorded and that the next invocation makes no attempt. A generic test template can verify acceptance;
use a feedback template with `feedback`, `reply_email`, `submitter` and `submitted_at` to verify the template contract.

## Error handling

WebCAF retries failures that are known to happen while establishing a connection, before the request reaches Notify.
It also retries Notify's documented `RateLimitError` with bounded exponential backoff. It does not retry read timeouts,
response-less ambiguous transport errors, HTTP server-error responses, daily-limit `TooManyRequestsError` responses, or
invalid responses after a successful request. A server-error response is not retried because Notify may have already
accepted the request, and retrying could send a duplicate email.
Retry delays are capped at five seconds, and at most two retries are shared across a recipient batch so synchronous
retry overhead cannot multiply with the recipient count or consume the full application request-time budget.

Recipient addresses are de-duplicated without regard to case. If one recipient is rejected, WebCAF continues with the
remaining recipients and then raises one aggregate error. A successful HTTP response with unreadable content is
reported as accepted with an invalid response, not as a failed status 201 request. Empty responses and responses without
a non-empty string notification ID are handled the same way.

The shared integration logs one aggregate error with batch outcomes, HTTP statuses, and safe categories based on
Notify's documented stable error types, such as authentication, validation, bad request, rate limit, and daily limit.
Logs do not include API credentials, personalisation data, raw email addresses, raw Notify messages, exception
tracebacks, or synthetic HTTP statuses for failures where no response was received.

Common failures are:

- Status 400: check the recipient, template ID, and required template personalisation.
- Status 401 or 403: check that the API key is valid and belongs to the expected Notify service.
- `RateLimitError` with status 429: WebCAF retries with bounded backoff.
- `TooManyRequestsError` with status 429: the daily allowance is exhausted and resets at midnight UTC.
- Status 500 or another server error: WebCAF does not retry because delivery may have occurred; check Notify's service
  status before deciding whether to send another notification.
- Transport failure without a response: delivery may be ambiguous and WebCAF does not report a synthetic status 503.

The `send_test_notification` command exits unsuccessfully when Notify rejects the request or remains unavailable.

## Scheduled feedback notifications

### Agreed policy

[CS-941, 29 December 2026](https://mhclgdigital.atlassian.net/browse/CS-941?focusedCommentId=947993)
confirms the following:

- Allow up to three attempts including the original. Automatically retry only confirmed transient failures.
  Hold permanent failures and ambiguous outcomes for operational review.
- Prevent concurrent processing and repeat sends after acceptance. Interrupted attempts must remain safe even if
  Notify accepted the email and WebCAF failed to save that result. Monitoring ends at Notify acceptance.
- Keep historical `not_attempted` submissions available for review. Configuring Notify later must never queue them.
- Store only a nullable sign-in indicator for the original submitter, with `null` for unknown historical values.
  No account identifier is needed to reproduce the template.
- Use a test Notify template and recipient for functional verification, following CS-845.

### Rollout decisions

Leave scheduled retries disabled by default. Confirm the production mailbox and template before enabling production
sends. Agree the schedule, execution and metric interface, alarm thresholds, operational owner, escalation route
and resend authority with the service team and DevOps under [CS-994](https://mhclgdigital.atlassian.net/browse/CS-994).
The proposed daily 02:00 Europe/London schedule belongs to EventBridge Scheduler. The next-midnight UTC eligibility
rule and 15-minute stale-claim threshold below are provisional. The command runs immediately when invoked.

### Run once

Apply migration `0049_feedback_notification_retries` before deploying the new code. Use the web application's
database, Django settings, `NOTIFY_API_KEY`, `NOTIFY_FEEDBACK_TEMPLATE_ID` and `FEEDBACK_NOTIFY_EMAIL`.
Set the mailbox explicitly to the approved address for that environment. Use separate non-production credentials
and test recipients in Dev. Never pass credentials or feedback to the command.

After approval, set `FEEDBACK_NOTIFY_RETRIES_ENABLED=true` on **both** web and worker. From `/app` run:

```shell
python manage.py retry_feedback_notifications
```

The ECS task definition must override the image's Gunicorn entrypoint with `["python"]` and set the command to
`["manage.py", "retry_feedback_notifications"]`. No web server or worker loop is needed.

### Processing rules

- Three attempts in total, including the original. All use `max_retries=0` in the shared client. A reserved
  attempt counts even if interrupted. The original London submission time, contact address (or `Not given`)
  and sign-in indicator are reused; no copy of the submission or account identifier is stored.
- Only a confirmed connection-establishment failure or a documented rate or daily limit rejection (HTTP 429)
  schedules another send. It becomes due at the next midnight UTC, when the daily quota resets. The scheduler
  controls the actual off-peak run. A second invocation on the same UTC day cannot repeat a failed retry.
- If Notify confirms the daily quota is exhausted (HTTP 429 with `TooManyRequestsError`), the command records
  the rejection and stops before claiming another submission. The rejection counts as an attempt, including
  a third attempt that requires review. Earlier results stand. Waiting submissions keep their attempt counts
  and due dates. A short-term `RateLimitError` or an ambiguous quota response does not stop the scan.
- Invalid requests, validation errors, authentication and client setup failures require correction. Server errors,
  read timeouts, other uncertain transport failures, unreadable responses and unexpected errors require review for
  possible acceptance. Successful acceptance or a populated `notified_at` always excludes a row.
- Existing rows retain their outcomes. Their count starts at zero tracked attempts, sign-in indicator is unknown
  and no retry date is assigned. Missing configuration skips the original send. Failures while retries are disabled
  get no retry date. Enabling the switch does not backfill either group. Previously scheduled rows keep their due
  dates while the task is paused; review these before restarting.
- Each run fixes its cutoff at startup and claims one due row at a time, earliest due first, then by primary key.
  A short PostgreSQL transaction locks the row with `SKIP LOCKED`, reserves the attempt and commits a unique
  claim before the network call. Only that claim can record the outcome. The initial insert reserves its own
  claim. A crash or failed write leaves the claim unresolved; no worker automatically reclaims it.

### Monitoring and intervention

Filter stdout on `event=feedback_notification_retries`. Each run emits one JSON summary, including an empty run.
Example after two retries:

```json
{"event":"feedback_notification_retries","RetryAttempts":2,"RetryAccepted":1,"RetryFailed":1,"RetryUnresolved":0,"RetryRunCompleted":1,"OutstandingFailed":3,"OutstandingUnresolved":1,"ExhaustedNotifications":1,"StaleClaims":0,"ReviewRequired":2}
```

- `RetryAttempts` counts reservations this run. `RetryAccepted`, `RetryFailed` and `RetryUnresolved` count
  persisted retry outcomes. A failed write can leave fewer outcomes than reservations.
- `OutstandingFailed` and `OutstandingUnresolved` are database totals including first attempts and historical
  failures. Active claims under 15 minutes old are excluded from the unresolved count. `StaleClaims` counts
  claims at least 15 minutes old. `ExhaustedNotifications` counts retryable failures stopped by the attempt limit.
- `ReviewRequired` counts distinct submissions requiring intervention, including all `not_attempted` records,
  unscheduled failures, unresolved results, stale claims and conflicting acceptance evidence. The totals overlap.
  Use the latest snapshot. Reviewing a row does not remove it from the totals.
- Exit **0** and `RetryRunCompleted=1` mean the scan finished, even if individual notifications failed. Exit
  **1** and `RetryRunCompleted=0` indicate disabled retries, missing or invalid configuration, client setup or
  authentication failure, a confirmed daily quota rejection, a processing error, or unavailable counts.
  The command stops on client setup or authentication failure to protect the remaining attempts. Unavailable
  totals are omitted. Check ECS exit status and scheduler invocation separately: a task that fails to start or
  is terminated may emit no summary.
- **Daily quota reached:** the partial summary includes the rejection in `RetryAttempts` and `RetryFailed`.
  `OutstandingFailed` includes submissions still waiting. Wait for quota recovery before running again.
  Only the current invocation stops; other workers and new runs can still claim waiting submissions.
  Before enabling scheduled retries, confirm under CS-994 that the caller will not immediately relaunch the task
  after this error.

Support staff with `webcaf.view_feedback` can use **Django Admin → Feedback → Notification review → All requiring
review**. Select **Not attempted** to see submissions with no recorded attempt, including historical rows with
a blank review reason. Do not infer that no email was sent. Check the attempt time, status and reason.
For a stale claim first confirm the worker has stopped.
Reconcile possible acceptance against Notify and the approved support mailbox. If uncertain, leave the submission
on hold and escalate to the designated service owner. Do not clear claims or send another email without authorisation.
Correct configuration before restarting a failed task. Re-running the command processes only remaining eligible rows.
There is no resend action or operational case tracking in Admin.

Keep submitted text, addresses, record identifiers and raw errors out of monitoring, alerts and ticket evidence.
The command suppresses Sentry events and spans while handling feedback and emits aggregate counts only.

### Verification

Run `uv run pytest tests/test_feedback_notifications.py tests/test_feedback.py tests/admin/test_feedback_admin.py`
against local PostgreSQL with the simulator running. These tests use mocked Notify calls.

To check acceptance and repeat execution against Notify, configure `NOTIFY_INTEGRATION_API_KEY` and
`NOTIFY_INTEGRATION_FEEDBACK_TEMPLATE_ID` as described in [Automated tests](#automated-tests), then run:

```shell
RUN_GOVUK_NOTIFY_INTEGRATION_TESTS=true uv run pytest tests/test_notify_integration.py::FeedbackNotifyIntegrationTest
```

Check that the test passed; a skip means the opt-in settings were incomplete. Repeat verification once the final
feedback template and support mailbox are approved.

For [CS-941](https://mhclgdigital.atlassian.net/browse/CS-941) and CS-994, separately demonstrate the scheduled
Dev task in `eu-west-2` using approved synthetic data. Check a persisted outcome, safe repeat invocation, a failed
invocation and a failed task, CloudWatch counts, and absence of personal data in logs and alarms. Record sanitised
evidence on both tickets before completing the joint integration check.
