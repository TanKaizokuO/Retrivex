import Link from "next/link";
import { Suspense } from "react";

import { MeasuredResults } from "@/components/landing/bench-stats";
import { LandingActions } from "@/components/landing/landing-actions";
import { BUILDER_READY } from "@/lib/features";

const STEPS = [
  {
    name: "Analyse",
    text: "Upload files and see their type, structure and text statistics.",
    href: "/analyze",
    link: "Analyse documents",
  },
  {
    name: "Recommend",
    text: "Fixed rules propose chunking, embedding, retrieval and reranking, with their reasons.",
    href: "/guide",
    link: "Read the strategy guide",
  },
  {
    name: "Build",
    text: "Arrange the steps as a pipeline over a project's documents.",
    href: BUILDER_READY ? "/pipelines" : "/projects",
    link: BUILDER_READY ? "Open pipelines" : "Open projects",
  },
  {
    name: "Run",
    text: "Ask a project's documents a question and see which chunks answer it.",
    href: "/projects",
    link: "Choose a project",
  },
  {
    name: "Benchmark",
    text: "Compare configurations on a golden set of questions with known answers.",
    href: "/benchmarks",
    link: "See the benchmarks",
  },
];

export default function Home() {
  return (
    <div className="page flex flex-col gap-8 py-8">
      <div className="flex flex-col gap-3">
        <h1 className="text-3xl font-semibold">
          Build and benchmark RAG pipelines
        </h1>
        <p className="max-w-prose text-muted">
          Retrivex analyses your documents, recommends chunking, retrieval and
          reranking, and measures the choice on a golden question set.
        </p>
        <Suspense fallback={<div className="min-h-8" />}>
          <LandingActions />
        </Suspense>
      </div>
      <Suspense fallback={null}>
        <MeasuredResults />
      </Suspense>
      <section aria-labelledby="how" className="flex flex-col gap-3">
        <h2 id="how" className="text-base font-semibold">
          How it works
        </h2>
        <ol className="flex flex-col divide-y divide-border border-y border-border">
          {STEPS.map(({ name, text, href, link }) => (
            <li
              key={name}
              className="flex flex-col gap-1 py-3 md:flex-row md:items-baseline md:gap-4"
            >
              <h3 className="shrink-0 font-medium md:w-28">{name}</h3>
              <p className="min-w-0 flex-1 text-muted">{text}</p>
              <p className="shrink-0 md:w-48">
                <Link className="link" href={href}>
                  {link}
                </Link>
              </p>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
