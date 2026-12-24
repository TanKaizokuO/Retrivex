"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  Suspense,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
} from "react";

import { Button } from "@/components/ui/button";
import { Field, Input } from "@/components/ui/field";
import { $api } from "@/lib/api/client";
import { toApiError, type ApiError } from "@/lib/api/errors";
import { safeNext } from "@/lib/safe-next";

type Mode = "login" | "register";

const COPY = {
  login: {
    title: "Sign in",
    submit: "Sign in",
    other: "/register",
    otherText: "No account?",
    otherLink: "Create one",
  },
  register: {
    title: "Create account",
    submit: "Create account",
    other: "/login",
    otherText: "Have an account?",
    otherLink: "Sign in",
  },
} as const;

interface Problems {
  email?: string;
  password?: string;
  /** The server's refusal. */
  form?: ApiError;
}

/** The same limits as the API, which checks them again. */
function check(mode: Mode, email: string, password: string): Problems {
  const problems: Problems = {};
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
    problems.email = "Enter an email address, such as name@example.com.";
  }
  if (!password) {
    problems.password = "Enter a password.";
  } else if (
    mode === "register" &&
    (password.length < 8 || password.length > 128)
  ) {
    problems.password = "Use 8 to 128 characters.";
  }
  return problems;
}

const noChange = () => () => {};

/** The link to the other form, keeping where to go afterwards. */
function OtherForm({ mode, next }: { mode: Mode; next: string | null }) {
  const { other, otherText, otherLink } = COPY[mode];
  return (
    <p className="text-muted">
      {otherText}{" "}
      <Link
        className="link"
        href={next ? `${other}?next=${encodeURIComponent(next)}` : other}
      >
        {otherLink}
      </Link>
    </p>
  );
}

function OtherFormWithNext({ mode }: { mode: Mode }) {
  return <OtherForm mode={mode} next={useSearchParams().get("next")} />;
}

export function AuthForm({ mode }: { mode: Mode }) {
  const copy = COPY[mode];
  const [problems, setProblems] = useState<Problems>({});
  const [created, setCreated] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const emailRef = useRef<HTMLInputElement>(null);
  const passwordRef = useRef<HTMLInputElement>(null);
  // Until React has the form, sending it would put the password into a page request.
  const ready = useSyncExternalStore(
    noChange,
    () => true,
    () => false,
  );
  // Errors are shown in the form, and a 401 here means a wrong password.
  const quiet = { meta: { silent: true, anonymous: true } };
  const register = $api.useMutation("post", "/api/v1/auth/register", quiet);
  const login = $api.useMutation("post", "/api/v1/auth/login", quiet);
  const pending = register.isPending || login.isPending || leaving;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const email = emailRef.current?.value.trim() ?? "";
    const password = passwordRef.current?.value ?? "";
    const found = check(mode, email, password);
    setProblems(found);
    if (found.email) return emailRef.current?.focus();
    if (found.password) return passwordRef.current?.focus();

    const body = { email, password };
    let signingIn = mode === "login";
    try {
      if (mode === "register") {
        // Registering does not sign in.
        await register.mutateAsync({ body });
        setCreated(true);
        signingIn = true;
      }
      await login.mutateAsync({ body });
    } catch (error) {
      const failure = toApiError(error);
      if (!signingIn && failure.code === "ALREADY_EXISTS") {
        setProblems({ email: failure.message });
        emailRef.current?.focus();
      } else {
        setProblems({ form: failure });
      }
      return;
    }
    setLeaving(true);
    const next = new URLSearchParams(window.location.search).get("next");
    // A full load, so nothing fetched while signed out is kept.
    window.location.assign(safeNext(next, window.location.origin));
  }

  const refusal = problems.form;
  return (
    <div className="mx-auto flex w-full max-w-90 flex-col gap-4 px-4 py-8">
      <h1 className="text-xl font-semibold">{copy.title}</h1>
      {refusal && (
        <div role="alert" className="rounded-md bg-danger-soft p-3 text-danger">
          {created && mode === "register" && (
            <p>Your account was created. Signing you in failed.</p>
          )}
          <p className="break-words">
            {refusal.message}
            {refusal.retryAfter
              ? ` Try again in ${refusal.retryAfter} seconds.`
              : ""}
          </p>
          {refusal.requestId && (
            <p className="font-mono text-xs break-all">
              Request ID: {refusal.requestId}
            </p>
          )}
        </div>
      )}
      <form
        method="post"
        noValidate
        onSubmit={submit}
        className="flex flex-col gap-3"
      >
        <Field label="Email" required error={problems.email}>
          <Input
            ref={emailRef}
            name="email"
            type="email"
            autoComplete="email"
            maxLength={320}
            data-testid="auth-email"
          />
        </Field>
        <Field
          label="Password"
          required
          error={problems.password}
          hint={mode === "register" ? "8 to 128 characters." : undefined}
        >
          <Input
            ref={passwordRef}
            name="password"
            type="password"
            autoComplete={
              mode === "register" ? "new-password" : "current-password"
            }
            data-testid="auth-password"
          />
        </Field>
        <Button
          type="submit"
          variant="primary"
          loading={pending}
          disabled={!ready}
          data-testid="auth-submit"
        >
          {copy.submit}
        </Button>
      </form>
      <Suspense fallback={<OtherForm mode={mode} next={null} />}>
        <OtherFormWithNext mode={mode} />
      </Suspense>
    </div>
  );
}
