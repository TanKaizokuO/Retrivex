# Acme Vector Store API Reference

All endpoints are served under `/v2` and exchange JSON. Every request must carry the header `X-Api-Key`. A missing or wrong key returns status 401 with the code `UNAUTHORIZED`.

## Conventions

### Errors

Errors use one shape: an object with `code`, `message` and `request_id`. The `request_id` is also sent in the response header `X-Request-Id` and is the value to quote when you contact support.

### Rate limits

Each key may send 600 requests per minute. A request over the limit returns status 429 with the header `Retry-After`, which holds the number of seconds to wait.

## Collections

### Create a collection

`POST /v2/collections`

```json
{
  "name": "docs",
  "dim": 384,
  "metric": "cosine"
}
```

The response has status 201 and echoes the collection with its `created_at` time. The field `dim` must be between 2 and 4096.

### List collections

`GET /v2/collections` returns every collection with its point count. Use the query parameter `limit` (default 50, maximum 100) and the cursor in `next_cursor` to page through the list.

### Delete a collection

`DELETE /v2/collections/{name}` removes the collection and all of its points. The call is idempotent: deleting a collection that does not exist returns status 204 as well.

## Points

### Upsert points

`PUT /v2/collections/{name}/points`

```python
import httpx

response = httpx.put(
    "http://localhost:7420/v2/collections/docs/points",
    headers={"X-Api-Key": "secret"},
    json={"points": [{"id": "a1", "vector": [0.1, 0.2, 0.3], "payload": {"lang": "en"}}]},
)
response.raise_for_status()
```

The body holds a `points` array of at most 500 entries. The response reports `upserted`, the number of points that were written.

### Delete points

`POST /v2/collections/{name}/points/delete` takes either a list of `ids` or a `filter` object. When both are sent, only the points that match both are deleted.

## Search

### Vector search

`POST /v2/collections/{name}/search`

```json
{
  "vector": [0.12, 0.08, 0.31],
  "limit": 5,
  "filter": {"lang": {"eq": "en"}},
  "with_payload": true
}
```

The response lists `hits`, each with `id`, `score` and, when requested, `payload`. Scores for the cosine metric lie between -1 and 1, and a higher score is a closer match.

### Hybrid search

Add `"mode": "hybrid"` and a `text` field to the search body. The service fuses the vector ranking and the keyword ranking and returns the fused score in `score`. The fields `vector_score` and `keyword_score` are returned as well so that the contribution of each side can be inspected.

## Status codes

| Status | Code | Meaning |
|--------|------|---------|
| 400 | BAD_REQUEST | The body could not be parsed |
| 401 | UNAUTHORIZED | The API key is missing or wrong |
| 404 | NOT_FOUND | The collection does not exist |
| 409 | COLLECTION_EXISTS | A collection with that name exists |
| 413 | BATCH_TOO_LARGE | More than 500 points in one request |
| 429 | RATE_LIMITED | The key exceeded 600 requests per minute |
