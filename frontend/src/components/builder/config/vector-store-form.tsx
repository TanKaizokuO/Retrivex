import { Facts } from "@/components/project/facts";

/** One store, so there is nothing to choose. */
export function VectorStoreForm() {
  return (
    <Facts
      items={[
        ["Store", "pgvector, HNSW, or an exact scan above 2,000 dimensions"],
        ["Distance", "cosine"],
      ]}
    />
  );
}
