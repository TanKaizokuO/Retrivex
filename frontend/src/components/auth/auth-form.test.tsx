import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderToString } from "react-dom/server";
import { QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthForm } from "@/components/auth/auth-form";
import { makeQueryClient } from "@/lib/api/query-client";
import { failure, json, user } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

const params = vi.hoisted(() => ({ current: new URLSearchParams() }));
vi.mock("next/navigation", () => ({
  useSearchParams: () => params.current,
}));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();
const assign = vi.fn<(url: string) => void>();
const origin = window.location.origin;

function visit(search: string) {
  params.current = new URLSearchParams(search);
  vi.stubGlobal("location", {
    origin,
    href: `${origin}/login${search}`,
    pathname: "/login",
    search,
    assign,
  });
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  visit("");
});

afterEach(() => {
  fetchMock.mockReset();
  assign.mockReset();
  vi.unstubAllGlobals();
});

async function fill(email: string, password: string, button: string) {
  const actor = userEvent.setup();
  await actor.type(screen.getByLabelText(/^Email/), email);
  await actor.type(screen.getByLabelText(/^Password/), password);
  await actor.click(screen.getByRole("button", { name: button }));
  return actor;
}

const paths = () =>
  fetchMock.mock.calls.map(([request]) => new URL(request.url).pathname);

describe("AuthForm", () => {
  it("cannot be sent before the page has loaded its script", () => {
    const html = renderToString(
      <QueryClientProvider client={makeQueryClient()}>
        <AuthForm mode="login" />
      </QueryClientProvider>,
    );
    const page = document.createElement("div");
    page.innerHTML = html;
    expect(page.querySelector("form")).toHaveAttribute("method", "post");
    expect(page.querySelector("button[type=submit]")).toBeDisabled();
  });

  it("signs in and goes to `next`", async () => {
    visit("?next=%2Fprojects%3Fpage%3D2");
    fetchMock.mockImplementation(async () =>
      json({ user, access_token: "x", token_type: "bearer" }),
    );
    renderWithClient(<AuthForm mode="login" />);
    await fill("ada@example.com", "correct horse", "Sign in");
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith("/projects?page=2"),
    );
    expect(paths()).toEqual(["/api/v1/auth/login"]);
    expect(await fetchMock.mock.calls[0][0].json()).toEqual({
      email: "ada@example.com",
      password: "correct horse",
    });
  });

  it("never follows `next` off the site", async () => {
    visit("?next=%2F%2Fevil.example");
    fetchMock.mockImplementation(async () =>
      json({ user, access_token: "x", token_type: "bearer" }),
    );
    renderWithClient(<AuthForm mode="login" />);
    await fill("ada@example.com", "correct horse", "Sign in");
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/dashboard"));
  });

  it("shows a refusal in the form, without a redirect", async () => {
    fetchMock.mockImplementation(async () =>
      failure(401, "INVALID_CREDENTIALS", "Invalid email or password"),
    );
    const { navigate } = renderWithClient(<AuthForm mode="login" />);
    await fill("ada@example.com", "wrong password", "Sign in");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Invalid email or password");
    expect(alert).toHaveTextContent("Request ID: req-1");
    expect(assign).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("checks the fields first and focuses the wrong one", async () => {
    renderWithClient(<AuthForm mode="register" />);
    await fill("ada@example.com", "short", "Create account");
    const password = screen.getByLabelText(/^Password/);
    expect(password).toHaveFocus();
    expect(password).toBeInvalid();
    expect(password).toHaveAccessibleDescription(
      "8 to 128 characters. Use 8 to 128 characters.",
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("registers and then signs in", async () => {
    fetchMock.mockImplementation(async (request) =>
      request.url.endsWith("/register")
        ? json(user, 201)
        : json({ user, access_token: "x", token_type: "bearer" }),
    );
    renderWithClient(<AuthForm mode="register" />);
    await fill("ada@example.com", "correct horse", "Create account");
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/dashboard"));
    expect(paths()).toEqual(["/api/v1/auth/register", "/api/v1/auth/login"]);
  });

  it("puts a taken address on the email field", async () => {
    fetchMock.mockImplementation(async () =>
      failure(409, "ALREADY_EXISTS", "An account with this email already exists"),
    );
    renderWithClient(<AuthForm mode="register" />);
    await fill("ada@example.com", "correct horse", "Create account");
    await waitFor(() =>
      expect(screen.getByLabelText(/^Email/)).toHaveAccessibleDescription(
        "An account with this email already exists",
      ),
    );
    expect(screen.getByLabelText(/^Email/)).toHaveFocus();
    expect(assign).not.toHaveBeenCalled();
  });

  it("says so when the account was made but signing in failed", async () => {
    fetchMock.mockImplementation(async (request) =>
      request.url.endsWith("/register")
        ? json(user, 201)
        : failure(429, "RATE_LIMIT_EXCEEDED", "Too many sign-in attempts"),
    );
    renderWithClient(<AuthForm mode="register" />);
    await fill("ada@example.com", "correct horse", "Create account");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Your account was created. Signing you in failed.",
    );
  });

  it("keeps `next` on the link to the other form", () => {
    visit("?next=%2Fprojects");
    renderWithClient(<AuthForm mode="login" />);
    expect(screen.getByRole("link", { name: "Create one" })).toHaveAttribute(
      "href",
      "/register?next=%2Fprojects",
    );
  });
});
