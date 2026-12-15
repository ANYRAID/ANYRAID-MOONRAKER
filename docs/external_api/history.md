# Job History

Moonraker's `history` component tracks print job completion data.
The following endpoints are available to manage Moonraker's job
history data.

## Get job list

```{.http .apirequest title="HTTP Request"}
GET /server/history/list?limit=50&start=50&since=1&before=5&order=asc
```

```{.json .apirequest title="JSON-RPC Request"}
{
    "jsonrpc": "2.0",
    "method": "server.history.list",
    "params":{
        "limit": 50,
        "start": 10,
        "since": 464.54,
        "before": 1322.54,
        "order": "asc"
    },
    "id": 5656
}
```

/// api-parameters
    open: True

| Name     |  Type  | Default   | Description                                     |
| -------- | :----: | --------- | ----------------------------------------------- |
| `limit`  |  int   | 50        | Maximum number of job entries to return.        |
| `start`  |  int   | 0         | The record number indicating the first entry    |
|          |        |           | of the returned list.                           |^
| `before` | float  | undefined | A timestamp in unix time. When specified, the   |
|          |        |           | returned list will only contain entries created |^
|          |        |           | before this date.                               |^
| `since`  | float  | undefined | A timestamp in unix time. When specified, the   |
|          |        |           | returned list will only contain entries created |^
|          |        |           | after this date.                                |^
| `order`  | string | "desc"    | The order of the list returned.  May be `asc`   |
|          |        |           | (ascending) or `desc` (descending).             |^

///

/// collapse-code
```{.json .apiresponse title="Example Response"}
{
    "count": 1,
    "jobs": [
        {
            "job_id": "000001",
            "exists": true,
            "end_time": 1615764265.6493807,
            "filament_used": 7.83,
            "filename": "test/history_test.gcode",
            "metadata": {
                // Object containing metadata at time of job
            },
            "print_duration": 18.37201827496756,
            "status": "completed",
            "start_time": 1615764496.622146,
            "total_duration": 18.37201827496756,
            "user": "testuser",
            "auxiliary_data": [
                {
                    "provider": "sensor hist_test",
                    "name": "power_consumption",
                    "value": 4.119977,
                    "description": "Printer Power Consumption",
                    "units": "kWh"
                },
                {
                    "provider": "sensor hist_test",
                    "name": "max_current",
                    "value": 2.768851,
                    "description": "Maximum current draw",
                    "units": "A"
                },
                {
                    "provider": "sensor hist_test",
                    "name": "min_current",
                    "value": 0.426725,
                    "description": "Minimum current draw",
                    "units": "A"
                },
                {
                    "provider": "sensor hist_test",
                    "name": "avg_current",
                    "value": 1.706872,
                    "description": "Average current draw",
                    "units": "A"
                },
                {
                    "provider": "sensor hist_test",
                    "name": "status",
                    "value": 2,
                    "description": "Power Switch Status",
                    "units": null
                },
                {
                    "provider": "sensor hist_test",
                    "name": "filament",
                    "value": 19.08058495194607,
                    "description": "filament usage tracker",
                    "units": "mm"
                },
                {
                    "provider": "spoolman",
                    "name": "spool_ids",
                    "value": [
                        1
                    ],
                    "description": "Spool IDs used",
                    "units": null
                }
            ]
        }
    ]
}
```
///

/// api-response-spec
    open: True

| Field   |   Type   | Description                                        |
| ------- | :------: | -------------------------------------------------- |
| `count` |   int    | The number of entries returned by the query.       |
| `jobs`  | [object] | An array of [Job History](#job-history-entry-spec) |
|         |          | objects.                                           |^

| Field            |      Type      | Description                                                 |
| ---------------- | :------------: | ----------------------------------------------------------- |
| `job_id`         |     string     | A unique ID for the entry.                                  |
| `user`           | string \| null | The user that started the job.  Will be `null`              |
|                  |                | if Moonraker cannot identify a user (ie: job)               |^
|                  |                | was started via Klipper's display.                          |^
| `filename`       |     string     | The path, relative to `gcodes` root, of the file            |
|                  |                | associated with the job.                                    |^
| `exists`         |      bool      | A value of `true` indicates that the file                   |
|                  |                | associated with the job exists on disk and has              |^
|                  |                | not been modified.                                          |^
| `status`         |     string     | The [job status](#job-history-status-desc)                  |
|                  |                | at the time of query.                                       |^
| `start_time`     |     float      | A timestamp, in unix time, indicating when                  |
|                  |                | the job started.                                            |^
| `end_time`       | float \| null  | A timestamp, in unix time, indicating when                  |
|                  |                | the job finished.  Will be `null` if the                    |^
|                  |                | job is in progress or if Moonraker is                       |^
|                  |                | interrupted prior to the job completion.                    |^
| `print_duration` |     float      | The amount of time, in seconds, the job                     |
|                  |                | spent printing (ie: printer not idle).                      |^
| `total_duration` |     float      | The total amount of time, in seconds, the                   |
|                  |                | job took to print.  This includes time paused.              |^
| `filament_used`  |     float      | The amount of filament (in mm) used during the job.         |
| `metadata`       |     object     | The [gcode metadata](./file_manager.md#gcode-metadata-spec) |
|                  |                | object associated with the job.  The `job_id` and           |^
|                  |                | `print_start_time` fields are removed from the metadata as  |^
|                  |                | they are redundant.                                         |^
| `auxiliary_data` |    [object]    | An array of [auxiliary field](#job-history-aux-field-spec)  |
|                  |                | objects containing supplemental history data related to     |^
|                  |                | the job.                                                    |^
{ #job-history-entry-spec } Job History

| Field         |      Type      | Description                                       |
| ------------- | :------------: | ------------------------------------------------- |
| `provider`    |     string     | The component or extension that generated the     |
|               |                | auxiliary field.                                  |^
| `name`        |     string     | A name identifying the field.                     |
| `description` |     string     | A brief description of the data in this entry.    |
| `value`       |      any       | The value associated with the field.  Can be any  |
|               |                | valid JSON type.                                  |^
| `units`       | string \| null | The unit type associated with the value.  For     |
|               |                | example this would be `mm` for millimeters.  Can  |^
|               |                | be `null` if no unit abbreviation is appropriate. |^
{ #job-history-aux-field-spec } Auxiliary Field

| Status              | Description                                           |
| ------------------- | ----------------------------------------------------- |
| `in_progress`       | The job is currently active.                          |
| `completed`         | The job successfully completed.                       |
| `cancelled`         | The job was cancelled by the user.                    |
| `error`             | The job was aborted due to an error during execution. |
| `klippy_shutdown`   | The job was aborted due to Klippy Shutdown.           |
| `klippy_disconnect` | Moonraker's connection to Klippy was lost while the   |
|                     | job was in progress.                                  |^
| `interrupted`       | Moonraker was abruptly terminated while the job was   |
|                     | in progress.                                          |^
{ #job-history-status-desc } Job Status

///
## Get job totals

```{.http .apirequest title="HTTP Request"}
GET /server/history/totals
```

```{.json .apirequest title="JSON-RPC Request"}
{
    "jsonrpc": "2.0",
    "method": "server.history.totals",
    "id": 5656
}
```

/// collapse-code
```{.json .apiresponse title="Example Response"}
{
    "job_totals": {
        "total_jobs": 3,
        "total_time": 11748.077333278954,
        "total_print_time": 11348.794790096988,
        "total_filament_used": 11615.718840001999,
        "longest_job": 11665.191012736992,
        "longest_print": 11348.794790096988
    },
    "auxiliary_totals": [
        {
            "provider": "sensor hist_test",
            "field": "power_consumption",
            "maximum": 4.119977,
            "total": 4.119977
        },
        {
            "provider": "sensor hist_test",
            "field": "avg_current",
            "maximum": 1.706872,
            "total": null
        },
        {
            "provider": "sensor hist_test",
            "field": "filament",
            "maximum": 19.08058495194607,
            "total": 19.08058495194607
        }
    ]
}
```
///

/// api-response-spec
    open: True

| Field              |   Type   | Description                                     |
| ------------------ | :------: | ----------------------------------------------- |
| `job_totals`       |  object  | A [Job Totals](#job-history-totals-spec) object |
|                    |          | reporting all current totals.                   |^
| `auxiliary_totals` | [object] | An array of                                     |
|                    |          | [Auxiliary Total](#job-auxiliary-totals-spec)   |^
|                    |          | objects.                                        |^

| Field                 |   Type   | Description                                            |
| --------------------- | :------: | ------------------------------------------------------ |
| `total_jobs`          |   int    | The total number of jobs tracked.                      |
| `total_time`          |  float   | The total amount of job work time (in seconds)         |
|                       |          | across all jobs, including time paused.                |^
| `total_print_time`    |  float   | The total amount of time printing (in seconds)         |
|                       |          | across all jobs.                                       |^
| `total_filament_used` |  float   | The total amount of filament used (in mm) across       |
|                       |          | all jobs.                                              |^
| `longest_job`         |  float   | The maximum time spent working on a single job,        |
|                       |          | including time paused.                                 |^
| `longest_print`       |  float   | The maximum time spent printing a single job.          |
| `auxiliary_totals`    | [object] | An array of                                            |
|                       |          | [Auxiliary Total](#job-auxiliary-totals-spec) objects. |^
{ #job-history-totals-spec } Job Totals

| Field      |     Type      | Description                                     |
| ---------- | :-----------: | ----------------------------------------------- |
| `provider` |    string     | The component or extension that generated the   |
|            |               | auxiliary totals.                               |^
| `field`    |    string     | The corresponding `name` of the auxiliary field |
|            |               | used to generate totals.                        |^
| `maximum`  | float \| null | The maximum value observed across all prints.   |
|            |               | Will be `null` if the maximum is not available. |^
| `total`    | float \| null | The accumulated total value across all prints.  |
|            |               | Will be `null` if the total is not available.   |^
{ #job-auxiliary-totals-spec } Auxiliary Total

///

## Reset totals
Resets the persistent "job totals" to zero.

```{.http .apirequest title="HTTP Request"}
POST /server/history/reset_totals
```

```{.json .apirequest title="JSON-RPC Request"}
{
    "jsonrpc": "2.0",
    "method": "server.history.reset_totals",
    "id": 5534
}
```

/// collapse-code
```{.json .apiresponse title="Example Response"}
{
    "last_totals": {
        "total_jobs": 3,
        "total_time": 11748.077333278954,
        "total_print_time": 11348.794790096988,
        "total_filament_used": 11615.718840001999,
        "longest_job": 11665.191012736992,
        "longest_print": 11348.794790096988
    },
    "last_auxiliary_totals": [
        {
            "provider": "sensor hist_test",
            "field": "power_consumption",
            "maximum": 4.119977,
            "total": 4.119977
        },
        {
            "provider": "sensor hist_test",
            "field": "avg_current",
            "maximum": 1.706872,
            "total": null
        },
        {
            "provider": "sensor hist_test",
            "field": "filament",
            "maximum": 19.08058495194607,
            "total": 19.08058495194607
        }
    ]
}
```
///

/// api-response-spec
    open: True

| Field                   |   Type   | Description                                     |
| ----------------------- | :------: | ----------------------------------------------- |
| `last_totals`           |  object  | A [Job Totals](#job-history-totals-spec) object |
|                         |          | reporting all totals prior to the reset.        |^
| `last_auxiliary_totals` | [object] | An array of                                     |
|                         |          | [Auxiliary Total](#job-auxiliary-totals-spec)   |^
|                         |          | objects reporting totals prior to the reset.    |^

///

## Get a single job

```{.http .apirequest title="HTTP Request"}
GET /server/history/job?uid=<id>
```

```{.json .apirequest title="JSON-RPC Request"}
{
    "jsonrpc": "2.0",
    "method": "server.history.get_job",
    "params":{"uid": "{uid}"},
    "id": 4564
}
```

/// api-parameters
    open: True

| Name  |  Type  | Default      | Description                             |
| ----- | :----: | ------------ | --------------------------------------- |
| `uid` | string | **REQUIRED** | The unique identifier for the requested |
|       |        |              | job history.                            |^

///

/// collapse-code
```{.json .apiresponse title="Example Response"}
{
    "job": {
        "job_id": "000001",
        "exists": true,
        "end_time": 1615764265.6493807,
        "filament_used": 7.83,
        "filename": "test/history_test.gcode",
        "metadata": {
            // Object containing metadata at time of job
        },
        "print_duration": 18.37201827496756,
        "status": "completed",
        "start_time": 1615764496.622146,
        "total_duration": 18.37201827496756
    }
}
```
///

/// api-response-spec
    open: True

| Field |  Type  | Description                                                   |
| ----- | :----: | ------------------------------------------------------------- |
| `job` | object | The requested [Job History](#job-history-entry-spec ) object. |

///

## Delete a job

```{.http .apirequest title="HTTP Request"}
DELETE /server/history/job?uid=<id>
```

```{.json .apirequest title="JSON-RPC Request"}
{
    "jsonrpc": "2.0",
    "method": "server.history.delete_job",
    "params":{
        "uid": "{uid}"
    },
    "id": 5534
}
```

/// api-parameters
    open: True

| Name  |  Type  | Default         | Description                                |
| ----- | :----: | --------------- | ------------------------------------------ |
| `uid` | string | **REQUIRED**    | The unique identifier for the job entry    |
|       |        | if `all==false` | to delete.                                 |^
| `all` |  bool  | false           | When set to `true` all job history entries |
|       |        |                 | will be removed.                           |^

//// tip
If `all = true` is specified the `uid` parameter should be omitted.
////

///

```{.json .apiresponse title="Example Response"}
{
    "deleted_jobs": [
        "000000",
        "000001"
    ]
}
```

/// api-response-spec
    open: True

| Field          |   Type   | Description                           |
| -------------- | :------: | ------------------------------------- |
| `deleted_jobs` | [string] | An array of unique IDs indicating the |
|                |          | job entries that were deleted.        |^

///

### Signed SCREEN history association

The optional `[history screen_association]` section enables a read-only proof
endpoint. Set `origin` to the canonical loopback HTTP origin including its
explicit, non-default port. Set `issuer_public_key` to the trusted launch
issuer's 32-byte Ed25519 public key in lowercase hex. Set `signing_key_path` to
an absolute path to a separate, owner-only regular file containing the proof
signer's 32-byte seed in lowercase hex. Provision the corresponding proof
public key independently in the reader.

To enable SCREEN's signed start variant of [the print start API](printer.md#start-a-print-job),
set the optional `dispatch_public_key` to the SCREEN dispatch signer's raw
32-byte Ed25519 public key in lowercase hex. The dispatch, issuer and proof
keys must be separate. Provision the same dispatch public key at the Klippy
host and the matching issuer public key here. Existing proof-only installations
can leave this option unset.

An installation that has never enabled this section keeps the original
12-column history table (version 1). Older releases can continue to write to
it. Back up the database before first enabling the section. Enabling it adds a
nullable row identifier and registers the history table as version 2. Removing
the section later disables proofs and signed dispatch while retaining the
extended table, existing row identities and consumed starts. This version can
still record ordinary jobs in that database. To roll back to a release whose
writer expects 12 columns, restore a pre-upgrade backup before starting it.
Keep a separate backup of any jobs recorded since the upgrade.

The signed launch intent has the same eight fields as the receipt below,
followed by `expiresAt` as an integer Unix timestamp in seconds. It must be
in the future and at most 300 seconds ahead of the verifier's clock. Sign
the domain `screen-history-start-intent-v1` followed by a NUL byte and a
compact JSON array of those nine field values in that order. Use UTF-8 for
non-ASCII text and add the unpadded base64url Ed25519 signature as
`signature`. Moonraker verifies the signed intent against the configured
origin, proof authority and live database generation before forwarding it.

The launch issuer must attest the actual start in the same Klippy
`print_stats` update that transitions to printing. The optional
`anyraid_start_receipt` object uses the following signing order.

```text
origin, databaseGeneration, backendEpoch, taskId, startId, authorityKeyId, filename, fileSha256
```

Sign the UTF-8 bytes of the domain `screen-history-start-receipt-v1`, a NUL byte,
and the compact JSON array of field values in that order. Encode non-ASCII text directly in UTF-8. Add the unpadded
base64url Ed25519 signature as `signature`. The authority ID is the lowercase
SHA-256 hex digest of the proof public key in DER SubjectPublicKeyInfo format.
The digest of the started file is attested by the launch issuer. Stock Klippy
does not supply this receipt. Ordinary jobs continue to appear in history.

For signed starts, the requesting Moonraker username is recorded only when
the receipt matches all eight fields of a verified dispatch and the binding
is committed. The notification may arrive before the response or after it.
A response by itself never gives a username to the next job. Duplicate
callers, expiry of the pending intent or a disconnect leave the user as
`No User` if the receipt arrives later. A valid issuer receipt can still
establish the history binding independently of the username.

`GET /server/history/association` returns the configured origin, current
`databaseGeneration` and `authorityKeyId`. History list and individual job
responses add `rowId` and `databaseGeneration` only for a currently bound row.
To challenge it, POST the origin, canonical history `jobId`, `rowId`,
`databaseGeneration` and fresh `challenge` (32 random bytes in lowercase hex)
to the same endpoint. The signed response adds `backendEpoch`, `taskId` and
`startId`. The proof domain is `screen-isolated-history-binding-v1` followed
by NUL and the compact JSON array of origin, jobId, challenge,
databaseGeneration, rowId, backendEpoch, taskId and startId, in that order.
A reader must verify the challenge, row, pinned key and original start intent.

The SQLite history row and its binding commit together. A deleted job's
consumed start cannot bind a second row. A managed database restore revokes
the old generation before copying. Replacing the database file also breaks
continuity. The writer keeps a sibling hard link to the database so the filesystem
cannot recycle its identity after deletion. A displaced database may occupy disk
space until the writer establishes the replacement generation. Filesystem hard-link
support is required for this optional feature. The generation anchor and database must remain under
trusted local storage administration. Rolling back the whole host, or rewriting
the live file in place outside Moonraker while preserving all identity
markers, requires independent revocation of trust before the reader reconnects.

### Isolated cancellation receipts

With history association enabled, each new signed binding also stores a
fingerprint of the eight start fields in the same transaction. Older rows
remain eligible for start proofs only. The isolated adapter can supply one
issuer-signed cancellation receipt via the internal `record_cancel_receipt`
method. This method has no public write endpoint. The receipt signs the
eight start fields followed by `operationId`, `intentSha256`, `issuerEpoch`
and `result` under the domain `screen-history-cancel-receipt-v1`. The digest
covers the signed cancellation message before the signature is added.
The issuer epoch identifies the Klippy instance. The only accepted result
is `handler_returned`. Replays cannot replace the stored receipt.

For a read-only check, POST the same five challenge fields used by the
association endpoint, plus `operationId`, to
`/server/history/cancel_receipt`. The server rechecks the live row, generation,
file fingerprint and issuer signature. The response signs the eight association
proof fields in their existing order followed by the four cancellation fields
above, using domain `screen-history-cancel-proof-v1`. Both domains use the NUL
separator and compact JSON encoding described above. Readers must supply a new
challenge, verify the proof and compare the digest with their recorded request.

The isolated bridge exercises this path. Ordinary cancellation does not
produce this receipt. A returned handler cannot establish that motion stopped,
heater targets reached zero or cleanup completed. Missing evidence leaves
the operation unresolved. Do not retry a control request to obtain a receipt.

### Isolated cancellation outcomes

The isolated bridge may submit a second issuer-signed receipt through the
internal `record_cancel_terminal` method. There is no public write endpoint.
The issuer signs the twelve cancellation receipt fields in the order above,
including `result=handler_returned`, followed by these nine strings.

```text
configDigest, planDigest, sourceEpoch, deviceEpoch, heatIntentSha256, motion, heat, cleanupId, residual
```

Use domain `screen-history-cancel-terminal-v1` with the same NUL separator,
UTF-8 array encoding and signature format as the cancellation receipt.
The configuration, plan and heat-clear dispatch digests each use 64 lowercase
hexadecimal characters. The source epoch uses 1 to 128 ASCII letters, digits,
underscores or hyphens. The device epoch and cleanup ID are lowercase UUIDv4
strings. The only accepted observations are `motion=fenced_stopped`,
`heat=extruder=0,heater_bed=0` and `residual=none`. Both heater targets must
be present. Zero targets do not imply that either heater has cooled down.

Registration adds the separate `screen_history_cancel_terminals` table when
history association is enabled. Each insert requires a committed handler
receipt with identical signed fields and a matching, cancelled history row.
Moonraker checks the file identity, database generation and both issuer
signatures. The row ID, operation ID and cleanup ID must each be unused.
Concurrent submissions can commit only once. Deleting the job invalidates
its proof and leaves the identifiers consumed. An interrupted transaction
does not turn an existing handler receipt into a terminal outcome.

POST the same six fields as the cancellation receipt challenge to
`/server/history/cancel_terminal` with a fresh challenge. The read-only
response signs the twelve cancellation proof fields in order, followed by
`filename`, `fileSha256` and the nine strings above. The proof domain is
`screen-history-cancel-terminal-proof-v1`. The server checks the current
binding, cancelled row and both receipts in one database snapshot. A managed
restore invalidates the previous generation. An older installation's handler
receipt alone remains insufficient.

Readers must verify the challenge and proof against the pinned authority and
compare all identities and digests with the original start and dispatches.
Missing or inconsistent evidence leaves the outcome unknown. The observations
describe the isolated executor only. They cannot establish physical motion,
temperature, elapsed stopping time or readiness for a new job.
