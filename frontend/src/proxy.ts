import { NextResponse, type NextRequest } from "next/server";

// A convenience, so a signed-out visitor is not shown an empty page: only the cookie's presence
// is checked here. The API decides who may see what.
export function proxy(request: NextRequest) {
  // The `__Host-` name when the API's cookie is `Secure`, the plain one in plain-http development.
  const names = ["__Host-retrivex_session", "retrivex_session"];
  if (names.some((name) => request.cookies.get(name)?.value)) {
    return NextResponse.next();
  }
  const login = new URL("/login", request.url);
  const { pathname, search } = request.nextUrl;
  login.searchParams.set("next", pathname + search);
  return NextResponse.redirect(login);
}

// Never add `/api` here: Next buffers a matched request body and truncates it at 10 MB.
export const config = {
  matcher: [
    "/dashboard/:path*",
    "/projects/:path*",
    "/analyze/:path*",
    "/visualizer/:path*",
    "/pipelines/:path*",
    "/datasets/:path*",
  ],
};
