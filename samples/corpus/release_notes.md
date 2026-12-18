# Acme Vector Store Release Notes

## Version 2.4.0 (14 October 2026)

### New features

- Hybrid search is now available in every collection. It merges vector and keyword rankings with reciprocal rank fusion.
- The `acmevs snapshot create` command can write a snapshot while the server is serving queries.
- The dashboard has a Usage page with storage and request charts for each collection.

### Improvements

- Batch ingestion is 22 percent faster for batches of 500 points.
- The server now starts in under 3 seconds with a collection of one million vectors.

### Fixes

- Fixed a bug where deleting a point and adding it again in the same batch kept the old payload.
- Fixed a crash in compaction that happened when a segment held only deleted points.

## Version 2.3.2 (2 September 2026)

### Fixes

- Fixed an error where a filter on a numeric range returned points that were just outside the range.
- Fixed the `Retry-After` header, which was sent in milliseconds instead of seconds.

## Version 2.3.0 (5 August 2026)

### New features

- Payload filters now accept a list of allowed values.
- The maximum payload size grew from 4 KB to 8 KB per point.

### Breaking changes

- The default value of `ef_construction` changed from 128 to 200. Collections created before this release keep their old value until they are rebuilt.
- The endpoint `/v1/search` was removed. Use `/v2/collections/{name}/search`.
