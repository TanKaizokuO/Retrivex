import type { Project, ProjectTemplate } from "@/lib/api/types";

export function project(name: string, over: Partial<Project> = {}): Project {
  return {
    id: `id-${name}`,
    name,
    description: null,
    status: "active",
    total_files: 0,
    total_chunks: 0,
    dominant_doc_type: null,
    created_at: "2026-01-02T03:04:05Z",
    updated_at: "2026-01-02T03:04:05Z",
    ...over,
  };
}

export function page(items: Project[], total = items.length, number = 1) {
  return { items, total, page: number, per_page: 24 };
}

export const templates: ProjectTemplate[] = [
  {
    id: "legal",
    name: "Legal Q&A",
    description: "Contracts and policies",
    chunking: { method: "semantic", chunk_size: 500, overlap: 75 },
  },
  {
    id: "blank",
    name: "Start blank",
    description: "Choose settings later",
    chunking: null,
  },
];
