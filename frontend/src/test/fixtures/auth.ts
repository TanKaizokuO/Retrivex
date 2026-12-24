import type { User } from "@/lib/api/types";

export const user: User = {
  id: "7d0f4c2a-6a51-4c4e-9d0a-0d9a3f8a1b11",
  email: "ada@example.com",
  role: "user",
  created_at: "2026-01-02T03:04:05Z",
};

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

export function failure(status: number, code: string, message: string) {
  return json(
    { error: { code, message, request_id: "req-1", details: {} } },
    status,
  );
}
