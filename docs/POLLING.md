# Automatic bank checks

Keep the bank service and PostgreSQL running. Use the project virtual
environment. Each local command runs from the repository root.

| Command | Effect |
|---|---|
| `python manage.py poll_banks --once --dry-run` | Read version metadata for each configured portfolio. No warehouse writes. |
| `python manage.py poll_banks --once` | Check all portfolios once and synchronize any eligible new versions. |
| `python manage.py poll_banks --interval 30` | Repeat checks and wait 30 seconds after each sweep. Stop with Ctrl+C. |

Run one worker as a separate process. It does not start with the development
web server. Keep its output for the timestamp and outcome of each check.
A long transfer can delay checks for later portfolios in the same sweep.
The default interval is 30 seconds. The check uses an individual bank API
key for each tenant. Enable continuous polling only when these credentials
and the release build of the Rust processor are ready.

The worker requests metadata, then calls the same sync service as the
operator command for a new version. Under the PostgreSQL portfolio lock,
the service verifies that the published version is still the one selected.
If it changed, a future sweep selects the new version. An unchanged version
does not create another run or cause loan and payment downloads.

The worker reports a missing bank snapshot separately from an authentication
failure. A 404 may also mean the metadata URL is wrong, so confirm the bank
URL if all six portfolios appear empty. An error in one portfolio allows
the worker to continue checking the others.

A rejected immutable candidate is skipped until the bank publishes another
version or an operator deliberately reruns the manual command. The bank
client uses bounded GET retries. A temporary read, processing or database
failure can be attempted again in a later sweep. Repeated checks never
retry a POST. The [warehouse notes](WAREHOUSE.md) describe the lock and
transaction boundary.

## Acceptance check

Start with a dry run. Confirm that the expected three bank codes each have
both loan types. Run the continuous worker and publish a fresh, valid pair
through the bank. Check that the worker reports SUCCEEDED for that scope
and UNCHANGED on the next sweep. Inspect the active counts. Confirm that
no other portfolio changed. Repeat with an invalid pair in a test environment.
A failed version must leave the old active portfolio intact.

## Normalization examples

Select FRACTION for bare decimal rates such as 0.185. Select PERCENT_POINTS
for bare rates such as 18.5 in the supplied masked data. Explicit percent
and basis point suffixes take precedence. A decimal without a suffix cannot
identify its own unit. See the [validation rules](VALIDATION_RULES.md).
