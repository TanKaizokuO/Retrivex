import Link from "next/link";

export default function Home() {
  return (
    <div className="page pt-8">
      <h1 className="text-3xl font-semibold">Retrivex</h1>
      <p className="max-w-prose text-muted">
        Build, compare and benchmark retrieval pipelines.
      </p>
      <p className="mt-4 flex flex-wrap gap-4">
        <Link className="link" href="/login">Sign in</Link>
        <Link className="link" href="/register">Create an account</Link>
        <Link className="link" href="/benchmarks">Benchmarks</Link>
        <Link className="link" href="/guide">Strategy guide</Link>
      </p>
    </div>
  );
}
