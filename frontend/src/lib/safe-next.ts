/** Where to go after signing in when `next` is missing or points anywhere else. */
export const HOME_AFTER_LOGIN = "/dashboard";

/**
 * The `next` parameter as a path on `origin`. Anything that could leave the origin gives the
 * dashboard: `//host`, `/\host`, a tab or newline the URL parser would drop, an absolute URL.
 */
export function safeNext(
  next: string | null | undefined,
  origin: string,
): string {
  if (!next?.startsWith("/") || /[\\\u0000-\u001f\u007f]/.test(next)) {
    return HOME_AFTER_LOGIN;
  }
  try {
    const url = new URL(next, origin);
    // `/..//host` stays on the origin but normalises to `//host`, which would leave it if
    // resolved again.
    if (url.origin !== origin || url.pathname.startsWith("//")) {
      return HOME_AFTER_LOGIN;
    }
    return url.pathname + url.search + url.hash;
  } catch {
    return HOME_AFTER_LOGIN;
  }
}
