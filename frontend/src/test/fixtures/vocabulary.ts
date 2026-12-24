import type { Vocabulary } from "@/lib/api/types";

export const limits: Vocabulary["limits"] = {
  max_upload_mb: 1,
  zip_max_total_mb: 2,
  zip_max_entries: 4,
};

export const fileTypes: Vocabulary["file_types"] = {
  ".txt": "txt",
  ".md": "md",
  ".zip": "zip",
  ".env": "config",
};
