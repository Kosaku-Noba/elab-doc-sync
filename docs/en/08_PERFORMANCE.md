# Performance and constraints

[日本語](../08_PERFORMANCE.md) · [Sync engine](07_SYNC_ENGINE.md) · [Troubleshooting](09_TROUBLESHOOTING.md)

## Network behavior

The API client uses a 30-second default request timeout. File upload requests use 60 seconds regardless of file size. These are request settings, not a time budget for the complete synchronization. The CLI processes entries sequentially. Upload size limits and rate limits depend on the eLabFTW instance. The client has no independent rate limiter.

An upload POST is attempted once. After a timeout, disconnect, 5xx response or redirect, esync compares the before/after upload listings. Processing can continue if it identifies exactly one new matching upload by ID, filename and SHA-256. Otherwise automatic resubmission stops. Check `esync diff` and the entry's upload list before proceeding.

## API endpoints

Paths below are relative to the installation base and **include** `/api/v2`. Replace `{type}` with `items` for resources or `experiments` for experiments, `{id}` with the source entry ID, and `{target}` with `items` or `experiments` for relationships.

| Method | Path | Operation |
|---|---|---|
| GET, POST | `/api/v2/{type}` | List or search entries, or create an entry |
| GET, PATCH, DELETE | `/api/v2/{type}/{id}` | Read, update or delete an entry. PATCH also handles metadata |
| GET, POST | `/api/v2/{type}/{id}/uploads` | List or upload files |
| GET | `/api/v2/{type}/{id}/uploads/{upload_id}?format=binary` | Retrieve file content |
| DELETE | `/api/v2/{type}/{id}/uploads/{upload_id}` | Delete an upload |
| GET, POST | `/api/v2/{type}/{id}/tags` | List or add tags |
| PATCH, DELETE | `/api/v2/{type}/{id}/tags/{tag_id}` | Unassign or delete a tag |
| GET | `/api/v2/{type}/{id}/{target}_links` | List relationships |
| POST, DELETE | `/api/v2/{type}/{id}/{target}_links/{target_id}` | Create or remove a relationship |
| GET | `/api/v2/teams/current/resources_categories` | List resource categories. On 400 or 404, try `/api/v2/items_types` |
| GET | `/api/v2/teams/current/experiments_categories` | List experiment categories |
| GET | `/api/v2/experiments_templates` | List templates |
| GET | `/api/v2/experiments_templates/{id}` | Read a template |
| GET | `/api/v2/users/me` | Read user and team information |

The client sends the key directly in `Authorization`. JSON requests use `application/json` and file uploads use `multipart/form-data`. The table describes client capabilities. For example, `esync rm` only affects local tracking and optionally the local file, even though the client implements entry deletion.

## Other limits

- Push and pull are separate operations. Concurrent body changes are merged on pull. The final preflight check and remote write are separate requests.
- HTML conversion follows Python-Markdown and can differ from GitHub Flavored Markdown. Server rendering and accepted file types depend on the instance.
- Profiles apply per target. Select a target explicitly when listing entries or categories or creating a document on a particular connection.
- Some eLabFTW 5.5 deployments still return a deleted entry with `state=3`. The typed resource and experiment readers treat that state like a 404.
- A multi-entry operation can complete only partly. Check the result and retained state before retrying. See [recovery](13_MIGRATION_V1.md).
