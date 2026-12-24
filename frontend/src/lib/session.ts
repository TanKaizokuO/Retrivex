import { ApiError } from "@/lib/api/errors";

export type Navigate = (url: string) => void;

export function loginUrl(next: string): string {
  return `/login?next=${encodeURIComponent(next)}`;
}

/** A 401 that means the session is missing or over, not that a password was wrong. */
export function isSignedOut(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 401 &&
    error.code !== "INVALID_CREDENTIALS"
  );
}

/**
 * On such an error, leave for the login page with a full load, which starts with an empty query
 * cache and no hidden pages, and come back afterwards. The page that was left may be kept by the
 * browser for the Back button; `app/providers.tsx` loads it again if it comes back. Does nothing
 * on the sign-in pages themselves.
 */
export function redirectIfSignedOut(
  error: unknown,
  navigate: Navigate = (url) => window.location.assign(url),
): boolean {
  if (!isSignedOut(error) || typeof window === "undefined") return false;
  const { pathname, search } = window.location;
  if (pathname === "/login" || pathname === "/register") return false;
  navigate(loginUrl(pathname + search));
  return true;
}
