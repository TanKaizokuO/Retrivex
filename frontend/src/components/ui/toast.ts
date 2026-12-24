import { toast as sonner } from "sonner";

import { ApiError } from "@/lib/api/errors";

/** Shown by the `<Toaster />` in the root layout. */
export const toast = {
  success(message: string): void {
    sonner.success(message);
  },
  error(error: ApiError | string): void {
    if (typeof error === "string") {
      sonner.error(error);
      return;
    }
    sonner.error(error.message, {
      description: error.requestId
        ? `Request ID: ${error.requestId}`
        : undefined,
    });
  },
};
