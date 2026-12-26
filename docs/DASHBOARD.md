# Portfolio dashboard

Use the main Django service for the browser UI. Run the existing PostgreSQL setup,
migrations, tenant seeding and key setup first. Build the Rust release binary
before using sync. There is no additional front-end build, CDN or package.

- Start the bank simulator with `python external_bank/manage.py runserver 127.0.0.1:8001`.
- In a second terminal start `python manage.py runserver 127.0.0.1:8000`.
- Open `http://127.0.0.1:8000/dashboard/` and use one **adapter** key.
  On macOS, `pbcopy < local_data/api_keys/BANK001.key` copies it without printing it.
  Clear the clipboard after pasting. Never put a key in a URL, screenshot or commit.
- Sign out before using another bank. Commercial opens first. Switch to Retail with
  the top control. An empty portfolio stays empty until the first successful sync.

## Data and updates

Overview, Records, Field profile, Data health and Sync history read the warehouse
without calling the bank. The schedule opens on the year containing the most
installments. Current means zero days past due. No currency is inferred.
The current warning total is tied to the successful run for the published version.
A failed attempt is shown separately. A skipped sync does not clear old warnings.
The health screen displays issue counts and only bounded source coordinates.

Upload CSV reads bank metadata and uses the matching endpoint for a first
upload or update. It confirms the scope, checks the source version again and
streams a multipart pair to the bank. The per-file limit is 200,000,000 bytes.
Large uploads use Django's temporary files. No write is automatically retried.
The bank service must provide atomic publication. The preflight version check
does not serialize concurrent bank uploads. Check the bank version after a timeout.

Sync uses the same scoped service as POST /api/sync. It runs synchronously in
this local demo. The automatic worker can also pick up new versions if running.
History records manual and automatic attempts. A past automatic attempt is
not proof that the worker is still running. Reopen the page for fresh results.

## Access and checks

The adapter key is used once to establish a database session. Only the key row ID,
bank code and a server-bound rotation check are retained for authentication.
Revalidate active key ownership on every protected page. Browser mutations use
CSRF-protected POST. The JSON endpoints continue to require an adapter API key.
The browser never receives the separate bank key. Assets are served locally.
Use loopback for the demo. A deployed service also needs HTTPS, secure cookies,
DEBUG off, rate limiting and protected media and log settings.

Run `python -m pytest -q tests/test_dashboard.py`. The database tests use
disposable records and substitute bank I/O. A separate browser check on the
target machine is needed for the full bank and Rust flow and the file-size test.
