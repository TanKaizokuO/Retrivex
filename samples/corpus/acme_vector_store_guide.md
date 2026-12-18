# Acme Vector Store User Guide

Acme Vector Store is a small, self-hosted service that stores text chunks together with their embedding vectors and answers similarity queries over them. This guide covers installation, collections, indexing, querying and maintenance for version 2.4.

## Installation

Acme Vector Store runs as a single binary named `acmevs`. It needs 2 GB of free memory for a collection of one million vectors with 384 dimensions, and a data directory on a disk with at least twice the size of the data you plan to index.

### Running with Docker

The official image is published as `acme/vectorstore`. Start it with a mounted data directory so that collections survive a restart. The server listens on port 7420 by default and writes its data to `/var/lib/acmevs`.

### Running from a binary

Download the archive for your platform, unpack it and run `acmevs serve --data ./data`. The process logs one line per request and never logs the text of a query. Use `--port` to change the listening port and `--log-level` to change how much is written.

## Collections

A collection is a named group of vectors that share one dimension and one distance metric. The dimension and the metric are fixed when the collection is created and cannot be changed afterwards.

### Creating a collection

Create a collection with `acmevs collection create docs --dim 384 --metric cosine`. Collection names may contain lowercase letters, digits and hyphens, and must be at most 63 characters long. Creating a collection whose name already exists returns the error `COLLECTION_EXISTS`.

### Distance metrics

Acme Vector Store supports three metrics: cosine, dot and l2. Cosine is the default and is the right choice for most text embeddings. The dot metric expects vectors that are already normalised to unit length. The l2 metric measures straight-line distance and is mainly useful for image embeddings.

## Indexing

Vectors are indexed with an HNSW graph. Two settings control its quality and its cost: `m`, the number of links per node, and `ef_construction`, the size of the candidate list while the graph is built.

### Index parameters

The default value of `m` is 16 and the default value of `ef_construction` is 200. Raising `m` to 32 improves recall on hard queries but roughly doubles the memory used by the graph. Lowering `ef_construction` to 100 makes ingestion about 40 percent faster at a small cost in recall.

### Batch ingestion

Send vectors in batches of up to 500 points per request. A batch larger than 500 points is rejected with the error `BATCH_TOO_LARGE`. Each point has an id, a vector and an optional payload of up to 8 KB of JSON metadata. Points with an id that already exists are replaced, not duplicated.

## Querying

A query sends one vector and asks for the `limit` nearest points. The default limit is 10 and the largest allowed limit is 200.

### Filters

A query may carry a payload filter. Filters support equality, a list of allowed values and numeric ranges. Filters are applied during the graph search, not after it, so a restrictive filter does not shrink the number of results below the limit unless fewer points match.

### Hybrid search

Hybrid search combines the vector score with a keyword score computed over a text field. The two ranked lists are merged with reciprocal rank fusion using a constant of 60. Enable it by passing `mode=hybrid` together with the query text.

## Maintenance

### Backups

Create a snapshot with `acmevs snapshot create docs`. A snapshot is a consistent copy of one collection and can be taken while the server is serving queries. Snapshots are stored in the `snapshots` folder of the data directory and are kept for 7 days unless you change `--snapshot-retention`.

### Compaction

Deleting points only marks them as removed. Compaction rewrites the segments and reclaims the disk space. It runs automatically at 03:00 server time, and you can start it by hand with `acmevs collection compact docs`. Compaction never blocks queries, but it can raise query latency by up to 15 percent while it runs.

### Upgrading

Stop the server, replace the binary and start it again. Data written by version 2.x is read by every later 2.x release without conversion. Upgrading across a major version needs the `acmevs migrate` command, which keeps the old data directory untouched and writes a new one next to it.
