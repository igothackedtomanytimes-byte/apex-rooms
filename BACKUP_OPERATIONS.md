# APEX database recovery

## Render Free with external PostgreSQL

Set `APEX_SAVE_DATABASE_URL` in the game service environment to the private PostgreSQL connection string issued for APEX. Use a dedicated role and database with permission to create its two save tables. The server verifies the TLS certificate and hostname. Keep the connection string out of the Unity client and Git.

On boot the server restores the latest verified database image before opening the room service. A new writer takes over atomically when the image passes the checksum and SQLite integrity checks. Each game or Discord write is checkpointed before the server confirms it. A backend failure can therefore delay confirmations or disconnect a player. The old instance cannot overwrite a newer instance after deployment. The temporary working file contains the same player IDs, wallets, inventory, ranks, bans and administrative logs as the existing SQLite game.

`/healthz` reports the release, storage mode and whether an external checkpoint has been written. Verify a fresh-instance login and saved inventory after a release. Never deploy over live player records without a verified recovery point or explicit approval for that deployment.

The external database keeps the current save and a UTC daily recovery point, retaining approximately a month of daily history. A sleeping Render instance makes its next daily recovery point on wake. To recover a daily copy while authenticated as the database operator, use a new destination:

    python external_saves.py YYYY-MM-DD /private/recovery/fern.sqlite3

Restoring to an existing file fails. Run the recovered copy separately before considering a production cutover. The current and daily saves share the same external database. To protect against deletion of the entire provider project, keep an independent backup outside that account.

## Optional private S3 backup


The aiohttp server starts its daily backup task when APEX_BACKUP_BUCKET is set. Configure a private S3 bucket with public access blocked, bucket versioning and an appropriate retention policy. Use a service identity limited to PutObject and GetObject for apex/*. Keep credentials in hosting secrets. A successful backup includes a separate download, SHA-256 comparison and SQLite integrity check. Check server logs for failed backups.

From an authorized operator account with bucket access, run:

    python backup_store.py backup /durable/path/fern.sqlite3
    python backup_store.py restore BACKUP_OBJECT_KEY /empty/recovery-folder

Restore creates a separate database and refuses to overwrite an existing database. Test the recovered database against an isolated server with Discord integration disabled. Production cutover requires an explicit maintenance operation.
